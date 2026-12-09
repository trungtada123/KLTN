"""Resolve disclosure passages against registered text and PDF coordinates."""

import hashlib
import json
import re
from datetime import date
from fractions import Fraction
from html import unescape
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
_SHARE_INTEGER = r"[1-9]\d{0,2}(?:(?:[.]\d{3})+|(?:,\d{3})+)|[1-9]\d*"
_SHARES_HELD = re.compile(
    rf"\b(?:co|giu|nam giu|so huu)\s+({_SHARE_INTEGER})\s+co(?: phieu)?\b"
)
_SHARES_RECEIVED = re.compile(r"\bnhan (?:(?:duoc|them) )?(?:bao nhieu|may) co(?: phieu)?\b")
_DIVIDEND_YEAR = re.compile(r"\bco tuc (?:cua )?nam (20\d{2})\b")
_STOCK_DIVIDEND = re.compile(
    r"\bco\s+tuc\s+(?:cua\s+)?nam\s+(20\d{2})\s+bang\s+co\s+phieu\b"
)
_SHARE_ENTITLEMENT = re.compile(
    rf"\b(?:so\s+huu|nam\s+giu)\s+({_SHARE_INTEGER})\s+co\s+phieu(?:\s+thuong)?"
    rf"\s+(?:se\s+|duoc\s+)?nhan\s+(?:them\s+)?({_SHARE_INTEGER})\s+co\s+phieu\b"
)
_DIVIDEND_RATE = re.compile(r"\bty\s+le\s+(\d+(?:[.,]\d+)?)\s*%")
_RECORD_DATE = re.compile(
    r"\bngay\s+(\d{1,2})(?:\s+thang\s+|/)(\d{1,2})(?:\s+nam\s+|/)"
    r"(20\d{2}),?\s+(?:cong\s+ty\s+)?(?:da\s+)?chot\s+danh\s+sach\s+"
    r"co\s+dong\s+de\s+tra\s+co\s+tuc\s+bang\s+viec\s+phat\s+hanh\s+co\s+phieu\b"
)
_CONDITIONAL_LEAD_IN = re.compile(r"(?:[-*]\s*)?(?:khi|neu|truong hop)\b[^.!?:]{10,450}\bthi\s*:")
_FOOTNOTE_MARKER = re.compile(r"\((?:[ivx]{1,5}|\*{1,3})\)(?=\s)", re.I)
_NOTE_TITLE = re.compile(r"\d{1,3}(?:\.\d{1,3})*[.)]?\s+[^\W\d_][^\n]{2,120}")
_NOTE_SUBTITLE = re.compile(r"[a-z][.)]\s+[^\W\d_][^\n]{2,120}", re.I)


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
    manifest = getattr(exact, "manifest", None)
    if manifest is None:
        return None
    raw = manifest.read_bytes()
    if hashlib.sha256(raw).hexdigest() != exact.manifest_hash:
        return None
    entry = json.loads(raw)["documents"].get(document["document_id"])
    if not entry or entry.get("pdf_sha256") != document["sha256"]:
        return None
    registry = entry["registry_path"]
    relative = Path(registry)
    workspace = manifest.parents[1].resolve()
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


def _registered_quote_span(registered, page: int, quote: str):
    """Locate one quote across adjacent registered text units on the same page."""
    quote = quote.strip()
    if not 24 <= len(quote) <= 4096:
        return None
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
        matches = segment, first, first_offset, last, last_offset
    return matches


def _quote_box(segment, first, first_offset, last, last_offset):
    boxes = []
    for index in range(first, last + 1):
        unit = segment[index]
        left = first_offset if index == first else 0
        right = last_offset + 1 if index == last else len(unit["text"])
        box = _passage_box(unit, left, right)
        if box is None:
            return None
        boxes.append(box)
    return {
        name: aggregate(box[name] for box in boxes)
        for name, aggregate in (("xmin", min), ("ymin", min), ("xmax", max), ("ymax", max))
    }


def registered_quote_box(exact, document, page: int, quote: str) -> dict | None:
    """Find the box of an unambiguous registered PDF quote."""
    if span := _registered_quote_span(_registry(exact, document), page, quote):
        return _quote_box(*span)
    return None


def registered_source_box(exact, document, source_id: str, page: int, quote: str) -> dict | None:
    """Prefer a unique, registered source locator over reconstructing line geometry."""
    if registered := _registry(exact, document):
        document_id, rows = registered
        matches = [
            unit for raw in rows if (unit := json.loads(raw)).get("source_unit_id") == source_id
            and unit.get("source_document_id") == document_id
            and unit.get("page") == page and isinstance(unit.get("text"), str)
            and unit["text"].strip() == quote.strip()
        ]
        if len(matches) == 1:
            grounding = matches[0].get("grounding") or {}
            if grounding.get("page") == page and isinstance(grounding.get("box"), dict):
                return grounding["box"]
    return registered_quote_box(exact, document, page, quote)


def _conditional_lead_in(segment, first, first_offset):
    unit = segment[first]
    prior = unit["text"][:first_offset]
    if prior.rsplit("\n", 1)[-1].strip():
        return None
    if not prior.strip():
        if first == 0:
            return None
        previous = segment[first - 1]
        before = ((previous.get("grounding") or {}).get("range") or {}).get("end")
        after = ((unit.get("grounding") or {}).get("range") or {}).get("start")
        if type(before) is not int or type(after) is not int or not 0 <= after - before <= 8:
            return None
        unit, prior = previous, previous["text"]
    prior = prior.rstrip()
    left = right = len(prior)
    for line in reversed(prior.splitlines(keepends=True)[-4:]):
        left -= len(line)
        excerpt = prior[left:right]
        if _CONDITIONAL_LEAD_IN.fullmatch(" ".join(fold(excerpt).split())):
            box = _passage_box(unit, left, right)
            if box is not None:
                return {"quote": excerpt.strip(), "box": box, "source_id": unit["source_unit_id"]}
    return None


def _adjacent_units(before, after) -> bool:
    end = ((before.get("grounding") or {}).get("range") or {}).get("end")
    start = ((after.get("grounding") or {}).get("range") or {}).get("start")
    return type(end) is int and type(start) is int and 0 <= start - end <= 8


def _table_note_heading(registered, page, footnote, offset):
    marker = _FOOTNOTE_MARKER.match(footnote["text"])
    if not marker or offset > marker.end():
        return None
    document_id, rows = registered
    units = [unit for raw in rows if (
        (unit := json.loads(raw)).get("source_document_id") == document_id
        and unit.get("page") == page and isinstance(unit.get("text"), str)
    )]
    tables = [unit for unit in units if unit.get("source_type") == "table" and _adjacent_units(unit, footnote)]
    if len(tables) != 1:
        return None
    table, = tables
    labels = [unescape(re.sub(r"<[^>]*>", "", cell)).strip().casefold()
              for cell in re.findall(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", table["text"], re.I | re.S)]
    reference = marker[0].casefold()
    if sum(label.endswith(reference) and re.search(r"[^\W\d_]", label[:-len(reference)]) is not None
           for label in labels) != 1:
        return None
    headings = [unit for unit in units if unit.get("source_type") == "text" and _adjacent_units(unit, table)]
    if len(headings) != 1:
        return None
    heading, = headings
    quote = heading["text"].strip()
    lines = [line.strip() for line in quote.splitlines() if line.strip()]
    if not (1 <= len(lines) <= 2 and _NOTE_TITLE.fullmatch(lines[0])
            and (len(lines) == 1 or _NOTE_SUBTITLE.fullmatch(lines[1]))):
        return None
    if box := _passage_box(heading, 0, len(heading["text"])):
        return {"quote": quote, "box": box, "source_id": heading["source_unit_id"]}
    return None


def registered_quote_with_context(exact, document, page: int, quote: str):
    """Keep a pinned same-page condition or the verified heading of a table note."""
    registered = _registry(exact, document)
    span = _registered_quote_span(registered, page, quote)
    if not span or (box := _quote_box(*span)) is None:
        return None, None
    segment, first, first_offset, last, _ = span
    context = _conditional_lead_in(segment, first, first_offset)
    if context is None and first == last:
        context = _table_note_heading(registered, page, segment[first], first_offset)
    return box, context


def parse_grouped_integer(value: str) -> int:
    """Convert an integer token already matched by a disclosure or input pattern."""
    return int(value.replace(".", "").replace(",", ""))


def find_registered_stock_dividend(exact, document, question: str, *, original_question: str | None = None):
    """Compute a stock dividend from a user quantity and one pinned disclosure."""
    requested = " ".join(fold(question).split())
    if "co tuc" not in requested or not re.search(r"\bnhan\b", requested):
        return None
    text = " ".join(fold(original_question or question).split())
    amounts = _SHARES_HELD.findall(text)
    years = set(_DIVIDEND_YEAR.findall(text))
    if len(amounts) != 1 or len(years) != 1 or not _SHARES_RECEIVED.search(text):
        return None
    amount = parse_grouped_integer(amounts[0])
    if amount > 10**12:
        return None
    date_requested = bool(re.search(
        r"\b(?:chot\s+(?:quyen|danh sach)|ngay dang ky cuoi cung)\b"
        r".{0,55}\b(?:hom nao|ngay nao|khi nao|may)\b", text,
    ))
    if re.search(r"\b(?:tien mat|gia co phieu|thue|khi nao nhan|ngay thanh toan|vi sao)\b", text):
        return None
    registered = _registry(exact, document)
    if registered is None:
        return None
    document_id, rows = registered
    matches = []
    for raw in rows:
        unit = json.loads(raw)
        page, quote = unit.get("page"), unit.get("text")
        if (
            unit.get("source_document_id") != document_id or unit.get("source_type") != "text"
            or unit.get("table") is not None or type(page) is not int or page < 1 or not isinstance(quote, str)
            or not _STOCK_DIVIDEND.search(fold(quote))
        ):
            continue
        # Map normalized offsets back to the original OCR substring for citing.
        letters = [(i, item) for i, char in enumerate(quote) for item in fold(char)]
        normalized = "".join(item for _, item in letters)
        events = list(_STOCK_DIVIDEND.finditer(normalized))
        for index, event in enumerate(events):
            if event[1] not in years:
                continue
            right = events[index + 1].start() if index + 1 < len(events) else len(normalized)
            segment = normalized[event.start():right]
            ratios = list(_SHARE_ENTITLEMENT.finditer(segment))
            if len(ratios) != 1:
                return None
            [ratio] = ratios
            held, issued = map(parse_grouped_integer, ratio.groups())
            rate = Fraction(issued, held)
            prefix = segment[:ratio.end()]
            if any(Fraction(value.replace(",", ".")) / 100 != rate for value in _DIVIDEND_RATE.findall(prefix)):
                return None
            total = amount * rate
            if total.denominator != 1:
                return None
            dates = list(_RECORD_DATE.finditer(segment, ratio.end()))
            if len(dates) > 1 or date_requested and not dates:
                return None
            record = None
            finish = ratio.end()
            if dates:
                day, month, year = map(int, dates[0].groups())
                try:
                    record = date(year, month, day)
                except ValueError:
                    return None
                finish = dates[0].end()
            start = letters[event.start()][0]
            end = letters[event.start() + finish - 1][0] + 1
            excerpt = quote[start:end]
            box = _passage_box(unit, start, end)
            if not box:
                return None
            matches.append({
                "source_id": unit["source_unit_id"], "page": page, "quote": excerpt, "box": box,
                "held": amount, "base": held, "issued": issued, "received": total.numerator,
                "record_date": record,
            })
    return matches[0] if len(matches) == 1 else None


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
