"""Per-learner draft review and explicit, budget-bounded weak-question generation."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal

from accounts import Account
from answer_evaluator import preflight
from question_refiner import fetch_question, input_hash, lock_corpus, model_from_env
from review_scheduler import require_personal_membership, personal_decision
from weak_question_generator import (
    choose_targets, retrieve_sources, visible_questions, generate_candidate, save_result,
)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    question_version: str = Field(pattern=r"^[a-f0-9]{64}$")
    decision: Literal["approved", "rejected"]


class WeakRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    confirmed: bool
    limit: int = Field(default=1, ge=1, le=3)


def make_router(*, require_account, settings, db_connect, active_corpus, read_api_key,
                user_upstage_client, service_errors, paid_lock):
    router = APIRouter()

    def question(conn, account, mode, collection, corpus, qid, *, lock=False):
        # Membership must be checked even for globally approved personal cards.
        row = fetch_question(conn, collection, corpus, qid, lock=lock)
        try:
            require_personal_membership(conn, row, account.user_id, mode)
        except ValueError:
            raise HTTPException(404, "검수할 개인 문제를 찾을 수 없습니다.") from None
        return row

    @router.get("/api/personal")
    def personal(account: Account = Depends(require_account)):
        mode, collection = settings()
        with service_errors(), db_connect() as conn:
            corpus = active_corpus(conn, collection)
            rows = conn.execute("""
                SELECT q.question_id,q.subject,q.question_text,q.review_status,
                       q.evidence_pages,d.decision AS personal_review_status
                FROM recallforge.questions q
                JOIN recallforge.study_chunks c USING(collection,corpus_id,chunk_id)
                LEFT JOIN recallforge.personal_question_decisions d
                  ON d.question_id=q.question_id AND d.question_fingerprint=q.fingerprint
                  AND d.collection=q.collection AND d.corpus_id=q.corpus_id
                  AND d.user_id=%s AND d.mode=%s
                WHERE q.collection=%s AND q.corpus_id=%s
                  AND q.question_scope='personal' AND q.question_type IN ('cloze','short_answer') AND q.review_status IN ('draft','approved')
                  AND EXISTS(SELECT 1 FROM recallforge.personal_question_memberships m
                     WHERE m.user_id=%s AND m.mode=%s AND m.question_id=q.question_id
                       AND m.collection=q.collection AND m.corpus_id=q.corpus_id)
                AND (c.private_owner IS NULL OR c.private_owner=%s)
                AND NOT EXISTS (SELECT 1 FROM recallforge.question_discards x
                  WHERE x.user_id=%s AND x.mode=%s AND x.question_id=q.question_id
                    AND x.collection=q.collection AND x.corpus_id=q.corpus_id)
                ORDER BY (d.decision IS NULL AND q.review_status='draft') DESC, q.created_at DESC
                LIMIT 100
            """, (account.user_id,mode,collection,corpus,account.user_id,mode,account.user_id,account.user_id,mode)).fetchall()
            return {"questions": rows}

    @router.get("/api/personal/{qid}/preview")
    def preview(qid: str, account: Account = Depends(require_account)):
        mode, collection = settings()
        with service_errors(), db_connect() as conn:
            corpus = active_corpus(conn, collection)
            row = question(conn, account, mode, collection, corpus, qid)
            return {"question_id":qid, "question_version":input_hash(row),
                    "subject":row["subject"], "question_text":row["question_text"],
                    "answer":row["answer"], "evidence":row["evidence"],
                    "evidence_pages":row["evidence_pages"], "source":row["source"],
                    "personal_review_status":personal_decision(conn,row,account.user_id,mode),
                    "source_ok":preflight(row) is None}

    @router.post("/api/personal/{qid}/decision")
    def decide(qid: str, body: Decision, account: Account = Depends(require_account)):
        mode, collection = settings()
        with service_errors(), db_connect() as conn:
            corpus = active_corpus(conn, collection)
            lock_corpus(conn,collection,corpus)
            conn.execute("SELECT user_id FROM recallforge.review_users WHERE user_id=%s FOR UPDATE",(account.user_id,)).fetchone()
            row = question(conn, account, mode, collection, corpus, qid, lock=True)
            if input_hash(row) != body.question_version:
                raise HTTPException(409, "문제가 변경되었습니다. 다시 검수하세요.")
            if body.decision == "approved" and preflight(row) is not None:
                raise HTTPException(422, "원문 검증에 실패한 문제는 승인할 수 없습니다.")
            conn.execute("""
                INSERT INTO recallforge.personal_question_decisions
                (user_id,mode,question_id,question_fingerprint,collection,corpus_id,decision)
                VALUES (%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT(user_id,mode,question_id,question_fingerprint)
                DO UPDATE SET decision=EXCLUDED.decision,decided_at=now()
            """,(account.user_id,mode,qid,row["fingerprint"],collection,corpus,body.decision))
            return {"question_id":qid,"decision":body.decision}

    @router.post("/api/personal/weak")
    def weak(body: WeakRequest, account: Account = Depends(require_account)):
        mode, collection = settings()
        if not body.confirmed:
            raise HTTPException(400, "문제 생성 비용을 확인하세요.")
        if not paid_lock.acquire(blocking=False):
            raise HTTPException(409, "다른 분석 또는 채점이 진행 중입니다.")
        try:
            with service_errors():
                with db_connect() as conn:
                    corpus = active_corpus(conn,collection)
                    rows, skipped = choose_targets(conn,collection,corpus,account.user_id,mode,None,2,body.limit)
                    key = read_api_key(conn,account)
                if not rows:
                    return {"selected":0,"results":[],"skipped":skipped}
                if not key:
                    raise HTTPException(409, "본인의 Upstage API 키를 등록하세요.")
                model = model_from_env(None,"UPSTAGE_WEAK_MODEL")
                refiner = model_from_env(None,"UPSTAGE_REFINER_MODEL")
                results = []
                with user_upstage_client(key) as client:
                    for parent in rows:
                        sources = retrieve_sources(collection,corpus,parent,4,client=client)
                        with db_connect() as conn:
                            existing = visible_questions(conn,collection,corpus,account.user_id,mode,parent["subject"])
                        candidate = generate_candidate(client,model,refiner,parent,sources,existing)
                        with db_connect() as conn:
                            result = save_result(conn,account.user_id,mode,parent,sources,candidate,model,refiner,2)
                        results.append({k:result.get(k) for k in ("concept","outcome","question_id")})
                return {"selected":len(rows),"results":results,"skipped":skipped}
        finally:
            paid_lock.release()
    return router
