"""Source quality overlay: allow only exact, manually reviewed text spans.

The original corpus, embeddings and review flags are immutable. This metadata
is applied separately by quality_improvement.py, not by the LLM.
"""
import hashlib
import re

KEY = "quality_review_v1"

def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()

def curated_ranges(chunk: dict) -> list[tuple[int, int]]:
    meta = chunk.get("metadata")
    overlay = meta.get(KEY) if isinstance(meta, dict) else None
    content = chunk.get("content")
    if not isinstance(content, str) or not isinstance(overlay, dict):
        return []
    if overlay.get("content_sha256") != sha(content):
        return []
    ranges = overlay.get("ranges")
    if not isinstance(ranges, list) or not 1 <= len(ranges) <= 100:
        return []
    out = []
    for r in ranges:
        if not isinstance(r, dict):
            return []
        a, b = r.get("start"), r.get("end")
        if type(a) is not int or type(b) is not int or not 0 <= a < b <= len(content):
            return []
        if r.get("sha256") != sha(content[a:b]):
            return []
        out.append((a, b))
    return sorted(set(out))

def eligible_sql(alias: str = "") -> str:
    """Coarse SQL prefilter only. candidate_ranges remains authoritative."""
    if alias and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", alias):
        raise ValueError("invalid SQL alias")
    p = alias + "." if alias else ""
    return (f"(({p}eligible_for_auto_quiz AND NOT {p}needs_review) OR "
            f"({p}needs_review AND jsonb_typeof({p}metadata->'{KEY}')='object'))")

SUBJECT_RULES = {
    "민법": "판례의 다수의견과 배척된 법리를 구분하고 요건·예외·법률효과를 함께 유지한다.",
    "특허법": "청구범위, 특허의 요건 및 효과, 연구·시험 등 예외의 적용 조건을 보존한다.",
    "상표법": "지정상품, 식별력, 전체관찰·요부관찰의 조건과 예외를 구별한다.",
    "디자인보호법": "비교표는 검수된 단일 열만 쓰고 개정 시점·원칙·예외를 혼합하지 않는다.",
    "물리": "물리량과 변수 정의, 방향·부호·성립 조건을 보존하며 수식 전체를 빈칸으로 선택한다.",
    "화학": "반응 조건, 화학종·전하·계수·단위·첨자를 보존한다. 불완전한 식은 제외한다.",
    "생물": "세포 내 위치, 과정의 주체와 방향, 조건, 생성물 및 물질을 구별한다.",
    "지구과학": "지질학적 선후관계, 환경 및 적용 조건을 보존하고 도표 없이 확정할 수 없는 내용은 제외한다.",
}
