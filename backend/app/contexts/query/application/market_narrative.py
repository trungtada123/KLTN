"""Describe verified Market SQL results with their observed values."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, time
from decimal import Decimal, InvalidOperation, localcontext

from app.contexts.market.application.price_request import fold_price_text
from app.contexts.query.application.answer_synthesis import _display_amount, _market_sql_unit
from app.contexts.query.application.answer_synthesis_evidence import (
    _MARKET_TZ,
    _iso,
    _market_dimension,
    _number,
    _symbol,
)

_GROUP_KEYS = {"instruments.ticker", "instruments.id", "price_bars.instrument_id", "price_bars.ts"}
_PEAK = re.compile(r"\b(?:cao nhat|lon nhat|soi dong nhat|dinh|peak|max|busiest)\b")
_AVERAGE = re.compile(r"\b(?:binh quan|trung binh|average|avg|mean)\b")
_CURRENT = re.compile(r"\b(?:thuc te|phien hien tai|phien muc tieu|current|target|actual)\b")
_START = re.compile(r"\b(?:dau ky|dau tien|dau khoang|start|first)\b")
_END = re.compile(r"\b(?:cuoi ky|moc cuoi|cuoi khoang|cuoi cung|end|last|final)\b")
_CHANGE = re.compile(r"\b(?:thay doi|chenh lech|tang truong|sinh loi|change|return|pct|percent)\b")
_HIGHER_RETURN = re.compile(r"\btang (?:manh|nhieu) hon\b")
_SESSION_DIRECTION = re.compile(r"\b(?:tang|giam|dung gia|bien dong|thay doi|chenh lech|direction|change|delta)\b")
_PRICE_COMPARISON = re.compile(r"\b(?:so sanh|doi chieu|compare)\b")
_DETAILED_PRICE_REQUEST = re.compile(
    r"\b(?:(?:tung|moi|hang) (?:ngay|phien|gio|phut)|(?:dang|thanh|lap) bang|"
    r"bang (?:so lieu|gia)|liet ke|danh sach|bieu do|"
    r"cao nhat|thap nhat|binh quan|trung binh|vi sao|tai sao|"
    r"each (?:day|session)|daily table|average|maximum|minimum|intraday)\b"
)
_PRICE_EXPLANATION = re.compile(
    r"\b(?:vi sao|tai sao|giai thich|nguyen nhan)\b.{0,75}\b"
    r"(?:gia|dien bien|bien dong|tang|giam)\b|\b(?:nguyen nhan|do tin nao)\b"
)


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
    observed_volumes = _measure(cells, "price_bars.volume")
    volumes = [cell for cell in observed_volumes if _share_unit(cell.unit)]
    if len(dates) == len(openings) == len(closes) == 1 and len(cells) <= 5 and (
        "phien" in question and "mo cua" in question and "dong cua" in question
    ):
        opening, closing = openings[0], closes[0]
        extra = [cell for cell in cells if cell not in (opening, closing, *dates)]
        is_open_close = frozenset({"price_bars.open", "price_bars.close"})
        exchange = next((cell for cell in extra if cell.sources == {"instruments.exchange"}), None)
        if (ticker and opening.unit and opening.unit == closing.unit
                and not any(_AVERAGE.search(cell.search_text) or _PEAK.search(cell.search_text)
                            for cell in (opening, closing))
                and all(cell.sources - _GROUP_KEYS == is_open_close and _SESSION_DIRECTION.search(cell.search_text)
                        for cell in extra if cell != exchange)):
            delta = _difference(closing, opening)
            subject = f"{ticker} trên {exchange.value}" if exchange else ticker
            return (
                f"Phiên {dates[0].value}, {subject} mở cửa ở {opening.amount} và đóng cửa ở {closing.amount}. "
                f"Giá đóng cửa {_direction(delta, closing.unit, 'lúc mở cửa')}."
            )
    average = _pick(volumes, _AVERAGE)
    peak = _pick(volumes, _PEAK)
    if not peak and average and _PEAK.search(question):
        candidates = [cell for cell in volumes if cell != average and _share_unit(cell.unit)]
        peak = candidates[0] if len(candidates) == 1 else None
    if len(dates) == 1 and peak and average and peak != average and all(
        _share_unit(cell.unit) for cell in (peak, average)
    ):
        extras = [cell for cell in cells if cell not in (peak, average, *dates)]
        if (not Decimal(peak.value) >= Decimal(average.value) > 0
                or any(cell not in observed_volumes or cell.unit != "%" for cell in extras)):
            return None
        change = _relative_change(peak, average)
        who = f" của {ticker}" if ticker else ""
        baseline = _display_amount(average.value, "cổ phiếu/phiên")
        return (
            f"Phiên {dates[0].value} có khối lượng giao dịch cao nhất{who}, "
            f"đạt {_display_amount(peak.value, 'cổ phiếu')}. "
            f"Khối lượng phiên này {_direction(change, '%', 'mức bình quân ' + baseline)}."
        )
    closing_prices = [cell for cell in closes if cell.unit and cell.unit != "%"]
    peak, last = _pick(closing_prices, _PEAK), _pick(closing_prices, _END)
    if peak and not last and len(closing_prices) == 2 and _PEAK.search(question):
        last = next(cell for cell in closing_prices if cell != peak)
    if 1 <= len(dates) <= 2 and len(cells) <= 5 and peak and last and peak != last and peak.unit == last.unit:
        peak_day = _pick(dates, _PEAK)
        last_day = (
            next((cell for cell in dates if cell != peak_day), None)
            if peak_day else _pick(dates, _END)
        )
        extra = [cell for cell in cells if cell not in (peak, last, *dates)]
        if ((last_day or len(dates) == 1) and Decimal(peak.value) >= Decimal(last.value) > 0
                and all(cell.sources - _GROUP_KEYS == {"price_bars.close"}
                        and (cell.unit == "%" or cell.kind == "boolean") for cell in extra)):
            peak_when = f" vào ngày {peak_day.value}" if peak_day else " trong giai đoạn"
            end_when = f" ngày {last_day.value}" if last_day else ""
            subject = f"{ticker} đạt mức đóng cửa cao nhất" if ticker else "Mức đóng cửa cao nhất là"
            return (
                f"{subject} {peak.amount}{peak_when}. "
                f"Cuối kỳ{end_when}, giá đóng cửa ở {last.amount}, "
                f"{_direction(_relative_change(last, peak), '%', 'đỉnh')}."
            )
    return None


def _two_rows(question: str, rows: list[tuple[str, list[Cell]]]) -> str | None:
    if len(rows) != 2 or not all(ticker for ticker, _ in rows) or rows[0][0] == rows[1][0]:
        return None
    first_dates, second_dates = ([cell.value for cell in cells if cell.kind == "date"] for _, cells in rows)
    if first_dates != second_dates:
        return None
    if "khoi luong" in question and _AVERAGE.search(question):
        changes = []
        for ticker, cells in rows:
            volumes = [cell for cell in _measure(cells, "price_bars.volume") if _share_unit(cell.unit)]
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


def _session_date(value: object) -> str | None:
    if day := _iso(value, day=True):
        return day
    if stamp := _iso(value):
        local = datetime.fromisoformat(stamp).astimezone(_MARKET_TZ)
        if local.time() == time.min:
            return local.date().isoformat()
    return None


def _period_session_columns(table: dict, trace: dict, lineage: dict) -> tuple | None:
    """Identify comparable dates and closing values in series or grouped SQL output."""
    roles = trace.get("same_session_columns") or {}
    columns = table["columns"]
    if roles.get("measure") == "price_bars.close" and {"ticker", "day", "metric"} <= roles.keys():
        ticker, day, close = (roles[role] for role in ("ticker", "day", "metric"))
        currency = roles.get("currency")
        if (
            set(lineage.get(day) or ()) == {"price_bars.ts"}
            and set(lineage.get(close) or ()) == {"price_bars.close"}
            and all(column["name"] in {ticker, day, close, currency} for column in columns)
        ):
            return ticker, currency, [(day, close)]
        return None

    if len(table["rows"]) != 2:
        return None
    ticker = next((name for name, sources in lineage.items()
                   if set(sources) == {"instruments.ticker"}), None)
    currency = next((name for name, sources in lineage.items()
                     if set(sources) == {"instruments.currency"}), None)
    dates, closes = [], []
    for column in columns:
        name = column["name"]
        sources = set(lineage.get(name) or ())
        label = fold_price_text(f"{column.get('description', '')} {name.replace('_', ' ')}")
        start, end = bool(_START.search(label)), bool(_END.search(label))
        if name in (ticker, currency):
            continue
        if column.get("kind") == "date" and sources == {"price_bars.ts"}:
            dates.append((name, start, end))
        elif column.get("kind") == "number" and sources - _GROUP_KEYS == {"price_bars.close"}:
            if _CHANGE.search(label) or _market_sql_unit(column.get("unit") or "") == "%":
                continue
            closes.append((name, start, end))
        else:
            return None
    if not ticker or len(dates) != 2 or len(closes) != 2:
        return None
    if any({(start, end) for _, start, end in pair} != {(True, False), (False, True)}
           for pair in (dates, closes)):
        return None
    dates.sort(key=lambda column: column[2])
    closes.sort(key=lambda column: column[2])
    return ticker, currency, [(day[0], close[0]) for day, close in zip(dates, closes, strict=True)]


def market_period_comparison(section: dict, question: str) -> str | None:
    """Compare changes between shared observed sessions, using the full SQL result."""
    intent = fold_price_text(question)
    if (not _PRICE_COMPARISON.search(intent) or "dong cua" not in intent
            or _DETAILED_PRICE_REQUEST.search(intent)):
        return None
    table, trace = section.get("market_query") or {}, section.get("sql_trace") or {}
    rows, columns = table.get("rows") or [], table.get("columns") or []
    lineage = trace.get("column_lineage") or {}
    if (
        section.get("status") != "complete"
        or table.get("verification") != "read_only_sql_execution"
        or trace.get("status") != "COMPLETED"
        or trace.get("sql_origin") != "model"
        or (trace.get("model_review") or {}).get("performed") is not True
        or len(rows) < 2 or not columns
        or table.get("row_count", len(rows)) != len(rows)
    ):
        return None
    roles = _period_session_columns(table, trace, lineage)
    if not roles:
        return None
    ticker_column, currency_column, sessions_columns = roles
    if set(lineage.get(ticker_column) or ()) != {"instruments.ticker"}:
        return None
    if currency_column and (
        len({row.get(currency_column) for row in rows}) != 1 or not rows[0].get(currency_column)
    ):
        return None
    close_columns = {close for _, close in sessions_columns}
    units = {_market_sql_unit(column.get("unit") or "") for column in columns
             if column["name"] in close_columns}
    if len(units) != 1 or not (unit := units.pop()) or unit == "%":
        return None
    prices: dict[str, dict[str, Decimal]] = {}
    for row in rows:
        ticker = _symbol(row.get(ticker_column))
        if not ticker:
            return None
        sessions = prices.setdefault(ticker, {})
        for day_column, value_column in sessions_columns:
            day = _session_date(row.get(day_column))
            value = _number(row.get(value_column))
            if not day or day in sessions or value is None or Decimal(value) <= 0:
                return None
            sessions[day] = Decimal(value)
    if len(prices) != 2 or any(len(sessions) < 2 for sessions in prices.values()):
        return None
    expected = {entity.get("ticker") for entity in (section.get("task") or {}).get("entities", [])}
    if expected and expected != prices.keys():
        return None
    (first, second) = prices.values()
    start, end = min(first), max(first)
    if (min(second), max(second)) != (start, end):
        return None
    movements: dict[str, Decimal] = {}
    facts = []
    for ticker, sessions in prices.items():
        with localcontext() as context:
            context.prec = 40
            change = (sessions[end] - sessions[start]) / sessions[start] * 100
        movements[ticker] = change
        closing = _display_amount(sessions[end], unit)
        if change:
            direction, bridge = ("tăng", "lên") if change > 0 else ("giảm", "xuống")
            opening = _display_amount(sessions[start], unit)
            facts.append(f"{ticker} {direction} {_display_amount(abs(change), '%')} "
                         f"từ {opening} {bridge} {closing}")
        else:
            facts.append(f"{ticker} đi ngang ở {closing}")
    low, high = sorted(movements, key=movements.__getitem__)
    comparison = ""
    if movements[low] == movements[high]:
        comparison = " Hai mã có cùng tỷ lệ thay đổi."
    elif movements[high] <= 0:
        comparison = f" {low} giảm mạnh hơn {high}."
    elif movements[low] >= 0:
        comparison = f" {high} tăng mạnh hơn {low}."
    start_label = _market_dimension(start, "date")
    end_label = _market_dimension(end, "date")
    return f"Từ phiên {start_label} đến phiên {end_label}, {facts[0]}, còn {facts[1]}.{comparison}"


def market_narrative(
    section: dict, question: str, conclusion: str | None = None, *, instruments=()
) -> str | None:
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
    if not single_ticker and len(rows) == 1:
        sql = trace.get("raw_sql") or ""
        observed = [ticker for ticker in instruments if f"'{ticker}'" in sql]
        single_ticker = observed[0] if len(observed) == 1 else None
    data = [(_symbol(row.get(ticker_col)) or single_ticker or "", _cells(query, row, lineage)) for row in rows]
    if not all(cells for _, cells in data) or sum(len(cells) for _, cells in data) > 22:
        return None
    intent = fold_price_text(question)
    if len(data) == 1 and (summary := _single_row(intent, *data[0])):
        return summary
    if summary := _two_rows(intent, data):
        return summary
    paragraphs = []
    for ticker, cells in data:
        facts = ", ".join(f"{cell.label[:1].lower()}{cell.label[1:]} là {cell.amount}" for cell in cells)
        sentence = f"Với {ticker}, {facts}." if ticker else f"{facts[:1].upper()}{facts[1:]}."
        paragraphs.append(sentence)
    if conclusion:
        paragraphs.append(conclusion)
    return "\n\n".join(paragraphs)


def annotate_news_price_context(sections: list[dict], question: str) -> None:
    if not any(section["service"] == "market" for section in sections):
        return
    if not _PRICE_EXPLANATION.search(fold_price_text(question)):
        return
    for section in sections:
        answer = section["answer"]
        if section["service"] == "news" and "nguyen nhan bien dong gia" not in fold_price_text(answer):
            section["answer"] = f"{answer}\n\nChưa đủ căn cứ để kết luận nguyên nhân biến động giá."
