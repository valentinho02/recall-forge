import pymupdf
import re
import json

SUBJECT_RANGES = {
    "민법": (15, 24),
    "특허법": (26, 34),
    "상표법": (36, 41),
    "디자인보호법": (43, 46),
    "물리": (48, 59),
    "화학": (61, 86),
    "생물": (88, 117),
    "지구과학": (119, 138)
}


def parse_pdf(pdf_path):
    documents = []

    with pymupdf.open(pdf_path) as doc:

        for subject, (start, end) in SUBJECT_RANGES.items():

            for page_num in range(start, end + 1):

                page = doc[page_num - 1]

                # 머리글 및 바닥글 제외
                rect = pymupdf.Rect(
                    0, 49, page.rect.width, 797
                )

                text = page.get_text(
                    "text",
                    clip=rect,
                    sort=True
                )

                documents.append({
                    "source": pdf_path,
                    "subject": subject,
                    "page": page_num,
                    "text": text.strip(),
                    "needs_review": bool(
                        re.search(r"[\uE000-\uF8FF]", text)
                    )
                })

    return documents


documents = parse_pdf("study.pdf")

with open("parsed_data.json", "w", encoding="utf-8") as f:
    json.dump(
        documents,
        f,
        ensure_ascii=False,
        indent=4
    )

print(f"총 {len(documents)}페이지 추출 완료")