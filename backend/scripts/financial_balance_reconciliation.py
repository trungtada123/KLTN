"""Resolve a missing balance-sheet scale from same-scope opening balances."""

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal, localcontext

from app.integrations.financial_exact_lookup import _COMMA_GROUPED_NUMBER, _NUMBER, _amount, _box
from app.integrations.financial_report_selection import fold

_BALANCE_TITLE = re.compile(r"^(?:bang can doi ke toan|bao cao tinh hinh tai chinh)\b")
_SCOPES = frozenset({"separate", "consolidated", "combined"})
_SCALE = {"vnd": Decimal(1), "million_vnd": Decimal(1_000_000)}
_MINIMUM_OPENING_AMOUNTS = 3


def _line_identity(row):
    code, label = row.get("code"), row.get("label")
    if not isinstance(code, str) or not re.fullmatch(r"\d{2,4}[a-z]?", code):
        return None
    if not isinstance(label, str):
        return None
    label = re.sub(r"<br\s*/?>", " ", label, flags=re.IGNORECASE).strip()
    label = re.sub(r"^(?:[A-Z]-|[IVXLCDM]+\.|[-–])\s+", "", label)
    label = re.sub(r"\s*\(\*{1,3}\)$", "", label)
    label = re.sub(rf"\s*\({re.escape(code)}\s*=\s*\d+(?:\s*[+−-]\s*\d+)+\)$", "", label)
    label = " ".join(fold(label).split())
    return (code, label) if label else None


def _location(row):
    if not all(isinstance(row.get(key), str) and row[key] for key in (
        "document_id", "ticker", "table_id", "source_id", "heading",
    )):
        return None
    if (
        row.get("scope") not in _SCOPES
        or row.get("statement") not in {None, "statement_of_financial_position"}
        or not _BALANCE_TITLE.match(fold(row["heading"]).lstrip(" #*_"))
        or any(type(row.get(key)) is not int or row[key] < 0 for key in ("page", "row", "col"))
        or row["page"] == 0
    ):
        return None
    if not isinstance(row.get("box"), dict) or not isinstance(row.get("table_box"), dict):
        return None
    if not _box(row["box"]) or not _box(row["table_box"]):
        return None
    cell, table = row["box"], row["table_box"]
    if any(cell[edge] < table[edge] - 0.005 for edge in ("xmin", "ymin")) or any(
        cell[edge] > table[edge] + 0.005 for edge in ("xmax", "ymax")
    ):
        return None
    return row["document_id"], row["page"], row["table_id"]


def _number(row):
    value = row.get("quote")
    if isinstance(value, str) and len(value) <= 160 and any(
        pattern.fullmatch(value) for pattern in (_NUMBER, _COMMA_GROUPED_NUMBER)
    ):
        return _amount(value)
    return None


def _opening_and_closing(rows):
    try:
        opening, closing = sorted({date.fromisoformat(row["day"]) for row in rows})
    except (KeyError, TypeError, ValueError):
        return None
    if (opening.month, opening.day, opening.year) != (1, 1, closing.year):
        return None
    opening_day, closing_day = opening.isoformat(), closing.isoformat()
    opening_rows = [row for row in rows if row["day"] == opening_day]
    closing_rows = [row for row in rows if row["day"] == closing_day]
    first_columns = {row["col"] for row in opening_rows}
    last_columns = {row["col"] for row in closing_rows}
    if (
        len(first_columns) != 1 or len(last_columns) != 1 or first_columns & last_columns
        or any(row.get("period_role") not in {None, "opening"} for row in opening_rows)
        or any(row.get("period_role") not in {None, "closing"} for row in closing_rows)
    ):
        return None
    return opening_day, opening_rows, closing_rows


def _numbered_lines(rows):
    result = {}
    codes = set()
    for row in rows:
        line, value = _line_identity(row), _number(row)
        if line is None or value is None:
            continue
        code, _ = line
        if code in codes:
            return None
        codes.add(code)
        result[line] = row, value
    return result


def reconcile_balance_units(
    target_rows: Sequence[Mapping],
    reference_rows: Sequence[Mapping],
) -> list[dict]:
    """Return recovered cells with an audit of the exact opening-scale witnesses.

    The caller has already bound every supplied row to the canonical source
    cell and local statement column. A reference must independently establish
    its unit, and three distinct positive opening balances must agree within
    one reference column. Rows already reconciled by this routine cannot be
    used as references.
    """
    if not target_rows:
        return []
    first = target_rows[0]
    place = _location(first)
    if place is None or any(
        _location(row) != place or row["ticker"] != first["ticker"] or row["scope"] != first["scope"]
        or row["heading"] != first["heading"] or row["table_box"] != first["table_box"]
        or row.get("unit") is not None for row in target_rows
    ):
        return []
    if len({row["source_id"] for row in target_rows}) != len(target_rows):
        return []
    if not (periods := _opening_and_closing(target_rows)):
        return []
    opening_day, opening_rows, closing_rows = periods
    opening_lines = _numbered_lines(opening_rows)
    closing_lines = _numbered_lines(closing_rows)
    if not opening_lines or not closing_lines:
        return []
    paired_lines = {
        line for line in opening_lines.keys() & closing_lines.keys()
        if opening_lines[line][0]["row"] == closing_lines[line][0]["row"]
    }

    references = defaultdict(list)
    target_hash = first.get("document_sha256")
    for row in reference_rows:
        if not (reference_place := _location(row)):
            continue
        if (
            row["document_id"] != first["document_id"] and row["ticker"] == first["ticker"]
            and (not target_hash or row.get("document_sha256") != target_hash)
            and row["scope"] == first["scope"] and row.get("day") == opening_day
            and row.get("period_role") in {None, "opening"} and row.get("unit") in _SCALE
            and not row.get("unit_reconciliation")
        ):
            references[(*reference_place, row["col"])].append(row)

    supported = []
    with localcontext() as context:
        context.prec = 170
        for column in references.values():
            if not (reference_lines := _numbered_lines(column)):
                continue
            matches = sorted(paired_lines & reference_lines.keys())
            positive = [
                line for line in matches
                if min(opening_lines[line][1], reference_lines[line][1]) > 0
            ]
            if len({opening_lines[line][1] for line in positive}) < _MINIMUM_OPENING_AMOUNTS:
                continue
            if len({reference_lines[line][0]["unit"] for line in matches}) != 1:
                return []
            units = [
                unit for unit, factor in _SCALE.items() if all(
                    opening_lines[line][1] * factor
                    == reference_lines[line][1] * _SCALE[reference_lines[line][0]["unit"]]
                    for line in matches
                )
            ]
            if len(units) != 1:
                return []
            supported.append((units[0], column[0]["document_id"], positive, reference_lines))

    if len({item[0] for item in supported}) != 1:
        return []
    unit, reference_document, witnesses, mapped = min(
        supported, key=lambda item: (-len(item[2]), item[1]),
    )
    proof = {
        "reason": "SAME_SCOPE_OPENING_BALANCES",
        "opening_day": opening_day,
        "reference_document_id": reference_document,
        "reference_document_sha256": mapped[witnesses[0]][0].get("document_sha256"),
        "witnesses": [{
            "row_code": code,
            "opening_source_id": opening_lines[code, label][0]["source_id"],
            "opening_quote": opening_lines[code, label][0]["quote"],
            "reference_source_id": mapped[code, label][0]["source_id"],
            "reference_quote": mapped[code, label][0]["quote"],
            "reference_unit": mapped[code, label][0]["unit"],
        } for code, label in witnesses],
    }
    return [
        {**row, "unit": unit, "unit_reconciliation": proof}
        for row in target_rows if _line_identity(row) in paired_lines and _number(row) is not None
    ]
