"""Layout-aware PDF reading. Page provenance is never inferred by the LLM."""
from __future__ import annotations

import json
import re
import unicodedata
from collections import defaultdict, Counter
from pathlib import Path

import httpx
import pymupdf
from fastapi import HTTPException

from scope_analyzer import Document, Page, normalize_text, is_readable, parse_pages

MAX_PDF_PAGES = 300
MAX_PDF_CHARS = 600_000
PARSE_BATCH = 10
# Visual-dependent elements are not usable for text-only automatic grading.
EXCLUDED = {"figure", "chart", "image", "table", "header", "footer", "page_number"}


def damaged(text):
    return (not is_readable(text) or "\ufffd" in text
            or any(unicodedata.category(c) == "Co" for c in text)
            or text.count("(cid:") > 0)


def native_agrees(native, parsed):
    """Conservative completeness check (not a proof of semantic equivalence).
    Ignore layout whitespace; compare native non-whitespace character inventory.
    A clean digital layer is an independent signal, not an OCR ground truth.
    """
    def inventory(value):
        return Counter(c for c in unicodedata.normalize("NFKC",value).casefold()
                       if c.isalnum() or unicodedata.category(c) == "Sm")
    baseline, observed = inventory(native), inventory(parsed)
    n=sum(baseline.values())
    if not n:
        return False
    intersection=sum((baseline & observed).values())
    if intersection / n < .75 or intersection / max(1,sum(observed.values())) < .75:
        return False
    # Avoid accepting changed constants, dates or units merely because most
    # of a page agrees. Compare digit runs after Unicode compatibility folding.
    numbers=lambda value: Counter(re.findall(r"\d+(?:[.,]\d+)*",
                                             unicodedata.normalize("NFKC",value)))
    return numbers(native)==numbers(parsed)


def parse_layout(key, pdf, force):
    try:
        response = httpx.post("https://api.upstage.ai/v1/document-digitization",
            headers={"Authorization": "Bearer " + key},
            data={"model": "document-parse", "ocr": "force" if force else "auto",
                  "output_formats": json.dumps(["markdown", "text"]), "coordinates": "false"},
            files={"document": ("pages.pdf", pdf, "application/pdf")}, timeout=120.0)
        response.raise_for_status()
        return response.json()
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status in (401, 403):
            raise HTTPException(503, "Upstage API 키를 확인하세요.", headers={"X-RecallForge-Error":"upstage_auth"}) from None
        if status == 429:
            raise HTTPException(503, "Upstage 사용 한도 또는 잔액을 확인하세요.") from None
        raise HTTPException(503, "PDF 문서 인식 요청에 실패했습니다. 다시 시도하세요.") from None
    except (httpx.HTTPError, ValueError):
        raise HTTPException(503, "PDF 문서 인식 서비스에 연결할 수 없습니다.") from None


def unpack_layout(data, numbers):
    """Map 1-based batch-local page identifiers back to exact original pages."""
    if not isinstance(data, dict) or not isinstance(data.get("elements"), list):
        raise RuntimeError("문서 인식 응답 형식 오류")
    texts = defaultdict(list)
    for element in data["elements"]:
        if not isinstance(element, dict):
            raise RuntimeError("문서 인식 요소 형식 오류")
        page = element.get("page")
        if type(page) is not int or not 1 <= page <= len(numbers):
            raise RuntimeError("문서 인식 페이지 위치 오류")
        if element.get("category") in EXCLUDED:
            continue
        content = element.get("content")
        if not isinstance(content, dict):
            continue
        value = content.get("markdown") or content.get("text") or ""
        if isinstance(value, str) and value.strip() and not damaged(value):
            texts[numbers[page-1]].append(normalize_text(value))
        elif isinstance(value, str) and value.strip() and not any(
                c == "\ufffd" or unicodedata.category(c) == "Co" for c in value) and "(cid:" not in value:
            # Short headings/bullets are useful in context, not evidence by themselves.
            texts[numbers[page-1]].append(normalize_text(value))
    return {n:"\n\n".join(texts[n]) for n in numbers}


def read_full_pdf(path, key, *, page_spec="", progress=lambda *_: None):
    path = Path(path)
    try:
        with path.open("rb") as handle:
            if b"%PDF-" not in handle.read(1024):
                raise ValueError()
        doc = pymupdf.open(str(path))
    except Exception:
        raise ValueError("올바른 PDF 파일을 첨부하세요.") from None
    with doc:
        if not doc.is_pdf or doc.needs_pass:
            raise ValueError("암호화되었거나 올바르지 않은 PDF입니다.")
        if not 1 <= doc.page_count <= MAX_PDF_PAGES:
            raise ValueError(f"한 문서는 최대 {MAX_PDF_PAGES}쪽까지 처리합니다. 문서를 나눠 첨부하세요.")
        # Backward compatibility for API clients explicitly selecting a range.
        if page_spec.strip():
            numbers = parse_pages(page_spec, doc.page_count, min(doc.page_count, 150))
        else:
            numbers = list(range(1, doc.page_count+1))
        pages, calls, forced, total = [], 0, 0, 0
        # Inspect native glyphs before paying for parsing; force OCR where broken.
        risky, native_text = {}, {}
        mismatched, ocr_only, checked, visual_pages = [], [], [], set()
        native_chars = 0
        progress("inspecting",0,len(numbers))
        for i,n in enumerate(numbers,1):
            try:
                native = doc[n-1].get_text("text", sort=True)
            except Exception:
                native = ""
            native_chars += len(native)
            if native_chars > MAX_PDF_CHARS:
                raise ValueError("문서의 텍스트가 너무 많습니다. 문서를 나눠 첨부하세요.")
            risky[n] = damaged(native)
            native_text[n] = native
            progress("inspecting",i,len(numbers))
        groups = []
        for force in (False, True):
            selected = [n for n in numbers if risky[n] == force]
            groups.extend((force, selected[i:i+PARSE_BATCH]) for i in range(0,len(selected),PARSE_BATCH))
        for force, group in groups:
            progress("reading", len(pages), len(numbers))
            with pymupdf.open() as piece:
                for n in group:
                    piece.insert_pdf(doc, from_page=n-1, to_page=n-1)
                result = parse_layout(key, piece.tobytes(), force)
            calls += 1
            forced += len(group) if force else 0
            texts = unpack_layout(result, group)
            # Visual material is intentionally excluded. Compare text-only pages;
            # never repair a missing equation or invent text from context.
            visual = {group[e["page"]-1] for e in result["elements"]
                      if e.get("category") in EXCLUDED}
            visual_pages.update(group[e["page"]-1] for e in result["elements"]
                                if e.get("category") in {"table","figure","chart","image"})
            for n in group:
                if risky[n]:
                    ocr_only.append(n)
                elif n not in visual:
                    checked.append(n)
                    if not native_agrees(native_text[n],texts[n]):
                        with pymupdf.open() as retry:
                            retry.insert_pdf(doc,from_page=n-1,to_page=n-1)
                            second=unpack_layout(parse_layout(key,retry.tobytes(),True),[n])[n]
                        calls+=1
                        forced+=1
                        if native_agrees(native_text[n],second) and not damaged(second):
                            texts[n]=second
                        else:
                            mismatched.append(n)
                            texts[n]=""
            for n in group:
                value = texts[n]
                total += len(value)
                if total > MAX_PDF_CHARS:
                    raise ValueError("문서의 인식 텍스트가 너무 많습니다. 문서를 나눠 첨부하세요.")
                pages.append(Page(n,value, is_readable(value) and not damaged(value)))
            progress("reading", len(pages), len(numbers))
        return Document(path.name,doc.page_count,sorted(pages,key=lambda p:p.number)), {
            "parse_calls":calls,"ocr_pages":forced, "parsed_pages":len(numbers),
            "native_checked_pages":checked,"ocr_only_pages":ocr_only,
            "reading_mismatch_pages":mismatched,"excluded_visual_pages":sorted(visual_pages)}
