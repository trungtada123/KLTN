"""Resolve disclosure passages against registered text and PDF coordinates."""

import hashlib
import json
import re
from pathlib import Path

from app.integrations.financial_report_selection import fold

_FX_TOPIC = re.compile(
    r"\b(?:danh gia lai\b.{0,100}\b(?:ngoai te|ty gia)|"
    r"ty gia\b.{0,100}\bdanh gia lai|chenh lech ty gia\b.{0,100}\b(?:ngoai te|cuoi ky))\b"
)
_LAND_TOPIC = re.compile(r"\bquyen su dung dat(?: lau dai| co thoi han)?\b")
_LAND_POLICY = re.compile(r"\b(?:khau hao|phan bo|hao mon|ghi nhan|hinh thuc|chinh sach|xu ly)\b")
_FX_HEADING = re.compile(r"(?:cac )?nghiep vu bang ngoai te")
_FX_START = re.compile(r"ty gia giao dich thuc te khi danh gia lai cac khoan muc tien te")
_LAND_HEADING = re.compile(r"quyen su dung dat")
_NUMBERED_HEADING = re.compile(r"^\s*\d+(?:\.\d+)+\.?\s+")
_MARKDOWN_HEADING = re.compile(r"^\s*(?:\*\*[^*]+\*\*|#{1,6}\s+.+)\s*$")
_MAX_REGISTRY_BYTES = 8 * 1024 * 1024


def _heading(line):
    return fold(_NUMBERED_HEADING.sub("", line).strip(" *#\n\r\t"))


def _excerpt(text, heading, start=None):
    """Find one matching subsection in a single registered text block."""
    lines = text.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    starts = [index for index, line in enumerate(lines) if heading.fullmatch(_heading(line))]
    if len(starts) != 1:
        return None
    first = starts[0] + 1
    last = next((index for index in range(first, len(lines)) if (
        _NUMBERED_HEADING.match(lines[index]) or _MARKDOWN_HEADING.match(lines[index])
    )), len(lines))
    if start is not None:
        first = next(
            (index for index in range(first, last) if start.match(fold(lines[index]).strip())),
            last,
        )
    raw = text[offsets[first]:offsets[last]]
    quote = raw.strip()
    if not 80 <= len(quote) <= 1800:
        return None
    offset = offsets[first] + len(raw) - len(raw.lstrip())
    return quote, offset, offset + len(quote)


def _passage_box(unit, start, end):
    grounding = unit.get("grounding") or {}
    whole = grounding.get("range") or {}
    base = whole.get("start")
    if type(base) is not int or whole.get("end") != base + len(unit["text"]):
        return None
    boxes = []
    for line in unit.get("atomic_grounding", []):
        span = line.get("range") or {}
        left, right = span.get("start"), span.get("end")
        if (line.get("page") == unit["page"] and type(left) is int and type(right) is int
                and left < base + end and right > base + start and line.get("box")):
            boxes.append(line["box"])
    if not boxes:
        return None
    return {
        name: aggregate(box[name] for box in boxes)
        for name, aggregate in (("xmin", min), ("ymin", min), ("xmax", max), ("ymax", max))
    }


def _registry(exact, document):
    raw = exact.manifest.read_bytes()
    if hashlib.sha256(raw).hexdigest() != exact.manifest_hash:
        return None
    entry = json.loads(raw)["documents"].get(document["document_id"])
    if not entry or entry.get("pdf_sha256") != document["sha256"]:
        return None
    registry = entry["registry_path"]
    relative = Path(registry)
    workspace = exact.manifest.parents[1].resolve()
    if relative.is_absolute() or relative.suffix != ".jsonl":
        return None
    base = workspace.parent if relative.parts[0] == workspace.name else workspace
    path = (base / relative).resolve()
    if not path.is_relative_to(workspace):
        return None
    with path.open("rb") as stream:
        source = stream.read(_MAX_REGISTRY_BYTES + 1)
    if (len(source) > _MAX_REGISTRY_BYTES
            or hashlib.sha256(source).hexdigest() != entry["input_pins"].get(registry)):
        return None
    return entry["source_document_id"], source.splitlines()


def registered_quote_box(exact, document, page: int, quote: str) -> dict | None:
    """Locate a quote across adjacent registered text units on the same page."""
    quote = quote.strip()
    if not 24 <= len(quote) <= 4096:
        return None
    registered = _registry(exact, document)
    if registered is None:
        return None
    document_id, rows = registered
    segments, units = [], []
    for raw in rows:
        unit = json.loads(raw)
        text = unit.get("text")
        if (
            unit.get("source_document_id") != document_id
            or unit.get("page") != page or unit.get("source_type") != "text"
            or unit.get("table") is not None or not isinstance(text, str)
        ):
            if units:
                segments.append(units)
                units = []
            continue
        units.append(unit)
    if units:
        segments.append(units)

    wanted = "".join(quote.split())
    matches = []
    for segment in segments:
        positions = [
            (index, offset, character)
            for index, unit in enumerate(segment)
            for offset, character in enumerate(unit["text"])
            if not character.isspace()
        ]
        text = "".join(character for _, _, character in positions)
        start = text.find(wanted)
        if start < 0:
            continue
        if matches or text.find(wanted, start + 1) >= 0:
            return None
        first, first_offset, _ = positions[start]
        last, last_offset, _ = positions[start + len(wanted) - 1]
        boxes = []
        for index in range(first, last + 1):
            unit = segment[index]
            left = first_offset if index == first else 0
            right = last_offset + 1 if index == last else len(unit["text"])
            box = _passage_box(unit, left, right)
            if box is None:
                return None
            boxes.append(box)
        matches = boxes
    if not matches:
        return None
    return {
        name: aggregate(box[name] for box in matches)
        for name, aggregate in (("xmin", min), ("ymin", min), ("xmax", max), ("ymax", max))
    }


def find_registered_disclosure(exact, document, question):
    """Return a literal, unambiguous subsection with its original registered source ID."""
    query = " ".join(fold(question).split())
    fx = bool(_FX_TOPIC.search(query))
    land = bool(_LAND_TOPIC.search(query) and _LAND_POLICY.search(query))
    if fx == land:
        return None
    registered = _registry(exact, document)
    if registered is None:
        return None
    document_id, rows = registered
    heading, opening = (_FX_HEADING, _FX_START) if fx else (_LAND_HEADING, None)
    required_terms = (
        ("ty gia mua", "ty gia ban", "ngoai te") if fx
        else ("quyen su dung dat", "khau hao", "lau dai")
    )
    matched = []
    for row in rows:
        unit = json.loads(row)
        page, text = unit.get("page"), unit.get("text")
        if (unit.get("source_document_id") != document_id or unit.get("source_type") != "text"
                or unit.get("table") is not None or type(page) is not int or page < 1
                or not isinstance(text, str)):
            continue
        excerpt = _excerpt(text, heading, opening)
        if excerpt is None:
            continue
        quote, start, end = excerpt
        subject = " ".join(fold(quote).split())
        if not all(word in subject for word in required_terms):
            continue
        matched.append({
            "source_id": unit["source_unit_id"], "page": page, "quote": quote,
            "box": _passage_box(unit, start, end),
        })
    return matched[0] if len(matched) == 1 else None
