"""RecallForge local web server: FastAPI adapter for existing project modules.

Local development (default): python -m uvicorn api:app --host 127.0.0.1 --port 8000 --no-proxy-headers
No schema migration, question generation or paid API call at import/startup.
"""
from __future__ import annotations

from source_quality import eligible_sql

import logging
import asyncio
import hashlib
import time
from collections import deque, defaultdict
import os
from contextlib import contextmanager, asynccontextmanager
from datetime import timedelta
from pathlib import Path
from threading import Lock
from typing import Literal
from uuid import UUID
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request, Depends
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from question_generator import DEFAULT_COLLECTION, active_corpus, db_connect, load_env
from question_refiner import fetch_question, input_hash, model_from_env
from answer_evaluator import MAX_ANSWER_LENGTH, evaluate_answer, preflight
from review_scheduler import (
    check_due, check_question_access, due_rows, get_existing_event, history,
    now_utc, public_question, read_cards, record_review, stats_for, user_card,
    weak_questions, accuracy_rows, reset_accuracy, local_time,
)

from accounts import (
    Account, COOKIE, SESSION_SECONDS, authenticate, create_account, create_session,
    revoke_session, session_account, save_api_key, delete_api_key, read_api_key,
    user_upstage_client, store_practice_result,
)

ROOT = Path(__file__).resolve().parent
load_env()
log = logging.getLogger("recallforge")
DEPLOYMENT = os.getenv("RECALLFORGE_ENV", "local")
if DEPLOYMENT not in {"local", "production"}:
    raise RuntimeError("RECALLFORGE_ENV must be local or production")
PRODUCTION = DEPLOYMENT == "production"
PUBLIC_ORIGIN = os.getenv("RECALLFORGE_PUBLIC_ORIGIN", "").rstrip("/")
if PRODUCTION:
    parsed = urlsplit(PUBLIC_ORIGIN)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
        or parsed.path or parsed.query or parsed.fragment or parsed.hostname in {"localhost","127.0.0.1","::1"}):
        raise RuntimeError("Production requires an exact HTTPS public origin")
    if not os.getenv("RECALLFORGE_MASTER_KEY"):
        raise RuntimeError("Production requires RECALLFORGE_MASTER_KEY")
    from accounts import master_cipher
    master_cipher()  # Verify key format before accepting traffic.
    if os.getenv("RECALLFORGE_MODE") != "study":
        raise RuntimeError("Production requires RECALLFORGE_MODE=study")
    hosts = [parsed.hostname]
else:
    hosts = ["127.0.0.1", "localhost", "[::1]"]
from recallforge_mcp import mcp_lifespan, MCPEndpoint
from starlette.routing import Route
mcp_services = {}
from study_alarm import make_router as make_alarm_router, alarm_worker
from study_preferences import make_router as make_preferences_router, read_keywords

@asynccontextmanager
async def application_lifespan(app):
    async with mcp_lifespan(mcp_services,hosts,PUBLIC_ORIGIN)(app):
        stop = asyncio.Event()
        worker = asyncio.create_task(alarm_worker(db_connect,PUBLIC_ORIGIN,stop)) if PRODUCTION else None
        try:
            yield
        finally:
            if worker:
                stop.set()
                await worker

app = FastAPI(lifespan=application_lifespan,title="RecallForge", version="1.0.0-rc1",
              docs_url=None if PRODUCTION else "/docs", redoc_url=None,
              openapi_url=None if PRODUCTION else "/openapi.json")
app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
# Only one paid review request at a time in this single-process development server.
grading_lock = Lock()


@app.exception_handler(RequestValidationError)
async def invalid_request(_request: Request, _exc: RequestValidationError):
    # FastAPI's default errors may contain raw input. Never echo the answer.
    return JSONResponse({"detail": "입력 형식이 올바르지 않습니다."}, status_code=422,
                        headers={"Cache-Control": "no-store"})


@app.middleware("http")
async def local_only(request: Request, call_next):
    # Prevent other sites from using a browser to send requests to localhost.
    # No CORS middleware; the frontend is served by the same FastAPI process.
    if request.headers.get("sec-fetch-site") == "cross-site":
        return JSONResponse({"detail": "다른 사이트의 요청은 허용하지 않습니다."}, status_code=403)
    origin = request.headers.get("origin")
    expected_origin = PUBLIC_ORIGIN if PRODUCTION else f"{request.url.scheme}://{request.headers.get('host')}"
    # Only the dedicated machine upload route may omit Origin; it requires a
    # scoped bearer token and never falls back to browser session cookies.
    machine_upload = (request.method == "POST" and request.url.path == "/api/import/pdf"
                      and not origin and not request.cookies and
                      request.headers.get("authorization","").startswith("Bearer rf_pdf_"))
    machine_mcp = (request.url.path == "/mcp" and not origin and not request.cookies)
    if (origin and origin != expected_origin) or (PRODUCTION and request.method not in {"GET","HEAD","OPTIONS"} and origin != expected_origin and not (machine_upload or machine_mcp)):
        return JSONResponse({"detail": "허용하지 않는 요청 출처입니다."}, status_code=403)
    if not PRODUCTION and request.client and request.client.host not in {"127.0.0.1", "::1"}:
        return JSONResponse({"detail": "로컬 개발용 서버입니다."}, status_code=403)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = ("default-src 'self'; script-src 'self'; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; "
        "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
    if PRODUCTION:
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    if request.url.path in {"/", "/index.html", "/app.js", "/math.js", "/install.js", "/alarm.js", "/styles.css", "/sw.js", "/manifest.webmanifest"}:
        response.headers["Cache-Control"] = "no-cache"
    if request.url.path.startswith("/api/") or request.url.path == "/mcp":
        response.headers["Cache-Control"] = "no-store"
    return response


def settings() -> tuple[str, str]:
    mode = os.getenv("RECALLFORGE_MODE", "test")
    collection = os.getenv("RECALLFORGE_COLLECTION", DEFAULT_COLLECTION)
    if mode not in {"test", "study"}:
        raise HTTPException(503, "RECALLFORGE_MODE는 test 또는 study여야 합니다.")
    if not collection or len(collection) > 100:
        raise HTTPException(503, "RECALLFORGE_COLLECTION을 확인하세요.")
    return mode, collection


# Local single-worker rate limiter for login and registration.
_auth_lock = Lock()
_auth_attempts = defaultdict(deque)


def limit_auth(request: Request, action: str) -> None:
    now = time.monotonic()
    key = (request.client.host if request.client else "local", action)
    limit = 5 if action == "register" else 10
    with _auth_lock:
        hits = _auth_attempts[key]
        while hits and hits[0] < now - 60:
            hits.popleft()
        if len(hits) >= limit:
            raise HTTPException(429, "요청이 너무 많습니다. 1분 후 다시 시도하세요.")
        hits.append(now)


def require_account(request: Request) -> Account:
    with service_errors():
        with db_connect() as conn:
            account = session_account(conn, request.cookies.get(COOKIE))
        if account is None:
            raise HTTPException(401, "로그인이 필요합니다.")
        return account


def account_status(account: Account) -> dict:
    return {"username": account.username, "api_key_saved": account.key_saved,
            "study_session_supported": True}


def login_response(request: Request, account: Account, token: str):
    response = JSONResponse(account_status(account))
    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True,
                        samesite="strict", secure=PRODUCTION or request.url.scheme == "https", path="/")
    return response


class AccountRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=64)
    password: SecretStr = Field(min_length=1, max_length=128)


class KeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    api_key: SecretStr = Field(min_length=10, max_length=512)


@app.post("/api/auth/register")
def register(body: AccountRequest, request: Request):
    if PRODUCTION and os.getenv("RECALLFORGE_ALLOW_REGISTRATION") != "1":
        raise HTTPException(403, "현재 초대 전용 서비스입니다. 관리자에게 계정을 요청하세요.")
    limit_auth(request, "register")
    with service_errors():
        try:
            with db_connect() as conn:
                account = create_account(conn, body.username, body.password.get_secret_value())
                token = create_session(conn, account, request.cookies.get(COOKIE))
        except ValueError:
            raise HTTPException(400, "아이디는 영문·숫자·_·- 3~32자, 비밀번호는 10~128자여야 합니다.") from None
        except Exception as exc:
            if getattr(exc, "sqlstate", None) == "23505":
                raise HTTPException(409, "이미 사용 중인 아이디입니다.") from None
            raise
        return login_response(request, account, token)


@app.post("/api/auth/login")
def login(body: AccountRequest, request: Request):
    limit_auth(request, "login")
    with service_errors():
        with db_connect() as conn:
            account = authenticate(conn, body.username, body.password.get_secret_value())
            if not account:
                raise HTTPException(401, "아이디 또는 비밀번호가 맞지 않습니다.")
            token = create_session(conn, account, request.cookies.get(COOKIE))
        return login_response(request, account, token)


@app.post("/api/auth/logout")
def logout(request: Request):
    with service_errors():
        with db_connect() as conn:
            revoke_session(conn, request.cookies.get(COOKIE))
        response = JSONResponse({"ok": True})
        response.delete_cookie(COOKIE, path="/", httponly=True, samesite="strict",
                               secure=PRODUCTION or request.url.scheme == "https")
        return response


@app.get("/api/auth/me")
def me(account: Account = Depends(require_account)):
    return account_status(account)


@app.put("/api/account/api-key")
def set_key(body: KeyRequest, account: Account = Depends(require_account)):
    with service_errors():
        try:
            with db_connect() as conn:
                save_api_key(conn, account, body.api_key.get_secret_value())
        except ValueError:
            raise HTTPException(400, "Upstage API 키 형식을 확인하세요.") from None
        return {"api_key_saved": True}


@app.delete("/api/account/api-key")
def remove_key(account: Account = Depends(require_account)):
    with service_errors():
        with db_connect() as conn:
            delete_api_key(conn, account)
        return {"api_key_saved": False}


@contextmanager
def service_errors():
    """Avoid returning provider exceptions, SQL, credentials or answer payloads."""
    try:
        yield
    except HTTPException:
        raise
    except Exception as exc:
        status = getattr(exc, "status_code", None)
        sqlstate = getattr(exc, "sqlstate", None)
        log.warning("Operation failed: %s SQLSTATE=%s HTTP=%s", type(exc).__name__, sqlstate, status)
        if status in (401, 403):
            # Provider authentication failure must not masquerade as a login
            # failure or an incorrect learner answer. Never echo the provider body.
            raise HTTPException(503, "Upstage가 등록된 API 키를 인증하지 못했습니다. 계정 설정에서 유효한 Upstage API 키를 다시 등록하세요. 해당 요청은 처리되지 않았습니다.",
                                headers={"X-RecallForge-Error": "upstage_auth"}) from None
        if status == 429:
            raise HTTPException(503, "Upstage 요청 한도 또는 잔액을 확인하세요. 잠시 후 다시 시도할 수 있습니다.",
                                headers={"X-RecallForge-Error": "upstage_quota"}) from None
        if type(exc).__name__ in ("APITimeoutError", "APIConnectionError"):
            raise HTTPException(503, "Upstage 응답이 지연되거나 연결되지 않았습니다. 잠시 후 다시 시도하세요.",
                                headers={"X-RecallForge-Error": "upstage_connection"}) from None
        if sqlstate == "42P01":
            raise HTTPException(503, "DB 테이블이 없습니다. accounts.py init과 rag_question_generator.py init을 실행하세요.") from None
        if isinstance(exc, ImportError):
            raise HTTPException(503, "Python 의존성이 누락되었습니다. 기존 .venv를 확인하세요.") from None
        if isinstance(exc, ValueError):
            raise HTTPException(409, "문제 또는 복습 상태가 변경되었습니다. 다시 조회하세요.") from None
        raise HTTPException(503, "DB 또는 채점 서비스 연결에 실패했습니다. 서버 환경과 Docker를 확인하세요.") from None


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    question_version: str = Field(pattern=r"^[a-f0-9]{64}$")
    attempt_id: UUID
    # SecretStr prevents unmasked answer output in model repr.
    answer: SecretStr
    self_rating: Literal["again", "hard", "good", "easy"] = "good"
    practice: bool = False
    duration_ms: int | None = Field(default=None, ge=0, le=86_400_000)

    @field_validator("answer")
    @classmethod
    def validate_answer(cls, value: SecretStr) -> SecretStr:
        answer = value.get_secret_value().strip()
        if not 1 <= len(answer) <= MAX_ANSWER_LENGTH:
            raise ValueError("답안 길이를 확인하세요.")
        return SecretStr(answer)


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/api/health")
def health(account: Account = Depends(require_account)):
    with service_errors():
        mode, collection = settings()
        user = account.user_id
        with db_connect() as conn:
            corpus = active_corpus(conn, collection)
            conn.execute("SELECT 1 FROM recallforge.review_cards LIMIT 1")
        return {"status": "ok", "mode": mode, "collection": collection,
                "active_corpus": corpus, "api_key_configured": account.key_saved}


@app.get("/api/dashboard")
def dashboard(account: Account = Depends(require_account)):
    with service_errors():
        mode, collection = settings()
        user = account.user_id
        at = now_utc()
        with db_connect() as conn:
            corpus = active_corpus(conn, collection)
            rows = read_cards(conn, collection, corpus, user, mode)
            stat_rows, cutoff = accuracy_rows(conn, collection, corpus, user, mode, rows)
            summary = stats_for(stat_rows, at)
            summary["accuracy_reset_at_kst"] = local_time(cutoff)
            catalog = subject_catalog(conn, collection, corpus, user, mode, rows, at)
            weak = weak_questions(rows, 100)
            recent = history(conn, collection, corpus, user, mode, 10)
            days = conn.execute("""
                SELECT (reviewed_at AT TIME ZONE 'Asia/Seoul')::date AS day, count(*) AS count
                FROM recallforge.review_events
                WHERE collection=%s AND corpus_id=%s AND user_id=%s AND mode=%s
                AND (reviewed_at AT TIME ZONE 'Asia/Seoul')::date >=
                    (CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Seoul')::date - 6
                GROUP BY 1 ORDER BY 1
            """, (collection, corpus, user, mode)).fetchall()
        counts = {str(row["day"]): row["count"] for row in days}
        from zoneinfo import ZoneInfo
        today = at.astimezone(ZoneInfo("Asia/Seoul")).date()
        activity = [{"day": str(today - timedelta(days=6-i)),
                     "count": counts.get(str(today - timedelta(days=6-i)), 0)} for i in range(7)]
        return {"user": account.username, "mode": mode, "stats": summary, "subject_catalog": catalog, "weak_questions": weak,
                "history": recent, "activity": activity}


class AccuracyResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    confirmed: Literal[True]


@app.post("/api/stats/reset-accuracy")
def reset_accuracy_api(body: AccuracyResetRequest, account: Account = Depends(require_account)):
    # Same operation lock as grading, so an in-flight answer cannot be
    # accidentally counted on the wrong side of the reset.
    if not grading_lock.acquire(blocking=False):
        raise HTTPException(409, "다른 분석 또는 채점이 진행 중입니다. 잠시 후 다시 시도하세요.")
    try:
        with service_errors():
            mode, collection = settings()
            with db_connect() as conn:
                corpus=active_corpus(conn, collection)
                cutoff=reset_accuracy(conn,collection,corpus,account.user_id,mode)
            return {"reset":True, "accuracy_reset_at_kst":local_time(cutoff)}
    finally:
        grading_lock.release()


def subject_catalog(conn, collection, corpus, user, mode, cards, at):
    """List the active corpus subjects, including ones with no playable cards.

    Source counts aren't question counts. Only read_cards provides the playable
    inventory. Never count another learner's personal questions or expose answers.
    """
    source_rows = conn.execute(f"""
        SELECT subject, count(*) AS chunks,
               count(*) FILTER (WHERE {eligible_sql()}) AS eligible_chunks,
               count(*) FILTER (WHERE needs_review) AS review_chunks
        FROM recallforge.study_chunks
        WHERE collection=%s AND corpus_id=%s AND (private_owner IS NULL OR private_owner=%s)
          AND metadata->>'source_type' IS DISTINCT FROM 'photo'
        GROUP BY subject ORDER BY subject
    """, (collection, corpus, user)).fetchall()
    inventory = conn.execute("""
        SELECT q.subject, count(*) AS generated,
               count(*) FILTER (WHERE q.question_scope='shared' AND q.review_status='draft') AS shared_drafts,
               count(*) FILTER (WHERE q.question_scope='personal' AND q.review_status='draft'
                    AND pd.decision IS DISTINCT FROM 'approved') AS personal_drafts
        FROM recallforge.questions q
        JOIN recallforge.study_chunks c USING(collection,corpus_id,chunk_id)
        LEFT JOIN recallforge.personal_question_decisions pd
          ON pd.question_id=q.question_id AND pd.question_fingerprint=q.fingerprint
          AND pd.collection=q.collection AND pd.corpus_id=q.corpus_id
          AND pd.user_id=%s AND pd.mode=%s
        WHERE q.collection=%s AND q.corpus_id=%s AND q.review_status IN ('draft','approved')
          AND (q.question_scope='shared' OR (q.question_scope='personal'
            AND pd.decision IS DISTINCT FROM 'rejected'
            AND EXISTS (SELECT 1 FROM recallforge.personal_question_memberships a
              WHERE a.user_id=%s AND a.mode=%s AND a.question_id=q.question_id
              AND a.collection=q.collection AND a.corpus_id=q.corpus_id)))
          AND (c.private_owner IS NULL OR (c.private_owner=%s AND q.question_scope='personal'))
          AND (q.question_type<>'photo' OR c.metadata->>'photo_mode'=%s)
          AND NOT EXISTS (SELECT 1 FROM recallforge.question_discards x
             WHERE x.user_id=%s AND x.mode=%s AND x.question_id=q.question_id
             AND x.collection=q.collection AND x.corpus_id=q.corpus_id)
        GROUP BY q.subject
    """, (user, mode, collection, corpus, user, mode, user,mode,user,mode)).fetchall()
    sources = {r["subject"]: r for r in source_rows}
    generated = {r["subject"]: r for r in inventory}
    available = defaultdict(lambda: {"total": 0, "due": 0, "new": 0, "future": 0})
    for row in cards:
        group = available[row["subject"]]
        group["total"] += 1
        due = row["learner_due_at"]
        group["new" if due is None else "due" if due <= at else "future"] += 1
    result = []
    for subject in sorted(set(sources) | set(generated) | set(available)):
        source = sources.get(subject, {})
        created = generated.get(subject, {})
        result.append({"subject": subject, "chunks": source.get("chunks", 0),
            "eligible_chunks": source.get("eligible_chunks", 0), "review_chunks": source.get("review_chunks", 0),
            "generated": created.get("generated", 0), "shared_drafts": created.get("shared_drafts", 0),
            "personal_drafts": created.get("personal_drafts", 0), **available[subject]})
    return result


def topic_name(row: dict) -> str:
    # Use source chapter headings, not model answers or answer-bearing concepts.
    return " ".join(str(row.get("heading") or "기타").split())[:200] or "기타"


def topic_id(row: dict) -> str:
    return hashlib.sha256((row["subject"] + "\0" + topic_name(row)).encode()).hexdigest()


@app.get("/api/topics")
def topics(account: Account = Depends(require_account)):
    with service_errors():
        mode, collection = settings()
        now = now_utc()
        with db_connect() as conn:
            corpus = active_corpus(conn, collection)
            rows = read_cards(conn, collection, corpus, account.user_id, mode)
            catalog = subject_catalog(conn, collection, corpus, account.user_id, mode, rows, now)
        groups = {}
        for row in rows:
            tid = topic_id(row)
            item = groups.setdefault(tid, {"id": tid, "subject": row["subject"],
                "name": topic_name(row), "total": 0, "due": 0, "new": 0, "future": 0})
            item["total"] += 1
            due = row["learner_due_at"]
            item["new" if due is None else "due" if due <= now else "future"] += 1
        return {"topics": sorted(groups.values(), key=lambda t: (t["subject"], t["name"])), "subjects": catalog}


@app.get("/api/queue")
def queue(
    subject: str | None = Query(default=None, max_length=50),
    limit: int = Query(default=10, ge=1, le=30),
    new_limit: int = Query(default=3, ge=0, le=30),
    question_id: str | None = Query(default=None, max_length=128),
    topic: list[str] = Query(default=[]),
    practice: bool = False,
    account: Account = Depends(require_account),
):
    with service_errors():
        mode, collection = settings()
        user = account.user_id
        with db_connect() as conn:
            corpus = active_corpus(conn, collection)
            rows = read_cards(conn, collection, corpus, user, mode, subject)
        if len(topic) > 100 or any(len(t) != 64 or any(c not in "0123456789abcdef" for c in t) for t in topic):
            raise HTTPException(422, "주제 선택을 확인하세요.")
        if topic:
            chosen = set(topic)
            rows = [row for row in rows if topic_id(row) in chosen]
        if question_id:
            rows = [row for row in rows if row["question_id"] == question_id]
        if practice:
            selected = sorted(rows, key=lambda r: (r["learner_due_at"] is None,
                r["learner_due_at"] or now_utc(), r["question_id"]))[:limit]
        else:
            selected = due_rows(rows, now_utc(), limit, new_limit)
        # Public projection excludes reference answers, evidence, and explanations.
        return {"questions": [{**public_question(row), "question_version": input_hash(row)}
                               for row in selected], "mode": mode, "practice": practice}


@app.post("/api/reviews")
def submit_review(body: ReviewRequest, account: Account = Depends(require_account)):
    # No caller can supply a grade, authenticated user, mode or next due date.
    if not grading_lock.acquire(blocking=False):
        raise HTTPException(409, "다른 답안을 채점 중입니다. 잠시 후 다시 시도하세요.")
    try:
        with service_errors():
            mode, collection = settings()
            user = account.user_id
            answer = body.answer.get_secret_value()
            with db_connect() as conn:
                existing = get_existing_event(conn, body.attempt_id, user, mode,
                                              collection, body.question_id, answer)
                practice_previous = conn.execute(
                    "SELECT * FROM recallforge.web_practice_attempts WHERE attempt_id=%s",
                    (body.attempt_id,)).fetchone()
                if practice_previous:
                    expected = (user, collection, mode, body.question_id, body.question_version,
                                hashlib.sha256(answer.encode()).hexdigest())
                    actual = tuple(practice_previous[k] for k in ("user_id", "collection", "mode",
                        "question_id", "question_version", "answer_hash"))
                    if not body.practice or actual != expected:
                        raise HTTPException(409, "이미 사용된 복습 요청입니다.")
                    return {**practice_previous["result"], "idempotent_replay": True}
                if existing and body.practice:
                    raise HTTPException(409, "이미 사용된 복습 요청입니다.")
                if existing:
                    return {**existing, "idempotent_replay": True}
                corpus = active_corpus(conn, collection)
                row = fetch_question(conn, collection, corpus, body.question_id)
                check_question_access(conn, row, user, mode)
                if row.get("question_type") == "photo":
                    raise HTTPException(409, "사진 문제는 자기 채점을 사용하세요.")
                if input_hash(row) != body.question_version:
                    raise HTTPException(409, "문제가 변경되었습니다. 복습 목록을 다시 불러오세요.")
                if preflight(row) is not None:
                    raise HTTPException(409, "문항의 원문 검증이 필요합니다.")
                if not body.practice:
                    previous = user_card(conn, user, mode, row)
                    check_due(previous, now_utc(), False)
                keywords = read_keywords(conn,user,collection,mode,corpus,body.question_id,body.question_version)
                key = read_api_key(conn, account)
                if not key:
                    raise HTTPException(409, "설정에서 본인의 Upstage API 키를 등록하세요.",
                                        headers={"X-RecallForge-Error": "upstage_auth"})
            # External API call outside the DB transaction; every answer is semantically graded.
            model = model_from_env(None, "UPSTAGE_EVALUATOR_MODEL")
            with user_upstage_client(key) as client:
                evaluation = evaluate_answer(client, model, row, answer,
                    allow_draft=(mode == "test" or row.get("question_scope") == "personal"),
                    **({"required_keywords":keywords} if keywords else {}))
            if body.practice:
                result = {"practice": True, "recorded": False, "verdict": evaluation["verdict"],
                          "question_id": body.question_id, "reason": evaluation["reason"],
                          "feedback": evaluation["feedback"], "reference_answer": evaluation["reference_answer"],
                          "next_due_at_kst": None}
                with db_connect() as conn:
                    store_practice_result(conn, body.attempt_id, user, collection, mode, body.question_id,
                        body.question_version, hashlib.sha256(answer.encode()).hexdigest(), result)
                return result
            if evaluation["verdict"] == "uncertain":
                return {"recorded": False, "verdict": "uncertain", "question_id": body.question_id,
                        "reason": evaluation["reason"], "feedback": evaluation["feedback"],
                        "reference_answer": evaluation["reference_answer"], "next_due_at_kst": None}
            # Existing scheduler checks corpus, question version, access, due time, idempotency,
            # trusted verdict, then atomically saves FSRS state and event.
            with db_connect() as conn:
                return record_review(conn, row, user, mode, evaluation, body.self_rating, body.attempt_id,
                                     duration_ms=body.duration_ms, early=False)
    finally:
        grading_lock.release()


# Authenticated scope analysis and question generation use the same paid-operation
# lock as grading. Router is registered before static files.
from scope_web import make_router
app.include_router(make_router(require_account=require_account, settings=lambda: settings(),
    db_connect=lambda: db_connect(), active_corpus=lambda c, coll: active_corpus(c, coll),
    read_api_key=lambda c, a: read_api_key(c, a), user_upstage_client=lambda k: user_upstage_client(k),
    service_errors=service_errors, paid_lock=grading_lock, mcp_services=mcp_services))

from personal_web import make_router as make_personal_router
app.include_router(make_personal_router(require_account=require_account, settings=lambda: settings(),
    db_connect=lambda: db_connect(), active_corpus=lambda c, coll: active_corpus(c, coll),
    read_api_key=lambda c, a: read_api_key(c, a), user_upstage_client=lambda k: user_upstage_client(k),
    service_errors=service_errors, paid_lock=grading_lock))

from photo_web import make_router as make_photo_router
app.include_router(make_photo_router(require_account=require_account, settings=lambda: settings(),
    db_connect=lambda: db_connect(), active_corpus=lambda c, coll: active_corpus(c, coll),
    service_errors=service_errors, paid_lock=grading_lock,
    read_api_key=lambda c,a: read_api_key(c,a), user_upstage_client=lambda k: user_upstage_client(k)))

app.router.routes.append(Route("/mcp",endpoint=MCPEndpoint(),methods=["GET","POST","DELETE"]))

app.include_router(make_preferences_router(require_account=require_account,settings=lambda:settings(),
    db_connect=lambda:db_connect(),active_corpus=lambda c,coll:active_corpus(c,coll),service_errors=service_errors))
app.include_router(make_alarm_router(require_account=require_account,db_connect=lambda:db_connect(),service_errors=service_errors,settings=lambda:settings()))

# Register the frontend last so /api and /docs match first.
app.mount("/", StaticFiles(directory=ROOT / "web", html=True), name="web")
