"""Authenticated, local-only PDF scope-to-RAG adapter.

No raw PDF survives its request; short-lived scope data remains in server memory.
Only the account's own key is used. Existing CLI modules remain unchanged.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock, Thread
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
from personal_pdf import run_direct_pdf, MAX_QUESTIONS, DEFAULT_QUESTIONS, PDFInputError, safe_filename, safe_label
from pdf_automation import (issue_token, revoke_token, machine_account, import_hash,
    reserve_import, finish_import, get_import, recent_imports, JOB_RE)
from pdf_reader_quality import read_full_pdf
from markdown_source import make_document

MAX_BYTES = 20 * 1024 * 1024
MAX_PAGES = 150
MAX_BATCHES = 30
MAX_TOPICS = 5
TTL = 30 * 60
MAX_CACHED = 32


# Estimated work share, not elapsed time. The counts within each phase
# come from completed real work; 100 is reserved for committed results.
PROGRESS_STAGES = {
    "inspecting": (0, 5), "reading": (5, 40), "classifying": (40, 45),
    "embedding": (45, 55), "retrieving": (55, 60),
    "generating": (60, 83), "refilling": (83, 96), "saving": (96, 99),
}


def job_percentage(stage, done, total):
    start,end=PROGRESS_STAGES.get(stage,(0,0))
    fraction=max(0,min(1,done/total)) if total>0 else 0
    return min(99,int(start+(end-start)*fraction))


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
                read_api_key, user_upstage_client, service_errors, paid_lock, mcp_services=None):
    router = APIRouter()
    cache = ScopeCache()
    jobs = {}
    jobs_lock = Lock()

    def update_job(job_id, **fields):
        with jobs_lock:
            jobs[job_id].update(fields)

    @router.get("/api/scope/jobs/{job_id}")
    def status(job_id: str, account: Account = Depends(require_account)):
        with jobs_lock:
            job=jobs.get(job_id)
            if not job or job["owner"]!=account.user_id or (
                    job["state"] in ("ready","error") and job["expires"]<monotonic()):
                raise HTTPException(404,"처리 결과를 찾을 수 없습니다. 내 PDF 문제를 확인하세요.")
            return {k:v for k,v in job.items() if k not in ("owner","expires")}


    def require_machine(request: Request):
        with service_errors(),db_connect() as conn:
            account=machine_account(conn,request.headers.get("authorization"))
        if account is None:
            raise HTTPException(401,"유효한 연동 토큰이 필요합니다.")
        return account

    @router.post("/api/account/pdf-token")
    def create_pdf_token(confirmed: bool=Query(default=False),account: Account=Depends(require_account)):
        if not confirmed:
            raise HTTPException(400,"자동 PDF 전송 및 Upstage 비용에 동의해야 합니다.")
        if not account.key_saved:
            raise HTTPException(409,"Upstage API 키를 먼저 등록하세요.")
        with service_errors(),db_connect() as conn:
            token=issue_token(conn,account)
        return {"token":token,"expires_in_days":90}

    @router.delete("/api/account/pdf-token")
    def delete_pdf_token(account: Account=Depends(require_account)):
        with service_errors(),db_connect() as conn:
            revoke_token(conn,account)
        return {"revoked":True}

    def import_status(row):
        with jobs_lock:
            live=jobs.get(row["job_id"])
            if live and row["state"]=="running":
                return {"job_id":row["job_id"],"filename":row["filename"],
                        **{k:v for k,v in live.items() if k not in ("owner","expires")}}
        payload={"job_id":row["job_id"],"filename":row["filename"],"state":row["state"]}
        if row["state"]=="ready":
            payload.update(progress_percent=100,result=row["result"])
        elif row["state"]=="error":
            payload.update(message=(row["result"] or {}).get("message","처리 실패"))
        else:
            # A restart may interrupt a paid job. Never silently resubmit it.
            payload.update(state="interrupted",message="서버가 중단되었습니다. 복습 목록을 확인하세요. 자동 재전송하지 않습니다.")
        return payload

    @router.get("/api/import/jobs/{job_id}")
    def machine_status(job_id: str,account: Account=Depends(require_machine)):
        if not JOB_RE.fullmatch(job_id):
            raise HTTPException(404,"연동 작업을 찾을 수 없습니다.")
        with service_errors(),db_connect() as conn:
            row=get_import(conn,account.user_id,job_id)
        if not row:
            raise HTTPException(404,"연동 작업을 찾을 수 없습니다.")
        return import_status(row)

    @router.get("/api/account/pdf-imports")
    def import_history(account: Account=Depends(require_account)):
        with service_errors(),db_connect() as conn:
            rows=recent_imports(conn,account.user_id)
        return {"jobs":[import_status(row) for row in rows]}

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

    def direct_file(path, pages, account, collection, mode, filename, subject, count,
                    progress=lambda *_: None):
        with service_errors():
            corpus, key = context(account, collection)
            try:
                document, parsing = read_full_pdf(path,key,page_spec=pages,progress=progress)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
            with user_upstage_client(key) as client:
                try:
                    report = run_direct_pdf(client, document, db_connect=db_connect,
                        owner=account.user_id, mode=mode, collection=collection, corpus=corpus,
                        filename=filename, subject=subject, count=count,progress=progress)
                    warnings=list(report.get("warnings",[]))
                    if parsing.get("reading_mismatch_pages"):
                        warnings.append("원본 텍스트와 재인식 결과의 불일치로 제외한 페이지: "+
                                        ", ".join(map(str,parsing["reading_mismatch_pages"])))
                    if parsing.get("ocr_only_pages"):
                        warnings.append("OCR만 사용한 페이지는 원본 텍스트와 독립 대조할 수 없습니다: "+
                                        ", ".join(map(str,parsing["ocr_only_pages"])))
                    if parsing.get("excluded_visual_pages"):
                        warnings.append("그림·표 자체에 의존하는 출제는 제외했습니다. 해당 페이지: "+
                                        ", ".join(map(str,parsing["excluded_visual_pages"])))
                    return {**report,**parsing,"warnings":warnings}
                except PDFInputError as exc:
                    raise HTTPException(422, str(exc)) from None

    def start_job(account,runner,args,*,automation=None,file_digest=None,cleanup=lambda:None):
        job_id=uuid4().hex
        if automation:
            collection,mode,filename,subject,count=automation
            corpus,_=context(account,collection,need_key=False)
            request_hash=import_hash(file_digest,mode,collection,corpus,subject,count)
            with service_errors(),db_connect() as conn:
                row,created=reserve_import(conn,account.user_id,job_id,request_hash,filename)
            if not created:
                return {**import_status(row),"replayed":True},False
        with jobs_lock:
            for jid,j in list(jobs.items()):
                if j["state"] in ("ready","error") and j["expires"]<monotonic():
                    del jobs[jid]
            while len(jobs)>=MAX_CACHED:
                del jobs[min(jobs,key=lambda k:jobs[k]["expires"])]
            jobs[job_id]={"owner":account.user_id,"state":"running","stage":"inspecting",
                "done":0,"total":0,"progress_percent":0,"expires":monotonic()+TTL}
        def progress(stage,done,total):
            with jobs_lock:
                job=jobs[job_id]
                # No retrograde movement if an implementation reports
                # the same/earlier phase twice.
                percent=job_percentage(stage,done,total)
                if percent>=job["progress_percent"]:
                    job.update(stage=stage,done=done,total=total,progress_percent=percent)
        def process():
            try:
                result=runner(*args,progress=progress)
                if automation:
                    with db_connect() as conn:
                        finish_import(conn,account.user_id,job_id,"ready",result)
                update_job(job_id,state="ready",stage="complete",progress_percent=100,result=result,expires=monotonic()+TTL)
            except Exception as exc:
                message=str(exc.detail) if isinstance(exc,HTTPException) else "자료 처리에 실패했습니다. 복습 목록을 확인하세요."
                if automation:
                    try:
                        with db_connect() as conn:
                            finish_import(conn,account.user_id,job_id,"error",{"message":message})
                    except Exception:
                        logging.getLogger("recallforge").error("Import receipt update failed")
                update_job(job_id,state="error",message=message,expires=monotonic()+TTL)
            finally:
                try:
                    cleanup()
                finally:
                    paid_lock.release()
        Thread(target=process,daemon=True).start()
        return {"job_id":job_id,"state":"running","progress_percent":0},True

    async def upload(request, account, confirmed, runner, *args, background=False, automation=None):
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
        # Transfer the temporary directory and paid lock to a background job.
        # The original PDF is removed on success or failure.
        if not paid_lock.acquire(blocking=False):
            raise HTTPException(409,"다른 분석 또는 채점이 진행 중입니다. 잠시 후 시도하세요.")
        temp = None
        handed_off = False
        try:
            temp=TemporaryDirectory(prefix="recallforge_scope_")
            destination=Path(temp.name)/"upload.pdf"
            total=0
            file_hash=hashlib.sha256()
            with destination.open("wb") as handle:
                async for chunk in request.stream():
                    total+=len(chunk)
                    if total>MAX_BYTES:
                        raise HTTPException(413,"PDF는 최대 20MB까지 첨부할 수 있습니다.")
                    handle.write(chunk)
                    file_hash.update(chunk)
            if not total:
                raise HTTPException(422,"빈 PDF입니다.")
            if not background:
                return await run_in_threadpool(runner,destination,*args)
            payload,handed_off=start_job(account,runner,(destination,*args),
                automation=automation,file_digest=file_hash.hexdigest(),cleanup=temp.cleanup)
            return payload
        finally:
            if not handed_off:
                try:
                    if temp is not None: temp.cleanup()
                finally:
                    paid_lock.release()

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
                     count: int = Query(default=DEFAULT_QUESTIONS, ge=1, le=MAX_QUESTIONS),
                     background: bool = Query(default=False),
                     confirmed: bool = Query(default=False),
                     account: Account = Depends(require_account)):
        mode, collection = config()
        return await upload(request, account, confirmed, direct_file, pages, account,
                            collection, mode, filename, subject, count,background=background)

    @router.post("/api/import/pdf",status_code=202)
    async def machine_import(request: Request,
                     filename: str=Query(default="학습자료.pdf",max_length=150),
                     subject: str=Query(default="",max_length=50),
                     count: int=Query(default=DEFAULT_QUESTIONS,ge=1,le=MAX_QUESTIONS),
                     confirmed: bool=Query(default=False),
                     account: Account=Depends(require_machine)):
        mode,collection=config()
        filename=safe_filename(filename)
        try:
            subject=safe_label(subject) if subject.strip() else ""
        except PDFInputError as exc:
            raise HTTPException(422,str(exc)) from None
        return await upload(request,account,confirmed,direct_file,"",account,
                            collection,mode,filename,subject,count,background=True,
                            automation=(collection,mode,filename,subject,count))

    def direct_markdown(document, account, collection, mode, subject, count, progress):
        with service_errors():
            corpus,key=context(account,collection)
            progress("reading",1,1)
            with user_upstage_client(key) as client:
                try:
                    report=run_direct_pdf(client,document,db_connect=db_connect,
                        owner=account.user_id,mode=mode,collection=collection,corpus=corpus,
                        filename=document.filename,subject=subject,count=count,progress=progress)
                except PDFInputError as exc:
                    raise HTTPException(422,str(exc)) from None
            return {**report,"source_kind":"markdown","sections":len(document.pages)}

    def submit_markdown(account,title,markdown,subject,count,confirmed):
        if confirmed is not True:
            raise HTTPException(400,"자료 전송 및 Upstage 비용에 명시적으로 동의해야 합니다.")
        if not account.key_saved:
            raise HTTPException(409,"Upstage API 키를 먼저 등록하세요.")
        try:
            document,digest=make_document(title,markdown)
            subject=safe_label(subject) if subject.strip() else ""
        except PDFInputError as exc:
            raise HTTPException(422,str(exc)) from None
        if not 1<=count<=MAX_QUESTIONS:
            raise HTTPException(422,"문제 수는 1~100개입니다.")
        mode,collection=config()
        if not paid_lock.acquire(blocking=False):
            raise HTTPException(409,"다른 분석 또는 채점이 진행 중입니다. 잠시 후 시도하세요.")
        handed_off=False
        try:
            payload,handed_off=start_job(account,direct_markdown,
                (document,account,collection,mode,subject,count),
                automation=(collection,mode,document.filename,subject,count),file_digest=digest)
            return payload
        finally:
            if not handed_off:
                paid_lock.release()

    if mcp_services is not None:
        mcp_services.update(authenticate=require_machine,submit=submit_markdown,status=machine_status)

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
