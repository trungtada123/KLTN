"""Describe small, verified Market SQL results with their observed values."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, localcontext

from app.contexts.market.application.price_request import fold_price_text
from app.contexts.query.application.answer_synthesis import _display_amount, _market_sql_unit
from app.contexts.query.application.answer_synthesis_evidence import _market_dimension, _symbol


_GROUP_KEYS = {"instruments.ticker", "instruments.id", "price_bars.instrument_id", "price_bars.ts"}
_PEAK = re.compile(r"\b(?:cao nhat|lon nhat|soi dong nhat|dinh|peak|max|busiest)\b")
_AVERAGE = re.compile(r"\b(?:binh quan|trung binh|average|avg|mean)\b")
_CURRENT = re.compile(r"\b(?:thuc te|phien hien tai|phien muc tieu|current|target|actual)\b")
_END = re.compile(r"\b(?:cuoi ky|moc cuoi|cuoi khoang|end|last|final)\b")
_CHANGE = re.compile(r"\b(?:thay doi|chenh lech|tang truong|sinh loi|change|return|pct|percent)\b")
_HIGHER_RETURN = re.compile(r"\btang (?:manh|nhieu) hon\b")


@dataclass(frozen=True)
class Cell:
    label: str
    kind: str
    unit: str
    value: str | Decimal
    sources: frozenset[str]
    name: str

    @property
    def search_text(self) -> str:
        return fold_price_text(f"{self.label} {self.name.replace('_', ' ')}")

    @property
    def amount(self) -> str:
        return _display_amount(self.value, self.unit) if isinstance(self.value, Decimal) else self.value


def _cells(query: dict, row: dict, lineage: dict) -> list[Cell]:
    cells = []
    for column in query.get("columns") or []:
        name, kind = column.get("name"), column.get("kind")
        raw = row.get(name)
        sources = frozenset(lineage.get(name) or ())
        if raw is None or not sources or sources == {"instruments.ticker"} or (
            raw == "VND" and sources == {"instruments.currency"}
        ):
            continue
        if kind == "number":
            try:
                value = Decimal(str(raw))
            except InvalidOperation:
                continue
            if not value.is_finite():
                continue
        else:
            value = _market_dimension(raw, kind)
            if not value:
                continue
        label = " ".join((column.get("description") or name).split()).rstrip(".:")
        unit = _market_sql_unit(column.get("unit") or "") if kind == "number" else ""
        cells.append(Cell(label, kind, unit, value, sources, name))
    return cells


def _measure(cells: list[Cell], field: str) -> list[Cell]:
    return [cell for cell in cells if cell.kind == "number" and cell.sources - _GROUP_KEYS == {field}]


def _pick(cells: list[Cell], pattern: re.Pattern) -> Cell | None:
    matches = [cell for cell in cells if pattern.search(cell.search_text)]
    return matches[0] if len(matches) == 1 else None


def _share_unit(value: str) -> bool:
    return bool(re.fullmatch(
        r"(?:co phieu|shares?)(?:\s*(?:/|per)\s*(?:phien|session|bar))?", fold_price_text(value)
    ))


def _difference(current: Cell, reference: Cell) -> Decimal:
    with localcontext() as context:
        context.prec = 40
        return Decimal(current.value) - Decimal(reference.value)


def _relative_change(current: Cell, reference: Cell) -> Decimal:
    with localcontext() as context:
        context.prec = 40
        return (_difference(current, reference) / Decimal(reference.value)) * 100


def _direction(delta: Decimal, unit: str, reference: str) -> str:
    if not delta:
        return f"bằng {reference}"
    comparison = "cao hơn" if delta > 0 else "thấp hơn"
    return f"{comparison} {reference} {_display_amount(abs(delta), unit)}"


def _single_row(question: str, ticker: str, cells: list[Cell]) -> str | None:
    dates = [cell for cell in cells if cell.kind == "date"]
    openings = _measure(cells, "price_bars.open")
    closes = _measure(cells, "price_bars.close")
    volumes = _measure(cells, "price_bars.volume")
    if len(dates) == len(openings) == len(closes) == 1 and len(cells) <= 5 and (
        "mo cua" in question and "dong cua" in question
    ):
        opening, closing = openings[0], closes[0]
        if opening.unit and opening.unit == closing.unit:
            delta = _difference(closing, opening)
            return (
                f"Phiên {dates[0].value}, {ticker} mở cửa ở {opening.amount} và đóng cửa ở {closing.amount}. "
                f"Giá đóng cửa {_direction(delta, closing.unit, 'lúc mở cửa')}."
            )
    if len(dates) == 1 and len(cells) <= 5 and (peak := _pick(volumes, _PEAK)) and (
        average := _pick(volumes, _AVERAGE)
    ) and peak != average and all(_share_unit(cell.unit) for cell in (peak, average)):
        if not (Decimal(peak.value) >= Decimal(average.value) > 0):
            return None
        change = _relative_change(peak, average)
        return (
            f"Phiên {dates[0].value} có khối lượng giao dịch cao nhất của {ticker}, "
            f"đạt {_display_amount(peak.value, 'cổ phiếu')}. "
            f"Khối lượng phiên này {_direction(change, '%', 'bình quân')} "
            f"({_display_amount(average.value, 'cổ phiếu/phiên')})."
        )
    peak, last = _pick(closes, _PEAK), _pick(closes, _END)
    if len(dates) == 2 and len(cells) <= 6 and peak and last and peak != last and peak.unit == last.unit:
        peak_day, last_day = _pick(dates, _PEAK), _pick(dates, _END)
        if peak_day and last_day and peak_day != last_day and Decimal(peak.value) >= Decimal(last.value) > 0:
            return (
                f"{ticker} đạt mức đóng cửa cao nhất {peak.amount} vào ngày {peak_day.value}. "
                f"Cuối kỳ ngày {last_day.value}, giá đóng cửa ở {last.amount}, "
                f"{_direction(_relative_change(last, peak), '%', 'đỉnh')}."
            )
    return None


def _two_rows(question: str, rows: list[tuple[str, list[Cell]]]) -> str | None:
    if len(rows) != 2 or not all(ticker for ticker, _ in rows) or rows[0][0] == rows[1][0]:
        return None
    if "khoi luong" in question and _AVERAGE.search(question):
        changes = []
        for ticker, cells in rows:
            volumes = _measure(cells, "price_bars.volume")
            average = _pick(volumes, _AVERAGE)
            actuals = [cell for cell in volumes if cell != average]
            actual = actuals[0] if len(actuals) == 1 else _pick(actuals, _CURRENT)
            if not (average and actual and Decimal(average.value) > 0
                    and all(_share_unit(cell.unit) for cell in (average, actual))):
                break
            delta = _relative_change(actual, average)
            changes.append(f"{ticker} {_direction(delta, '%', 'mức bình quân của chính mã này')}")
        if len(changes) == 2:
            return f"Khối lượng giao dịch của {changes[0]}, còn {changes[1]}."
    if "dong cua" not in question or not _CHANGE.search(question):
        return None
    price_changes = [
        _pick([cell for cell in cells if cell.unit == "%" and cell.sources - _GROUP_KEYS == {"price_bars.close"}], _CHANGE)
        for _, cells in rows
    ]
    first, second = price_changes
    if not first or not second or first.name != second.name:
        return None
    phrases = []
    changes = (Decimal(first.value), Decimal(second.value))
    for (ticker, _), delta in zip(rows, changes, strict=True):
        direction = "tăng" if delta > 0 else "giảm"
        phrases.append(f"{ticker} {direction} {_display_amount(abs(delta), '%')}" if delta else f"{ticker} đi ngang")
    summary = f"Giá đóng cửa của {phrases[0]}, còn {phrases[1]}."
    if _HIGHER_RETURN.search(question):
        if changes[0] == changes[1]:
            return f"{summary} Hai mã có cùng tỷ lệ thay đổi."
        winner, other = (0, 1) if changes[0] > changes[1] else (1, 0)
        comparison = "tăng mạnh hơn" if changes[winner] > 0 else "có tỷ lệ thay đổi cao hơn"
        return f"{summary} {rows[winner][0]} {comparison} {rows[other][0]}."
    return summary


def market_narrative(section: dict, question: str) -> str | None:
    """Render facts only, while full rows and provenance stay attached to the answer."""
    query, trace = section.get("market_query") or {}, section.get("sql_trace") or {}
    rows = query.get("rows") or []
    lineage = trace.get("column_lineage") or {}
    if (section.get("status") != "complete" or query.get("verification") != "read_only_sql_execution"
            or trace.get("status") != "COMPLETED" or not lineage or not 1 <= len(rows) <= 6):
        return None
    if any(row.get(column["name"]) is None for row in rows for column in query["columns"]
           if lineage.get(column["name"])):
        return None
    ticker_col = next((name for name, sources in lineage.items() if set(sources) == {"instruments.ticker"}), None)
    entities = (section.get("task") or {}).get("entities") or []
    single_ticker = _symbol(entities[0].get("ticker")) if len(entities) == 1 else None
    data = [(_symbol(row.get(ticker_col)) or single_ticker or "", _cells(query, row, lineage)) for row in rows]
    if not all(cells for _, cells in data) or sum(len(cells) for _, cells in data) > 22:
        return None
    intent = fold_price_text(question)
    if len(data) == 1 and data[0][0] and (summary := _single_row(intent, *data[0])):
        return summary
    if summary := _two_rows(intent, data):
        return summary
    paragraphs = []
    for ticker, cells in data:
        facts = ", ".join(f"{cell.label[:1].lower()}{cell.label[1:]} là {cell.amount}" for cell in cells)
        sentence = f"Với {ticker}, {facts}." if ticker else f"{facts[:1].upper()}{facts[1:]}."
        paragraphs.append(sentence)
    return "\n\n".join(paragraphs)
