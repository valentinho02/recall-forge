"""Local-only RecallForge account and Upstage credential storage."""
from __future__ import annotations

import argparse
import getpass
import hashlib
import hmac
import os
import re
import secrets
import stat
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from question_generator import db_connect, load_env
from review_scheduler import verify_user

COOKIE = "recallforge_session"
SESSION_SECONDS = 7 * 24 * 3600
KEY_FILE = Path.home() / ".recallforge" / "master.key"

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS recallforge.web_accounts (
        username TEXT PRIMARY KEY,
        user_id TEXT UNIQUE NOT NULL REFERENCES recallforge.review_users(user_id),
        password_hash TEXT NOT NULL,
        encrypted_key TEXT,
        key_updated_at TIMESTAMPTZ,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE IF NOT EXISTS recallforge.web_sessions (
        token_hash TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES recallforge.web_accounts(user_id) ON DELETE CASCADE,
        expires_at TIMESTAMPTZ NOT NULL
    )""",
    """CREATE INDEX IF NOT EXISTS web_sessions_expiry ON recallforge.web_sessions(expires_at)""",
    """CREATE TABLE IF NOT EXISTS recallforge.web_practice_attempts (
        attempt_id UUID PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES recallforge.web_accounts(user_id) ON DELETE CASCADE,
        collection TEXT NOT NULL, mode TEXT NOT NULL, question_id TEXT NOT NULL,
        question_version TEXT NOT NULL, answer_hash TEXT NOT NULL, result JSONB NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
)


@dataclass(frozen=True)
class Account:
    username: str
    user_id: str
    key_saved: bool


def normalize_username(username: str) -> str:
    username = username.strip().lower()
    if not re.fullmatch(r"[a-z0-9_-]{3,32}", username):
        raise ValueError("아이디는 영문 소문자, 숫자, _, -로 3~32자 입력하세요.")
    return username


def validate_password(password: str) -> None:
    if not 10 <= len(password) <= 128:
        raise ValueError("비밀번호는 10~128자로 입력하세요.")


def _derive(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**15,
                          r=8, p=3, dklen=32, maxmem=64*1024*1024)


def hash_password(password: str) -> str:
    validate_password(password)
    salt = secrets.token_bytes(16)
    return "scrypt-v1$" + salt.hex() + "$" + _derive(password, salt).hex()


def verify_password(password: str, stored: str | None) -> bool:
    # Unknown users still run the same KDF; no account-specific early return.
    if not 1 <= len(password) <= 128:
        return False
    if stored is None:
        _derive(password, b"\0"*16)
        return False
    try:
        version, salt, expected = stored.split("$")
        salt_bytes, digest = bytes.fromhex(salt), bytes.fromhex(expected)
        if version != "scrypt-v1" or len(salt_bytes) != 16 or len(digest) != 32:
            return False
        return hmac.compare_digest(_derive(password, salt_bytes), digest)
    except (ValueError, TypeError):
        return False


def init_master_key() -> None:
    if os.getenv("RECALLFORGE_MASTER_KEY"):
        master_cipher()
        return
    KEY_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if KEY_FILE.is_symlink():
        raise RuntimeError("마스터 키 파일이 심볼릭 링크입니다.")
    try:
        fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        master_cipher()
        return
    with os.fdopen(fd, "wb") as f:
        f.write(Fernet.generate_key())
        f.flush()
        os.fsync(f.fileno())
    master_cipher()


def master_cipher() -> Fernet:
    env = os.getenv("RECALLFORGE_MASTER_KEY")
    try:
        if env:
            return Fernet(env.strip().encode())
        if KEY_FILE.is_symlink() or not KEY_FILE.is_file():
            raise RuntimeError("마스터 키가 없습니다. 기존 키를 복구하거나 accounts.py init을 실행하세요.")
        if stat.S_IMODE(KEY_FILE.stat().st_mode) & 0o077:
            raise RuntimeError("마스터 키 파일 권한을 600으로 설정하세요.")
        return Fernet(KEY_FILE.read_bytes().strip())
    except (OSError, ValueError) as exc:
        raise RuntimeError("마스터 키 설정을 확인하세요.") from None


def encrypt_key(user_id: str, key: str) -> str:
    key = key.strip()
    if not (10 <= len(key) <= 512) or any(c.isspace() or not 33 <= ord(c) <= 126 for c in key):
        raise ValueError("Upstage API 키 형식을 확인하세요.")
    return master_cipher().encrypt((user_id + "\0" + key).encode()).decode()


def decrypt_key(user_id: str, token: str) -> str:
    try:
        identity, key = master_cipher().decrypt(token.encode()).decode().split("\0", 1)
        if identity != user_id:
            raise ValueError
        return key
    except (InvalidToken, ValueError, UnicodeError, TypeError):
        raise RuntimeError("저장된 API 키를 복호화할 수 없습니다. 마스터 키를 확인하세요.") from None


def init_tables(conn) -> None:
    for sql in SCHEMA:
        conn.execute(sql)
    from pdf_automation import init_automation
    init_automation(conn)
    from study_preferences import init_preferences
    from study_alarm import init_alarms
    init_preferences(conn)
    init_alarms(conn)


def create_account(conn, username: str, password: str, *, legacy_user: str | None = None) -> Account:
    username = normalize_username(username)
    password_hash = hash_password(password)
    if legacy_user:
        # CLI-only migration; web signups cannot claim an existing learner ID.
        verify_user(legacy_user)
        if not conn.execute("SELECT user_id FROM recallforge.review_users WHERE user_id=%s",
                            (legacy_user,)).fetchone():
            raise ValueError("기존 학습 사용자를 찾을 수 없습니다.")
        user_id = legacy_user
    else:
        user_id = "web_" + uuid4().hex
        conn.execute("INSERT INTO recallforge.review_users(user_id) VALUES (%s)", (user_id,))
    conn.execute("""INSERT INTO recallforge.web_accounts(username,user_id,password_hash)
                    VALUES (%s,%s,%s)""", (username, user_id, password_hash))
    return Account(username, user_id, False)


def authenticate(conn, username: str, password: str) -> Account | None:
    try:
        username = normalize_username(username)
    except ValueError:
        username = ""
    row = conn.execute("""SELECT username,user_id,password_hash,encrypted_key IS NOT NULL AS key_saved
                          FROM recallforge.web_accounts WHERE username=%s""", (username,)).fetchone()
    if not verify_password(password, row["password_hash"] if row else None) or not row:
        return None
    return Account(row["username"], row["user_id"], row["key_saved"])


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(conn, account: Account, previous_token: str | None = None) -> str:
    revoke_session(conn, previous_token)
    conn.execute("DELETE FROM recallforge.web_sessions WHERE expires_at <= now()")
    token = secrets.token_urlsafe(32)
    conn.execute("""INSERT INTO recallforge.web_sessions(token_hash,user_id,expires_at)
                    VALUES (%s,%s,now() + (%s * interval '1 second'))""",
                 (token_hash(token), account.user_id, SESSION_SECONDS))
    return token


def revoke_session(conn, token: str | None) -> None:
    if token and len(token) <= 128:
        conn.execute("DELETE FROM recallforge.web_sessions WHERE token_hash=%s", (token_hash(token),))


def session_account(conn, token: str | None) -> Account | None:
    if not token or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        return None
    row = conn.execute("""SELECT a.username,a.user_id,a.encrypted_key IS NOT NULL AS key_saved
                         FROM recallforge.web_sessions s
                         JOIN recallforge.web_accounts a ON a.user_id=s.user_id
                         WHERE s.token_hash=%s AND s.expires_at>now()""",
                       (token_hash(token),)).fetchone()
    return Account(row["username"], row["user_id"], row["key_saved"]) if row else None


def save_api_key(conn, account: Account, key: str) -> None:
    conn.execute("""UPDATE recallforge.web_accounts SET encrypted_key=%s,key_updated_at=now()
                    WHERE user_id=%s""", (encrypt_key(account.user_id, key), account.user_id))


def delete_api_key(conn, account: Account) -> None:
    conn.execute("""UPDATE recallforge.web_accounts SET encrypted_key=NULL,key_updated_at=NULL
                    WHERE user_id=%s""", (account.user_id,))


def read_api_key(conn, account: Account) -> str | None:
    row = conn.execute("SELECT encrypted_key FROM recallforge.web_accounts WHERE user_id=%s",
                       (account.user_id,)).fetchone()
    return decrypt_key(account.user_id, row["encrypted_key"]) if row and row["encrypted_key"] else None


def user_upstage_client(key: str):
    # Explicit per-account key. Never set process-global environment variables or
    # silently use the developer's UPSTAGE_API_KEY as a fallback.
    from openai import OpenAI
    from vector_store import UPSTAGE_BASE_URL
    return OpenAI(api_key=key, base_url=UPSTAGE_BASE_URL, timeout=60.0, max_retries=0)


def store_practice_result(conn, attempt_id, user, collection, mode, question_id,
                          question_version, answer_hash, result):
    from psycopg.types.json import Jsonb
    conn.execute("""INSERT INTO recallforge.web_practice_attempts
        (attempt_id,user_id,collection,mode,question_id,question_version,answer_hash,result)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
        (attempt_id,user,collection,mode,question_id,question_version,answer_hash,Jsonb(result)))



def main():
    load_env()
    p = argparse.ArgumentParser(description="RecallForge 계정 초기화 / 기존 로컬 사용자 연결")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    a = sub.add_parser("adopt")
    a.add_argument("--legacy-user", required=True)
    a.add_argument("--username", required=True)
    c = sub.add_parser("create", help="관리자 전용 새 계정 생성")
    c.add_argument("--username", required=True)
    r = sub.add_parser("reset-password", help="관리자 전용 비밀번호 재설정 및 세션 무효화")
    r.add_argument("--username", required=True)
    args = p.parse_args()
    try:
        if args.command == "init":
            # Refuse to invent a new master key if encrypted keys already exist.
            with db_connect() as conn:
                init_tables(conn)
                any_keys = conn.execute("SELECT 1 FROM recallforge.web_accounts WHERE encrypted_key IS NOT NULL LIMIT 1").fetchone()
                if any_keys:
                    master_cipher()
                else:
                    init_master_key()
            print("계정 테이블과 마스터 키 준비 완료")
        else:
            password = getpass.getpass("새 로그인 비밀번호 (10자 이상): ")
            if password != getpass.getpass("비밀번호 확인: "):
                raise ValueError("비밀번호가 일치하지 않습니다.")
            with db_connect() as conn:
                if args.command == "reset-password":
                    username = normalize_username(args.username)
                    target = conn.execute("SELECT user_id FROM recallforge.web_accounts WHERE username=%s FOR UPDATE",
                                          (username,)).fetchone()
                    if not target:
                        raise ValueError("계정을 찾을 수 없습니다.")
                    conn.execute("UPDATE recallforge.web_accounts SET password_hash=%s WHERE username=%s",
                                 (hash_password(password),username))
                    conn.execute("DELETE FROM recallforge.web_sessions WHERE user_id=%s",(target["user_id"],))
                    print("비밀번호 변경 및 기존 세션 무효화 완료")
                else:
                    account = create_account(conn, args.username, password,
                                             legacy_user=getattr(args,"legacy_user",None))
                    print(f"계정 준비 완료: {account.username}")
    except ValueError as exc:
        p.exit(1, f"{exc}\n")
    except Exception:
        p.exit(1, "계정 작업 실패. DB 초기화, 중복 계정, 마스터 키 설정을 확인하세요.\n")


if __name__ == "__main__":
    main()
