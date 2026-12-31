"""Scoped machine credentials and durable PDF import receipts (no raw PDFs)."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
from accounts import Account

TOKEN_RE = re.compile(r"rf_pdf_[A-Za-z0-9_-]{43}")
JOB_RE = re.compile(r"[a-f0-9]{32}")

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS recallforge.pdf_import_tokens (
        user_id TEXT PRIMARY KEY REFERENCES recallforge.web_accounts(user_id) ON DELETE CASCADE,
        digest TEXT UNIQUE NOT NULL, expires_at TIMESTAMPTZ NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS recallforge.pdf_import_jobs (
        job_id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES recallforge.web_accounts(user_id) ON DELETE CASCADE,
        request_hash TEXT NOT NULL, filename TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('running','ready','error')),
        result JSONB, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        UNIQUE(user_id, request_hash)
    )""",
)

def init_automation(conn):
    for sql in SCHEMA:
        conn.execute(sql)

def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()

def issue_token(conn, account):
    token = "rf_pdf_" + secrets.token_urlsafe(32)
    conn.execute("""INSERT INTO recallforge.pdf_import_tokens(user_id,digest,expires_at)
        VALUES (%s,%s,now()+interval '90 days')
        ON CONFLICT(user_id) DO UPDATE SET digest=excluded.digest,expires_at=excluded.expires_at""",
        (account.user_id,digest(token)))
    return token

def revoke_token(conn, account):
    conn.execute("DELETE FROM recallforge.pdf_import_tokens WHERE user_id=%s",(account.user_id,))

def machine_account(conn, authorization):
    if not authorization or not authorization.startswith("Bearer "):
        return None
    token=authorization[7:]
    if not TOKEN_RE.fullmatch(token):
        return None
    row=conn.execute("""SELECT a.username,a.user_id,a.encrypted_key IS NOT NULL AS key_saved
        FROM recallforge.pdf_import_tokens t JOIN recallforge.web_accounts a USING(user_id)
        WHERE t.digest=%s AND t.expires_at>now()""",(digest(token),)).fetchone()
    return Account(row["username"],row["user_id"],row["key_saved"]) if row else None

def import_hash(file_digest, mode, collection, corpus, subject, count):
    return digest(json.dumps([file_digest,mode,collection,corpus,subject,count],ensure_ascii=False))

def reserve_import(conn, owner, job_id, request_hash, filename):
    row=conn.execute("""INSERT INTO recallforge.pdf_import_jobs
        (job_id,user_id,request_hash,filename,state) VALUES (%s,%s,%s,%s,'running')
        ON CONFLICT(user_id,request_hash) DO NOTHING RETURNING job_id,state,filename,result""",
        (job_id,owner,request_hash,filename)).fetchone()
    if row:
        return row,True
    return conn.execute("""SELECT job_id,state,filename,result FROM recallforge.pdf_import_jobs
        WHERE user_id=%s AND request_hash=%s""",(owner,request_hash)).fetchone(),False

def finish_import(conn, owner, job_id, state, result):
    from psycopg.types.json import Jsonb
    conn.execute("""UPDATE recallforge.pdf_import_jobs SET state=%s,result=%s
        WHERE user_id=%s AND job_id=%s AND state='running'""",
        (state,Jsonb(result),owner,job_id))

def get_import(conn, owner, job_id):
    return conn.execute("""SELECT job_id,state,filename,result FROM recallforge.pdf_import_jobs
        WHERE user_id=%s AND job_id=%s""",(owner,job_id)).fetchone()

def recent_imports(conn, owner):
    return conn.execute("""SELECT job_id,state,filename,result FROM recallforge.pdf_import_jobs
        WHERE user_id=%s ORDER BY created_at DESC LIMIT 20""",(owner,)).fetchall()
