"""Recurring, account-scoped quiz alarms using approved study questions."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import random
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from urllib.parse import urlsplit
from uuid import uuid4, UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from cryptography.hazmat.primitives import serialization
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from psycopg.types.json import Jsonb

from review_scheduler import read_cards
from vector_store import active_corpus

log = logging.getLogger("recallforge.alarm")
# Preserve any previous one-shot alarm; migrate once without deleting user data.
SCHEMA = """CREATE TABLE IF NOT EXISTS recallforge.web_quiz_alarms (
    user_id TEXT PRIMARY KEY REFERENCES recallforge.web_accounts(user_id) ON DELETE CASCADE,
    alarm_id UUID NOT NULL UNIQUE, due_at TIMESTAMPTZ NOT NULL,
    questions JSONB NOT NULL, cursor INTEGER NOT NULL DEFAULT 0,
    phase TEXT NOT NULL DEFAULT 'choice' CHECK(phase IN ('choice','transcribe','completed','cancelled')),
    subscription JSONB, next_push_at TIMESTAMPTZ, push_count INTEGER NOT NULL DEFAULT 0
)"""

SCHEDULE_SCHEMA = """CREATE TABLE IF NOT EXISTS recallforge.web_alarm_schedules (
    alarm_id UUID PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES recallforge.web_accounts(user_id) ON DELETE CASCADE,
    label TEXT NOT NULL, hour SMALLINT NOT NULL CHECK(hour BETWEEN 0 AND 23),
    minute SMALLINT NOT NULL CHECK(minute BETWEEN 0 AND 59),
    timezone_name TEXT NOT NULL, weekdays JSONB NOT NULL,
    subject TEXT NOT NULL, question_count INTEGER NOT NULL CHECK(question_count BETWEEN 1 AND 10),
    collection TEXT NOT NULL, mode TEXT NOT NULL,
    enabled BOOLEAN NOT NULL DEFAULT TRUE, due_at TIMESTAMPTZ,
    occurrence_id UUID, questions JSONB, cursor INTEGER NOT NULL DEFAULT 0,
    phase TEXT NOT NULL DEFAULT 'scheduled' CHECK(phase IN ('scheduled','choice','transcribe','completed','disabled')),
    subscription JSONB, next_push_at TIMESTAMPTZ, push_count INTEGER NOT NULL DEFAULT 0,
    last_notice TEXT, legacy BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
)"""
MAX_ALARMS = 20
SEOUL = "Asia/Seoul"

def init_alarms(conn):
    conn.execute(SCHEMA)
    conn.execute(SCHEDULE_SCHEMA)
    conn.execute("""CREATE INDEX IF NOT EXISTS alarm_schedule_owner
                 ON recallforge.web_alarm_schedules(user_id)""")
    conn.execute("""CREATE INDEX IF NOT EXISTS alarm_schedule_due
                 ON recallforge.web_alarm_schedules(due_at) WHERE enabled""")
    conn.execute("""ALTER TABLE recallforge.web_quiz_alarms
                 ADD COLUMN IF NOT EXISTS migrated_at TIMESTAMPTZ""")
    conn.execute("""INSERT INTO recallforge.web_alarm_schedules
       (alarm_id,user_id,label,hour,minute,timezone_name,weekdays,subject,question_count,
        collection,mode,enabled,due_at,occurrence_id,questions,cursor,phase,subscription,
        next_push_at,push_count,legacy)
       SELECT alarm_id,user_id,'기존 알람',
         EXTRACT(HOUR FROM due_at AT TIME ZONE 'Asia/Seoul')::smallint,
         EXTRACT(MINUTE FROM due_at AT TIME ZONE 'Asia/Seoul')::smallint,
         'Asia/Seoul','[]'::jsonb,'',jsonb_array_length(questions),
         'study','study',TRUE,due_at,alarm_id,questions,cursor,phase,
         subscription,next_push_at,push_count,TRUE
       FROM recallforge.web_quiz_alarms
       WHERE migrated_at IS NULL AND phase IN ('choice','transcribe')
       ON CONFLICT(alarm_id) DO NOTHING""")
    conn.execute("UPDATE recallforge.web_quiz_alarms SET migrated_at=now() WHERE migrated_at IS NULL")

P256_ORDER = 0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551
PUSH_INTERVAL = timedelta(minutes=2)
# A forgotten alarm must not generate notifications forever. The challenge still
# stays pending until solved or explicitly cancelled.
PUSH_MAX_AGE = timedelta(hours=24)
PUSH_HOSTS = {"fcm.googleapis.com","updates.push.services.mozilla.com","web.push.apple.com",
              "push.services.mozilla.com","android.googleapis.com"}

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
    model_config=ConfigDict(extra="forbid",str_strip_whitespace=True)
    label: str=Field(default="기상 알람",max_length=60)
    hour: int=Field(ge=0,le=23,strict=True)
    minute: int=Field(ge=0,le=59,strict=True)
    timezone_name: str=Field(default=SEOUL,min_length=1,max_length=80)
    weekdays: list[int]=Field(default_factory=list,max_length=7)
    subject: str=Field(default="",max_length=100)
    question_count: int=Field(default=1,ge=1,le=10,strict=True)
    subscription: Subscription | None=None

    @field_validator("timezone_name")
    @classmethod
    def zone(cls,value):
        try:
            ZoneInfo(value)
        except (ValueError,ZoneInfoNotFoundError):
            raise ValueError("지원하지 않는 시간대입니다.") from None
        return value

    @field_validator("weekdays",mode="before")
    @classmethod
    def days(cls,value):
        if not isinstance(value,list) or any(type(v) is not int or not 0<=v<=6 for v in value):
            raise ValueError("반복 요일을 확인하세요.")
        if len(value)!=len(set(value)):
            raise ValueError("중복 요일입니다.")
        return sorted(value)

class AlarmToggle(BaseModel):
    model_config=ConfigDict(extra="forbid")
    enabled: bool=Field(strict=True)

class AlarmAnswer(BaseModel):
    model_config=ConfigDict(extra="forbid")
    alarm_id: UUID
    occurrence_id: UUID
    index: int=Field(ge=0,le=9,strict=True)
    choice: int | None=Field(default=None,ge=0,le=3,strict=True)
    transcription: str | None=Field(default=None,max_length=300)
    @model_validator(mode="after")
    def one_answer(self):
        if (self.choice is None)==(self.transcription is None):
            raise ValueError("한 가지 답안만 제출하세요.")
        return self

def next_alarm_time(now,hour,minute,timezone_name,weekdays):
    """Select the next wall-clock occurrence, not a fixed UTC +24h interval.
    No weekdays means one shot (today or tomorrow). A spring-forward missing time
    fires at the corresponding forward-shifted local time; fall-back fires once.
    """
    zone=ZoneInfo(timezone_name)
    local=now.astimezone(zone)
    for offset in range(8):
        day=local.date()+timedelta(days=offset)
        if weekdays and day.weekday() not in weekdays:
            continue
        candidate=datetime(day.year,day.month,day.day,hour,minute,tzinfo=zone,fold=0).astimezone(timezone.utc)
        if candidate>now:
            return candidate
    raise ValueError("다음 알람 시간을 계산할 수 없습니다.")

def normalized(value):
    return "".join(c for c in unicodedata.normalize("NFKC",value).casefold()
                   if c.isalnum())

def usable_rows(rows):
    result=[]
    for row in rows:
        if row.get("question_type","cloze") not in {"cloze","short_answer"}:
            continue
        # Keep the morning challenge quick: skip long text and multi-blank questions.
        prompt=str(row.get("question_text") or "").strip()
        answer=" ".join(str(row.get("answer") or "").split())
        if not prompt or not answer or len(prompt)>300 or len(answer)>100:
            continue
        if prompt.count("____")>1 or not normalized(answer):
            continue
        if normalized(answer) in normalized(prompt):
            continue # do not show a question with its own answer in the prompt
        result.append((row,prompt,answer))
    return result

def distinguishable(a,b):
    x,y=normalized(a),normalized(b)
    return bool(x and y and x!=y and x not in y and y not in x
                and SequenceMatcher(None,x,y).ratio()<0.72)

def build_quiz(rows,subject,count,rng=None):
    """Use exact validated reference answers; no invented study facts or LLM cost.
    Easy, familiar and short cards first. Distractors are distinct bank answers;
    prefer same-subject options, but allow obviously different subjects to keep
    the alarm simple. Two or three choices are allowed in a small bank.
    """
    rng=rng or random.SystemRandom()
    pool=usable_rows(rows)
    candidates=[item for item in pool if (not subject or item[0]["subject"]==subject)
                and item[0].get("difficulty") in {"easy","medium"}]
    rng.shuffle(candidates)
    candidates.sort(key=lambda x:(x[0].get("difficulty")!="easy",
        x[0].get("last_verdict")!="correct", len(x[2])>40 or len(x[1])>180))
    questions=[];used=set()
    for row,prompt,answer in candidates:
        key=normalized(answer)
        if key in used:
            continue
        options=[answer]
        distractors=list(pool)
        rng.shuffle(distractors)
        distractors.sort(key=lambda x:x[0]["subject"]!=row["subject"])
        for other,_,wrong in distractors:
            if other["question_id"]==row["question_id"] or normalized(wrong) in normalized(prompt):
                continue
            if not all(distinguishable(wrong,option) for option in options):
                continue
            # Avoid alternatives explicitly supported by the same evidence span.
            if normalized(wrong) in normalized(str(row.get("evidence") or "")):
                continue
            options.append(wrong)
            if len(options)==4:
                break
        if len(options)<2:
            continue
        rng.shuffle(options)
        q=AlarmQuestion(prompt=prompt,options=options,answer_index=options.index(answer))
        questions.append({**q.model_dump(),"subject":row["subject"],"question_id":row["question_id"]})
        used.add(key)
        if len(questions)==count:
            break
    return questions

def quiz_for(conn,user,collection,mode,subject,count):
    try:
        corpus=active_corpus(conn,collection)
    except RuntimeError as exc:
        raise ValueError(str(exc)) from exc
    rows=read_cards(conn,collection,corpus,user,mode)
    return build_quiz(rows,subject,count)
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
    active=bool(row["enabled"] and phase in {"choice","transcribe"} and row["due_at"]<=now)
    result={"alarm_id":str(row["alarm_id"]),"label":row["label"],"hour":row["hour"],
        "minute":row["minute"],"timezone_name":row["timezone_name"],"weekdays":row["weekdays"],
        "subject":row["subject"],"question_count":row["question_count"],"enabled":row["enabled"],
        "due_at":row["due_at"].isoformat() if row["due_at"] else None,
        "phase":phase,"active":active,"index":row["cursor"],
        "total":len(row["questions"] or []) if active else row["question_count"],
        "push_enabled":bool(row["subscription"]),"last_notice":row["last_notice"],"legacy":row["legacy"]}
    if active:
        result["occurrence_id"]=str(row["occurrence_id"])
        q=row["questions"][row["cursor"]]
        result["question"]={"prompt":q["prompt"],"options":q["options"],"subject":q.get("subject","")}
        if phase=="transcribe":
            result["correct_text"]=q["options"][q["answer_index"]]
    return result

def finish_occurrence(conn,row,now,notice,*,disable=False):
    """A repeat remains enabled after solving/skipping; choose the next FUTURE day.
    Each occurrence receives its own UUID, so delayed answer retries cannot
    advance another morning's challenge.
    """
    repeat=bool(row["weekdays"]) and not disable
    due=next_alarm_time(now,row["hour"],row["minute"],row["timezone_name"],row["weekdays"]) if repeat else None
    return conn.execute("""UPDATE recallforge.web_alarm_schedules SET
         enabled=%s,due_at=%s,phase=%s,occurrence_id=NULL,questions=NULL,cursor=0,
         next_push_at=NULL,push_count=0,last_notice=%s
         WHERE alarm_id=%s RETURNING *""",
        (repeat,due,"scheduled" if repeat else "completed",notice,row["alarm_id"])).fetchone()

def activate_due(conn,now,user=None):
    args=[now]
    scope=""
    if user is not None:
        scope=" AND user_id=%s";args.append(user)
    due=conn.execute("""SELECT * FROM recallforge.web_alarm_schedules
       WHERE enabled AND phase='scheduled' AND due_at<=%s"""+scope+
       " ORDER BY due_at,alarm_id LIMIT 20 FOR UPDATE SKIP LOCKED",args).fetchall()
    for row in due:
        # Refresh from current accessible cards on EACH occurrence, not a frozen
        # manually authored list. If a learner later discards material, do not
        # ring with an impossible task.
        try:
            questions=quiz_for(conn,row["user_id"],row["collection"],row["mode"],row["subject"],row["question_count"])
        except ValueError:
            questions=[]
        if not questions:
            finish_occurrence(conn,row,now,"출제 가능한 쉬운 문제가 없어 이번 알람을 건너뛰었습니다.")
            continue
        conn.execute("""UPDATE recallforge.web_alarm_schedules SET phase='choice',
          occurrence_id=%s,questions=%s,cursor=0,push_count=0,
          next_push_at=CASE WHEN subscription IS NOT NULL THEN %s ELSE NULL END,
          last_notice=NULL WHERE alarm_id=%s""",(uuid4(),Jsonb(questions),now,row["alarm_id"]))

def make_router(*,require_account,db_connect,service_errors,settings):
    router=APIRouter()
    def fetch(conn,account,aid,lock=False):
        row=conn.execute("SELECT * FROM recallforge.web_alarm_schedules WHERE user_id=%s AND alarm_id=%s"+
            (" FOR UPDATE" if lock else ""), (account.user_id,aid)).fetchone()
        if not row:
            raise HTTPException(404,"알람을 찾을 수 없습니다.")
        return row
    def lock_owner(conn,account):
        conn.execute("SELECT user_id FROM recallforge.web_accounts WHERE user_id=%s FOR UPDATE",(account.user_id,)).fetchone()
    def ensure_bank(conn,account,collection,mode,body):
        try:
            quiz=quiz_for(conn,account.user_id,collection,mode,body.subject,body.question_count)
        except ValueError:
            quiz=[]
        if len(quiz)<body.question_count:
            raise HTTPException(422,"선택한 범위에 객관식으로 출제할 쉬운 문제가 부족합니다. 문제 수를 줄이거나 전체 과목을 선택하세요.")
    def check_push(body):
        if body.subscription and (os.getenv("RECALLFORGE_ENV")!="production" or not vapid_key()):
            raise HTTPException(503,"서버 푸시 설정을 확인하세요.")
    @router.get("/api/alarm")
    def get_alarms(account=Depends(require_account)):
        with service_errors(),db_connect() as conn:
            now=utcnow()
            activate_due(conn,now,account.user_id)
            rows=conn.execute("""SELECT * FROM recallforge.web_alarm_schedules
              WHERE user_id=%s ORDER BY enabled DESC,hour,minute,created_at""",(account.user_id,)).fetchall()
            return {"alarms":[public_alarm(row,now) for row in rows],
                    "push_key":public_vapid() if os.getenv("RECALLFORGE_ENV")=="production" else None}

    @router.post("/api/alarm")
    def create_alarm(body: AlarmCreate,account=Depends(require_account)):
        check_push(body)
        mode,collection=settings()
        with service_errors(),db_connect() as conn:
            lock_owner(conn,account)
            total=conn.execute("SELECT count(*) AS n FROM recallforge.web_alarm_schedules WHERE user_id=%s",(account.user_id,)).fetchone()["n"]
            if total>=MAX_ALARMS:
                raise HTTPException(409,"알람은 최대 20개까지 등록할 수 있습니다.")
            ensure_bank(conn,account,collection,mode,body)
            due=next_alarm_time(utcnow(),body.hour,body.minute,body.timezone_name,body.weekdays)
            sub=body.subscription.model_dump() if body.subscription else None
            row=conn.execute("""INSERT INTO recallforge.web_alarm_schedules
              (alarm_id,user_id,label,hour,minute,timezone_name,weekdays,subject,question_count,
               collection,mode,enabled,due_at,subscription)
              VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,TRUE,%s,%s) RETURNING *""",
              (uuid4(),account.user_id,body.label or "기상 알람",body.hour,body.minute,body.timezone_name,
               Jsonb(body.weekdays),body.subject,body.question_count,collection,mode,due,Jsonb(sub) if sub else None)).fetchone()
            return {"alarm":public_alarm(row)}

    @router.put("/api/alarm/{aid}")
    def edit_alarm(aid:UUID,body:AlarmCreate,account=Depends(require_account)):
        check_push(body)
        mode,collection=settings()
        with service_errors(),db_connect() as conn:
            row=fetch(conn,account,aid,True)
            if public_alarm(row)["active"]:
                raise HTTPException(409,"울리는 알람을 먼저 완료하거나 중단하세요.")
            ensure_bank(conn,account,collection,mode,body)
            due=next_alarm_time(utcnow(),body.hour,body.minute,body.timezone_name,body.weekdays) if row["enabled"] else None
            sub=(body.subscription.model_dump() if body.subscription else None) if "subscription" in body.model_fields_set else row["subscription"]
            row=conn.execute("""UPDATE recallforge.web_alarm_schedules SET label=%s,hour=%s,minute=%s,
                timezone_name=%s,weekdays=%s,subject=%s,question_count=%s,collection=%s,mode=%s,
                due_at=%s,subscription=%s,phase=%s,questions=NULL,occurrence_id=NULL,cursor=0,
                next_push_at=NULL,push_count=0,last_notice=NULL,legacy=FALSE WHERE alarm_id=%s RETURNING *""",
                (body.label or "기상 알람",body.hour,body.minute,body.timezone_name,Jsonb(body.weekdays),body.subject,
                 body.question_count,collection,mode,due,Jsonb(sub) if sub else None,"scheduled" if row["enabled"] else "disabled",aid)).fetchone()
            return {"alarm":public_alarm(row)}

    @router.patch("/api/alarm/{aid}")
    def toggle_alarm(aid:UUID,body:AlarmToggle,account=Depends(require_account)):
        with service_errors(),db_connect() as conn:
            row=fetch(conn,account,aid,True)
            if row["enabled"]==body.enabled:
                return {"alarm":public_alarm(row)}
            if body.enabled:
                # Legacy schedules can be edited to use the bank before reactivation.
                if row["legacy"]:
                    raise HTTPException(422,"기존 알람의 출제 범위를 편집한 뒤 다시 켜세요.")
                try:
                    quiz=quiz_for(conn,account.user_id,row["collection"],row["mode"],row["subject"],row["question_count"])
                except ValueError:
                    quiz=[]
                if len(quiz)<row["question_count"]:
                    raise HTTPException(422,"출제 가능한 쉬운 문제가 부족합니다.")
            due=next_alarm_time(utcnow(),row["hour"],row["minute"],row["timezone_name"],row["weekdays"]) if body.enabled else None
            row=conn.execute("""UPDATE recallforge.web_alarm_schedules SET enabled=%s,due_at=%s,phase=%s,
                occurrence_id=NULL,questions=NULL,cursor=0,next_push_at=NULL,push_count=0,last_notice=NULL
                WHERE alarm_id=%s RETURNING *""",(body.enabled,due,"scheduled" if body.enabled else "disabled",aid)).fetchone()
            return {"alarm":public_alarm(row)}

    @router.post("/api/alarm/answer")
    def answer_alarm(body: AlarmAnswer,account=Depends(require_account)):
        with service_errors(),db_connect() as conn:
            row=fetch(conn,account,body.alarm_id,True)
            if row["occurrence_id"]!=body.occurrence_id or row["cursor"]!=body.index:
                return {"alarm":public_alarm(row),"completed":False} # stale retries cannot advance another alarm
            if not public_alarm(row)["active"]:
                raise HTTPException(409,"현재 울리는 알람이 아닙니다.")
            # A duplicate choice arriving after a wrong choice must not advance
            # the required dictation. Return the authoritative current phase.
            if row["phase"]=="transcribe" and body.choice is not None:
                return {"alarm":public_alarm(row),"completed":False}
            try:
                cursor,phase=advance_alarm(row["questions"],row["cursor"],row["phase"],body.choice,body.transcription)
            except ValueError as exc:
                raise HTTPException(422,str(exc)) from None
            complete=phase=="completed"
            if complete:
                row=finish_occurrence(conn,row,utcnow(),"문제를 모두 완료했습니다.")
            else:
                row=conn.execute("UPDATE recallforge.web_alarm_schedules SET cursor=%s,phase=%s WHERE alarm_id=%s RETURNING *",
                    (cursor,phase,body.alarm_id)).fetchone()
            return {"alarm":public_alarm(row),"completed":complete}

    @router.post("/api/alarm/{aid}/skip")
    def skip_alarm(aid:UUID,account=Depends(require_account)):
        with service_errors(),db_connect() as conn:
            row=fetch(conn,account,aid,True)
            if not public_alarm(row)["active"]:
                raise HTTPException(409,"현재 울리는 알람이 아닙니다.")
            return {"alarm":public_alarm(finish_occurrence(conn,row,utcnow(),"이번 알람을 비상 중단했습니다."))}

    @router.delete("/api/alarm/{aid}")
    def delete_alarm(aid:UUID,account=Depends(require_account)):
        with service_errors(),db_connect() as conn:
            fetch(conn,account,aid,True)
            conn.execute("DELETE FROM recallforge.web_alarm_schedules WHERE user_id=%s AND alarm_id=%s",(account.user_id,aid))
            return {"deleted":True}
    return router

def push_due(db_connect,origin):
    # Claim due schedules, then claim individual deliveries using the occurrence ID.
    now=utcnow()
    with db_connect() as conn:
        activate_due(conn,now)
        rows=conn.execute("""WITH ready AS (
           SELECT alarm_id FROM recallforge.web_alarm_schedules
           WHERE enabled AND phase IN ('choice','transcribe') AND due_at<=%s
             AND next_push_at<=%s AND due_at>=%s AND subscription IS NOT NULL
           ORDER BY next_push_at LIMIT 12 FOR UPDATE SKIP LOCKED)
           UPDATE recallforge.web_alarm_schedules a SET next_push_at=%s,push_count=push_count+1
           FROM ready WHERE a.alarm_id=ready.alarm_id
           RETURNING a.alarm_id,a.occurrence_id,a.subscription""",
           (now,now,now-PUSH_MAX_AGE,now+PUSH_INTERVAL)).fetchall()
    key=vapid_key()
    if not key or not origin:
        return
    from pywebpush import webpush, WebPushException
    import requests
    class NoRedirect(requests.Session):
        def post(self,url,**kw):
            return super().post(url,allow_redirects=False,**kw)
    for row in rows:
        try:
            sub=row["subscription"]
            validate_endpoint(sub["endpoint"])
            with db_connect() as conn:
                still=conn.execute("""SELECT 1 FROM recallforge.web_alarm_schedules
                   WHERE alarm_id=%s AND occurrence_id=%s AND enabled AND phase IN ('choice','transcribe')
                   AND subscription IS NOT NULL""",(row["alarm_id"],row["occurrence_id"])).fetchone()
            if not still:
                continue
            with NoRedirect() as transport:
                webpush(sub,data=json.dumps({"type":"quiz-alarm"}),vapid_private_key=key,
                    vapid_claims={"sub":origin},ttl=90,timeout=8,requests_session=transport)
        except WebPushException as exc:
            code=exc.response.status_code if exc.response is not None else None
            if code in (404,410):
                with db_connect() as conn:
                    conn.execute("""UPDATE recallforge.web_alarm_schedules SET subscription=NULL,next_push_at=NULL
                        WHERE alarm_id=%s AND occurrence_id=%s""",(row["alarm_id"],row["occurrence_id"]))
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
