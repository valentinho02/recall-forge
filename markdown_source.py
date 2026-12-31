"""Prepare supplied Markdown as private, numbered text sections, not OCR pages."""
from __future__ import annotations

import hashlib
import re

MAX_MARKDOWN_CHARS = 60_000
MAX_TITLE = 100

def make_document(title: str, markdown: str):
    from personal_pdf import PDFInputError, page_segments
    from scope_analyzer import Document, Page
    title=" ".join(title.split())
    if not title or len(title)>MAX_TITLE or any(c in title for c in '/\\'):
        raise PDFInputError("자료 제목은 경로 없이 1~100자로 입력하세요.")
    if not 80 <= len(markdown) <= MAX_MARKDOWN_CHARS:
        raise PDFInputError("학습 자료는 80~60,000자입니다. 긴 자료는 나누어 등록하세요.")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]", markdown):
        raise PDFInputError("자료에 읽을 수 없는 제어 문자가 있습니다.")
    text=markdown.replace("\r\n","\n").replace("\r","\n")
    if len("".join(text.split()))<60:
        raise PDFInputError("충분한 학습 내용이 필요합니다.")
    # Sections are contiguous original text spans, preserving formulas, code,
    # tables and Korean. Do not rewrite or silently fix source material.
    pages=[Page(i,s,True) for i,s in enumerate(page_segments(text),1)]
    filename=(title.removesuffix(".md")+".md")
    digest=hashlib.sha256(("markdown-v1\0"+text).encode("utf-8")).hexdigest()
    return Document(filename,len(pages),pages),digest
