"""Private resumable sessions and per-question, source-bound grading rubrics."""
from __future__ import annotations

import json
import re
import unicodedata
from typing import Any
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from psycopg.types.json import Jsonb

from question_refiner import fetch_question, input_hash
from review_scheduler import check_question_access, require_personal_membership, is_discarded

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS recallforge.web_study_sessions (
        user_id TEXT NOT NULL REFERENCES recallforge.web_accounts(user_id) ON DELETE CASCADE,
        collection TEXT NOT NULL, mode TEXT NOT NULL, corpus_id TEXT NOT NULL,
        state JSONB NOT NULL, client_revision BIGINT NOT NULL DEFAULT 0, updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY(user_id,collection,mode)
    )""",
    """CREATE TABLE IF NOT EXISTS recallforge.web_question_keywords (
        user_id TEXT NOT NULL REFERENCES recallforge.web_accounts(user_id) ON DELETE CASCADE,
        collection TEXT NOT NULL, mode TEXT NOT NULL, corpus_id TEXT NOT NULL,
        question_id TEXT NOT NULL, question_version TEXT NOT NULL,
        keywords JSONB NOT NULL, PRIMARY KEY(user_id,collection,mode,corpus_id,question_id,question_version)
    )""",
)

def init_preferences(conn):
    for sql in SCHEMA:
        conn.execute(sql)

def compact(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFC", value)).casefold()

def validate_keywords(keywords, reference):
    """A user may select required terms from the existing reference, not add facts."""
    seen, result = set(), []
    for value in keywords:
        term = " ".join(value.split())
        key = compact(term)
        if not key or len(term) > 80 or key not in compact(reference):
            raise ValueError("키워드는 모범답안에 포함된 표현이어야 합니다.")
        if key not in seen:
            seen.add(key)
            result.append(term)
    return result

def read_keywords(conn, user, collection, mode, corpus, qid, version):
    row = conn.execute("""SELECT keywords FROM recallforge.web_question_keywords
        WHERE user_id=%s AND collection=%s AND mode=%s AND corpus_id=%s
          AND question_id=%s AND question_version=%s""",
        (user,collection,mode,corpus,qid,version)).fetchone()
    return row["keywords"] if isinstance(row, dict) else []

class KeywordsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    question_version: str = Field(pattern=r"^[a-f0-9]{64}$")
    keywords: list[str] = Field(max_length=12)

class SessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: dict[str, Any] | None
    revision: int = Field(ge=0, le=9_000_000_000_000_000)

def validate_snapshot(state):
    """Display-only checkpoint. Never authorize a grade from this client state."""
    if state is None:
        return
    if len(json.dumps(state, ensure_ascii=False).encode()) > 512_000:
        raise ValueError("복습 저장 용량을 초과했습니다.")
    qs = state.get("questions")
    if not isinstance(qs,list) or not 1 <= len(qs) <= 30:
        raise ValueError("복습 목록이 올바르지 않습니다.")
    index = state.get("index")
    if type(index) is not int or not 0 <= index < len(qs):
        raise ValueError("복습 위치가 올바르지 않습니다.")
    for q in qs:
        if (not isinstance(q,dict) or not isinstance(q.get("question_id"),str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}",q["question_id"])
            or not isinstance(q.get("question_version"),str)
            or not re.fullmatch(r"[a-f0-9]{64}",q["question_version"])):
            raise ValueError("복습 문제 버전이 올바르지 않습니다.")
    if not isinstance(state.get("counts"),dict) or not isinstance(state.get("outcomes"),list):
        raise ValueError("복습 기록 형식 오류")
    if not isinstance(state.get("attempt"),str) or not isinstance(state.get("answer"),str):
        raise ValueError("복습 입력 형식 오류")
    if state.get("rating") not in {"again","hard","good","easy"}:
        raise ValueError("복습 난이도 형식 오류")
    if type(state.get("practice")) is not bool:
        raise ValueError("복습 방식 형식 오류")

def make_router(*, require_account, settings, db_connect, active_corpus, service_errors):
    router = APIRouter()

    def context(conn):
        mode, collection = settings()
        return mode, collection, active_corpus(conn, collection)

    def question(conn, account, mode, collection, corpus, qid, version):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}",qid):
            raise HTTPException(404,"문제를 찾을 수 없습니다.")
        row = fetch_question(conn,collection,corpus,qid)
        if row.get("question_scope")=="personal":
            # Preview already lets a learner inspect their own draft. Allow
            # selecting source terms there without granting review eligibility.
            require_personal_membership(conn,row,account.user_id,mode)
            if is_discarded(conn,row,account.user_id,mode):
                raise HTTPException(409,"버린 문제입니다.")
        else:
            check_question_access(conn,row,account.user_id,mode)
        if row.get("question_type") == "photo":
            raise HTTPException(400,"사진 문제의 키워드 채점은 지원하지 않습니다.")
        if input_hash(row) != version:
            raise HTTPException(409,"문제가 변경되었습니다. 다시 불러오세요.")
        return row

    @router.get("/api/study-session")
    def load_session(account=Depends(require_account)):
        with service_errors(), db_connect() as conn:
            mode, collection, corpus = context(conn)
            row = conn.execute("""SELECT state,client_revision FROM recallforge.web_study_sessions
                WHERE user_id=%s AND collection=%s AND mode=%s AND corpus_id=%s""",
                (account.user_id,collection,mode,corpus)).fetchone()
            return {"state":row["state"] if row else None,"revision":row["client_revision"] if row else 0}

    @router.put("/api/study-session")
    def save_session(body: SessionRequest, account=Depends(require_account)):
        try:
            validate_snapshot(body.state)
        except ValueError as exc:
            raise HTTPException(422,str(exc)) from None
        with service_errors(), db_connect() as conn:
            mode, collection, corpus = context(conn)
            conn.execute("""INSERT INTO recallforge.web_study_sessions
                (user_id,collection,mode,corpus_id,state,client_revision) VALUES (%s,%s,%s,%s,%s,%s)
                ON CONFLICT(user_id,collection,mode) DO UPDATE SET corpus_id=EXCLUDED.corpus_id,
                state=EXCLUDED.state,client_revision=EXCLUDED.client_revision,updated_at=now()
                WHERE recallforge.web_study_sessions.corpus_id<>EXCLUDED.corpus_id
                   OR recallforge.web_study_sessions.client_revision<=EXCLUDED.client_revision""",
                (account.user_id,collection,mode,corpus,Jsonb(body.state),body.revision))
            return {"saved":True}

    @router.get("/api/keywords/{qid}")
    def get_keywords(qid: str, question_version: str, account=Depends(require_account)):
        with service_errors(),db_connect() as conn:
            mode,collection,corpus=context(conn)
            question(conn,account,mode,collection,corpus,qid,question_version)
            return {"keywords":read_keywords(conn,account.user_id,collection,mode,corpus,qid,question_version)}

    @router.put("/api/keywords/{qid}")
    def set_keywords(qid: str, body: KeywordsRequest, account=Depends(require_account)):
        with service_errors(),db_connect() as conn:
            mode,collection,corpus=context(conn)
            row=question(conn,account,mode,collection,corpus,qid,body.question_version)
            try:
                keywords=validate_keywords(body.keywords,row["answer"])
            except ValueError as exc:
                raise HTTPException(422,str(exc)) from None
            keys=(account.user_id,collection,mode,corpus,qid,body.question_version)
            if keywords:
                conn.execute("""INSERT INTO recallforge.web_question_keywords
                   (user_id,collection,mode,corpus_id,question_id,question_version,keywords)
                   VALUES (%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT(user_id,collection,mode,corpus_id,question_id,question_version)
                   DO UPDATE SET keywords=EXCLUDED.keywords""",(*keys,Jsonb(keywords)))
            else:
                conn.execute("""DELETE FROM recallforge.web_question_keywords WHERE
                   user_id=%s AND collection=%s AND mode=%s AND corpus_id=%s
                   AND question_id=%s AND question_version=%s""",keys)
            return {"keywords":keywords}
    return router
