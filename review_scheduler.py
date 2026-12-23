#!/usr/bin/env python3
"""RecallForge: persistent per-user FSRS review scheduling.

Requires Python >=3.10 and fsrs==6.3.4:
    python -m pip install fsrs==6.3.4

Local developer CLI:
    python review_scheduler.py demo
    python review_scheduler.py init
    python review_scheduler.py --user inho --test due --subject 민법
    python review_scheduler.py --user inho --test quiz --subject 민법 --limit 3
    python review_scheduler.py --user inho --test stats
    python review_scheduler.py --user inho --test weak

Real study (approved questions only; omit --test):
    python review_scheduler.py --user jungwoo due
    python review_scheduler.py --user jungwoo quiz
    python review_scheduler.py --user jungwoo stats

Test and real records are separate even for the same user identifier. User IDs
are local development identifiers, NOT authentication or authorization. The future
HTTP/mobile layer must authenticate users and derive the ID server-side.
"""
from __future__ import annotations

from source_quality import eligible_sql

import argparse
import hashlib
import json
import re
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from importlib.metadata import version
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from question_generator import DEFAULT_COLLECTION, active_corpus, db_connect, load_env, upstage_client
from question_refiner import SELECT_QUESTION, fetch_question, input_hash, lock_corpus, model_from_env, report_error
from answer_evaluator import evaluate_answer, preflight

FSRS_VERSION = "6.3.4"
SCHEDULER_VERSION = "recallforge-fsrs-v1"
DESIRED_RETENTION = 0.90
MAX_INTERVAL_DAYS = 365
SEOUL = ZoneInfo("Asia/Seoul")
UTC = timezone.utc
RATINGS = ("again", "hard", "good", "easy")
VERDICTS = ("correct", "partial", "incorrect")

# One row per local learner. Separate test/real state is enforced in both keys
# and queries. No user credentials or real identity information is required.
CREATE_USERS = """
CREATE TABLE IF NOT EXISTS recallforge.review_users (
    user_id TEXT PRIMARY KEY CHECK (length(user_id) BETWEEN 1 AND 64),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""

# Study history follows the particular question *version*, not just its stable ID.
# Refining an answer/blank changes fingerprint, so prior learning remains auditable
# but the changed version starts fresh. Old corpora are retained, not mixed.
CREATE_CARDS = """
CREATE TABLE IF NOT EXISTS recallforge.review_cards (
    user_id TEXT NOT NULL REFERENCES recallforge.review_users(user_id),
    mode TEXT NOT NULL CHECK (mode IN ('study','test')),
    question_id TEXT NOT NULL REFERENCES recallforge.questions(question_id),
    question_fingerprint TEXT NOT NULL,
    collection TEXT NOT NULL,
    corpus_id TEXT NOT NULL,
    fsrs_card JSONB NOT NULL,
    fsrs_version TEXT NOT NULL,
    scheduler_version TEXT NOT NULL,
    due_at TIMESTAMPTZ NOT NULL,
    last_review_at TIMESTAMPTZ NOT NULL,
    correct_count INTEGER NOT NULL DEFAULT 0 CHECK(correct_count>=0),
    partial_count INTEGER NOT NULL DEFAULT 0 CHECK(partial_count>=0),
    incorrect_count INTEGER NOT NULL DEFAULT 0 CHECK(incorrect_count>=0),
    again_count INTEGER NOT NULL DEFAULT 0 CHECK(again_count>=0),
    hard_count INTEGER NOT NULL DEFAULT 0 CHECK(hard_count>=0),
    last_verdict TEXT NOT NULL CHECK(last_verdict IN ('correct','partial','incorrect')),
    last_rating TEXT NOT NULL CHECK(last_rating IN ('again','hard','good','easy')),
    PRIMARY KEY(user_id,mode,question_id,question_fingerprint),
    CHECK(due_at>last_review_at)
)
"""
# Personal variants live in the ordinary questions table but require explicit
# assignment to a learner AND mode. Existing questions migrate to shared.
ADD_QUESTION_SCOPE = """
ALTER TABLE recallforge.questions ADD COLUMN IF NOT EXISTS question_scope TEXT
NOT NULL DEFAULT 'shared' CHECK (question_scope IN ('shared','personal'))
"""
CREATE_WEAK_ASSIGNMENTS = """
CREATE TABLE IF NOT EXISTS recallforge.weak_question_assignments (
    user_id TEXT NOT NULL REFERENCES recallforge.review_users(user_id),
    mode TEXT NOT NULL CHECK (mode IN ('study','test')),
    question_id TEXT NOT NULL REFERENCES recallforge.questions(question_id),
    parent_question_id TEXT NOT NULL REFERENCES recallforge.questions(question_id),
    parent_fingerprint TEXT NOT NULL,
    collection TEXT NOT NULL,
    corpus_id TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY(user_id,mode,question_id),
    CHECK(question_id<>parent_question_id)
)
"""
CREATE_WEAK_ASSIGNMENT_INDEX = """
CREATE INDEX IF NOT EXISTS weak_assignments_parent_idx
ON recallforge.weak_question_assignments(user_id,mode,parent_question_id,parent_fingerprint)
"""

# A scope-derived question may be attached to multiple chosen PDF topics and
# never requires a fake parent question. Both assignment sources grant access.
CREATE_SCOPE_ASSIGNMENTS = """
CREATE TABLE IF NOT EXISTS recallforge.scope_question_assignments (
    user_id TEXT NOT NULL REFERENCES recallforge.review_users(user_id),
    mode TEXT NOT NULL CHECK (mode IN ('study','test')),
    question_id TEXT NOT NULL REFERENCES recallforge.questions(question_id),
    topic_id TEXT NOT NULL,
    scope_topic TEXT NOT NULL,
    collection TEXT NOT NULL,
    corpus_id TEXT NOT NULL,
    scope_pages INTEGER[] NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY(user_id,mode,topic_id,question_id)
)
"""
CREATE_SCOPE_ASSIGNMENT_INDEX = """
CREATE INDEX IF NOT EXISTS scope_assignments_user_idx
ON recallforge.scope_question_assignments(user_id,mode,collection,corpus_id,question_id)
"""
CREATE_PHOTOS = """
CREATE TABLE IF NOT EXISTS recallforge.photo_questions (
    question_id TEXT PRIMARY KEY REFERENCES recallforge.questions(question_id),
    user_id TEXT NOT NULL REFERENCES recallforge.review_users(user_id),
    mode TEXT NOT NULL CHECK(mode IN ('study','test')),
    collection TEXT NOT NULL, corpus_id TEXT NOT NULL,
    mime TEXT NOT NULL CHECK(mime IN ('image/jpeg','image/png','image/webp')),
    original_bytes BYTEA NOT NULL CHECK(octet_length(original_bytes) BETWEEN 1 AND 8388608),
    sha256 TEXT NOT NULL, has_reference BOOLEAN NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""
CREATE_DISCARDS = """
CREATE TABLE IF NOT EXISTS recallforge.question_discards (
    user_id TEXT NOT NULL REFERENCES recallforge.review_users(user_id),
    mode TEXT NOT NULL CHECK(mode IN ('study','test')),
    question_id TEXT NOT NULL REFERENCES recallforge.questions(question_id),
    collection TEXT NOT NULL, corpus_id TEXT NOT NULL,
    question_fingerprint TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY(user_id,mode,question_id)
)
"""
CREATE_PERSONAL_MEMBERSHIPS = """
CREATE OR REPLACE VIEW recallforge.personal_question_memberships AS
SELECT user_id,mode,question_id,collection,corpus_id FROM recallforge.weak_question_assignments
UNION
SELECT user_id,mode,question_id,collection,corpus_id FROM recallforge.scope_question_assignments
UNION
SELECT user_id,mode,question_id,collection,corpus_id FROM recallforge.photo_questions
"""

CREATE_CARD_INDEX = """
CREATE INDEX IF NOT EXISTS review_cards_due_idx
ON recallforge.review_cards(user_id,mode,collection,corpus_id,due_at)
"""
CREATE_EVENTS = """
CREATE TABLE IF NOT EXISTS recallforge.review_events (
    attempt_id UUID PRIMARY KEY,
    user_id TEXT NOT NULL,
    mode TEXT NOT NULL CHECK(mode IN ('study','test')),
    question_id TEXT NOT NULL,
    question_fingerprint TEXT NOT NULL,
    collection TEXT NOT NULL,
    corpus_id TEXT NOT NULL,
    subject TEXT NOT NULL,
    verdict TEXT NOT NULL CHECK(verdict IN ('correct','partial','incorrect')),
    rating TEXT NOT NULL CHECK(rating IN ('again','hard','good','easy')),
    reviewed_at TIMESTAMPTZ NOT NULL,
    previous_due_at TIMESTAMPTZ,
    next_due_at TIMESTAMPTZ NOT NULL,
    fsrs_version TEXT NOT NULL,
    scheduler_version TEXT NOT NULL,
    evaluation JSONB NOT NULL,
    previous_card JSONB,
    next_card JSONB NOT NULL,
    fsrs_review_log JSONB NOT NULL,
    FOREIGN KEY(user_id,mode,question_id,question_fingerprint)
      REFERENCES recallforge.review_cards(user_id,mode,question_id,question_fingerprint),
    CHECK(next_due_at>reviewed_at)
)
"""
CREATE_EVENT_INDEX = """
CREATE INDEX IF NOT EXISTS review_events_history_idx
ON recallforge.review_events(user_id,mode,collection,corpus_id,reviewed_at DESC)
"""
UPSERT_CARD = """
INSERT INTO recallforge.review_cards (
    user_id,mode,question_id,question_fingerprint,collection,corpus_id,
    fsrs_card,fsrs_version,scheduler_version,due_at,last_review_at,
    correct_count,partial_count,incorrect_count,again_count,hard_count,
    last_verdict,last_rating
) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
ON CONFLICT (user_id,mode,question_id,question_fingerprint)
DO UPDATE SET
    fsrs_card=EXCLUDED.fsrs_card,fsrs_version=EXCLUDED.fsrs_version,
    scheduler_version=EXCLUDED.scheduler_version,due_at=EXCLUDED.due_at,
    last_review_at=EXCLUDED.last_review_at,correct_count=EXCLUDED.correct_count,
    partial_count=EXCLUDED.partial_count,incorrect_count=EXCLUDED.incorrect_count,
    again_count=EXCLUDED.again_count,hard_count=EXCLUDED.hard_count,
    last_verdict=EXCLUDED.last_verdict,last_rating=EXCLUDED.last_rating
"""
INSERT_EVENT = """
INSERT INTO recallforge.review_events (
    attempt_id,user_id,mode,question_id,question_fingerprint,collection,corpus_id,
    subject,verdict,rating,reviewed_at,previous_due_at,next_due_at,
    fsrs_version,scheduler_version,evaluation,previous_card,next_card,fsrs_review_log
) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
"""

# SELECT_QUESTION is existing q.*, joined with the source chunk. Extra fields
# from the user's card are aliased so the source/evaluation row stays compatible.
CARD_SELECT = SELECT_QUESTION.replace(
    "SELECT q.*,",
    """SELECT q.*, rc.fsrs_card AS learner_card, rc.due_at AS learner_due_at,
           rc.last_review_at AS learner_last_review_at,
           COALESCE(rc.correct_count,0) AS correct_count,
           COALESCE(rc.partial_count,0) AS partial_count,
           COALESCE(rc.incorrect_count,0) AS incorrect_count,
           COALESCE(rc.again_count,0) AS again_count,
           COALESCE(rc.hard_count,0) AS hard_count,
           rc.last_verdict, rc.last_rating, """, 1,
) + """
LEFT JOIN recallforge.review_cards rc
  ON rc.question_id=q.question_id AND rc.question_fingerprint=q.fingerprint
  AND rc.collection=q.collection AND rc.corpus_id=q.corpus_id
  AND rc.user_id=%s AND rc.mode=%s
"""


def now_utc() -> datetime:
    return datetime.now(UTC)


def local_time(value: datetime | None) -> str | None:
    return value.astimezone(SEOUL).isoformat(timespec="seconds") if value is not None else None


def emit(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False))


def fsrs_module():
    """Load the exact tested Py-FSRS version lazily (init/help do not need it)."""
    try:
        installed = version("fsrs")
        from fsrs import Card, Scheduler, Rating
    except ImportError:
        raise RuntimeError(f"먼저 python3 -m pip install fsrs=={FSRS_VERSION} 을 실행하세요.") from None
    if installed != FSRS_VERSION:
        raise RuntimeError(f"FSRS 버전 불일치: {installed}. fsrs=={FSRS_VERSION}을 설치하세요.")
    return Card, Scheduler, Rating


def scheduler_instance():
    _, Scheduler, _ = fsrs_module()
    # Use upstream FSRS parameters rather than an invented interval formula.
    # Config version is recorded alongside each card/event; no silent migration.
    return Scheduler(
        desired_retention=DESIRED_RETENTION,
        learning_steps=(timedelta(minutes=1), timedelta(minutes=10)),
        relearning_steps=(timedelta(minutes=10),),
        maximum_interval=MAX_INTERVAL_DAYS,
        enable_fuzzing=False,
    )


def stable_card_id(user: str, mode: str, question_id: str, fingerprint: str) -> int:
    payload = json.dumps([user, mode, question_id, fingerprint], separators=(",", ":"))
    # FSRS uses an integer card_id. DB identity is the full composite key.
    return int(hashlib.sha256(payload.encode()).hexdigest()[:15], 16)


def choose_rating(verdict: str, self_rating: str = "good") -> str | None:
    """Hard means remembered correctly with difficulty, NOT a wrong answer."""
    if self_rating not in RATINGS:
        raise ValueError("회상 난이도는 again/hard/good/easy 중 하나입니다.")
    if verdict == "uncertain":
        return None
    if verdict in ("incorrect", "partial"):
        return "again"
    if verdict == "correct":
        # A learner who guessed a correct answer may honestly choose Again.
        return self_rating
    raise ValueError("알 수 없는 채점 결과입니다.")


def next_schedule(previous: dict | None, card_id: int, rating: str,
                  reviewed_at: datetime, duration_ms: int | None = None) -> dict:
    """Pure, real-FSRS calculation. No database or API calls."""
    Card, _, Rating = fsrs_module()
    scheduler = scheduler_instance()
    if (reviewed_at.tzinfo is None or reviewed_at.utcoffset() is None
            or reviewed_at.utcoffset() != timedelta(0)):
        raise ValueError("복습 시각은 UTC여야 합니다.")
    if rating not in RATINGS:
        raise ValueError("잘못된 FSRS rating")
    if duration_ms is not None and (type(duration_ms) is not int or duration_ms < 0):
        raise ValueError("잘못된 풀이 소요 시간")
    if previous is None:
        card = Card(card_id=card_id, due=reviewed_at)
    else:
        card = Card.from_json(json.dumps(previous))
        if card.card_id != card_id:
            raise RuntimeError("저장된 FSRS 카드 ID가 일치하지 않습니다.")
        if card.last_review is not None and reviewed_at < card.last_review:
            raise RuntimeError("이전 복습보다 과거 시각으로 기록할 수 없습니다.")
    old_due = card.due if previous is not None else None
    updated, log = scheduler.review_card(
        card, getattr(Rating, rating.capitalize()),
        review_datetime=reviewed_at, review_duration=duration_ms,
    )
    if updated.due <= reviewed_at:
        raise RuntimeError("FSRS가 유효하지 않은 다음 복습 시각을 반환했습니다.")
    return {
        "card": json.loads(updated.to_json()), "log": json.loads(log.to_json()),
        "previous_due": old_due, "next_due": updated.due,
        "interval_seconds": int((updated.due - reviewed_at).total_seconds()),
    }


# Personal acceptance is versioned and never changes a shared/global question.
CREATE_PERSONAL_DECISIONS = """
CREATE TABLE IF NOT EXISTS recallforge.personal_question_decisions (
 user_id TEXT NOT NULL REFERENCES recallforge.review_users(user_id),
 mode TEXT NOT NULL CHECK(mode IN ('study','test')),
 question_id TEXT NOT NULL REFERENCES recallforge.questions(question_id),
 question_fingerprint TEXT NOT NULL,
 collection TEXT NOT NULL, corpus_id TEXT NOT NULL,
 decision TEXT NOT NULL CHECK(decision IN ('approved','rejected')),
 decided_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 PRIMARY KEY(user_id,mode,question_id,question_fingerprint)
)
"""

# A statistical reset is a cutoff, not deletion or a change to the FSRS card.
# Keep test/study mode and active corpus separate for each learner.
CREATE_ACCURACY_RESETS = """
CREATE TABLE IF NOT EXISTS recallforge.accuracy_resets (
    user_id TEXT NOT NULL REFERENCES recallforge.review_users(user_id),
    mode TEXT NOT NULL CHECK(mode IN ('study','test')),
    collection TEXT NOT NULL,
    corpus_id TEXT NOT NULL,
    reset_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY(user_id,mode,collection,corpus_id)
)
"""

def init_review_tables(conn) -> None:
    for statement in (CREATE_USERS, CREATE_CARDS, CREATE_CARD_INDEX, CREATE_EVENTS, CREATE_EVENT_INDEX,
                      ADD_QUESTION_SCOPE, CREATE_WEAK_ASSIGNMENTS, CREATE_WEAK_ASSIGNMENT_INDEX,
                      CREATE_SCOPE_ASSIGNMENTS, CREATE_SCOPE_ASSIGNMENT_INDEX, CREATE_PHOTOS, CREATE_DISCARDS, CREATE_PERSONAL_MEMBERSHIPS, CREATE_PERSONAL_DECISIONS, CREATE_ACCURACY_RESETS):
        conn.execute(statement)


def verify_user(user: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", user):
        raise ValueError("--user는 1~64자의 영문/숫자/_/- 식별자를 사용하세요.")


def mode_of(test: bool) -> str:
    return "test" if test else "study"


def check_status(row: dict, mode: str) -> None:
    if mode not in ("study", "test"):
        raise ValueError("잘못된 학습 모드입니다.")
    if row["review_status"] != "approved" and not (
            mode == "test" and row["review_status"] == "draft"):
        raise ValueError("승인된 문제만 학습에 사용합니다. 미승인 문제는 --test로 개발 테스트하세요.")


def personal_decision(conn, row: dict, user: str, mode: str) -> str | None:
    result = conn.execute("""
        SELECT decision FROM recallforge.personal_question_decisions
        WHERE user_id=%s AND mode=%s AND question_id=%s AND question_fingerprint=%s
          AND collection=%s AND corpus_id=%s
    """, (user, mode, row["question_id"], row["fingerprint"],
          row["collection"], row["corpus_id"])).fetchone()
    return result["decision"] if result else None


def require_personal_membership(conn, row: dict, user: str, mode: str) -> None:
    if row.get("private_owner") not in (None, user):
        raise ValueError("이 사용자의 학습 자료가 아닙니다.")
    if row.get("question_scope") != "personal":
        raise ValueError("개인화 문항만 직접 검수할 수 있습니다.")
    if mode not in ("study", "test") or row["review_status"] not in ("draft", "approved"):
        raise ValueError("검수할 수 없는 문제입니다.")
    member = conn.execute("""
        SELECT 1 AS allowed FROM recallforge.personal_question_memberships
        WHERE user_id=%s AND mode=%s AND question_id=%s AND collection=%s AND corpus_id=%s
    """, (user, mode, row["question_id"], row["collection"], row["corpus_id"])).fetchone()
    if not member:
        raise ValueError("이 사용자/모드에 배정되지 않은 개인화 문제입니다.")


def is_discarded(conn, row: dict, user: str, mode: str) -> bool:
    return bool(conn.execute("""SELECT 1 FROM recallforge.question_discards
        WHERE user_id=%s AND mode=%s AND question_id=%s AND collection=%s AND corpus_id=%s""",
        (user,mode,row["question_id"],row["collection"],row["corpus_id"])).fetchone())


def reviewable_preflight(row: dict):
    if row.get("question_type") == "photo":
        return None if (row.get("private_owner") is None and row.get("question_scope") == "shared"
            and row.get("generation_model") == "manual-photo"
            and row.get("metadata", {}).get("source_type") == "photo"
            and not row.get("eligible_for_auto_quiz")) else "invalid_photo"
    return preflight(row)


def check_question_access(conn, row: dict, user: str, mode: str, *, allow_discarded=False) -> None:
    if row.get("private_owner") is not None and (row["private_owner"] != user or row.get("question_scope") != "personal"):
        raise ValueError("이 사용자의 학습 자료가 아닙니다.")
    if row.get("question_scope", "shared") == "shared":
        check_status(row, mode)
        if row.get("question_type") == "photo" and row.get("metadata",{}).get("photo_mode") != mode:
            raise ValueError("다른 학습 모드의 사진입니다.")
        if not allow_discarded and is_discarded(conn,row,user,mode):
            raise ValueError("버린 문제입니다.")
        return
    require_personal_membership(conn, row, user, mode)
    decision = personal_decision(conn, row, user, mode)
    if decision == "rejected":
        raise ValueError("내 학습에서 제외한 문제입니다.")
    if mode == "study" and row["review_status"] == "draft" and decision != "approved":
        raise ValueError("개인화 문제를 먼저 검수하고 승인하세요.")
    if not allow_discarded and is_discarded(conn,row,user,mode):
        raise ValueError("버린 문제입니다.")


def read_cards(conn, collection: str, corpus: str, user: str, mode: str,
               subject: str | None = None) -> list[dict]:
    if mode not in ("study", "test"):
        raise ValueError("잘못된 학습 모드입니다.")
    # A decision is scoped by learner, mode, corpus and exact fingerprint.
    select = CARD_SELECT.replace("SELECT q.*,", "SELECT q.*, pd.decision AS personal_review_status,", 1)
    select += """
LEFT JOIN recallforge.personal_question_decisions pd
  ON pd.question_id=q.question_id AND pd.question_fingerprint=q.fingerprint
  AND pd.collection=q.collection AND pd.corpus_id=q.corpus_id
  AND pd.user_id=%s AND pd.mode=%s
"""
    shared_status = "q.review_status IN ('approved','draft')" if mode == "test" else "q.review_status='approved'"
    personal_status = "q.review_status IN ('approved','draft')" if mode == "test" else """(
       q.review_status='approved' OR (q.review_status='draft' AND pd.decision='approved'))"""
    where = ["q.collection=%s", "q.corpus_id=%s",
             f"""({eligible_sql("c")} OR (q.question_type='photo' AND EXISTS
                 (SELECT 1 FROM recallforge.photo_questions p WHERE p.question_id=q.question_id AND p.mode=%s)))""",
             f"""((q.question_scope='shared' AND {shared_status})
                 OR (q.question_scope='personal' AND {personal_status}
                 AND pd.decision IS DISTINCT FROM 'rejected' AND EXISTS (
                 SELECT 1 FROM recallforge.personal_question_memberships a
                 WHERE a.user_id=%s AND a.mode=%s AND a.question_id=q.question_id
                 AND a.collection=q.collection AND a.corpus_id=q.corpus_id)))"""]
    params = [user, mode, user, mode, collection, corpus, mode, user, mode]
    where.append("(c.private_owner IS NULL OR (c.private_owner=%s AND q.question_scope='personal'))")
    params.append(user)
    where.append("""NOT EXISTS (SELECT 1 FROM recallforge.question_discards d
          WHERE d.user_id=%s AND d.mode=%s AND d.question_id=q.question_id
          AND d.collection=q.collection AND d.corpus_id=q.corpus_id)""")
    params.extend([user,mode])
    if subject:
        where.append("q.subject=%s")
        params.append(subject)
    rows = conn.execute(select + " WHERE " + " AND ".join(where) +
                        " ORDER BY q.created_at,q.question_id", params).fetchall()
    return [row for row in rows if reviewable_preflight(row) is None]


def due_rows(rows: list[dict], at: datetime, limit: int, new_limit: int) -> list[dict]:
    """Overdue cards first, then a capped number of new cards per session."""
    due = [r for r in rows if r["learner_due_at"] is not None and r["learner_due_at"] <= at]
    due.sort(key=lambda r: (r["learner_due_at"], r["question_id"]))
    new = [r for r in rows if r["learner_due_at"] is None]
    # Targeted new cards supplement existing due reviews, before generic new cards.
    new.sort(key=lambda r: r.get("question_scope", "shared") != "personal")
    return (due + new[:new_limit])[:limit]


def public_question(row: dict) -> dict:
    # Never leak an answer, explanation or source text before the user submits.
    return {
        "question_id": row["question_id"], "subject": row["subject"],
        "question_text": row["question_text"], "difficulty": row["difficulty"],
        "question_status": row["review_status"],
        "personal_review_status": row.get("personal_review_status"),
        "question_scope": row.get("question_scope", "shared"),
        "question_type": row.get("question_type", "cloze"),
        "photo_auto_grade": row.get("question_type")=="photo" and row.get("metadata",{}).get("photo_auto_grade") is True,
        "queue_type": "new" if row["learner_due_at"] is None else "review",
        "due_at_kst": local_time(row["learner_due_at"]),
        "last_rating": row["last_rating"],
    }


def user_card(conn, user: str, mode: str, row: dict, lock: bool = False) -> dict | None:
    query = """SELECT * FROM recallforge.review_cards
        WHERE user_id=%s AND mode=%s AND question_id=%s AND question_fingerprint=%s"""
    if lock:
        query += " FOR UPDATE"
    return conn.execute(query, (user, mode, row["question_id"], row["fingerprint"])).fetchone()


def event_result(row: dict) -> dict:
    result = row["evaluation"]
    return {
        "attempt_id": str(row["attempt_id"]), "user": row["user_id"], "mode": row["mode"],
        "question_id": row["question_id"], "verdict": row["verdict"],
        "rating": row["rating"], "reference_answer": result["reference_answer"],
        "reason": result["reason"], "feedback": result["feedback"],
        "reviewed_at_kst": local_time(row["reviewed_at"]),
        "next_due_at_kst": local_time(row["next_due_at"]),
        "interval_seconds": int((row["next_due_at"] - row["reviewed_at"]).total_seconds()),
        "recorded": True,
    }


def get_existing_event(conn, attempt_id: UUID, user: str, mode: str,
                       collection: str, question_id: str, answer: str | None = None) -> dict | None:
    event = conn.execute("""
        SELECT * FROM recallforge.review_events WHERE attempt_id=%s
    """, (attempt_id,)).fetchone()
    if event is None:
        return None
    if (event["user_id"], event["mode"], event["collection"], event["question_id"]) != (
            user, mode, collection, question_id):
        raise ValueError("attempt-id가 다른 학습 요청에 사용되었습니다.")
    if answer is not None and event["evaluation"]["student_answer"] != answer:
        raise ValueError("같은 attempt-id로 다른 답안을 제출할 수 없습니다.")
    return event_result(event)


def check_due(previous: dict | None, at: datetime, early: bool) -> None:
    if previous and not early and previous["due_at"] > at:
        raise ValueError(f"아직 복습 시간이 아닙니다. 다음 복습: {local_time(previous['due_at'])}")
    if previous and (previous["fsrs_version"] != FSRS_VERSION
                     or previous["scheduler_version"] != SCHEDULER_VERSION):
        raise RuntimeError("저장된 카드의 FSRS/스케줄러 버전이 다릅니다. 마이그레이션이 필요합니다.")


def count_update(previous: dict | None, verdict: str, rating: str) -> dict:
    fields = ("correct_count", "partial_count", "incorrect_count", "again_count", "hard_count")
    counts = {k: previous[k] if previous else 0 for k in fields}
    counts[verdict + "_count"] += 1
    if rating in ("again", "hard"):
        counts[rating + "_count"] += 1
    return counts


def record_review(conn, row: dict, user: str, mode: str, evaluation: dict,
                  self_rating: str, attempt_id: UUID, duration_ms: int | None = None,
                  early: bool = False) -> dict:
    """Transactional scheduler update; trusted evaluator output must come from server.

    Never expose this as an endpoint accepting client-provided verdicts. The
    FastAPI server should call evaluate_answer and then this function itself.
    """
    verify_user(user)
    check_question_access(conn, row, user, mode)
    verdict = evaluation["verdict"]
    rating = choose_rating(verdict, self_rating)
    manual = row.get("question_type") == "photo" and evaluation.get("grading_method") == "self_assessment"
    if row.get("question_type") == "photo" and (
            (row.get("metadata",{}).get("photo_auto_grade") is True and evaluation.get("grading_method")!="photo_ai")
            or (row.get("metadata",{}).get("photo_auto_grade") is not True and not manual)):
        raise ValueError("사진 문제의 채점 방식을 확인하세요.")
    if (rating is None or evaluation["question_issue"] != "none"
            or evaluation["validation_error"] is not None or (not evaluation["api_called"] and not manual)):
        return {"recorded": False, "verdict": "uncertain", "rating": None,
                "reason": evaluation["reason"], "feedback": evaluation["feedback"],
                "next_due_at_kst": None}
    # The trusted evaluator marks every global draft ineligible. The personal
    # decision, already checked above and rechecked at commit, is the only
    # exception. A learner cannot make a shared draft eligible.
    personally_reviewed = row.get("question_scope") == "personal" and row["review_status"] == "draft" and mode == "study"
    if mode == "study" and evaluation["eligible_for_review_history"] is not True and not personally_reviewed:
        raise ValueError("실제 복습 기록으로 사용할 수 없는 채점 결과입니다.")
    if (evaluation["question_id"] != row["question_id"]
            or evaluation["question_fingerprint"] != row["fingerprint"]
            or evaluation["question_status"] != row["review_status"]):
        raise ValueError("채점 결과의 문제 버전이 다릅니다.")

    from psycopg.types.json import Jsonb
    lock_corpus(conn, row["collection"], row["corpus_id"])
    # Serialize reviews by local learner, including concurrent first reviews.
    conn.execute("INSERT INTO recallforge.review_users(user_id) VALUES (%s) ON CONFLICT DO NOTHING",
                 (user,))
    conn.execute("SELECT user_id FROM recallforge.review_users WHERE user_id=%s FOR UPDATE",
                 (user,)).fetchone()
    existing = get_existing_event(conn, attempt_id, user, mode, row["collection"],
                                  row["question_id"], evaluation["student_answer"])
    if existing:
        if manual and existing["verdict"] != verdict:
            raise ValueError("이미 다른 판정으로 처리된 요청입니다.")
        return {**existing, "idempotent_replay": True}
    current = fetch_question(conn, row["collection"], row["corpus_id"], row["question_id"], lock=True)
    check_question_access(conn, current, user, mode)
    if input_hash(current) != input_hash(row):
        raise RuntimeError("채점 중 원본 문제가 변경되었습니다. 복습 기록을 저장하지 않습니다.")
    if reviewable_preflight(current) is not None:
        raise RuntimeError("문제·근거 재검증에 실패했습니다. 복습 기록을 저장하지 않습니다.")
    at = now_utc()
    previous = user_card(conn, user, mode, current, lock=True)
    check_due(previous, at, early)
    card_id = stable_card_id(user, mode, current["question_id"], current["fingerprint"])
    previous_card = previous["fsrs_card"] if previous else None
    scheduled = next_schedule(previous_card, card_id, rating, at, duration_ms)
    counts = count_update(previous, verdict, rating)
    if personally_reviewed:
        evaluation = {**evaluation, "approval_basis": "learner_confirmed_current_version"}
    keys = (user, mode, current["question_id"], current["fingerprint"],
            current["collection"], current["corpus_id"])
    conn.execute(UPSERT_CARD, (*keys, Jsonb(scheduled["card"]), FSRS_VERSION,
        SCHEDULER_VERSION, scheduled["next_due"], at,
        counts["correct_count"], counts["partial_count"], counts["incorrect_count"],
        counts["again_count"], counts["hard_count"], verdict, rating))
    conn.execute(INSERT_EVENT, (attempt_id, *keys, current["subject"], verdict, rating, at,
        scheduled["previous_due"], scheduled["next_due"], FSRS_VERSION, SCHEDULER_VERSION,
        Jsonb(evaluation), Jsonb(previous_card) if previous_card is not None else None,
        Jsonb(scheduled["card"]), Jsonb(scheduled["log"])))
    # Card update and event insert are committed together by db_connect() context.
    return {
        "attempt_id": str(attempt_id), "user": user, "mode": mode,
        "question_id": current["question_id"], "verdict": verdict, "rating": rating,
        "reference_answer": evaluation["reference_answer"], "reason": evaluation["reason"],
        "feedback": evaluation["feedback"], "recorded": True,
        "reviewed_at_kst": local_time(at), "next_due_at_kst": local_time(scheduled["next_due"]),
        "interval_seconds": scheduled["interval_seconds"], "counts": counts,
        "stability": scheduled["card"]["stability"],
        "difficulty": scheduled["card"]["difficulty"],
    }


def reset_accuracy(conn, collection: str, corpus: str, user: str, mode: str):
    """Set only this learner's statistics cutoff, preserving every event/card."""
    lock_corpus(conn, collection, corpus)
    if not conn.execute("SELECT user_id FROM recallforge.review_users WHERE user_id=%s FOR UPDATE",
                        (user,)).fetchone():
        raise ValueError("사용자 계정이 없습니다.")
    cutoff = now_utc()
    conn.execute("""
        INSERT INTO recallforge.accuracy_resets(user_id,mode,collection,corpus_id,reset_at)
        VALUES (%s,%s,%s,%s,%s)
        ON CONFLICT(user_id,mode,collection,corpus_id)
        DO UPDATE SET reset_at=EXCLUDED.reset_at
    """, (user,mode,collection,corpus,cutoff))
    return cutoff


def accuracy_rows(conn, collection: str, corpus: str, user: str, mode: str, rows: list[dict]):
    """Return stat-only copies with post-reset counters for the exact playable
    question versions. Historical counts and due dates remain unchanged."""
    reset=conn.execute("""
        SELECT reset_at FROM recallforge.accuracy_resets
        WHERE user_id=%s AND mode=%s AND collection=%s AND corpus_id=%s
    """,(user,mode,collection,corpus)).fetchone()
    if not reset:
        return rows,None
    cutoff=reset["reset_at"]
    recent=conn.execute("""
        SELECT question_id,question_fingerprint,
            COUNT(*) FILTER (WHERE verdict='correct') AS correct_count,
            COUNT(*) FILTER (WHERE verdict='partial') AS partial_count,
            COUNT(*) FILTER (WHERE verdict='incorrect') AS incorrect_count,
            COUNT(*) FILTER (WHERE rating='again') AS again_count,
            COUNT(*) FILTER (WHERE rating='hard') AS hard_count
        FROM recallforge.review_events
        WHERE user_id=%s AND mode=%s AND collection=%s AND corpus_id=%s
          AND reviewed_at>= %s
        GROUP BY question_id,question_fingerprint
    """,(user,mode,collection,corpus,cutoff)).fetchall()
    fields=("correct_count","partial_count","incorrect_count","again_count","hard_count")
    by_version={(r["question_id"], r["question_fingerprint"]):r for r in recent}
    filtered=[]
    for row in rows:
        counts=by_version.get((row["question_id"],row["fingerprint"]),{})
        filtered.append({**row, **{k:counts.get(k,0) for k in fields}})
    return filtered,cutoff


def stats_for(rows: list[dict], at: datetime) -> dict:
    def summarize(group):
        correct = sum(r["correct_count"] for r in group)
        partial = sum(r["partial_count"] for r in group)
        incorrect = sum(r["incorrect_count"] for r in group)
        total = correct + partial + incorrect
        new = sum(r["learner_due_at"] is None for r in group)
        due = sum(r["learner_due_at"] is not None and r["learner_due_at"] <= at for r in group)
        future = [r["learner_due_at"] for r in group
                  if r["learner_due_at"] is not None and r["learner_due_at"] > at]
        return {"available_questions": len(group), "new": new, "due_reviews": due,
                "scheduled_future": len(future), "review_count": total,
                "correct_count": correct, "partial_count": partial, "incorrect_count": incorrect,
                "again_count": sum(r["again_count"] for r in group),
                "hard_count": sum(r["hard_count"] for r in group),
                "accuracy": round(correct / total, 4) if total else None,
                "next_scheduled_at_kst": local_time(min(future)) if future else None}
    subjects = sorted({r["subject"] for r in rows})
    return {**summarize(rows), "subjects": [
        {"subject": s, **summarize([r for r in rows if r["subject"] == s])} for s in subjects],
        "note": "현재 활성 자료 & 현 문제 버전만 집계합니다. 과거 기록은 history에 보존됩니다."}


def weak_questions(rows: list[dict], limit: int) -> list[dict]:
    # A simple diagnostic for later targeted question generation; NOT a second
    # scheduling formula. It highlights accumulated mistakes and hard recalls.
    candidates = [r for r in rows if r["incorrect_count"] or r["partial_count"]
                  or r["again_count"] or r["hard_count"]]
    candidates.sort(key=lambda r: (
        r["last_rating"] not in ("again", "hard"),
        -(r["incorrect_count"] + r["partial_count"]),
        -r["again_count"], -r["hard_count"], r["question_id"]))
    return [{
        "question_id": r["question_id"], "chunk_id": r["chunk_id"], "subject": r["subject"],
        "concept": r["concept"], "incorrect_count": r["incorrect_count"],
        "partial_count": r["partial_count"], "again_count": r["again_count"],
        "hard_count": r["hard_count"], "last_rating": r["last_rating"],
        "due_at_kst": local_time(r["learner_due_at"]),
        "fsrs_difficulty": (r["learner_card"] or {}).get("difficulty"),
    } for r in candidates[:limit]]


def history(conn, collection: str, corpus: str, user: str, mode: str, limit: int) -> list[dict]:
    rows = conn.execute("""
        SELECT attempt_id,question_id,question_fingerprint,subject,verdict,rating,
               reviewed_at,next_due_at,evaluation->>'student_answer' AS student_answer,
               evaluation->>'reference_answer' AS reference_answer
        FROM recallforge.review_events
        WHERE collection=%s AND corpus_id=%s AND user_id=%s AND mode=%s
        ORDER BY reviewed_at DESC,attempt_id DESC LIMIT %s
    """, (collection, corpus, user, mode, limit)).fetchall()
    return [{
        **{k: v for k, v in r.items() if k not in ("attempt_id", "reviewed_at", "next_due_at")},
        "attempt_id": str(r["attempt_id"]), "reviewed_at_kst": local_time(r["reviewed_at"]),
        "next_due_at_kst": local_time(r["next_due_at"]),
    } for r in rows]


def ask_answer(row: dict) -> tuple[str, int]:
    print(row["question_text"])
    start = time.monotonic()
    answer = input("답안 (또는 :quit): ")
    while not answer.strip():
        answer = input("답안을 입력하세요. 모르면 '모르겠다': ")
    return answer, int((time.monotonic() - start) * 1000)


def ask_rating(evaluation: dict, default: str | None) -> str:
    if evaluation["verdict"] != "correct":
        return "again"
    if default is not None:
        return default
    print("답안을 작성할 당시의 회상 난이도는?")
    print("1 모르고 맞힘 / 2 어렵게 맞힘 / 3 보통 / 4 쉽게 맞힘")
    mapping = {"1": "again", "2": "hard", "3": "good", "4": "easy", "": "good"}
    while True:
        value = input("난이도 (기본 3): ").strip()
        if value in mapping:
            return mapping[value]
        print("1~4 중에서 선택하세요.")


def grade_and_record(client, model: str, row: dict, user: str, mode: str, answer: str,
                     self_rating: str | None, attempt_id: UUID, duration_ms: int | None,
                     early: bool = False) -> dict:
    # Check due/duplicate before consuming the paid API call.
    with db_connect() as conn:
        existing = get_existing_event(conn, attempt_id, user, mode, row["collection"],
                                      row["question_id"], answer)
        if existing:
            return {**existing, "idempotent_replay": True}
        if active_corpus(conn, row["collection"]) != row["corpus_id"]:
            raise RuntimeError("활성 자료 버전이 변경되었습니다.")
        check_question_access(conn, row, user, mode)
        check_due(user_card(conn, user, mode, row), now_utc(), early)
    evaluation = evaluate_answer(client, model, row, answer, allow_draft=(mode == "test" or row.get("question_scope") == "personal"))
    print("판정:", evaluation["verdict"])
    print("모범답안:", evaluation["reference_answer"])
    print("설명:", evaluation["reason"])
    print("복습:", evaluation["feedback"])
    if evaluation["verdict"] == "uncertain":
        print("불확실 판정: 정오답 기록 및 FSRS 주기를 변경하지 않습니다.")
        return {"recorded": False, "question_id": row["question_id"], "mode": mode,
                "verdict": "uncertain", "reason": evaluation["reason"]}
    rating = ask_rating(evaluation, self_rating)
    with db_connect() as conn:
        return record_review(conn, row, user, mode, evaluation, rating, attempt_id,
                             duration_ms=duration_ms, early=early)


def demo() -> dict:
    """No DB, no LLM, no saved data. Compare actual FSRS intervals."""
    at = now_utc()
    examples = []
    for rating in RATINGS:
        result = next_schedule(None, 1, rating, at)
        examples.append({"rating": rating, "interval_seconds": result["interval_seconds"],
                         "next_due_at_kst": local_time(result["next_due"]),
                         "stability": result["card"]["stability"],
                         "difficulty": result["card"]["difficulty"]})
    return {"demo": True, "fsrs_version": FSRS_VERSION, "desired_retention": DESIRED_RETENTION,
            "learning_steps_minutes": [1, 10], "relearning_steps_minutes": [10],
            "maximum_interval_days": MAX_INTERVAL_DAYS, "new_card_examples": examples}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--collection", default=DEFAULT_COLLECTION)
    p.add_argument("--user", help="로컬 학습자 ID (예: inho / jungwoo)")
    p.add_argument("--test", action="store_true", help="별도 테스트 학습 기록. draft 사용 가능.")
    cmds = p.add_subparsers(dest="command", required=True)
    cmds.add_parser("init", help="복습 테이블 3개 생성")
    cmds.add_parser("demo", help="실제 FSRS 계산 예시 (DB/API 없음)")
    due = cmds.add_parser("due", help="현재 복습할 문제(정답 제외) 및 새 문제 조회")
    quiz = cmds.add_parser("quiz", help="복습 세션: AI 채점 및 주기 저장")
    for parser in (due, quiz):
        parser.add_argument("--subject")
        parser.add_argument("--limit", type=int, default=10)
        parser.add_argument("--new-limit", type=int, default=5,
                            help="한 세션의 새 문제 최대 개수")
    quiz.add_argument("--model")
    quiz.add_argument("--rating", choices=RATINGS, help="정답 회상 난이도 기본값 (미지정 시 질문)")
    review = cmds.add_parser("review", help="문제 하나를 채점하고 복습 기록")
    review.add_argument("question_id")
    review.add_argument("--answer", help="생략하면 직접 입력")
    review.add_argument("--rating", choices=RATINGS, help="정답 회상 난이도 (미지정 시 질문)")
    review.add_argument("--model")
    review.add_argument("--early", action="store_true", help="명시적 조기 복습 (FSRS 기록 변화)")
    review.add_argument("--attempt-id", type=UUID, help="동일 요청 재시도용 UUID")
    stats = cmds.add_parser("stats", help="개인별 과목 통계 및 복습 예정")
    stats.add_argument("--subject")
    weak = cmds.add_parser("weak", help="틀렸거나 헷갈린 개념 목록")
    weak.add_argument("--subject")
    weak.add_argument("--limit", type=int, default=10)
    hist = cmds.add_parser("history", help="저장된 복습 이력")
    hist.add_argument("--limit", type=int, default=20)
    args = p.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", args.collection):
        p.error("잘못된 collection 이름")
    if hasattr(args, "limit") and not 1 <= args.limit <= 100:
        p.error("--limit은 1~100")
    if hasattr(args, "new_limit") and not 0 <= args.new_limit <= 100:
        p.error("--new-limit은 0~100")
    try:
        if args.command == "demo":
            emit(demo())
            return 0
        if args.command != "init":
            if not args.user:
                p.error("--user를 지정하세요. 예: --user inho --test quiz")
            verify_user(args.user)
        load_env()
        mode = mode_of(args.test)
        with db_connect() as conn:
            corpus = active_corpus(conn, args.collection)
            init_review_tables(conn)
            if args.command == "init":
                print("사용자, FSRS 카드 상태, 복습 이력 테이블 초기화 완료")
                return 0
            if args.command == "history":
                emit({"user": args.user, "mode": mode, "history": history(
                    conn, args.collection, corpus, args.user, mode, args.limit)})
                return 0
            if args.command == "review":
                row = fetch_question(conn, args.collection, corpus, args.question_id)
                check_question_access(conn, row, args.user, mode)
                existing = (get_existing_event(conn, args.attempt_id, args.user, mode, args.collection,
                           args.question_id, args.answer) if args.attempt_id else None)
                if existing:
                    emit({**existing, "idempotent_replay": True})
                    return 0
                check_due(user_card(conn, args.user, mode, row), now_utc(), args.early)
                rows = [row]
            else:
                rows = read_cards(conn, args.collection, corpus, args.user, mode, args.subject)
                if args.command == "stats":
                    rows,cutoff=accuracy_rows(conn,args.collection,corpus,args.user,mode,rows)
        if args.command == "stats":
            emit({"user": args.user, "mode": mode, **stats_for(rows, now_utc()),
                  "accuracy_reset_at_kst":local_time(cutoff)})
            return 0
        if args.command == "weak":
            emit({"user": args.user, "mode": mode, "weak_questions": weak_questions(rows, args.limit)})
            return 0
        if args.command in ("due", "quiz"):
            rows = due_rows(rows, now_utc(), args.limit, args.new_limit)
            if args.command == "due":
                emit({"user": args.user, "mode": mode, "count": len(rows),
                      "questions": [public_question(r) for r in rows]})
                return 0
        if not rows:
            print("지금 복습할 문제가 없습니다. 승인된 문제가 있는지, 또는 다음 복습 시간을 확인하세요.")
            return 0
        # Validate dependency before any paid calls.
        fsrs_module()
        model = model_from_env(args.model, "UPSTAGE_EVALUATOR_MODEL")
        print("문제/원문/답안을 Upstage로 전송해 의미를 채점합니다(비용 발생 가능).")
        print("답안과 채점 결과는 로컬 PostgreSQL 학습 이력에 저장됩니다.")
        if mode == "test":
            print("TEST 모드: 실제 학습 기록과 분리되며 draft를 사용할 수 있습니다.")
        client = upstage_client()
        counts = Counter()
        try:
            for i, row in enumerate(rows, 1):
                print(f"\n[{i}/{len(rows)}] {row['subject']} ({row['review_status']})")
                if args.command == "review" and args.answer is not None:
                    print(row["question_text"])
                    answer, duration = args.answer, None
                else:
                    answer, duration = ask_answer(row)
                if re.fullmatch(r":\s*quit", answer.strip(), re.I):
                    break
                attempt_id = (getattr(args, "attempt_id", None) or uuid4())
                outcome = grade_and_record(client, model, row, args.user, mode, answer,
                                           args.rating, attempt_id, duration,
                                           early=getattr(args, "early", False))
                counts[outcome["verdict"]] += 1
                emit(outcome)
        finally:
            client.close()
        emit({"user": args.user, "mode": mode, "session_results": dict(counts)})
        return 0
    except (KeyboardInterrupt, EOFError):
        print("\n학습 종료 (미제출 답안은 기록하지 않음)")
        return 130
    except Exception as exc:
        report_error(exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
