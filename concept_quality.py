"""Deterministic source and stand-alone question validation for new PDF cards."""
from __future__ import annotations
import re
from question_generator import (CandidateError, candidate_ranges, compact, display_text,
    find_evidence, formula_text_safe, evidence_page_numbers, hash_text, UNSAFE_FRAGMENT)
LEGACY_VERSION = "private-pdf-concept-v2"
PREVIOUS_VERSION = "private-pdf-concept-v3"
VERSION = "private-pdf-concept-v4"
SUPPORTED_VERSIONS = {LEGACY_VERSION, PREVIOUS_VERSION, VERSION}
FIELDS = ("question", "answer", "concept", "difficulty", "evidence", "explanation")
# Korean prompts are required; English technical expressions may be retained.
REQUEST = re.compile(r"(?:무엇|어떤|어떻게|왜|이유|차이|설명|비교|판단|구하|계산|작성|제시|나타내|말하|정리|서술|고르|선택|인가|있는가|하는가)")
DANGLING = re.compile(r"(?:위의|아래의|다음 그림|위 그림|다음 표|위 표|앞서 언급|해당 슬라이드|위 규정|다음 코드|위 코드)")
TRIVIAL = re.compile(r"(?:풀네임|약어의 전체|약자(?:는|의)|무슨 약자|약어를 풀|full\s*name|stands for)",re.I)

# Only new cards must satisfy these stricter requirements. Never silently
# invalidate an existing v2 card or change its fingerprint/review history.
EXPLICIT_END = re.compile(r"(?:[?？]|(?:인가|있는가|하는가|되는가|인가요|나요|한가|는가|을까|할까)[.。]?|(?:하시오|쓰시오|적으시오|보이시오|구하시오|밝히시오|하세요|해보세요|하라|보여라|쓰라|알려줘|제시해)[.。]?)$")
EXTERNAL_CONTEXT = re.compile(r"(?:다음\s*중|(?:위|아래|다음|앞서 제시한)\s*(?:문장|자료|예시|코드|수식|설명|내용|표|그림)|(?:이것|그것|이\s*용어|해당\s*문장)(?:은|는|이|가|을|를))")

# Conservative deterministic screen: semantic atomicity is checked separately.
MULTI_REQUEST = re.compile(r"(?:설명|서술|계산|비교|판단|제시|정리|작성|구하|말하)(?:하고|하며|한\s*(?:후|뒤)|하여|고)\s*.+(?:설명|서술|계산|비교|판단|제시|정리|작성|구하|말하)")
def compound_question(q):
    return len(re.findall(r"[?？]", q)) > 1 or bool(MULTI_REQUEST.search(q)) or bool(
        re.search(r"(?:하시오|쓰시오|적으시오|하세요|하라|쓰라)[.。]\s*.+(?:[?？]|하시오|쓰시오|하세요)",q)) or bool(
        re.search(r"각각\s*(?:설명|서술|제시|작성|계산|구하|말하)", q))

def make_concept_card(chunk,item,collection,corpus,model,*,version=VERSION):
    if version not in SUPPORTED_VERSIONS:
        raise CandidateError("invalid_concept_origin")
    if not isinstance(item,dict) or set(item)!=set(FIELDS) or not all(isinstance(v,str) for v in item.values()):
        raise CandidateError("invalid_concept_schema")
    q,a,concept,difficulty,quote,explanation = [display_text(item[k]) for k in FIELDS]
    qmin,qmax,amax = (12,400,200) if version == VERSION else (24,700,400)
    if not (qmin<=len(compact(q))<=qmax and 1<=len(compact(a))<=amax and 2<=len(concept)<=100
            and 20<=len(compact(quote))<=900 and 12<=len(compact(explanation))<=900):
        raise CandidateError("insufficient_question_context")
    if (not REQUEST.search(q) or DANGLING.search(q) or TRIVIAL.search(q)
            or "____" in q or UNSAFE_FRAGMENT.search(q) or UNSAFE_FRAGMENT.search(quote)
            or any(not formula_text_safe(t) for t in (q,a,quote,explanation))):
        raise CandidateError("ambiguous_or_unsafe_question")
    if version in (PREVIOUS_VERSION, VERSION) and (not re.search(r"[가-힣]",q) or not EXPLICIT_END.search(q)
                              or EXTERNAL_CONTEXT.search(q)):
        raise CandidateError("unspecified_question_request")
    if version == VERSION and compound_question(q):
        raise CandidateError("compound_question")
    if difficulty not in {"easy","medium","hard"}:
        raise CandidateError("invalid_difficulty")
    # Avoid giving away meaningful multi-character reference answers in the question.
    if len(compact(a))>=5 and compact(a).casefold() in compact(q).casefold():
        raise CandidateError("answer_leak")
    r,x,y=find_evidence(candidate_ranges(chunk),quote)
    start,end=r.offset+x,r.offset+y
    actual=chunk["content"][start:end]
    fingerprint=hash_text(version,chunk["private_owner"],chunk["metadata"]["private_document_id"],
                          chunk["subject"],compact(q),compact(a))
    return {"question_id":"q_"+hash_text(collection,corpus,fingerprint)[:24],
        "collection":collection,"corpus_id":corpus,"chunk_id":chunk["chunk_id"],
        "subject":chunk["subject"],"question_text":q,"answer":a,"concept":concept,
        "difficulty":difficulty,"explanation":explanation,"evidence":actual,
        "evidence_start":start,"evidence_end":end,"evidence_pages":evidence_page_numbers(chunk,start,end),
        "fingerprint":fingerprint,"generation_model":model,"prompt_version":version,
        "question_scope":"personal","question_type":"short_answer","review_status":"draft"}

def concept_preflight(row):
    if row.get("prompt_version") not in SUPPORTED_VERSIONS or not row.get("metadata",{}).get("private_document_id") or not row.get("private_owner"):
        return "invalid_concept_origin"
    item={**{k:row[k] for k in ("answer","concept","difficulty","evidence","explanation")},
          "question":row["question_text"]}
    try:
        card=make_concept_card(row,item,row["collection"],row["corpus_id"],row["generation_model"],version=row["prompt_version"])
    except (CandidateError,KeyError,TypeError) as exc:
        return str(exc)
    if any(card[k]!=row[k] for k in ("evidence","evidence_start","evidence_end","evidence_pages","fingerprint")):
        return "stored_concept_mismatch"
    return None
