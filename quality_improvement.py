#!/usr/bin/env python3
"""Offline audit and atomic, API-free application of a reviewed source pack.

The pack stores only hashes and offsets, not the study PDF or its text.
No embedding, prompt, grading calls or existing review-history changes.
"""
from __future__ import annotations
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys

from source_quality import KEY, sha, curated_ranges
from question_generator import (candidate_ranges, valid_candidate, insert_params,
                                INSERT_QUESTION, init_questions, compact)
from answer_evaluator import preflight
from question_refiner import SELECT_QUESTION
from vector_store import active_corpus, corpus_id, db_connect, load_env, read_chunks

PACK = Path(__file__).with_name("quality_pack_v2.json")
MODEL = "manual-source-review-v1"
FIELDS = ("chunk_id", "subject", "source", "page", "pages", "heading",
          "text", "needs_review", "eligible_for_auto_quiz")

def local_rows(chunks):
    return [{**{k: c[k] for k in FIELDS if k in c}, "content": c["text"],
             "metadata": {k:v for k,v in c.items() if k not in FIELDS}} for c in chunks]

def reviewed_display(text, breaks):
    """Apply reviewed whitespace positions; never change any nonspace character."""
    if breaks is None:
        return text
    chars = compact(text)
    if (not isinstance(breaks,list) or any(type(x) is not int or not 0<x<len(chars) for x in breaks)
            or sorted(set(breaks)) != breaks):
        raise ValueError("검수 띄어쓰기 위치 오류")
    spaces = set(breaks)
    return "".join((" " if i in spaces else "")+ch for i,ch in enumerate(chars))

def plan(rows, corpus, collection, pack):
    if pack.get("schema_version") != "recallforge-quality-v1" or pack.get("corpus_id") != corpus:
        raise ValueError("검수 팩의 자료 버전과 활성 자료가 다릅니다. 변경하지 않습니다.")
    by_id = {c["chunk_id"]: dict(c) for c in rows}
    overlays = {}
    groups = defaultdict(list)
    for item in pack["items"]:
        c = by_id.get(item["chunk_id"])
        if not c or c["subject"] != item["subject"] or sha(c["content"]) != item["content_sha256"]:
            raise ValueError(f"원문 불일치: {item['chunk_id']}")
        a,b,x,y = (item[k] for k in ("start","end","answer_start","answer_end"))
        if not all(type(z) is int for z in (a,b,x,y)) or not 0<=a<=x<y<=b<=len(c["content"]):
            raise ValueError("검수 범위 오류")
        if sha(c["content"][a:b]) != item["span_sha256"]:
            raise ValueError("검수 원문 해시 불일치")
        groups[c["chunk_id"]].append(item)
    for cid,items in groups.items():
        c = by_id[cid]
        if c["needs_review"]:
            unique = {(i["start"],i["end"],i["span_sha256"]) for i in items}
            overlay = {"content_sha256": sha(c["content"]),
                       "ranges": [{"start":a,"end":b,"sha256":h} for a,b,h in sorted(unique)]}
            existing = (c.get("metadata") or {}).get(KEY)
            if existing is not None and existing != overlay:
                # Only a cumulative, exact superset may upgrade the previous pack.
                # Invalid or foreign metadata is never replaced.
                old_ranges = curated_ranges(c)
                current = {(r["start"],r["end"],r["sha256"]) for r in overlay["ranges"]}
                canonical = {"content_sha256":sha(c["content"]), "ranges":[
                    {"start":a,"end":b,"sha256":sha(c["content"][a:b])}
                    for a,b in old_ranges]}
                if (not old_ranges or existing != canonical
                        or not {(r["start"],r["end"],r["sha256"]) for r in canonical["ranges"]} <= current):
                    raise ValueError("다른 검수 정보가 이미 있습니다. 덮어쓰지 않습니다.")
            c["metadata"] = {**(c.get("metadata") or {}), KEY: overlay}
            overlays[cid] = overlay
    cards = []
    for cid,items in groups.items():
        c = by_id[cid]
        for i in items:
            q = valid_candidate(c, candidate_ranges(c),
                {"evidence": reviewed_display(c["content"][i["start"]:i["end"]], i.get("space_before")),
                 "answer": c["content"][i["answer_start"]:i["answer_end"]],
                 "concept": i["concept"], "difficulty": i["difficulty"], "extra_evidence": ""},
                collection, corpus, MODEL)
            q["prompt_version"] = "reviewed-source-pack-v1"
            if q["evidence_start"] != i["start"] or q["evidence_end"] != i["end"]:
                raise ValueError("근거 위치 불일치")
            if preflight({**c,**q}):
                raise ValueError("채점 사전 검증 실패")
            cards.append(q)
    if len({q["fingerprint"] for q in cards}) != len(cards):
        raise ValueError("검수 팩 내부 중복 문항")
    return list(by_id.values()), overlays, cards

def summary(before, after, overlays, cards):
    groups = defaultdict(Counter)
    for a,b in zip(before,after):
        g = groups[a["subject"]]
        g["chunks"] += 1
        g["original_candidates"] += bool(a["eligible_for_auto_quiz"] and not a["needs_review"])
        g["previous_usable"] += bool(candidate_ranges(a))
        g["usable_after"] += bool(candidate_ranges(b))
        g["reviewed_partial_chunks"] += a["chunk_id"] in overlays
        g["still_flagged"] += bool(a["needs_review"])
        g["flagged_without_curated_span"] += bool(a["needs_review"] and not curated_ranges(b))
        g["unflagged_but_excluded"] += bool(not a["needs_review"] and not candidate_ranges(b))
    for q in cards:
        groups[q["subject"]]["reviewed_drafts"] += 1
    return {"subjects": dict(sorted(groups.items())), "planned_drafts":len(cards),
            "reviewed_partial_chunks":len(overlays), "api_calls":0}

def db_rows(conn, collection, corpus, lock=False):
    return conn.execute("""
        SELECT chunk_id,subject,source,page,pages,heading,content,metadata,
               needs_review,eligible_for_auto_quiz
        FROM recallforge.study_chunks WHERE collection=%s AND corpus_id=%s AND private_owner IS NULL AND metadata->>'source_type' IS DISTINCT FROM 'photo'
        ORDER BY chunk_id
    """ + (" FOR UPDATE" if lock else ""), (collection,corpus)).fetchall()

# Match all substantive stored fields, not merely the fingerprint. A refined,
# rejected, personal, or independently generated card must never be approved here.
APPROVAL_FIELDS = (
    "question_id","fingerprint","collection","corpus_id","chunk_id","subject",
    "question_text","answer","concept","difficulty","explanation","evidence",
    "evidence_start","evidence_end","evidence_pages","generation_model","prompt_version",
)

def approval_state(stored, planned):
    if not stored:
        return "not_applied"
    if stored.get("question_scope","shared") != "shared":
        return "different_or_personal"
    if any(stored.get(k) != planned.get(k) for k in APPROVAL_FIELDS):
        return "different_or_personal"
    if stored["review_status"] == "rejected":
        return "rejected"
    if preflight(stored):
        return "source_preflight_failed"
    return "ready" if stored["review_status"] == "draft" else "already_approved"

def pending_sources(after):
    result = []
    for c in after:
        if c["needs_review"] and not curated_ranges(c):
            reasons = (c.get("metadata") or {}).get("review_reasons") or ["source_review_required"]
        elif not c["needs_review"] and not candidate_ranges(c):
            reasons = ["no_safe_question_range"]
        else:
            continue
        result.append({"chunk_id":c["chunk_id"],"subject":c["subject"],"pages":c["pages"],
                       "reasons":reasons})
    return result

def run(args):
    pack = json.loads(args.pack.read_text(encoding="utf-8"))
    if args.command == "audit":
        chunks = read_chunks(args.input)
        before = local_rows(chunks)
        after,overlays,cards = plan(before,corpus_id(chunks),args.collection,pack)
        report = summary(before,after,overlays,cards)
        report["corpus_id"] = corpus_id(chunks)
        report["status"] = "offline_preview"
    else:
        apply = args.command == "apply"
        approve = args.command == "approve"
        mutate = apply or approve
        if mutate and not getattr(args,"execute",False):
            raise ValueError("변경하려면 apply 또는 approve --execute를 명시하세요. 먼저 preview를 실행하세요.")
        load_env()
        with db_connect() as conn:
            from psycopg.types.json import Jsonb
            corpus = active_corpus(conn,args.collection)
            if mutate:
                locked = conn.execute("SELECT active_corpus FROM recallforge.collections WHERE name=%s FOR SHARE",
                                      (args.collection,)).fetchone()
                if not locked or locked["active_corpus"] != corpus:
                    raise RuntimeError("활성 자료 변경: 중단")
            before = db_rows(conn,args.collection,corpus,lock=mutate)
            after,overlays,cards = plan(before,corpus,args.collection,pack)
            report = summary(before,after,overlays,cards)
            report["corpus_id"] = corpus
            # Report unsafe existing cards but never change the status or history.
            old = conn.execute(SELECT_QUESTION + " WHERE q.collection=%s AND q.corpus_id=%s AND c.private_owner IS NULL AND q.question_type='cloze'"
                               + (" ORDER BY q.question_id FOR UPDATE OF q" if approve else ""),
                               (args.collection,corpus)).fetchall()
            projected = {c["chunk_id"]:c for c in after}
            invalid = [{"question_id":r["question_id"],"subject":r["subject"],"reason":reason}
                       for r in old if r["review_status"] != "rejected"
                       and (reason := preflight({**r,"metadata":projected[r["chunk_id"]]["metadata"]}))]
            report["existing_preflight_failures_after_apply"] = dict(Counter(r["reason"] for r in invalid))
            report["excluded_existing_questions"] = invalid
            fingerprints = {r["fingerprint"] for r in old if r["review_status"] != "rejected"}
            report["already_present_non_rejected"] = sum(q["fingerprint"] in fingerprints for q in cards)
            by_id = {r["question_id"]:r for r in old}
            states = [(q,approval_state(by_id.get(q["question_id"]),q)) for q in cards
                      if not getattr(args,"subject",None) or q["subject"]==args.subject]
            if not states and getattr(args,"subject",None):
                raise ValueError("해당 과목의 검수 문항이 없습니다.")
            report["approval_states"] = dict(Counter(state for _,state in states))
            if apply:
                init_questions(conn)
                for cid,overlay in overlays.items():
                    conn.execute("""UPDATE recallforge.study_chunks
                    SET metadata=metadata || %s
                    WHERE collection=%s AND corpus_id=%s AND chunk_id=%s""",
                        (Jsonb({KEY:overlay}),args.collection,corpus,cid))
                saved = sum(conn.execute(INSERT_QUESTION,insert_params(q)).fetchone() is not None
                            for q in cards)
                report.update(status="applied",saved_drafts=saved,skipped_existing=len(cards)-saved)
            elif approve:
                # Only approve cards already applied with the required source metadata.
                # Never silently apply the pack or revive rejected questions.
                ready = [q for q,state in states if state=="ready"]
                saved = sum(conn.execute("""
                    UPDATE recallforge.questions SET review_status='approved', reviewed_at=now()
                    WHERE question_id=%s AND review_status='draft' RETURNING question_id
                    """,(q["question_id"],)).fetchone() is not None for q in ready)
                report.update(status="approved",approved_now=saved)
            else:
                report["status"] = "db_preview"
    pending = pending_sources(after)
    report["pending_source_chunks"] = len(pending)
    if getattr(args,"show_pending",False):
        report["pending_sources"] = pending
    if args.show:
        report["questions"] = [{k:q[k] for k in ("subject","question_text","answer","evidence_pages")}
                               for q in cards if not getattr(args,"subject",None) or q["subject"]==args.subject]
    return report

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collection",default="study")
    parser.add_argument("--pack",type=Path,default=PACK)
    sub = parser.add_subparsers(dest="command",required=True)
    for name in ("audit","preview","apply","approve"):
        p=sub.add_parser(name)
        p.add_argument("--show",action="store_true")
        p.add_argument("--show-pending",action="store_true")
        if name in ("preview","approve"):
            p.add_argument("--subject")
        if name=="audit":
            p.add_argument("--input",type=Path,default=Path("chunked_data.json"))
        if name in ("apply","approve"):
            p.add_argument("--execute",action="store_true")
    try:
        print(json.dumps(run(parser.parse_args()),ensure_ascii=False,indent=2))
    except (ValueError,RuntimeError,OSError) as e:
        print(f"오류: {e}",file=sys.stderr)
        return 1
    return 0
if __name__ == "__main__":
    sys.exit(main())
