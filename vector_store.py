#!/usr/bin/env python3
"""RecallForge: PostgreSQL + pgvector.

Requires the previously delivered chunking.py and chunked_data.json.

    python vector_store.py check
    python vector_store.py init
    python vector_store.py ingest
    python vector_store.py stats
    python vector_store.py search "특허 침해 균등론" --subject 특허법 --top-k 5

The ingest command uses the original embedding comparison cache by default.
Set --embed-missing only if the cache is missing and you want a new paid
Upstage passage-embedding request. A search uses the Upstage query endpoint.
Database credentials and the Upstage key come from environment variables.
"""
from __future__ import annotations

from source_quality import eligible_sql

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

# Reuse exactly the preprocessing and cache key from chunking.py. This is
# critical: vectors must remain aligned with the same document order.
from chunking import (
    UPSTAGE_PASSAGE,
    UPSTAGE_QUERY,
    embedding_text,
    cache_key,
    vectorize,
    document_vectors,
)

ROOT = Path(__file__).resolve().parent
DIM = 1024
DEFAULT_COLLECTION = "study"
DEFAULT_CHUNKS = ROOT / "chunked_data.json"
DEFAULT_CACHE = ROOT / ".embedding_cache"
UPSTAGE_BASE_URL = "https://api.upstage.ai/v1"

CREATE_SCHEMA = "CREATE SCHEMA IF NOT EXISTS recallforge"
CREATE_COLLECTIONS = """
CREATE TABLE IF NOT EXISTS recallforge.collections (
    name           TEXT PRIMARY KEY,
    active_corpus  TEXT,
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""
CREATE_CHUNKS = """
CREATE TABLE IF NOT EXISTS recallforge.study_chunks (
    collection        TEXT NOT NULL REFERENCES recallforge.collections(name),
    corpus_id         TEXT NOT NULL,
    chunk_id          TEXT NOT NULL,
    source            TEXT NOT NULL,
    subject           TEXT NOT NULL,
    page              INTEGER NOT NULL CHECK (page > 0),
    pages             INTEGER[] NOT NULL,
    heading           TEXT NOT NULL DEFAULT '',
    content           TEXT NOT NULL CHECK (length(btrim(content)) > 0),
    needs_review      BOOLEAN NOT NULL,
    eligible_for_auto_quiz BOOLEAN NOT NULL,
    embedding_model   TEXT NOT NULL,
    embedding         vector(1024) NOT NULL,
    metadata          JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (collection, corpus_id, chunk_id),
    CHECK (embedding_model = 'solar-embedding-2-passage'),
    CHECK (NOT (needs_review AND eligible_for_auto_quiz))
)
"""
CREATE_SUBJECT_INDEX = """
CREATE INDEX IF NOT EXISTS study_chunks_subject_idx
ON recallforge.study_chunks (collection, corpus_id, subject)
"""
CREATE_HNSW_INDEX = """
CREATE INDEX IF NOT EXISTS study_chunks_embedding_hnsw_idx
ON recallforge.study_chunks USING hnsw (embedding vector_cosine_ops)
"""
UPSERT_CHUNK = """
INSERT INTO recallforge.study_chunks (
    collection, corpus_id, chunk_id, source, subject, page, pages,
    heading, content, needs_review, eligible_for_auto_quiz,
    embedding_model, embedding, metadata
) VALUES (
    %s, %s, %s, %s, %s, %s, %s,
    %s, %s, %s, %s,
    %s, %s, %s
)
ON CONFLICT (collection, corpus_id, chunk_id) DO UPDATE SET
    source=EXCLUDED.source, subject=EXCLUDED.subject,
    page=EXCLUDED.page, pages=EXCLUDED.pages, heading=EXCLUDED.heading,
    content=EXCLUDED.content, needs_review=EXCLUDED.needs_review,
    eligible_for_auto_quiz=EXCLUDED.eligible_for_auto_quiz,
    embedding_model=EXCLUDED.embedding_model,
    embedding=EXCLUDED.embedding, metadata=EXCLUDED.metadata,
    updated_at=now()
WHERE recallforge.study_chunks.private_owner IS NULL
"""


def load_env() -> None:
    from dotenv import load_dotenv
    # Explicit shell environment takes precedence over .env files.
    load_dotenv(ROOT / ".env.local", override=False)
    load_dotenv(ROOT / ".env", override=False)


def env_value(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value or "*" in value or value.lower() in {
        "your_key", "your_api_key", "replace_me", "your_database_url",
    }:
        raise RuntimeError(f"{name} 환경변수를 설정하세요.")
    return value


def read_chunks(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as f:
        chunks = json.load(f)
    if not isinstance(chunks, list) or not chunks:
        raise ValueError("chunked_data.json은 비어 있지 않은 배열이어야 합니다.")
    seen = set()
    for i, c in enumerate(chunks):
        if not isinstance(c, dict):
            raise ValueError(f"청크 {i}: 객체가 아닙니다.")
        for key in ("chunk_id", "source", "subject", "text"):
            if not isinstance(c.get(key), str) or not c[key].strip():
                raise ValueError(f"청크 {i}: {key} 누락 또는 잘못된 값")
        for key in ("needs_review", "eligible_for_auto_quiz"):
            if not isinstance(c.get(key), bool):
                raise ValueError(f"청크 {i}: {key}는 bool이어야 합니다.")
        if c["needs_review"] and c["eligible_for_auto_quiz"]:
            raise ValueError(f"청크 {i}: 검토 필요 청크가 자동출제 대상으로 지정됨")
        if c["chunk_id"] in seen:
            raise ValueError(f"청크 ID 중복: {c['chunk_id']}")
        seen.add(c["chunk_id"])
        if type(c.get("page")) is not int or c["page"] < 1:
            raise ValueError(f"청크 {i}: page가 유효하지 않습니다.")
        pages = c.get("pages")
        if (not isinstance(pages,list) or not pages or any(type(p) is not int or p < 1 for p in pages)
                or pages[0] != c["page"] or sorted(set(pages)) != pages):
            raise ValueError(f"청크 {i}: pages가 유효하지 않습니다.")
        if not isinstance(c.get("heading", ""), str):
            raise ValueError(f"청크 {i}: heading은 문자열이어야 합니다.")
        if "\x00" in c["text"]:
            raise ValueError(f"청크 {i}: DB에서 허용되지 않는 NUL 문자가 있음")
    # Do not sort: cached npz rows correspond exactly to this list's order.
    return chunks


def corpus_id(chunks: list[dict]) -> str:
    """Full snapshot fingerprint; also changes when source/review metadata changes."""
    payload = json.dumps(
        [UPSTAGE_PASSAGE, chunks], ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def cache_path(chunks: list[dict], cache_dir: Path) -> Path:
    texts = [embedding_text(c) for c in chunks]
    return cache_dir / f"upstage_{cache_key(texts, UPSTAGE_PASSAGE)}.npz"


def read_vectors(chunks: list[dict], cache_dir: Path):
    import numpy as np
    path = cache_path(chunks, cache_dir)
    if not path.is_file():
        raise FileNotFoundError(
            f"현재 청크와 일치하는 Upstage 벡터 파일 없음: {path.name}. "
            "프로젝트의 .embedding_cache를 확인하세요."
        )
    try:
        with np.load(path, allow_pickle=False) as stored:
            vectors = np.asarray(stored["vectors"], dtype=np.float32)
    except (OSError, ValueError, KeyError) as exc:
        raise ValueError(f"벡터 캐시 읽기 실패: {path.name}") from exc
    if vectors.shape != (len(chunks), DIM):
        raise ValueError(f"캐시 shape 불일치: {vectors.shape}; 예상 ({len(chunks)}, {DIM})")
    if not np.isfinite(vectors).all():
        raise ValueError("캐시에 NaN 또는 무한대 벡터가 있습니다.")
    if not np.allclose(np.linalg.norm(vectors, axis=1), 1.0, atol=1e-4):
        raise ValueError("캐시가 정규화된 벡터가 아닙니다.")
    return vectors


def upstage_client():
    # OpenAI-compatible SDK is only the HTTP client: the API call is to Upstage,
    # not OpenAI. OPENAI_API_KEY is not used anywhere in this file.
    from openai import OpenAI
    return OpenAI(
        api_key=env_value("UPSTAGE_API_KEY"),
        base_url=UPSTAGE_BASE_URL,
        timeout=60.0,
        max_retries=2,
    )


def load_or_embed(chunks: list[dict], cache_dir: Path, embed_missing: bool):
    try:
        vectors = read_vectors(chunks,cache_dir)
        print(f"기존 Upstage 캐시 재사용: {len(vectors)}개 (문서 임베딩 API 호출 없음)")
        return vectors
    except FileNotFoundError:
        if not embed_missing:
            raise
    # An existing but invalid cache is intentionally not overwritten silently.
    print("캐시가 없어 Upstage 문서 임베딩을 새로 요청합니다. API 비용이 발생할 수 있습니다.", flush=True)
    client = upstage_client()
    try:
        document_vectors(client, [embedding_text(c) for c in chunks], UPSTAGE_PASSAGE,
                         DIM, "upstage", 16, cache_dir, False)
    finally:
        client.close()
    return read_vectors(chunks,cache_dir)


def db_connect():
    import psycopg
    from psycopg.rows import dict_row
    return psycopg.connect(env_value("DATABASE_URL"), row_factory=dict_row, connect_timeout=10)


def init_db(conn, *, hnsw: bool = False) -> None:
    from pgvector.psycopg import register_vector
    # A managed DB may already have the extension installed by its administrator.
    ext = conn.execute("SELECT EXISTS(SELECT 1 FROM pg_extension WHERE extname='vector') AS installed").fetchone()
    if not ext["installed"]:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
    register_vector(conn)
    for statement in (CREATE_SCHEMA, CREATE_COLLECTIONS, CREATE_CHUNKS, CREATE_SUBJECT_INDEX):
        conn.execute(statement)
    conn.execute("ALTER TABLE recallforge.study_chunks ADD COLUMN IF NOT EXISTS private_owner TEXT")
    conn.execute("ALTER TABLE recallforge.study_chunks ALTER COLUMN embedding DROP NOT NULL")
    conn.execute("""DO $$ BEGIN
      IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='recallforge.study_chunks'::regclass AND conname='study_chunks_embedding_required') THEN
        ALTER TABLE recallforge.study_chunks ADD CONSTRAINT study_chunks_embedding_required
          CHECK (embedding IS NOT NULL OR (metadata->>'source_type' IS NOT DISTINCT FROM 'photo' AND NOT eligible_for_auto_quiz));
      END IF;
    END $$""")
    conn.execute("CREATE INDEX IF NOT EXISTS study_chunks_owner_idx ON recallforge.study_chunks(collection,corpus_id,private_owner)")
    if hnsw:
        conn.execute(CREATE_HNSW_INDEX)


def active_corpus(conn, collection: str) -> str:
    r = conn.execute("SELECT active_corpus FROM recallforge.collections WHERE name=%s",
                     (collection,)).fetchone()
    if not r or not r["active_corpus"]:
        raise RuntimeError(f"컬렉션 '{collection}'에 데이터가 없습니다. 먼저 ingest를 실행하세요.")
    return r["active_corpus"]


def chunk_parameters(collection: str, corpus: str, chunks: list[dict], vectors):
    from pgvector import Vector
    from psycopg.types.json import Jsonb
    if vectors.shape != (len(chunks), DIM):
        raise ValueError("청크/벡터 수 또는 차원 불일치")
    stored_keys = {"chunk_id", "source", "subject", "page", "pages", "heading",
                   "text", "needs_review", "eligible_for_auto_quiz"}
    for chunk, vector in zip(chunks, vectors):
        metadata = {k:v for k,v in chunk.items() if k not in stored_keys}
        yield (
            collection, corpus, chunk["chunk_id"], chunk["source"], chunk["subject"],
            chunk["page"], chunk["pages"], chunk.get("heading", ""), chunk["text"],
            chunk["needs_review"], chunk["eligible_for_auto_quiz"],
            UPSTAGE_PASSAGE, Vector(vector), Jsonb(metadata),
        )


def ingest(conn, collection: str, chunks: list[dict], vectors) -> str:
    """Atomic upsert + active version switch; prior snapshots are retained."""
    corpus = corpus_id(chunks)
    conn.execute(
        "INSERT INTO recallforge.collections(name) VALUES (%s) ON CONFLICT (name) DO NOTHING",
        (collection,),
    )
    # Serialize imports to the same collection.
    conn.execute("SELECT name FROM recallforge.collections WHERE name=%s FOR UPDATE",
                 (collection,)).fetchone()
    with conn.cursor() as cur:
        cur.executemany(UPSERT_CHUNK, chunk_parameters(collection,corpus,chunks,vectors))
    count = conn.execute(
        "SELECT count(*) AS n FROM recallforge.study_chunks WHERE collection=%s AND corpus_id=%s AND private_owner IS NULL AND metadata->>'source_type' IS DISTINCT FROM 'photo'",
        (collection,corpus),
    ).fetchone()["n"]
    if count != len(chunks):
        raise RuntimeError(f"저장 검증 실패: 예상 {len(chunks)}, 실제 {count}")
    # Mark the dataset as active only after every row has been validated.
    conn.execute(
        "UPDATE recallforge.collections SET active_corpus=%s, updated_at=now() WHERE name=%s",
        (corpus,collection),
    )
    return corpus


def stats(conn, collection: str) -> dict:
    corpus = active_corpus(conn,collection)
    subjects = conn.execute(f"""
        SELECT subject, count(*) AS chunks,
               count(*) FILTER (WHERE needs_review) AS needs_review,
               count(*) FILTER (WHERE eligible_for_auto_quiz) AS auto_quiz_candidates,
               count(*) FILTER (WHERE needs_review AND {eligible_sql()}) AS curated_chunks
        FROM recallforge.study_chunks
        WHERE collection=%s AND corpus_id=%s AND private_owner IS NULL AND metadata->>'source_type' IS DISTINCT FROM 'photo'
        GROUP BY subject ORDER BY subject
    """, (collection,corpus)).fetchall()
    total = sum(row["chunks"] for row in subjects)
    return {
        "collection":collection, "active_corpus":corpus,
        "embedding_model":UPSTAGE_PASSAGE, "dimensions":DIM,
        "total_chunks":total,
        "needs_review":sum(row["needs_review"] for row in subjects),
        "auto_quiz_candidates":sum(row["auto_quiz_candidates"] for row in subjects),
        "curated_chunks":sum(row["curated_chunks"] for row in subjects),
        "subjects":subjects,
    }


def embed_query(question: str):
    if not question.strip():
        raise ValueError("검색 질문을 입력하세요.")
    client = upstage_client()
    try:
        matrix, _ = vectorize(client,[question.strip()],UPSTAGE_QUERY,1,DIM,
                              provider="upstage",print_progress=False)
        return matrix[0]
    finally:
        client.close()


def search_chunks(conn, collection: str, query_vector, *, subject: str | None = None,
                  top_k: int = 5, eligible_only: bool = False,
                  approximate: bool = False, private_owner: str | None = None,
                  private_document_id: str | None = None) -> list[dict]:
    """Search only the active corpus. Returns full source text and provenance."""
    import numpy as np
    from pgvector import Vector
    if not 1 <= top_k <= 100:
        raise ValueError("top_k는 1~100 사이여야 합니다.")
    arr = np.asarray(query_vector,dtype=np.float32)
    if arr.shape != (DIM,) or not np.isfinite(arr).all() or np.linalg.norm(arr) == 0:
        raise ValueError(f"쿼리 벡터는 유효한 {DIM}차원 벡터여야 합니다.")
    vector = Vector(arr)
    corpus = active_corpus(conn,collection)
    if not approximate:
        # 408 vectors is small. Exact search gives a reliable baseline and
        # avoids HNSW post-filtering misses; transaction-local planner settings.
        conn.execute("SET LOCAL enable_indexscan=off")
        conn.execute("SET LOCAL enable_bitmapscan=off")
    conditions = ["collection=%s","corpus_id=%s","embedding_model=%s","embedding IS NOT NULL"]
    params: list[Any] = [vector,collection,corpus,UPSTAGE_PASSAGE]
    if private_owner is None:
        if private_document_id is not None:
            raise ValueError("개인 자료 검색에는 소유자가 필요합니다.")
        conditions.append("private_owner IS NULL")
    else:
        conditions.append("private_owner=%s")
        params.append(private_owner)
        if private_document_id is not None:
            conditions.append("metadata->>'private_document_id'=%s")
            params.append(private_document_id)
    if subject:
        conditions.append("subject=%s")
        params.append(subject)
    if eligible_only:
        conditions.append(eligible_sql())
    params.extend([vector,top_k])
    sql = """
        SELECT chunk_id, source, subject, page, pages, heading, content AS text,
               needs_review, eligible_for_auto_quiz, metadata, private_owner,
               1 - (embedding <=> %s) AS similarity
        FROM recallforge.study_chunks
        WHERE """ + " AND ".join(conditions) + """
        ORDER BY embedding <=> %s
        LIMIT %s
    """
    # Conditions are fixed SQL clauses; all user-supplied values are bound parameters.
    return conn.execute(sql,params).fetchall()


def check(chunks_path: Path, cache_dir: Path) -> dict:
    chunks = read_chunks(chunks_path)
    path = cache_path(chunks,cache_dir)
    result = {
        "total_chunks": len(chunks), "embedding_model":UPSTAGE_PASSAGE,
        "dimensions":DIM, "expected_cache":str(path),
        "benchmark_corpus_sha256":cache_key([embedding_text(c) for c in chunks],"corpus"),
        "snapshot_id":corpus_id(chunks),
        "needs_review":sum(c["needs_review"] for c in chunks),
        "auto_quiz_candidates":sum(c["eligible_for_auto_quiz"] for c in chunks),
    }
    if path.exists():
        result["cache_shape"] = list(read_vectors(chunks,cache_dir).shape)
        result["cache_valid"] = True
    else:
        result["cache_valid"] = False
        result["note"] = "기존 비교 실험을 실행한 로컬 프로젝트의 .embedding_cache가 필요합니다."
    return result


def emit(value: Any) -> None:
    print(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--collection",default=DEFAULT_COLLECTION,
                        help="논리 자료집 이름 (기본: study; 사용자 인증은 별도 구현 필요)")
    parser.add_argument("--input",type=Path,default=DEFAULT_CHUNKS)
    parser.add_argument("--cache-dir",type=Path,default=DEFAULT_CACHE)
    subs = parser.add_subparsers(dest="command",required=True)
    subs.add_parser("check",help="DB나 API 없이 입력/캐시 검증")
    init_parser = subs.add_parser("init",help="pgvector 확장, 스키마, 테이블 생성")
    init_parser.add_argument("--hnsw",action="store_true",help="선택적 근사 검색 인덱스 생성")
    ingest_parser = subs.add_parser("ingest",help="기존 캐시 벡터를 PostgreSQL에 저장")
    ingest_parser.add_argument("--embed-missing",action="store_true",
                               help="캐시가 없을 때만 새 문서 임베딩 API 호출")
    subs.add_parser("stats",help="현재 활성 자료집의 과목별 저장 수 확인")
    search_parser = subs.add_parser("search",help="Upstage 질문 임베딩 + pgvector 코사인 검색")
    search_parser.add_argument("query")
    search_parser.add_argument("--subject",help="과목으로 검색 범위를 제한")
    search_parser.add_argument("--top-k",type=int,default=5)
    search_parser.add_argument("--eligible-only",action="store_true",help="자동출제 후보 청크만 검색")
    search_parser.add_argument("--approximate",action="store_true",
                               help="HNSW 등 인덱스 사용 허용; 기본은 정확 검색")
    search_parser.add_argument("--full-text",action="store_true",help="미리보기 대신 전체 근거 출력")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}",args.collection):
        parser.error("--collection은 영문, 숫자, _, - 1~64자로 지정하세요.")
    if args.command=="search" and not 1 <= args.top_k <= 100:
        parser.error("--top-k는 1~100 사이여야 합니다.")

    try:
        if args.command=="check":
            emit(check(args.input,args.cache_dir))
            return 0
        load_env()
        if args.command=="init":
            with db_connect() as conn:
                init_db(conn,hnsw=args.hnsw)
            print("PostgreSQL + pgvector 초기화 완료")
            return 0

        if args.command=="ingest":
            chunks = read_chunks(args.input)
            # Validate connection and schema before requesting any missing vectors.
            with db_connect() as conn:
                init_db(conn)
            vectors = load_or_embed(chunks,args.cache_dir,args.embed_missing)
            with db_connect() as conn:
                init_db(conn)
                corpus = ingest(conn,args.collection,chunks,vectors)
            # The with block committed all writes. Read back using a new connection.
            with db_connect() as conn:
                summary = stats(conn,args.collection)
            if summary["active_corpus"] != corpus or summary["total_chunks"] != len(chunks):
                raise RuntimeError("저장 후 활성 자료집의 검증 실패 (다른 import와 경쟁했는지 확인).")
            emit(summary)
            return 0

        if args.command=="stats":
            with db_connect() as conn:
                emit(stats(conn,args.collection))
            return 0

        if args.command=="search":
            from pgvector.psycopg import register_vector
            # Fail early on an empty/uninitialized DB before paying for a query.
            with db_connect() as conn:
                active_corpus(conn,args.collection)
                if args.subject:
                    found=conn.execute("""
                        SELECT EXISTS(
                            SELECT 1 FROM recallforge.study_chunks c
                            JOIN recallforge.collections co
                              ON co.name=c.collection AND co.active_corpus=c.corpus_id
                            WHERE c.collection=%s AND c.subject=%s AND c.private_owner IS NULL
                        ) AS ok
                    """,(args.collection,args.subject)).fetchone()
                    if not found["ok"]:
                        raise ValueError(f"현재 자료집에 해당 과목이 없습니다: {args.subject}")
            query_vector=embed_query(args.query)
            with db_connect() as conn:
                register_vector(conn)
                rows=search_chunks(conn,args.collection,query_vector,subject=args.subject,
                                   top_k=args.top_k,eligible_only=args.eligible_only,
                                   approximate=args.approximate)
            if not args.full_text:
                rows=[{**row,"text":row["text"][:300]+("…" if len(row["text"])>300 else "")}
                      for row in rows]
            emit({"query":args.query,"subject":args.subject,"collection":args.collection,
                  "search_mode":"approximate_allowed" if args.approximate else "exact",
                  "results":rows})
            return 0
        return 1
    except ImportError as exc:
        print("의존성 누락: python -m pip install 'psycopg[binary]' pgvector numpy python-dotenv openai",
              file=sys.stderr)
        return 1
    except (ValueError, RuntimeError, FileNotFoundError) as exc:
        print(f"오류: {exc}",file=sys.stderr)
        return 1
    except Exception as exc:
        # Database connection errors may contain sensitive connection details.
        # Avoid dumping a URL or API credential in tool/terminal logs.
        state=getattr(exc,"sqlstate",None)
        status=getattr(exc,"status_code",None)
        hints={
            "42501":"DB 관리자에게 vector 확장/스키마 생성 권한을 확인하세요.",
            "58P01":"PostgreSQL 서버에 pgvector 확장이 설치되어 있는지 확인하세요.",
            "0A000":"PostgreSQL 또는 pgvector 버전의 기능 지원 여부를 확인하세요.",
            "42P01":"테이블이 없습니다. 먼저 init 또는 ingest를 실행하세요.",
            "28P01":"DB 사용자/비밀번호를 확인하세요.",
            "3D000":"DATABASE_URL의 DB 이름이 존재하는지 확인하세요.",
        }
        print(f"DB/API 오류: {type(exc).__name__}; SQLSTATE={state}; HTTP={status}",file=sys.stderr)
        if state in hints:
            print(hints[state],file=sys.stderr)
        elif status in (401,403):
            print("UPSTAGE_API_KEY의 접근 권한을 확인하세요.",file=sys.stderr)
        else:
            print("DATABASE_URL, PostgreSQL 실행 상태, 네트워크, Upstage API 상태를 확인하세요.",file=sys.stderr)
        return 1


if __name__=="__main__":
    raise SystemExit(main())

