#!/usr/bin/env python3
"""RecallForge: deterministic document chunking and embedding retrieval benchmark.

Offline:
    python chunking.py
Compare (API calls may incur charges):
    python chunking.py --compare
The two providers receive identical document/query text. No API keys are saved.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import statistics
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Character targets are deliberately smaller for formula-heavy subjects.
TARGETS = {
    "민법": 1000, "특허법": 800, "상표법": 800, "디자인보호법": 800,
    "물리": 600, "화학": 700, "생물": 700, "지구과학": 700,
}
DEFAULT_TARGET = 800
DEFAULT_OVERLAP = 100
OPENAI_MODEL = "text-embedding-3-large"
UPSTAGE_PASSAGE = "solar-embedding-2-passage"
UPSTAGE_QUERY = "solar-embedding-2-query"
LAW_SUBJECTS = {"민법", "특허법", "상표법", "디자인보호법"}

ROOT = Path(__file__).resolve().parent
DEFAULT_INPUT = ROOT / "cleaned_data.json"
DEFAULT_OUTPUT = ROOT / "chunked_data.json"
DEFAULT_EVAL = ROOT / "retrieval_eval.json"
DEFAULT_REPORT = ROOT / "embedding_comparison.json"

# Explicit top-level markers (not every numbered table row is a new topic).
MAJOR = re.compile(r"^(?:Chapter\s*\d+|제\s*\d+\s*절|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+\.|출제\s*예상\s*주제\s*\d*\s*:|▸)", re.I)
NUMBER_DOT = re.compile(r"^\d{1,2}\.\s*[^\d\s]")
NUMBER_PAREN = re.compile(r"^\d{1,2}\)\s*[^\d\s]")
OX_MARK = re.compile(r"(?m)^[ \t]*(?:□□|\[공통사례\])")
OX_ANSWER = re.compile(r"\(\s*[○×OXＯＸ]\s*\)")
SENTENCE = re.compile(r"(?:[.!?。！？][ \t\n]+|다\.[ \t\n]*)")
WS = re.compile(r"\s+")


@dataclass(frozen=True)
class PageSpan:
    row: dict
    start: int
    end: int


def read_json(path: Path) -> Any:
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write("\n")
    tmp.replace(path)


def validate_pages(rows: Any) -> list[dict]:
    if not isinstance(rows, list) or not rows:
        raise ValueError("입력은 비어 있지 않은 JSON 배열이어야 합니다.")
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or not all(k in row for k in ("source", "subject", "page", "text")):
            raise ValueError("입력에 source, subject, page, text 필드가 필요합니다.")
        if not isinstance(row["page"], int) or row["page"] <= 0:
            raise ValueError("page는 양의 정수여야 합니다.")
        if not all(isinstance(row[k], str) and row[k].strip() for k in ("source", "subject", "text")):
            raise ValueError("source, subject, text는 비어 있지 않은 문자열이어야 합니다.")
        key = row["source"], row["subject"], row["page"]
        if key in seen:
            raise ValueError(f"중복 페이지: {key}")
        seen.add(key)
        if any(0xE000 <= ord(c) <= 0xF8FF or c == "�" for c in row["text"]):
            raise ValueError(f"깨진 문자가 남은 페이지: {key}")
    # Stable source/subject grouping and page order regardless of input order.
    return sorted(rows, key=lambda r: (r["source"], r["subject"], r["page"]))


def join_pages(rows: list[dict]) -> tuple[str, list[PageSpan]]:
    parts, spans, offset = [], [], 0
    for row in rows:
        if parts:
            parts.append("\n\n")
            offset += 2
        t = row["text"]
        spans.append(PageSpan(row, offset, offset + len(t)))
        parts.append(t)
        offset += len(t)
    return "".join(parts), spans


def consecutive_runs(rows: list[dict]) -> list[list[dict]]:
    groups: list[list[dict]] = []
    for row in rows:
        if (groups and row["source"] == groups[-1][-1]["source"]
                and row["subject"] == groups[-1][-1]["subject"]
                and row["page"] == groups[-1][-1]["page"] + 1):
            groups[-1].append(row)
        else:
            groups.append([row])
    return groups


def is_heading(line: str, subject: str) -> bool:
    s = line.strip()
    if not s or len(s) > 140:
        return False
    if MAJOR.match(s):
        return True
    # Heading styles differ between sections of the original PDF.
    if subject == "물리":
        return bool(NUMBER_DOT.match(s) or NUMBER_PAREN.match(s))
    if subject in {"화학", "생물", "지구과학"}:
        return bool(NUMBER_DOT.match(s))
    if subject in LAW_SUBJECTS - {"민법"}:
        # Avoid splitting comparison tables at numbered list rows.
        return bool(NUMBER_DOT.match(s) and len(s) <= 60 and "  " not in s)
    return False


def trim_range(text: str, a: int, b: int) -> tuple[int, int]:
    while a < b and text[a].isspace():
        a += 1
    while b > a and text[b - 1].isspace():
        b -= 1
    return a, b


def sections(text: str, subject: str) -> list[tuple[int, int, str]]:
    """Segment at recognizable concept headings. O/X cases are a special unit."""
    if subject == "민법":
        # Multiple consecutive O/X statements may share a single explanation.
        # Close a case only after seeing the answer label; attach common scenarios.
        starts = list(OX_MARK.finditer(text))
        cuts = [0]
        for m in starts:
            if OX_ANSWER.search(text[cuts[-1]:m.start()]):
                cuts.append(m.start())
        cuts.append(len(text))
        return [(a,b,"판례 OX") for a,b in zip(cuts,cuts[1:]) if text[a:b].strip()]
    cuts = [(0, "")]
    for m in re.finditer(r"(?m)^.*$", text):
        line = m.group().strip()
        if is_heading(line, subject):
            if m.start() == 0:
                cuts[0] = (0, line)
            else:
                cuts.append((m.start(), line))
    raw = [(a, cuts[i+1][0] if i+1 < len(cuts) else len(text), h)
           for i,(a,h) in enumerate(cuts)
           if text[a:(cuts[i+1][0] if i+1<len(cuts) else len(text))].strip()]
    # Attach bare section/chapter titles to the first concrete topic instead
    # of indexing a meaningless standalone header. Do not merge chemistry
    # topic titles with arbitrary neighbors (the body may be an unparsed image).
    pending = None
    merged = []
    for a,b,h in raw:
        body=text[a:b].strip()
        header_only = body == h and bool(h) and len(h) <= 80 and (
            (subject=="물리" and NUMBER_DOT.match(h))
            or (subject=="생물" and NUMBER_DOT.match(h))
            or (subject=="지구과학" and MAJOR.match(h))
        )
        intro = not h and len(body)<80 and "시험장자료" in compact(body)
        if header_only or intro:
            if pending is None:
                pending=a
            continue
        merged.append((pending if pending is not None else a,b,h))
        pending=None
    if pending is not None:
        merged.append((pending,len(text),""))
    return merged


def safe_cut(text: str, start: int, limit: int, end: int) -> tuple[int, str]:
    """Prefer a paragraph/sentence/line boundary; never silently drop text."""
    if end <= limit:
        return end, "section_end"
    floor = start + max(1, int((limit - start) * 0.55))
    # For a math-bearing line prefer keeping its entire original line if possible.
    # A line break is safer than cutting LaTeX at an arbitrary character.
    candidates = [
        ("paragraph", [m.end() for m in re.finditer(r"\n\s*\n", text[start:limit])]),
        ("sentence", [m.end() for m in SENTENCE.finditer(text[start:limit])]),
        ("line", [m.end() for m in re.finditer(r"\n", text[start:limit])]),
        ("space", [m.end() for m in re.finditer(r"[ \t]+", text[start:limit])]),
    ]
    for kind, offsets in candidates:
        choices = [start + x for x in offsets if start + x >= floor]
        # Don't cut inside a LaTeX brace-delimited expression when splitting a line.
        for cut in reversed(choices):
            line_start = text.rfind("\n", start, cut) + 1
            piece = text[max(start, line_start):cut]
            if kind in {"sentence", "space"} and piece.count("{") != piece.count("}"):
                continue
            return cut, kind
    # A long single line/formula is left intact where possible rather than corrupted.
    next_line = text.find("\n", limit, end)
    if next_line != -1 and next_line - start <= 2000:
        return next_line + 1, "extended_line"
    # Rare pathological inputs still make progress; such chunks require manual review.
    return limit, "hard"


def overlap_start(text: str, start: int, cut: int, overlap: int) -> int:
    if overlap <= 0:
        return cut
    lo = max(start + 1, cut - overlap)
    # Whole prior lines/sentences only; no forced partial formula or word.
    possibilities = [m.end() + lo for m in re.finditer(r"\n|[.!?。！？][ \t]+", text[lo:cut])]
    # If boundary is the cut itself (e.g. ending newline), omit it.
    usable = [p for p in possibilities if lo <= p < cut and text[p:cut].strip()]
    return min(usable) if usable else cut


def divide_section(text: str, a: int, b: int, target: int, overlap: int, ox: bool):
    a, b = trim_range(text, a, b)
    if a >= b:
        return
    if ox:
        # A true/false proposition must stay with its explanation, even over target.
        # Current study.pdf cases are all short enough for these embedding APIs.
        yield a, b, "ox_complete", 0
        return
    start, prior_end = a, a
    while start < b:
        cut, kind = safe_cut(text, start, start + target, b)
        x, y = trim_range(text, start, cut)
        if x < y:
            yield x, y, kind, max(0, min(y, prior_end) - x)
        if cut >= b:
            break
        nxt = overlap_start(text, start, cut, overlap)
        # Guarantee forward progress. A tiny/very short final fragment is retained.
        prior_end = cut
        start = nxt if nxt > start else cut


def stable_id(source: str, subject: str, spans: list[dict], text: str) -> str:
    material = json.dumps([source, subject, spans, text], ensure_ascii=False, separators=(",", ":"))
    return "chunk_" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:20]


def build_chunks(rows: list[dict], override_size: int | None = None, overlap: int = DEFAULT_OVERLAP) -> list[dict]:
    result = []
    for run in consecutive_runs(rows):
        source, subject = run[0]["source"], run[0]["subject"]
        target = override_size or TARGETS.get(subject, DEFAULT_TARGET)
        # Non-civil-law subjects can also have paragraphs and tables continued
        # on consecutive pages. Joining only contiguous same-subject runs preserves them.
        text, spans = join_pages(run)
        for a, b, heading in sections(text, subject):
            ox = subject == "민법" and "□□" in text[a:b]
            for x, y, boundary, overlap_chars in divide_section(text, a, b, target, overlap, ox):
                chunk_text = text[x:y]
                touched = [s for s in spans if x < s.end and y > s.start]
                if not touched:
                    continue
                positions = [{"page": s.row["page"], "start_char": max(x,s.start)-s.start,
                              "end_char": min(y,s.end)-s.start} for s in touched]
                reasons = sorted({reason for s in touched for reason in s.row.get("review_reasons", [])})
                flags = any(s.row.get("needs_review", False) for s in touched)
                if boundary == "hard":
                    reasons.append("긴 행을 강제 분할함: 수식·표·문장 경계 확인 필요.")
                if ox and not OX_ANSWER.search(chunk_text):
                    flags = True
                    reasons.append("OX 정오 표시를 자동 확인하지 못함. 문제와 해설 연결을 원문 대조할 것.")
                if not ox and (chunk_text.strip()==heading.strip() or
                               ("시험장자료" in compact(chunk_text) and len(chunk_text)<80)):
                    flags=True
                    reasons.append("제목 외 본문이 추출되지 않았거나 매우 짧음. 독립 문제 생성 제외.")
                if len(chunk_text) > 2000:
                    flags = True
                    reasons.append("2,000자 초과 청크: 임베딩 모델 토큰 한도와 개념 경계를 확인할 것.")
                # Ensure byte-for-byte source coverage including line breaks within pages.
                pages = [s.row["page"] for s in touched]
                result.append({
                    "chunk_id": stable_id(source, subject, positions, chunk_text),
                    "source": source,
                    "subject": subject,
                    "page": pages[0],
                    "pages": pages,
                    "source_positions": positions,  # Python Unicode character offsets [start,end)
                    "heading": heading,
                    "text": chunk_text,
                    "char_count": len(chunk_text),
                    "target_chars": target,
                    "overlap_chars": overlap_chars,
                    "boundary": boundary,
                    "needs_review": bool(flags or boundary == "hard" or len(chunk_text) > 2000),
                    "review_reasons": reasons,
                    "eligible_for_auto_quiz": not (flags or boundary == "hard" or len(chunk_text) > 2000),
                })
    # Stable document order and links to neighboring chunks (only same source+subject).
    result.sort(key=lambda c: (c["source"], c["subject"], c["source_positions"][0]["page"],
                               c["source_positions"][0]["start_char"]))
    for i, c in enumerate(result):
        def neighbor(j: int) -> str | None:
            if 0 <= j < len(result):
                other = result[j]
                if (other["source"],other["subject"]) == (c["source"],c["subject"]):
                    return other["chunk_id"]
            return None
        c["prev_chunk_id"], c["next_chunk_id"] = neighbor(i-1), neighbor(i+1)
    return result


def verify_coverage(rows: list[dict], chunks: list[dict]) -> None:
    """Every non-whitespace input character must survive; all offsets must be valid."""
    by_page = {(r["source"], r["subject"], r["page"]): r["text"] for r in rows}
    covered = {key: bytearray(len(value)) for key, value in by_page.items()}
    ids = set()
    for c in chunks:
        if c["chunk_id"] in ids:
            raise ValueError("청크 ID 충돌")
        ids.add(c["chunk_id"])
        if not c["text"].strip():
            raise ValueError("빈 청크")
        parts = []
        for pos in c["source_positions"]:
            key = c["source"], c["subject"], pos["page"]
            a, b = pos["start_char"], pos["end_char"]
            if not 0 <= a < b <= len(by_page[key]):
                raise ValueError(f"잘못된 원문 위치: {key}, {a}, {b}")
            covered[key][a:b] = b"\1" * (b-a)
            parts.append(by_page[key][a:b])
        if "\n\n".join(parts) != c["text"]:
            raise ValueError(f"원문과 청크의 내용 불일치: {c['chunk_id']}")
    for key, t in by_page.items():
        if any(not covered[key][i] and not ch.isspace() for i,ch in enumerate(t)):
            raise ValueError(f"청킹 중 원문 문자 누락: {key}")


def chunk_stats(chunks: list[dict]) -> dict:
    groups = defaultdict(list)
    for c in chunks:
        groups[c["subject"]].append(c)
    def stats(seq):
        lengths = [c["char_count"] for c in seq]
        return {"count": len(seq), "min_chars": min(lengths), "max_chars": max(lengths),
                "mean_chars": round(statistics.mean(lengths), 1),
                "median_chars": round(statistics.median(lengths), 1),
                "needs_review": sum(c["needs_review"] for c in seq),
                "over_target": sum(c["char_count"] > c["target_chars"] for c in seq),
                "hard_splits": sum(c["boundary"] == "hard" for c in seq)}
    return {"overall": stats(chunks), "by_subject": {s: stats(seq) for s,seq in groups.items()}}


def compact(s: str) -> str:
    return WS.sub("", s).casefold()


def label_questions(raw_questions: Any, chunks: list[dict]) -> list[dict]:
    """Map human-curated source evidence to all chunks that actually contain it.

    Page alone is insufficient: it could mark an unrelated chunk as relevant.
    """
    if not isinstance(raw_questions, list) or not raw_questions:
        raise ValueError("검증 질문 파일에는 배열이 필요합니다.")
    output = []
    seen = set()
    for q in raw_questions:
        if not q.get("id") or q["id"] in seen or not q.get("query") or not q.get("subject") or not q.get("evidence"):
            raise ValueError(f"검증 질문 ID/필드 오류: {q.get('id')}")
        seen.add(q["id"])
        relevant = set()
        evidence_matches = []
        for ev in q["evidence"]:
            phrase = compact(ev["text"])
            if not phrase:
                raise ValueError(f"빈 근거: {q['id']}")
            matches = [c["chunk_id"] for c in chunks
                       if c["subject"] == q["subject"] and ev["page"] in c["pages"]
                       and (not ev.get("source") or c["source"] == ev["source"])
                       and phrase in compact(c["text"])]
            if not matches:
                raise ValueError(f"근거가 청크에서 확인되지 않음: {q['id']} (p.{ev['page']})")
            relevant.update(matches)
            evidence_matches.append({"page": ev["page"], "text": ev["text"], "chunk_ids": matches})
        output.append({**q, "relevant_chunk_ids": sorted(relevant), "evidence_matches": evidence_matches})
    return output


def embedding_text(chunk: dict) -> str:
    # Identical prefix for both providers. Do not prepend answers to queries.
    # Avoid duplicating full headings already at the start of the text.
    heading = chunk.get("heading", "")
    if heading and heading not in chunk["text"]:
        return f"과목: {chunk['subject']}\n주제: {heading}\n{chunk['text']}"
    return f"과목: {chunk['subject']}\n{chunk['text']}"


def vectorize(client, texts: list[str], model: str, batch_size: int, expected_dim: int,
              *, provider: str, print_progress: bool = True, progress=None):
    """Order by response index, validate dimension, normalize for cosine search."""
    import numpy as np
    vectors, timings, token_count = [], [], 0
    all_usage = True
    for start in range(0, len(texts), batch_size):
        batch = texts[start:start+batch_size]
        if not all(isinstance(t,str) and t.strip() for t in batch):
            raise ValueError("임베딩에 빈 문자열이 들어가면 안 됩니다.")
        kwargs = {"model": model, "input": batch}
        # Upstage official example accepts the OpenAI client's default format.
        if provider == "openai":
            kwargs["encoding_format"] = "float"
        begin = time.perf_counter()
        response = client.embeddings.create(**kwargs)
        timings.append(time.perf_counter() - begin)
        items = sorted(response.data, key=lambda item: item.index)
        if [x.index for x in items] != list(range(len(batch))):
            raise RuntimeError(f"{provider}: 응답 index 오류")
        matrix = np.asarray([x.embedding for x in items], dtype=np.float32)
        if matrix.shape != (len(batch), expected_dim) or not np.isfinite(matrix).all():
            raise RuntimeError(f"{provider}: 응답 벡터 크기/값 오류: {matrix.shape}")
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        if np.any(norms == 0):
            raise RuntimeError(f"{provider}: 영벡터 반환")
        vectors.append(matrix / norms)
        value = getattr(getattr(response, "usage", None), "prompt_tokens", None)
        if value is None:
            all_usage = False
        else:
            token_count += int(value)
        if progress is not None:
            progress(start+len(batch),len(texts))
        if print_progress:
            print(f"  [{provider}] {model}: {min(start+len(batch),len(texts))}/{len(texts)}", flush=True)
    return np.concatenate(vectors, axis=0), {
        "requests": len(timings), "seconds": round(sum(timings), 4),
        "median_request_ms": round(1000*statistics.median(timings), 2),
        "prompt_tokens": token_count if all_usage else None,
    }


def cache_key(texts: list[str], model: str) -> str:
    raw = json.dumps([model, texts], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def document_vectors(client, texts, model, dim, provider, batch_size, cache_dir, fresh):
    import numpy as np
    key = cache_key(texts, model)
    path = cache_dir / f"{provider}_{key}.npz"
    if not fresh and path.exists():
        try:
            with np.load(path, allow_pickle=False) as data:
                vec = data["vectors"]
            if (vec.shape == (len(texts),dim) and np.isfinite(vec).all()
                    and np.allclose(np.linalg.norm(vec,axis=1),1,atol=1e-4)):
                print(f"  [{provider}] 문서 임베딩 캐시 사용: {len(texts)}개", flush=True)
                return vec, {"cache_hit": True,"requests": 0,"seconds": 0.0,
                             "median_request_ms": None,"prompt_tokens": 0}
        except (ValueError, OSError, KeyError):
            print(f"  [{provider}] 캐시 재생성", flush=True)
    vec, info = vectorize(client,texts,model,batch_size,dim,provider=provider)
    cache_dir.mkdir(parents=True,exist_ok=True)
    tmp = path.with_suffix(".tmp.npz")
    np.savez_compressed(tmp,vectors=vec)
    tmp.replace(path)
    return vec, {**info,"cache_hit":False}


def score_metrics(records: list[dict], k: int) -> dict:
    total = len(records)
    if not total:
        return {}
    result = {"questions": total}
    for n in sorted({1, min(3,k), k}):
        result[f"hit@{n}"] = round(sum(1 for x in records if x["first_relevant_rank"] is not None
                                            and x["first_relevant_rank"] <= n)/total,4)
    result[f"mrr@{k}"] = round(sum(1/x["first_relevant_rank"] for x in records
                                     if x["first_relevant_rank"] is not None)/total,4)
    result[f"labeled_recall@{k}"] = round(statistics.mean(x["labeled_recall"] for x in records),4)
    return result


def retrieval_evaluation(chunks, questions, doc_vectors, query_vectors, k, subject_filter):
    import numpy as np
    results = []
    for q, vector in zip(questions, query_vectors):
        relevant = set(q["relevant_chunk_ids"])
        candidates = [i for i,c in enumerate(chunks) if not subject_filter or c["subject"] == q["subject"]]
        scores = doc_vectors[candidates] @ vector
        order = np.argsort(-scores, kind="stable")[:k]
        retrieved = []
        for local_index in order:
            c = chunks[candidates[int(local_index)]]
            retrieved.append({"chunk_id":c["chunk_id"],"subject":c["subject"],"pages":c["pages"],
                              "score":round(float(scores[local_index]),6),
                              "relevant":c["chunk_id"] in relevant,
                              "needs_review":c["needs_review"],"preview":c["text"][:160]})
        matched = [i+1 for i,item in enumerate(retrieved) if item["relevant"]]
        results.append({"id":q["id"],"subject":q["subject"],"query":q["query"],
                        "relevant_chunk_ids":q["relevant_chunk_ids"],
                        "first_relevant_rank":matched[0] if matched else None,
                        "labeled_recall":len(matched)/len(relevant),"retrieved":retrieved})
    groups = defaultdict(list)
    for r in results:
        groups[r["subject"]].append(r)
    return {"metrics":score_metrics(results,k),
            "by_subject":{s:score_metrics(v,k) for s,v in groups.items()},"queries":results}


def compare(chunks: list[dict], questions: list[dict], args) -> dict:
    # Imports are optional until the paid comparison is explicitly enabled.
    try:
        from openai import OpenAI
        from dotenv import load_dotenv
        import numpy  # noqa: F401
    except ImportError:
        raise RuntimeError("설치 필요: python -m pip install openai numpy python-dotenv") from None
    # Existing process env wins. Load project-local .env/.env.local without printing secrets.
    load_dotenv(ROOT / ".env.local", override=False)
    load_dotenv(ROOT / ".env", override=False)
    keys = {p:os.getenv(name,"").strip() for p,name in
            [("openai","OPENAI_API_KEY"),("upstage","UPSTAGE_API_KEY")]}
    missing = [name.upper()+"_API_KEY" for name,key in keys.items()
               if not key or "*" in key or key.lower() in {"your_key","your_api_key","replace_me"}]
    if missing:
        raise RuntimeError("환경변수 설정 필요: " + ", ".join(missing))
    specs = {
        "openai": ("https://api.openai.com/v1",OPENAI_MODEL,OPENAI_MODEL,3072),
        "upstage":("https://api.upstage.ai/v1",UPSTAGE_PASSAGE,UPSTAGE_QUERY,1024),
    }
    texts = [embedding_text(c) for c in chunks]
    queries = [q["query"] for q in questions]
    report = {"dataset":str(args.input.name),"chunks":len(chunks),"questions":len(questions),
              "k":args.top_k,"corpus_sha256":cache_key(texts,"corpus"),
              "evaluation_note":"수동 작성 근거 문자열을 포함하는 청크를 정답으로 간주한 소규모 벤치마크. 미라벨 관련 청크도 있을 수 있음. 정답 생성 정확도 자체는 평가하지 않음.",
              "review_note":"needs_review 청크도 동일하게 포함. 교재의 과학·법률 내용에 대한 외부 검증이 아님.",
              "providers":{}}
    for provider,(url,passage,query,dim) in specs.items():
        print(f"\n=== {provider.upper()} ===",flush=True)
        client=OpenAI(api_key=keys[provider],base_url=url,timeout=60.0,max_retries=2)
        try:
            dv, doc_info=document_vectors(client,texts,passage,dim,provider,args.batch_size,
                                          args.cache_dir,args.fresh)
            # Query one at a time for comparable online-style latency (no query cache).
            qv, query_info=vectorize(client,queries,query,1,dim,provider=provider,print_progress=False)
            report["providers"][provider]={
                "passage_model":passage,"query_model":query,"dimensions":dim,
                "document_embedding":doc_info,"query_embedding":query_info,
                "global":retrieval_evaluation(chunks,questions,dv,qv,args.top_k,False),
                "subject_filtered":retrieval_evaluation(chunks,questions,dv,qv,args.top_k,True)}
        finally:
            client.close()
    # A winner is not hard-coded by model reputation. Equal scores remain tied.
    metric=f"mrr@{args.top_k}"
    a=report["providers"]["openai"]["global"]["metrics"][metric]
    b=report["providers"]["upstage"]["global"]["metrics"][metric]
    report["higher_global_mrr"] = "tie" if a==b else ("openai" if a>b else "upstage")
    write_json(args.report,report)
    return report


def print_summary(report: dict) -> None:
    print("\n=== 비교 결과 (전체 과목 검색) ===")
    k=report["k"]
    print(f"{'provider':<10} {'Hit@1':>8} {'Hit@'+str(k):>8} {'MRR@'+str(k):>8} {'query ms':>12} {'doc tokens':>12}")
    for p,r in report["providers"].items():
        m=r["global"]["metrics"]
        print(f"{p:<10} {m['hit@1']:>8.4f} {m['hit@'+str(k)]:>8.4f} "
              f"{m['mrr@'+str(k)]:>8.4f} {str(r['query_embedding']['median_request_ms']):>12} "
              f"{str(r['document_embedding']['prompt_tokens']):>12}")
    print("전체 검색 MRR 기준:",report["higher_global_mrr"])
    print("주의: 검증 질문의 실제 관련 문서가 추가로 존재할 수 있으므로 결과를 직접 확인하세요.")


def main():
    parser=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--input",type=Path,default=DEFAULT_INPUT)
    parser.add_argument("--output",type=Path,default=DEFAULT_OUTPUT)
    parser.add_argument("--eval-file",type=Path,default=DEFAULT_EVAL)
    parser.add_argument("--report",type=Path,default=DEFAULT_REPORT)
    parser.add_argument("--cache-dir",type=Path,default=ROOT/".embedding_cache")
    parser.add_argument("--chunk-size",type=int,help="기본 과목별 글자 수 대신 모든 과목에 적용할 목표 (OX 예외)")
    parser.add_argument("--overlap",type=int,default=DEFAULT_OVERLAP)
    parser.add_argument("--top-k",type=int,default=5)
    parser.add_argument("--batch-size",type=int,default=16)
    parser.add_argument("--compare",action="store_true",help="청킹 후 두 임베딩 API 실제 호출 (비용 발생 가능)")
    parser.add_argument("--fresh",action="store_true",help="문서 벡터 캐시를 무시하고 다시 임베딩")
    args=parser.parse_args()
    if args.chunk_size is not None and not 200 <= args.chunk_size <= 1600:
        parser.error("--chunk-size는 200~1600 사이를 사용하세요.")
    if not 0 <= args.overlap < min(args.chunk_size or min(TARGETS.values()), 200):
        parser.error("--overlap은 0~199자 및 목표 청크 크기 미만이어야 합니다.")
    if not 1<=args.top_k<=50 or not 1<=args.batch_size<=64:
        parser.error("--top-k: 1~50, --batch-size: 1~64")
    try:
        rows=validate_pages(read_json(args.input))
        chunks=build_chunks(rows,args.chunk_size,args.overlap)
        verify_coverage(rows,chunks)
        write_json(args.output,chunks)
        print("원문 커버리지 검증 통과 (공백 제외 문자 누락 없음)")
        print(json.dumps(chunk_stats(chunks),ensure_ascii=False,indent=2))
        print(f"청크 파일: {args.output}")
        # Preflight the benchmark even offline, whenever labels are available.
        if args.eval_file.exists():
            questions=label_questions(read_json(args.eval_file),chunks)
            print(f"검증 질문 {len(questions)}개: 모든 근거가 청크와 매칭됨.")
        elif args.compare:
            raise RuntimeError(f"검증 질문 파일 필요: {args.eval_file}")
        else:
            questions=[]
        if args.compare:
            print("두 API에 학습 본문과 평가 질문을 전송합니다. API 비용이 발생할 수 있습니다.",flush=True)
            report=compare(chunks,questions,args)
            print_summary(report)
            print("비교 결과:",args.report)
        else:
            print("오프라인 청킹만 완료. 비교하려면 --compare 옵션을 사용하세요.")
        return 0
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"오류: {exc}",file=sys.stderr)
        return 1
    except Exception as exc:
        # SDK error messages may contain request information; disclose only safe metadata.
        print(f"API/실행 오류: {type(exc).__name__}, HTTP {getattr(exc,'status_code','unknown')}",file=sys.stderr)
        return 1

if __name__=="__main__":
    raise SystemExit(main())
