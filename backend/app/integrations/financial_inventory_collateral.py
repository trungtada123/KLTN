"""Pair inventory totals with dated collateral amounts in the same pinned note."""

import json
import re
from dataclasses import dataclass
from datetime import date
from uuid import uuid4

from app.contexts.query.application.inventory_collateral_intent import (
    COLLATERAL_INVENTORY,
    TOTAL_INVENTORY,
)
from app.integrations.financial_narrative_source import _passage_box, _registry
from app.integrations.financial_report_selection import catalog_report_scope, fold
from app.integrations.financial_reports import ExactTurn

_DAY = r"\d{1,2}/\d{1,2}/20\d{2}"
_AMOUNT = r"(?:\d{1,3}(?:\.\d{3})+|\d{1,3}(?:,\d{3})+|\d{1,18})"
_HEADER = re.compile(rf"\s*({_DAY})\s*\(\s*(?:vnd|dong)\s*\)\s*")
_SECTION = re.compile(r"\s*(\d+(?:\.\d+)+)\.?\s+hang ton kho\s*")
_NOTE = re.compile(
    r"\s*(?P<current>gia\s+tri\s+hang\s+ton\s+kho\s+(?:duoc\s+)?dung\s+de\s+"
    r"(?:the\s+chap\s*,\s*cam\s+co|cam\s+co\s*,\s*the\s+chap|the\s+chap|cam\s+co)\s+"
    rf"(?:cho\s+)?cac\s+khoan\s+vay\s+tai\s+ngay\s+(?P<day>{_DAY})\s+la\s+"
    rf"(?P<amount>{_AMOUNT})\s+(?:vnd|dong))\s*"
    rf"\(\s*(?P<prior>tai\s+ngay\s+(?P<prior_day>{_DAY})\s+la\s+"
    rf"(?P<prior_amount>{_AMOUNT})\s+(?:vnd|dong))\s*\)\.?\s*"
)


@dataclass(frozen=True, slots=True)
class InventoryOperand:
    kind: str
    day: date
    amount: int
    amount_quote: str
    heading: str
    section_ref: str
    citation: dict
    box: dict


def _date(text: str) -> date:
    day, month, year = map(int, text.split("/"))
    return date(year, month, day)


def _amount(text: str) -> int:
    return int(re.sub(r"[.,]", "", text))


def _span(unit: dict) -> tuple[int, int] | None:
    anchor = unit.get("grounding") or {}
    span = anchor.get("range") or {}
    left, right = span.get("start"), span.get("end")
    box = anchor.get("box") or {}
    if (
        anchor.get("page") == unit.get("page") and type(left) is int and type(right) is int
        and left <= right and all(type(box.get(key)) in {int, float}
                                  for key in ("xmin", "xmax", "ymin", "ymax"))
        and 0 <= box["xmin"] < box["xmax"] <= 1 and 0 <= box["ymin"] < box["ymax"] <= 1
    ):
        return left, right
    return None


def _adjacent(left, right):
    return bool(
        left.get("page") == right.get("page")
        and (a := _span(left)) and (b := _span(right)) and 0 <= b[0] - a[1] <= 12
    )


def _table_totals(heading, section, table, cells):
    """Only select totals in columns bound by the table's own date/unit headers."""
    table_id, page = table["source_unit_id"], table["page"]
    left, right = _span(table)
    index = {}
    for cell in cells:
        address = cell.get("table") or {}
        if cell.get("block_id") != table_id or cell.get("page") != page:
            continue
        if (
            address.get("table_id") != table_id or not (span := _span(cell))
            or not left <= span[0] <= span[1] <= right
            or cell.get("cell_id") != cell.get("source_unit_id")
            or any(type(address.get(key)) is not int for key in ("row", "col"))
        ):
            return {}
        key = address["row"], address["col"]
        if key in index:
            return {}
        index[key] = cell
    total_rows = [row for (row, col), cell in index.items() if col == 0 and row >= 2
                  and fold(cell["text"].strip()) in {"cong", "tong cong", "tong"}]
    if len(total_rows) != 1:
        return {}
    totals = {}
    for (row, col), header in index.items():
        if row != 0 or col <= 0 or not (match := _HEADER.fullmatch(fold(header["text"]))):
            continue
        day = _date(match[1])
        subheader = index.get((1, col), {})
        value_cell = index.get((total_rows[0], col), {})
        if (
            day in totals or fold(subheader.get("text", "").strip()) != "gia goc"
            or not (amount := _AMOUNT_MATCH.fullmatch(value_cell.get("text", "").strip()))
        ):
            return {}
        quote = amount[0]
        totals[day] = InventoryOperand(
            "total", day, _amount(quote), quote, heading, section,
            {"source_id": value_cell["source_unit_id"], "page": page, "quote": quote,
             "table_id": table_id, "row": total_rows[0], "col": col},
            value_cell["grounding"]["box"],
        )
    return totals


_AMOUNT_MATCH = re.compile(_AMOUNT)


def _pledged_values(heading, section, note):
    raw = note["text"]
    normalized = fold(raw)
    if len(raw) != len(normalized) or not (match := _NOTE.fullmatch(normalized)):
        return {}
    dates = [_date(match["day"]), _date(match["prior_day"])]
    if dates[0] <= dates[1]:
        return {}
    values = {}
    for day, group, amount in zip(
        dates, ("current", "prior"), ("amount", "prior_amount"), strict=True,
    ):
        if not (box := _passage_box(note, *match.span(group))):
            return {}
        quote = raw[slice(*match.span(amount))]
        values[day] = InventoryOperand(
            "pledged", day, _amount(quote), quote, heading, section,
            {"source_id": f"inventory-collateral-{note['source_unit_id']}-{day.isoformat()}",
             "page": note["page"], "quote": raw.strip()}, box,
        )
    return values


def _inventory_note_values(document_id, rows):
    main, cells = [], []
    for line in rows:
        unit = json.loads(line)
        if unit.get("source_document_id") != document_id:
            continue
        if unit.get("source_type") in {"text", "table"} and _span(unit):
            main.append(unit)
        elif unit.get("source_type") == "table_cell":
            cells.append(unit)
    # Prove scope-independent accounting meaning by adjacency in the registered
    # source, rather than assuming a page number or note number for an issuer.
    main.sort(key=lambda unit: (unit["page"], _span(unit)[0]))
    matches = []
    for heading, table, note in zip(main, main[1:], main[2:], strict=False):
        if (
            heading["source_type"] != "text" or table["source_type"] != "table"
            or note["source_type"] != "text" or not _adjacent(heading, table)
            or not _adjacent(table, note)
            or not (section := _SECTION.fullmatch(fold(heading["text"])))
        ):
            continue
        totals = _table_totals(heading["text"], section[1], table, cells)
        pledged = _pledged_values(heading["text"], section[1], note)
        if len(pledged) != 2 or set(totals) != set(pledged):
            continue
        if any(not 0 <= pledged[day].amount <= totals[day].amount or not totals[day].amount
               for day in totals):
            continue
        matches.append({
            (value.kind, value.day): value for value in (*totals.values(), *pledged.values())
        })
    return matches[0] if len(matches) == 1 else {}


def publish_inventory_operand(
    reports, owner, document, *, kind, day, scope, section_ref, allow_opening_label,
):
    exact = getattr(reports, "_exact", None)
    confirmed_scope = catalog_report_scope(
        document.get("period") or "", document.get("report_scope"),
    )
    if exact is None or not confirmed_scope or scope not in {"unspecified", confirmed_scope}:
        return None
    if not (registered := _registry(exact, document)):
        return None
    values = _inventory_note_values(*registered)
    selected = values.get((kind, day))
    if selected is None and allow_opening_label and (day.month, day.day) == (12, 31):
        # Opening may be printed as January 1 instead of the prior year end.
        selected = values.get((kind, date(day.year + 1, 1, 1)))
    if selected is None or section_ref and section_ref != selected.section_ref:
        return None
    pdf = exact.registered_pdf(document)
    exact.pdf(pdf)
    label = COLLATERAL_INVENTORY if kind == "pledged" else TOTAL_INVENTORY
    amount = f"{selected.amount:,}".replace(",", ".")
    answer = f"{label} tại ngày {selected.day:%d/%m/%Y} là {amount} đồng."
    identifier = selected.citation["source_id"]
    doc_id = document["document_id"]
    turn_id = uuid4().hex
    public = {
        "turn_id": turn_id, "document_id": doc_id, "revision": 1, "status": "draft",
        "report_title": document.get("title"), "report_period": document.get("period"),
        "answer": answer, "options": [], "citations": [selected.citation],
        "publication_validation": {"valid": True, "source_id": identifier},
    }
    source = {**pdf, "page": selected.citation["page"], "box": selected.box}
    public = reports._save(turn_id, ExactTurn(owner, doc_id, {identifier: source}, public))
    proof = {
        "kind": "registered_note_amount" if kind == "pledged" else "registered_source_cell",
        "label": label, "value": str(selected.amount), "quote": selected.amount_quote,
        "unit": "vnd",
        "day": selected.day.isoformat(), "period_start": None, "scope": confirmed_scope,
        "ticker": document["ticker"], "document_id": doc_id, "document_sha256": document["sha256"],
        "report_title": document.get("title"), "heading": selected.heading,
        "section_ref": selected.section_ref,
        **{key: val for key, val in selected.citation.items() if key != "quote"},
    }
    return public, proof
