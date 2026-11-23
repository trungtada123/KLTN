"""Verify an issuer's original and adjusted same-period figures from its disclosure."""

import calendar
import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from html import unescape
from uuid import uuid4

from app.integrations.financial_exact_lookup import _format_amount
from app.integrations.financial_publication_validator import fold, printed_metric_names
from app.integrations.financial_report_selection import catalog_report_scope
from app.integrations.financial_reports import ExactTurn, _ensure_waiting, _registered_artifact

_CHANGE = re.compile(r"(?:muc )?(?:bien dong|chenh lech|thay doi)")
_PERCENT = re.compile(r"(?:ty le )?(?:bien dong|chenh lech|thay doi)(?: ty le)?")
_CAPTION = re.compile(
    r"(?:giai trinh|thuyet minh)\b.*?\bquy\s+(iv|iii|ii|i|[1-4])\s+(?:nam )?(20\d{2})"
    r"\b.*?\bso voi cung ky nam truoc\b"
)
_BRIDGE = re.compile(
    r"\b(?:(?:chung toi|cong ty|doanh nghiep|tap doan) (?:da )?|da )"
    r"(?:dieu chinh(?: lai)?|trinh bay lai|tinh lai)\s+(?:cac )?so lieu cung ky"
    r"(?: cua)? nam (20\d{2})\b.*?\btheo (?:dung )?(?:cung|tuong tu) (?:mot )?phuong phap"
    r"(?: ke toan| hop nhat)?(?: nhu| voi)? nam (20\d{2})\b"
)
_REASON = re.compile(
    r"\bthay doi\b.{0,55}\bphuong phap (?:ke toan|hop nhat)\b.*?"
    r"\b(?:dan den|anh huong|tac dong)\b"
)
_UNCONFIRMED = re.compile(r"\b(?:khong|chua|se|co the|neu|gia su|du kien|de xuat|xem xet)\b")
_UNIT = re.compile(r"\b(?:dvt|don vi tinh) (ty dong|trieu dong|nghin dong|dong|vnd)\b")
_AMOUNT = re.compile(r"(?:\d{1,3}(?:\.\d{3}){1,7}|\d{1,3}(?:,\d{3}){1,7}|\d{1,24})")
_RATE = re.compile(r"[+-]?\d+(?:[,.]\d{1,4})?\s*%")
_QUARTERS = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "1": 1, "2": 2, "3": 3, "4": 4}
_UNITS = {
    "ty dong": "tỷ đồng",
    "trieu dong": "triệu đồng",
    "nghin dong": "nghìn đồng",
    "dong": "đồng",
    "vnd": "đồng",
}


@dataclass(frozen=True)
class ComparisonBasis:
    table: dict
    label: str
    unit: str
    amounts: tuple[Decimal, Decimal, Decimal, Decimal]
    cells: tuple[dict, ...]


def _plain(value):
    return unescape(re.sub(r"<[^>]+>", " ", str(value)))


def _metric_names(value):
    names = printed_metric_names(_plain(value))
    net_sales = {
        "doanh thu thuan",
        "doanh thu thuan ve ban hang va cung cap dich vu",
        "net_sales",
        "net_revenue",
    }
    if names & net_sales:
        names.update(net_sales)
    return names


def _position(unit):
    grounding = unit.get("grounding") or {}
    span = grounding.get("range") or {}
    box = grounding.get("box") or {}
    if (
        type(unit.get("page")) is not int
        or unit["page"] != grounding.get("page")
        or not all(type(span.get(k)) is int for k in ("start", "end"))
        or span["start"] >= span["end"]
        or not all(type(box.get(k)) in {int, float} for k in ("xmin", "ymin", "xmax", "ymax"))
        or not (0 <= box["xmin"] < box["xmax"] <= 1 and 0 <= box["ymin"] < box["ymax"] <= 1)
    ):
        return None
    return span["start"], span["end"]


def _registered_cell(registry, table, cell):
    source = registry.get(cell["id"])
    address = {key: cell[key] for key in ("row", "col", "rowspan", "colspan")}
    if (
        source
        and source.get("source_type") == "table_cell"
        and source.get("page") == table["page"]
        and source.get("block_id") == table["table_id"]
        and source.get("cell_id") == cell["id"]
        and source.get("table") == {"table_id": table["table_id"], **address}
        and source.get("text") == cell["markdown"]
        and source.get("grounding") == cell["grounding"]
        and (position := _position(source))
    ):
        start, end = _position(table)
        if start <= position[0] < position[1] <= end:
            return source
    return None


def _printed_number(text, *, percent=False):
    text = _plain(text).strip().replace("−", "-")
    if percent:
        return Decimal(text[:-1].strip().replace(",", ".")) if _RATE.fullmatch(text) else None
    parenthesized = text.startswith("(") and text.endswith(")")
    negative = text.startswith("-") or parenthesized
    clean = text[1:-1].strip() if parenthesized else text[1:] if text[:1] in {"-", "+"} else text
    if not _AMOUNT.fullmatch(clean):
        return None
    amount = Decimal(re.sub(r"[.,]", "", clean))
    return -amount if negative else amount


def _comparison_columns(cells, quarter, year, accumulated):
    headers = {cell["col"]: cell for cell in cells if cell["row"] == 1 and cell["colspan"] == 1}
    first_row = [cell for cell in cells if cell["row"] == 0]
    units = [
        (cell, _UNITS[match[1]])
        for cell in first_row
        if (match := _UNIT.search(fold(_plain(cell["markdown"]))))
    ]
    if len(units) != 1 or not any(
        cell["col"] == 0 and fold(_plain(cell["markdown"])) == "chi tieu" for cell in first_row
    ):
        return None
    candidates = []
    for col, cell in headers.items():
        if col == 0 or fold(_plain(cell["markdown"])) != f"nam {year}":
            continue
        block = [headers.get(index) for index in range(col, col + 4)]
        if any(item is None for item in block):
            continue
        prior, delta, rate = (_plain(item["markdown"]) for item in block[1:])
        if (
            fold(prior) != f"nam {year - 1}"
            or not _CHANGE.fullmatch(fold(delta))
            or "%" not in rate
            or not _PERCENT.fullmatch(fold(rate))
        ):
            continue
        group_cells = sorted(
            (item for item in first_row if col <= item["col"] < col + 4),
            key=lambda item: item["col"],
        )
        if any(item["col"] + item["colspan"] > col + 4 for item in group_cells):
            continue
        group = fold(" ".join(_plain(item["markdown"]) for item in group_cells))
        group = _UNIT.sub("", group).strip()
        is_ytd = group == "luy ke"
        is_quarter = any(
            group == f"quy {token}" and value == quarter for token, value in _QUARTERS.items()
        )
        if (accumulated and is_ytd) or (not accumulated and is_quarter):
            candidates.append((col, units[0][1], [*block, units[0][0], *group_cells]))
    return candidates[0] if len(candidates) == 1 else None


def _basis(table, registry, names, quarter, year, accumulated):
    if not (header := _comparison_columns(table["cells"], quarter, year, accumulated)):
        return None
    col, unit, headers = header
    cells = table["cells"]
    labels = [
        cell
        for cell in cells
        if cell["col"] == 0 and cell["row"] >= 2 and _metric_names(cell["markdown"]) & names
    ]
    if len(labels) != 1:
        return None
    label = labels[0]
    row = [cell for cell in cells if cell["row"] == label["row"] and col <= cell["col"] < col + 4]
    row.sort(key=lambda cell: cell["col"])
    if [cell["col"] for cell in row] != list(range(col, col + 4)) or any(
        cell["rowspan"] != 1 or cell["colspan"] != 1 for cell in row
    ):
        return None
    checked = []
    for cell in [*row, label, *headers]:
        if cell["markdown"].strip():
            if (source := _registered_cell(registry, table, cell)) is None:
                return None
            checked.append(source)
    amounts = tuple(
        _printed_number(cell["markdown"], percent=index == 3) for index, cell in enumerate(row)
    )
    current, prior, delta, rate = amounts
    if current is None or prior is None or delta is None or rate is None or prior <= 0:
        return None
    tolerance = 1 if unit != "đồng" else 0
    difference = current - prior
    computed = (difference / prior * 100).quantize(rate, rounding=ROUND_HALF_UP)
    if (
        abs(difference - delta) > tolerance
        or computed != rate
        or delta.compare(0) != difference.compare(0)
    ):
        return None
    return ComparisonBasis(
        table, label["markdown"], unit, (current, prior, delta, rate), tuple(checked)
    )


def _requested_period(task):
    window = task.time_scope
    start, end = window.start, window.end
    if not start or not end or start.year < 2:
        return None
    if (
        start.year != end.year
        or end.month % 3
        or end.day != calendar.monthrange(end.year, end.month)[1]
    ):
        return None
    quarter = end.month // 3
    is_quarter = start == date(end.year, end.month - 2, 1)
    is_ytd = start == date(end.year, 1, 1)
    if not (is_quarter or is_ytd):
        return None
    duration = (
        (start, end),
        (start.replace(year=start.year - 1), end.replace(year=end.year - 1)),
    )
    if any((item.start, item.end) not in duration or item.date for item in window.intervals):
        return None
    accumulated = is_ytd and (
        quarter != 1 or "luy ke" in fold(window.expression or task.interpreted_question)
    )
    return quarter, end.year, accumulated


def _asserted_match(pattern, source):
    text = fold(source["text"])
    match = pattern.search(text)
    return match if match and not _UNCONFIRMED.search(text, 0, match.end()) else None


def _registered_pairs(registry, tables, year, quarter, scope):
    """Find a caption, original table, cause, adjustment bridge and revised table in order."""
    groups = {}
    for source in registry.values():
        if source.get("source_type") in {"text", "table"} and _position(source):
            groups.setdefault(source["page"], []).append(source)
    for units in groups.values():
        _ensure_waiting()
        units.sort(key=_position)
        for index, bridge in enumerate(units):
            if bridge["source_type"] != "text" or index < 2 or index + 1 == len(units):
                continue
            match = _asserted_match(_BRIDGE, bridge)
            if not match or tuple(map(int, match.groups())) != (year - 1, year):
                continue
            reason, after = units[index - 1], units[index + 1]
            if reason["source_type"] != "text" or not _asserted_match(_REASON, reason):
                continue
            if (
                after["source_type"] != "table"
                or (before := units[index - 2])["source_type"] != "table"
            ):
                continue
            if index < 4 or (caption := units[index - 3])["source_type"] != "text":
                continue
            title = units[index - 4]
            match = _CAPTION.search(fold(caption["text"]))
            if not match or (_QUARTERS[match[1]], int(match[2])) != (quarter, year):
                continue
            scope_phrase = {"separate": "rieng", "consolidated": "hop nhat"}.get(scope)
            if (
                title["source_type"] != "text"
                or not scope_phrase
                or f"bao cao tai chinh {scope_phrase}" not in fold(title["text"])
                or catalog_report_scope(title["text"]) != scope
            ):
                continue
            if any(
                _position(a)[1] > _position(b)[0]
                for a, b in zip(
                    (title, caption, before, reason, bridge),
                    (caption, before, reason, bridge, after),
                    strict=True,
                )
            ):
                continue
            originals = tables.get(before["source_unit_id"]), tables.get(after["source_unit_id"])
            if all(
                table and table["grounding"] == source["grounding"]
                for table, source in zip(originals, (before, after), strict=True)
            ):
                yield *originals, caption, reason, bridge


def _find(registry, tables, names, quarter, year, accumulated, scope):
    matches = []
    for first, second, caption, reason, bridge in _registered_pairs(
        registry, tables, year, quarter, scope
    ):
        original = _basis(first, registry, names, quarter, year, accumulated)
        adjusted = _basis(second, registry, names, quarter, year, accumulated)
        if (
            original
            and adjusted
            and _metric_names(original.label) & _metric_names(adjusted.label)
            and original.unit == adjusted.unit
            and original.amounts[0] == adjusted.amounts[0]
        ):
            matches.append((original, adjusted, caption, reason, bridge))
    return matches[0] if len(matches) == 1 else None


def _basis_summary(basis, name, prior_year):
    _, prior, delta, rate = basis.amounts
    direction = "tăng" if delta > 0 else "giảm" if delta < 0 else "không đổi"
    percentage = format(abs(rate), "f").replace(".", ",")
    comparison = (
        f"{direction} {_format_amount(abs(delta))} {basis.unit} ({percentage}%)"
        if delta
        else direction
    )
    return (
        f"{name} năm {prior_year} là {_format_amount(prior)} {basis.unit}. "
        f"So với mức này, chỉ tiêu {comparison}."
    )


def answer_reported_comparison_bases(reports, owner, document, task) -> dict | None:
    """Publish two verified comparative bases, or leave the requested comparison unanswered."""
    scope = catalog_report_scope(document.get("period") or "", document.get("catalog_scope"))
    constraints = task.constraints
    document_id = document["document_id"]
    if (
        reports._exact is None
        or len(task.metrics) != 1
        or not (period := _requested_period(task))
        or constraints.scope not in {"unspecified", scope}
        or constraints.document_id not in {None, document_id}
        or constraints.column
        or constraints.row_code
        or constraints.section_ref
        or constraints.table not in {None, "notes"}
    ):
        return None
    quarter, year, accumulated = period
    try:
        workspace, entry, _ = reports._evidence_catalog(document_id)
        if entry["pdf_sha256"] != document["sha256"]:
            return None
        table_rows = json.loads(_registered_artifact(workspace, entry, "tables_path", ".json"))[
            "tables"
        ]
        source_rows = [
            json.loads(line)
            for line in _registered_artifact(
                workspace, entry, "registry_path", ".jsonl"
            ).splitlines()
        ]
        registry = {row["source_unit_id"]: row for row in source_rows}
        tables = {row["table_id"]: row for row in table_rows}
        if (
            len(registry) != len(source_rows)
            or len(tables) != len(table_rows)
            or any(row["source_document_id"] != entry["source_document_id"] for row in source_rows)
        ):
            return None
        match = _find(
            registry, tables, _metric_names(task.metrics[0]), quarter, year, accumulated, scope
        )
        if match is None:
            return None
        if constraints.unit:
            wanted = fold(constraints.unit)
            if constraints.unit.strip() != "%" and wanted not in {
                "phan tram",
                "percent",
                "percentage",
            }:
                printed = fold(match[0].unit)
                if wanted not in {printed, printed.replace("dong", "vnd")}:
                    return None
        pdf = reports._exact.registered_pdf(document)
        reports._exact.pdf(pdf)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        return None

    original, adjusted, caption, reason, bridge = match
    period_label = (
        f"lũy kế đến hết quý {quarter}/{year}" if accumulated else f"quý {quarter}/{year}"
    )
    answer = (
        f"{_plain(original.label)} {period_label} là "
        f"{_format_amount(original.amounts[0])} {original.unit}.\n\n"
        f"- {_basis_summary(original, 'Số báo cáo ban đầu', year - 1)}\n"
        f"- {_basis_summary(adjusted, 'Số đã điều chỉnh để so sánh', year - 1)}\n\n"
        f"Báo cáo giải thích rằng “{' '.join(reason['text'].split())}” "
        f"Số cùng kỳ {year - 1} ở bảng thứ hai được điều chỉnh theo phương pháp áp dụng năm {year}."
    )
    sources, citations = {}, []
    for source, table, label in (
        *(
            (source, basis.table, f"{name} · {position}")
            for basis, name in ((original, "Công bố ban đầu"), (adjusted, "Sau điều chỉnh"))
            for source, position in zip(
                basis.cells[:4],
                (str(year), str(year - 1), "Chênh lệch", "Tỷ lệ"),
                strict=True,
            )
        ),
        (reason, None, "Lý do hai cơ sở so sánh khác nhau"),
        (bridge, None, "Cơ sở điều chỉnh số cùng kỳ"),
    ):
        identity, page = source["source_unit_id"], source["page"]
        address = source.get("table") or {}
        citation = {
            "source_id": identity,
            "page": page,
            "quote": source["text"].strip(),
            "metric": label,
        }
        citation.update({key: address[key] for key in ("row", "col", "table_id") if key in address})
        citations.append(citation)
        sources[identity] = {**pdf, "page": page, "box": source["grounding"]["box"]}
        if table:
            sources[identity]["table_box"] = table["grounding"]["box"]
    turn_id = uuid4().hex
    return reports._save(
        turn_id,
        ExactTurn(
            owner,
            document_id,
            sources,
            dict(
                turn_id=turn_id,
                document_id=document_id,
                revision=1,
                status="draft",
                document_sha256=document["sha256"],
                report_title=document.get("title"),
                report_period=document.get("period"),
                answer=answer,
                options=[],
                citations=citations,
                publication_validation={"valid": True, "source_ids": list(sources)},
                request_context={"answer_path": "registered_comparison_bases"},
                comparison_proof={
                    "start": task.time_scope.start.isoformat(),
                    "end": task.time_scope.end.isoformat(),
                    "prior_start": task.time_scope.start.replace(year=year - 1).isoformat(),
                    "prior_end": task.time_scope.end.replace(year=year - 1).isoformat(),
                    "scope": scope,
                    "unit": original.unit,
                    "caption_source_id": caption["source_unit_id"],
                    "reason_source_id": reason["source_unit_id"],
                    "adjustment_source_id": bridge["source_unit_id"],
                    "bases": [
                        {
                            "basis": name,
                            "table_id": basis.table["table_id"],
                            "current": str(basis.amounts[0]),
                            "prior": str(basis.amounts[1]),
                            "delta": str(basis.amounts[2]),
                            "percent": str(basis.amounts[3]),
                            "cell_source_ids": [
                                source["source_unit_id"] for source in basis.cells[:4]
                            ],
                            "context_source_ids": list(
                                dict.fromkeys(
                                    source["source_unit_id"] for source in basis.cells[4:]
                                )
                            ),
                        }
                        for name, basis in (("published", original), ("comparable", adjusted))
                    ],
                },
            ),
        ),
    )
