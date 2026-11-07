"""Independent, source-pinned lookup facts for an explicitly shared-date list.

This never salvages rejected model claims or performs a requested comparison.
Only the existing exact-cell checks can establish a supported component.
"""

import re
from datetime import date

from app.integrations.financial_exact_lookup import (
    _UNITS,
    ExactLookup,
    _amount,
    _candidates,
    _format_amount,
    _normalize,
    _question_match,
)
from app.integrations.financial_report_selection import fold

_OPERATIONS = re.compile(
    r"\b(?:tru|chenh lech|so sanh|so voi|lon hon|nho hon|ty le|ty trong|"
    r"tang truong|tang bao nhieu|giam bao nhieu|tinh tong|tong cua|chia|nhan voi)\b"
    r"|(?<!tong )\bcong\b|[%+*/=]"
)


def _original_part(question: str, label: str) -> str:
    """Keep a requested label as user text, including composed Vietnamese accents."""
    folded, offsets = [], []
    for index, char in enumerate(question):
        for value in fold(char):
            if value.isspace():
                if not folded or folded[-1] == " ":
                    continue
                value = " "
            folded.append(value)
            offsets.append(index)
    start = "".join(folded).find(label)
    return question[offsets[start] : offsets[start + len(label) - 1] + 1] if start >= 0 else label


def independent_lookup_parts(lookup: ExactLookup, question: str, document: dict) -> dict | None:
    match = _question_match(question, document)
    if (
        not match
        or not match["date"]
        or match["code"]
        or not lookup._registered()
        or _OPERATIONS.search(match["label"])
    ):
        return None
    labels = match["label"].split(" va ")
    if not 2 <= len(labels) <= 3 or any(not label.strip() for label in labels):
        return None
    entry = lookup.documents.get(document["document_id"])
    if not entry or entry["sha256"] != document["sha256"]:
        return None
    # A conjunction inside one printed metric (cash and equivalents, for
    # example) must not become multiple requests after another guard failed.
    if any(_normalize(row["label"]) == match["label"] for row in entry["rows"]):
        return None
    if any(
        " va " in (label := _normalize(row["label"]))
        and re.search(r"(?<!\w)" + re.escape(label) + r"(?!\w)", match["label"])
        for row in entry["rows"]
    ):
        # A printed compound metric inside a longer request must not be split
        # into its component words (cash vs cash and equivalents, for example).
        return None
    day, month, year = map(int, match["date"].split("/"))
    try:
        requested_day = date(year, month, day).isoformat()
    except ValueError:
        return None
    sources, missing = [], []
    for label in labels:
        candidates = _candidates(entry["rows"], {**match, "label": label}, requested_day)
        if len(candidates) != 1 or not lookup._valid_cell(row := next(iter(candidates.values()))):
            missing.append(_original_part(question, label))
            continue
        answer = (
            f"{row['label']} của {document['ticker']} tại {day:02d}/{month:02d}/{year} "
            f"là {_format_amount(_amount(row['quote']))} {_UNITS[row['unit']]}" + "."
        )
        source = lookup._source_row(row, entry, answer, answer)
        lookup.pdf(source)
        sources.append(source)
    if not sources:
        return None
    answer = "\n".join(source["answer"] for source in sources)
    if missing:
        answer += (
            "\nChưa xác minh được từ nguồn đã đối chiếu: "
            + "; ".join(missing)
            + ". Đây là phần trả lời chưa đầy đủ; "
            "chưa thể kết luận báo cáo không công bố các mục này."
        )
    return {"answer": answer, "sources": sources, "missing": missing}
