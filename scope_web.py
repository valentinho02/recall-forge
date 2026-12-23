"""Authenticated, local-only PDF scope-to-RAG adapter.

No raw PDF survives its request; short-lived scope data remains in server memory.
Only the account's own key is used. Existing CLI modules remain unchanged.
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from accounts import Account
from scope_analyzer import SUBJECTS, extract_pdf, make_batches, analyze_scope
from query_rewriter import build_retrieval_plan
from rag_question_generator import select_topics, run_generation, list_assignments
from question_refiner import model_from_env
from personal_pdf import run_direct_pdf, MAX_QUESTIONS, PDFInputError

MAX_BYTES = 20 * 1024 * 1024
MAX_PAGES = 10
MAX_BATCHES = 4
MAX_TOPICS = 5
TTL = 30 * 60
MAX_CACHED = 32


class GenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    scope_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    topic_ids: list[str] = Field(min_length=1, max_length=MAX_TOPICS)
    allow_partial: bool = False
    confirmed: bool


class ScopeCache:
    """Opaque account-scoped capability; lookups verify authenticated owner."""
    def __init__(self):
        self.entries = {}
        self.lock = Lock()

    def _purge(self):
        now = monotonic()
        for key, entry in list(self.entries.items()):
            if entry["expires"] <= now:
                del self.entries[key]

    def put(self, owner, collection, corpus, scope):
        with self.lock:
            self._purge()
            # Only latest scope per account is retained.
            for key, val in list(self.entries.items()):
                if val["owner"] == owner:
                    del self.entries[key]
            if len(self.entries) >= MAX_CACHED:
                del self.entries[min(self.entries, key=lambda k: self.entries[k]["expires"])]
            sid = uuid4().hex
            self.entries[sid] = {"owner": owner, "collection": collection,
                "corpus": corpus, "scope": scope, "expires": monotonic() + TTL,
                "results": {}}
            return sid

    def get(self, sid, owner, collection, corpus):
        with self.lock:
            self._purge()
            item = self.entries.get(sid)
            if not item or item["owner"] != owner:
                raise HTTPException(404, "분석 결과가 없거나 만료되었습니다. PDF를 다시 분석하세요.")
            if item["collection"] != collection or item["corpus"] != corpus:
                raise HTTPException(409, "기준 자료가 변경되었습니다. PDF를 다시 분석하세요.")
            return item


def make_router(*, require_account, settings, db_connect, active_corpus,
                read_api_key, user_upstage_client, service_errors, paid_lock):
    router = APIRouter()
    cache = ScopeCache()

    def config():
        mode, collection = settings()
        # Study-mode drafts require per-learner human acceptance before review.
        return mode, collection

    @contextmanager
    def paid():
        if not paid_lock.acquire(blocking=False):
            raise HTTPException(409, "다른 분석 또는 채점이 진행 중입니다. 잠시 후 시도하세요.")
        try:
            yield
        finally:
            paid_lock.release()

    def context(account, collection, *, need_key=True):
        with db_connect() as conn:
            corpus = active_corpus(conn, collection)
            key = read_api_key(conn, account) if need_key else None
        if need_key and not key:
            raise HTTPException(409, "설정에서 본인의 Upstage API 키를 먼저 저장하세요.")
        return corpus, key

    def analyze_file(path, pages, account, collection):
        with service_errors():
            corpus, key = context(account, collection)
            try:
                document = extract_pdf(path, page_spec=pages or None, max_pages=MAX_PAGES)
                batches = make_batches(document)
                if not batches:
                    raise ValueError("읽을 수 있는 텍스트가 없습니다. OCR이 적용된 PDF가 필요합니다.")
                if len(batches) > MAX_BATCHES:
                    raise ValueError("분석 호출 한도를 초과합니다. 더 작은 페이지 범위를 선택하세요.")
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
            with user_upstage_client(key) as client:
                scope = analyze_scope(client, model_from_env(None, "UPSTAGE_SCOPE_MODEL"),
                                      document, max_batches=MAX_BATCHES)
            sid = cache.put(account.user_id, collection, corpus, scope)
            return {"scope_id": sid, "status": scope["status"],
                "warnings": scope["warnings"],
                "selected_pages": scope["document"]["selected_pages"],
                "api_calls": scope["api_calls"], "max_topics": MAX_TOPICS,
                "topics": [{k: t[k] for k in ("topic_id", "subject", "topic", "keywords", "pages")}
                           for t in scope["topics"]]}

    def direct_file(path, pages, account, collection, mode, filename, subject, count):
        with service_errors():
            corpus, key = context(account, collection)
            try:
                document = extract_pdf(path, page_spec=pages or None, max_pages=MAX_PAGES)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
            with user_upstage_client(key) as client:
                try:
                    return run_direct_pdf(client, document, db_connect=db_connect,
                        owner=account.user_id, mode=mode, collection=collection, corpus=corpus,
                        filename=filename, subject=subject, count=count)
                except PDFInputError as exc:
                    raise HTTPException(422, str(exc)) from None

    async def upload(request, account, confirmed, runner, *args):
        if not confirmed:
            raise HTTPException(400, "PDF 전송 및 API 비용에 동의해야 합니다.")
        if not account.key_saved:
            raise HTTPException(409, "설정에서 본인의 Upstage API 키를 먼저 저장하세요.")
        if request.headers.get("content-type", "").split(";")[0].lower() != "application/pdf":
            raise HTTPException(415, "PDF 파일을 첨부하세요.")
        length = request.headers.get("content-length")
        if length is not None:
            try:
                if not 0 < int(length) <= MAX_BYTES:
                    raise ValueError()
            except ValueError:
                raise HTTPException(413, "PDF는 최대 20MB까지 첨부할 수 있습니다.") from None
        # Hold the single-process paid lock during upload, parsing and API work.
        # Do not trust the browser's filename or Content-Length.
        with paid():
            with TemporaryDirectory(prefix="recallforge_scope_") as temp:
                destination = Path(temp) / "upload.pdf"
                total = 0
                with destination.open("wb") as handle:
                    async for chunk in request.stream():
                        total += len(chunk)
                        if total > MAX_BYTES:
                            raise HTTPException(413, "PDF는 최대 20MB까지 첨부할 수 있습니다.")
                        handle.write(chunk)
                if not total:
                    raise HTTPException(422, "빈 PDF입니다.")
                return await run_in_threadpool(runner, destination, *args)

    @router.post("/api/scope/analyze")
    async def analyze(request: Request, pages: str = Query(default="", max_length=100),
                      confirmed: bool = Query(default=False),
                      account: Account = Depends(require_account)):
        _, collection = config()
        return await upload(request, account, confirmed, analyze_file, pages, account, collection)

    @router.post("/api/scope/direct")
    async def direct(request: Request, pages: str = Query(default="", max_length=100),
                     filename: str = Query(default="학습자료.pdf", max_length=150),
                     subject: str = Query(default="", max_length=50),
                     count: int = Query(default=5, ge=1, le=MAX_QUESTIONS),
                     confirmed: bool = Query(default=False),
                     account: Account = Depends(require_account)):
        mode, collection = config()
        return await upload(request, account, confirmed, direct_file, pages, account,
                            collection, mode, filename, subject, count)

    @router.get("/api/scope/questions")
    def questions(account: Account = Depends(require_account)):
        mode, collection = settings()
        with service_errors():
            corpus, _ = context(account, collection, need_key=False)
            with db_connect() as conn:
                rows = list_assignments(conn, collection, corpus, account.user_id, mode, 100)
            allowed = {"draft", "approved"}
            return {"questions": [r for r in rows if r["review_status"] in allowed]}

    @router.post("/api/scope/generate")
    def generate(body: GenerateRequest, account: Account = Depends(require_account)):
        mode, collection = config()
        if not body.confirmed:
            raise HTTPException(400, "문제 생성 비용을 확인하세요.")
        if len(set(body.topic_ids)) != len(body.topic_ids) or any(
            len(t) != 26 or not t.startswith("t_") or
            any(c not in "0123456789abcdef" for c in t[2:]) for t in body.topic_ids):
            raise HTTPException(422, "주제 선택을 확인하세요.")
        with paid(), service_errors():
            corpus, key = context(account, collection)
            entry = cache.get(body.scope_id, account.user_id, collection, corpus)
            scope = entry["scope"]
            available = {t["topic_id"] for t in scope["topics"] if t["subject"] in SUBJECTS}
            if not set(body.topic_ids) <= available:
                raise HTTPException(422, "현재 분석에서 선택할 수 없는 주제입니다.")
            if scope["status"] == "partial" and not body.allow_partial:
                raise HTTPException(409, "일부 범위가 제외되었습니다. 확인한 후 출제하세요.")
            selection = tuple(sorted(body.topic_ids))
            if selection in entry["results"]:
                return {**entry["results"][selection], "replayed": True}
            # Cache completed selections; RAG also skips persisted identical request keys.
            with user_upstage_client(key) as client:
                plan = build_retrieval_plan(scope, ids=body.topic_ids, max_topics=MAX_TOPICS,
                    allow_partial=body.allow_partial, client=client,
                    model=model_from_env(None, "UPSTAGE_QUERY_REWRITE_MODEL"),
                    collection=collection, batch_topics=MAX_TOPICS)
                selected = select_topics(plan, limit=MAX_TOPICS, allow_partial=body.allow_partial)
                result = run_generation(client, plan, selected, account.user_id, mode,
                    model_from_env(None, "UPSTAGE_RAG_MODEL"),
                    model_from_env(None, "UPSTAGE_REFINER_MODEL"))
            # Do not send prompts, retrieval passages, reference answers, or key to browser.
            output = {"topics": [{k: t.get(k) for k in ("topic", "outcome", "question_id",
                        "reason", "quality_score")} for t in result["topics"]],
                      "outcomes": result["outcomes"], "warnings": plan["warnings"],
                      "rewrite_calls": plan["api_calls"], "chat_calls": result["chat_calls"]}
            entry["results"][selection] = output
            return output

    return router
