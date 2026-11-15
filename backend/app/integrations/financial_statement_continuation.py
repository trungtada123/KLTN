"""Carry an explicitly printed unit to the next page of the same statement."""

import re
from collections.abc import Mapping, Sequence

from app.integrations.financial_exact_lookup import _box
from app.integrations.financial_report_selection import fold

_CONTINUATION = re.compile(r"\s+tiep theo$")
_UNIT_DECLARATION = re.compile(r"^\s*don vi(?: tinh)?\s*:\s*([^<\n]+)")
_UNITS = {"vnd": "vnd", "dong": "vnd", "trieu vnd": "million_vnd", "trieu dong": "million_vnd"}


def _plain(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", fold(re.sub(r"<[^>]*>", " ", text))))


def _title(index, table_id, *, continued):
    table = index["tables"].get(table_id)
    context = index["contexts"].get(table_id) or {}
    scope = context.get("scope")
    if not table or context.get("scope_conflict") or scope not in {"separate", "consolidated"}:
        return None
    titles = []
    for title in context.get("titles", []):
        if (
            title.get("page") != table["page"]
            or title.get("source_document_id") != index["source_document_id"]
            or index["registry"].get(title.get("source_unit_id")) != title
        ):
            continue
        label = _plain(title["text"])
        if label.startswith(("bao cao ", "bang can doi ")) and re.search(
            r"\b(?:19|20)\d{2}\b", label
        ):
            titles.append((label, title))
    if len(titles) != 1:
        return None
    label, title = titles[0]
    if bool(_CONTINUATION.search(label)) != continued:
        return None
    return _CONTINUATION.sub("", label), scope, title


def _headers(table):
    return [cell for cell in table["cells"] if cell["row"] <= 2]


def _year_columns(table):
    headers = [(cell["col"], _plain(cell["markdown"])) for cell in _headers(table)]
    if not any("luy ke tu dau nam" in text for _, text in headers):
        return ()
    roles = [
        (col, role)
        for col, text in headers if col > 0
        for role in ("nam nay", "nam truoc")
        if re.search(rf"\b{role}\b", text)
    ]
    if len(roles) != 2 or len({col for col, _ in roles}) != 2:
        return ()
    return tuple(role for _, role in sorted(roles))


def _declared_unit(quote):
    matched = _UNIT_DECLARATION.match(fold(quote))
    return _UNITS.get(_plain(matched[1])) if matched else None


def _declarations(index, table_id):
    table = index["tables"][table_id]
    registry = index["registry"]
    records = [
        *index["contexts"].get(table_id, {}).get("units", []),
        *(registry.get(cell["id"]) for cell in _headers(table) if "id" in cell),
    ]
    return {
        record["source_unit_id"]: record for record in records
        if record and registry.get(record.get("source_unit_id")) == record
        and record.get("page") == table["page"]
        and record.get("source_document_id") == index["source_document_id"]
        and (not record.get("table") or record["table"].get("table_id") == table_id)
        and _UNIT_DECLARATION.match(fold(record["text"]))
    }


def _opening_witness(index, table_id, title, reviewed_units):
    table = index["tables"][table_id]
    page = table["page"]
    declared = _declarations(index, table_id)
    records = [
        (source_id, record["text"], (record.get("grounding") or {}).get("box"))
        for source_id, record in declared.items()
    ]
    table_box = (table.get("grounding") or {}).get("box")
    title_box = (title.get("grounding") or {}).get("box")
    if _box(table_box) and _box(title_box):
        for item in reviewed_units:
            if (
                item.get("table_id") != table_id or item.get("page") != page
                or item.get("title_source_id") != title["source_unit_id"]
            ):
                continue
            box, quote = item.get("box"), item.get("quote")
            if (
                not isinstance(quote, str) or not isinstance(box, dict) or not _box(box)
                or box["ymin"] < title_box["ymin"]
                or box["ymax"] > table_box["ymin"] + 0.03
                or box["xmax"] <= table_box["xmin"] or box["xmin"] >= table_box["xmax"]
            ):
                return None
            records.append((item.get("source_id") or f"reviewed_unit_{table_id}", quote, box))
    if not records:
        return None
    units = {_declared_unit(quote) for _, quote, _ in records}
    if len(units) != 1 or None in units:
        return None
    source_id, quote, box = records[0]
    return {
        "unit": units.pop(), "unit_source_id": source_id,
        "unit_page": page, "unit_quote": quote, "unit_box": box,
    }


def continuation_unit_witness(
    index: Mapping, pair: Mapping, reviewed_units: Sequence[Mapping],
) -> dict | None:
    """Resolve one unit for an already validated pair of horizontal fragments."""
    left_id, right_id = pair["left_table_id"], pair["right_table_id"]
    left, right = index["tables"].get(left_id), index["tables"].get(right_id)
    if not left or not right or left["page"] != right["page"] or left["page"] != pair["page"]:
        return None
    continuation = _title(index, left_id, continued=True)
    roles = _year_columns(right)
    if continuation is None or set(roles) != {"nam nay", "nam truoc"}:
        return None
    right_context = index["contexts"].get(right_id) or {}
    if (
        right_context.get("scope_conflict")
        or right_context.get("scope") not in {None, continuation[1]}
    ):
        return None
    previous = []
    for table_id, table in index["tables"].items():
        if table["page"] != left["page"] - 1 or _year_columns(table) != roles:
            continue
        opening = _title(index, table_id, continued=False)
        if opening is not None and opening[:2] == continuation[:2]:
            previous.append((table_id, opening[2]))
    if len(previous) != 1:
        return None
    table_id, title = previous[0]
    proof = _opening_witness(index, table_id, title, reviewed_units)
    if proof is None:
        return None
    local_units = {
        _declared_unit(record["text"])
        for fragment_id in (left_id, right_id)
        for record in _declarations(index, fragment_id).values()
    }
    return proof if local_units <= {proof["unit"]} else None
