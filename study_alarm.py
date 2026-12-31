"""Account-scoped, one-shot quiz alarm. Push is a best-effort background reminder."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4, UUID

from cryptography.hazmat.primitives import serialization
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from psycopg.types.json import Jsonb

log = logging.getLogger("recallforge.alarm")
SCHEMA = """CREATE TABLE IF NOT EXISTS recallforge.web_quiz_alarms (
    user_id TEXT PRIMARY KEY REFERENCES recallforge.web_accounts(user_id) ON DELETE CASCADE,
    alarm_id UUID NOT NULL UNIQUE, due_at TIMESTAMPTZ NOT NULL,
    questions JSONB NOT NULL, cursor INTEGER NOT NULL DEFAULT 0,
    phase TEXT NOT NULL DEFAULT 'choice' CHECK(phase IN ('choice','transcribe','completed','cancelled')),
    subscription JSONB, next_push_at TIMESTAMPTZ, push_count INTEGER NOT NULL DEFAULT 0
)"""
P256_ORDER = 0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551
PUSH_INTERVAL = timedelta(minutes=2)
# A forgotten alarm must not generate notifications forever. The challenge still
# stays pending until solved or explicitly cancelled.
PUSH_MAX_AGE = timedelta(hours=24)
PUSH_HOSTS = {"fcm.googleapis.com","updates.push.services.mozilla.com","web.push.apple.com",
              "push.services.mozilla.com","android.googleapis.com"}

def init_alarms(conn):
    conn.execute(SCHEMA)

def utcnow():
    return datetime.now(timezone.utc)

def b64(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()

def vapid_key():
    """Domain-separated signing key derived from the existing persistent secret."""
    secret = os.getenv("RECALLFORGE_MASTER_KEY")
    if not secret:
        return None
    from py_vapid import Vapid
    digest=hmac.new(secret.strip().encode(),b"RecallForge web push VAPID v1",hashlib.sha256).digest()
    raw=(int.from_bytes(digest,"big") % (P256_ORDER-1) + 1).to_bytes(32,"big")
    return Vapid.from_string(b64(raw))

def public_vapid():
    key=vapid_key()
    return b64(key.public_key.public_bytes(serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint)) if key else None

def validate_endpoint(value):
    url=urlsplit(value)
    if (url.scheme != "https" or url.hostname not in PUSH_HOSTS
        or url.port not in (None,443) or url.username or url.password or url.fragment
        or not url.path or len(value)>2048):
        raise ValueError("지원하지 않는 푸시 주소입니다.")
    return value

def decoded_key(value, length):
    try:
        raw=base64.b64decode(value+"="*(-len(value)%4),altchars=b"-_",validate=True)
    except Exception:
        raise ValueError("푸시 키 형식 오류") from None
    if len(raw)!=length:
        raise ValueError("푸시 키 길이 오류")
    return value

class Subscription(BaseModel):
    model_config=ConfigDict(extra="forbid")
    endpoint: str
    keys: dict[str,str]
    @field_validator("endpoint")
    @classmethod
    def check_endpoint(cls,value):
        return validate_endpoint(value)
    @field_validator("keys")
    @classmethod
    def check_keys(cls,value):
        if set(value)!={"p256dh","auth"}:
            raise ValueError("푸시 키 형식 오류")
        decoded_key(value["p256dh"],65)
        decoded_key(value["auth"],16)
        return value

class AlarmQuestion(BaseModel):
    model_config=ConfigDict(extra="forbid",str_strip_whitespace=True)
    prompt: str=Field(min_length=1,max_length=400)
    options: list[str]=Field(min_length=2,max_length=4)
    answer_index: int=Field(ge=0,le=3,strict=True)
    @model_validator(mode="after")
    def validate_choices(self):
        self.options=[unicodedata.normalize("NFC",v.strip()) for v in self.options]
        if any(not v or len(v)>300 or "\n" in v or "\r" in v for v in self.options):
            raise ValueError("보기는 1~300자의 한 줄 문장이어야 합니다.")
        if len(set(self.options))!=len(self.options) or self.answer_index>=len(self.options):
            raise ValueError("보기는 서로 달라야 하고 정답을 선택해야 합니다.")
        return self

class AlarmCreate(BaseModel):
    model_config=ConfigDict(extra="forbid")
    due_at: datetime
    questions: list[AlarmQuestion]=Field(min_length=1,max_length=10)
    subscription: Subscription | None=None

class AlarmAnswer(BaseModel):
    model_config=ConfigDict(extra="forbid")
    alarm_id: UUID
    index: int=Field(ge=0,le=9,strict=True)
    choice: int | None=Field(default=None,ge=0,le=3,strict=True)
    transcription: str | None=Field(default=None,max_length=300)
    @model_validator(mode="after")
    def one_answer(self):
        if (self.choice is None)==(self.transcription is None):
            raise ValueError("한 가지 답안만 제출하세요.")
        return self

def exact_match(value, correct):
    # Canonically equivalent Unicode (Hangul NFC) is the same spelling.
    # Do not ignore spaces, punctuation or letter case.
    return unicodedata.normalize("NFC",value)==unicodedata.normalize("NFC",correct)

def advance_alarm(questions,cursor,phase,choice=None,transcription=None):
    q=questions[cursor]
    if phase=="choice":
        if choice is None or choice>=len(q["options"]):
            raise ValueError("보기를 선택하세요.")
        if choice!=q["answer_index"]:
            return cursor,"transcribe"
    elif phase=="transcribe":
        if transcription is None:
            raise ValueError("정답을 받아쓰세요.")
        if not exact_match(transcription,q["options"][q["answer_index"]]):
            return cursor,"transcribe"
    else:
        raise ValueError("이미 종료된 알람입니다.")
    cursor+=1
    return cursor,"completed" if cursor==len(questions) else "choice"

def public_alarm(row, now=None):
    if not row:
        return None
    now=now or utcnow()
    phase=row["phase"]
    result={"alarm_id":str(row["alarm_id"]),"due_at":row["due_at"].isoformat(),
        "phase":phase,"active":phase in {"choice","transcribe"} and row["due_at"]<=now,
        "index":row["cursor"],"total":len(row["questions"]),"push_enabled":bool(row["subscription"])}
    if result["active"]:
        q=row["questions"][row["cursor"]]
        result["question"]={"prompt":q["prompt"],"options":q["options"]}
        if phase=="transcribe":
            result["correct_text"]=q["options"][q["answer_index"]]
    return result

def make_router(*,require_account,db_connect,service_errors):
    router=APIRouter()
    def fetch(conn,account,lock=False):
        return conn.execute("SELECT * FROM recallforge.web_quiz_alarms WHERE user_id=%s"+
            (" FOR UPDATE" if lock else ""), (account.user_id,)).fetchone()
    @router.get("/api/alarm")
    def get_alarm(account=Depends(require_account)):
        with service_errors(),db_connect() as conn:
            return {"alarm":public_alarm(fetch(conn,account)), "push_key":public_vapid() if os.getenv("RECALLFORGE_ENV")=="production" else None}
    @router.put("/api/alarm")
    def create_alarm(body: AlarmCreate,account=Depends(require_account)):
        now=utcnow()
        due=body.due_at
        if due.tzinfo is None or not now < due <= now+timedelta(days=30):
            raise HTTPException(422,"현재부터 30일 이내의 미래 시간을 선택하세요.")
        if body.subscription and (os.getenv("RECALLFORGE_ENV")!="production" or not vapid_key()):
            raise HTTPException(503,"서버 푸시 설정을 확인하세요.")
        with service_errors(),db_connect() as conn:
            # Serializes even first creation; only one outstanding alarm per account.
            conn.execute("SELECT user_id FROM recallforge.web_accounts WHERE user_id=%s FOR UPDATE",
                         (account.user_id,)).fetchone()
            old=fetch(conn,account,True)
            if old and old["phase"] in {"choice","transcribe"}:
                raise HTTPException(409,"기존 알람을 완료하거나 취소한 뒤 새로 예약하세요.")
            sub=body.subscription.model_dump() if body.subscription else None
            row=conn.execute("""INSERT INTO recallforge.web_quiz_alarms
                (user_id,alarm_id,due_at,questions,cursor,phase,subscription,next_push_at,push_count)
                VALUES (%s,%s,%s,%s,0,'choice',%s,%s,0)
                ON CONFLICT(user_id) DO UPDATE SET alarm_id=EXCLUDED.alarm_id,
                due_at=EXCLUDED.due_at,questions=EXCLUDED.questions,cursor=0,phase='choice',
                subscription=EXCLUDED.subscription,next_push_at=EXCLUDED.next_push_at,push_count=0
                RETURNING *""",(account.user_id,uuid4(),due,Jsonb([q.model_dump() for q in body.questions]),
                Jsonb(sub) if sub else None,due if sub else None)).fetchone()
            return {"alarm":public_alarm(row)}
    @router.post("/api/alarm/answer")
    def answer_alarm(body: AlarmAnswer,account=Depends(require_account)):
        with service_errors(),db_connect() as conn:
            row=fetch(conn,account,True)
            if not row or row["alarm_id"]!=body.alarm_id:
                raise HTTPException(404,"알람을 찾을 수 없습니다.")
            if row["phase"]=="completed" or row["cursor"]!=body.index:
                return {"alarm":public_alarm(row)} # stale retries cannot advance twice
            if row["phase"]=="cancelled" or row["due_at"]>utcnow():
                raise HTTPException(409,"현재 울리는 알람이 아닙니다.")
            try:
                cursor,phase=advance_alarm(row["questions"],row["cursor"],row["phase"],
                    body.choice,body.transcription)
            except ValueError as exc:
                raise HTTPException(422,str(exc)) from None
            row=conn.execute("""UPDATE recallforge.web_quiz_alarms SET cursor=%s,phase=%s,
                next_push_at=CASE WHEN %s='completed' THEN NULL ELSE next_push_at END,
                subscription=CASE WHEN %s='completed' THEN NULL ELSE subscription END
                WHERE user_id=%s RETURNING *""",(cursor,phase,phase,phase,account.user_id)).fetchone()
            return {"alarm":public_alarm(row)}
    @router.delete("/api/alarm/{aid}")
    def cancel_alarm(aid: UUID,account=Depends(require_account)):
        with service_errors(),db_connect() as conn:
            conn.execute("""UPDATE recallforge.web_quiz_alarms SET phase='cancelled',subscription=NULL,next_push_at=NULL
                 WHERE user_id=%s AND alarm_id=%s AND phase IN ('choice','transcribe')""",(account.user_id,aid))
            return {"alarm":public_alarm(fetch(conn,account))}
    return router

def push_due(db_connect,origin):
    # Single worker in production. SKIP LOCKED also avoids duplicate sends if
    # another instance briefly overlaps during deployment.
    key=vapid_key()
    if not key or not origin:
        return
    now=utcnow()
    with db_connect() as conn:
        rows=conn.execute("""WITH ready AS (
           SELECT user_id FROM recallforge.web_quiz_alarms WHERE phase IN ('choice','transcribe')
            AND next_push_at<=%s AND due_at>=%s AND subscription IS NOT NULL
            ORDER BY next_push_at LIMIT 12 FOR UPDATE SKIP LOCKED)
           UPDATE recallforge.web_quiz_alarms a SET next_push_at=%s,push_count=push_count+1
            FROM ready WHERE a.user_id=ready.user_id RETURNING a.alarm_id,a.subscription""",
           (now,now-PUSH_MAX_AGE,now+PUSH_INTERVAL)).fetchall()
    from pywebpush import webpush, WebPushException
    import requests
    class NoRedirect(requests.Session):
        def post(self,url,**kw):
            return super().post(url,allow_redirects=False,**kw)
    for row in rows:
        try:
            sub=row["subscription"]
            validate_endpoint(sub["endpoint"])
            # Re-check before sending in case the learner just completed it.
            with db_connect() as conn:
                still=conn.execute("""SELECT 1 FROM recallforge.web_quiz_alarms
                     WHERE alarm_id=%s AND phase IN ('choice','transcribe') AND subscription IS NOT NULL""",
                     (row["alarm_id"],)).fetchone()
            if not still:
                continue
            with NoRedirect() as transport:
                webpush(sub,data=json.dumps({"type":"quiz-alarm"}),vapid_private_key=key,
                    vapid_claims={"sub":origin},ttl=90,timeout=8,requests_session=transport)
        except WebPushException as exc:
            code=exc.response.status_code if exc.response is not None else None
            if code in (404,410):
                with db_connect() as conn:
                    conn.execute("UPDATE recallforge.web_quiz_alarms SET subscription=NULL,next_push_at=NULL WHERE alarm_id=%s",
                                 (row["alarm_id"],))
            else:
                log.warning("Push delivery failed, HTTP=%s",code)
        except Exception as exc:
            log.warning("Push delivery failed: %s",type(exc).__name__)

async def alarm_worker(db_connect,origin,stop):
    while not stop.is_set():
        try:
            await asyncio.to_thread(push_due,db_connect,origin)
        except Exception as exc:
            log.warning("Alarm worker unavailable: %s",type(exc).__name__)
        try:
            await asyncio.wait_for(stop.wait(),timeout=10)
        except TimeoutError:
            pass
