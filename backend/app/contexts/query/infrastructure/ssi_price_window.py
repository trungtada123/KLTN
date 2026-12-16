"""Bind explicit daily OHLC requests to one versioned SSI file before Text-to-SQL."""

import re
from calendar import monthrange
from dataclasses import dataclass
from datetime import date
from zoneinfo import ZoneInfo

from app.contexts.market.application.price_request import (
    fold_price_text,
    market_calendar_month,
    parse_price_request,
)
from app.contexts.query.infrastructure.ssi_daily_quote import ADJ, BASIS, RAW, external_engine
from sqlalchemy import Date, Numeric, column, select, text, values
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

VN = ZoneInfo("Asia/Ho_Chi_Minh")
OHLC = ("open", "high", "low", "close")


@dataclass(frozen=True)
class PriceWindow:
    ticker: str
    basis: str
    start: date
    end: date


def explicit_basis(q):
    # A financial clause may contain "kỳ hạn gốc" or "lợi nhuận thực tế".
    # Only a price-related modifier can select the raw series.
    raw = bool(re.search(
        r"\b(?:gia (?:dong cua |mo cua |giao dich |cao nhat |thap nhat )?"
        r"(?:goc|nguyen ban|thuc te)|(?:chua|khong|truoc khi|truoc) dieu chinh|"
        r"unadjusted|raw price)\b", q))
    adjusted = bool(ADJ.search(RAW.sub(" ", q)))
    if raw == adjusted or re.search(r"\b(?:truoc va sau|truoc/sau|ca hai loai)\b", q):
        return None
    return "unadjusted" if raw else "adjusted"


def price_window(request, plan, task, context, clock):
    """Use the user's basis even if the planner dropped it in a mixed turn."""
    if (task.operation != "query" or task.depends_on or task.constraints.refresh
            or task.constraints.source_mode not in {"auto", "stored"}
            or sum(t.service == "market" for t in plan.tasks) != 1
            or request.context.as_of or request.dataset_snapshot_id or request.context.period
            or request.context.portfolio_id or request.options.portfolio_account
            or request.options.force_refresh or request.options.plan_followup
            or request.options.financial_followup):
        return None
    original = request.question
    q = fold_price_text(original)
    part = task.interpreted_question.split("\n\nNgữ cảnh yêu cầu Market:", 1)[0]
    words = fold_price_text(part)
    if not re.search(r"\b(?:gia|dong cua|mo cua|price|close)\b", words):
        return None
    basis = explicit_basis(q)
    if not basis:
        return None
    if re.search(r"\b(?:rsi\d*|macd|sma\d*|ema\d*|khoi luong|volume|gia tri giao dich|"
                 r"trong phien|phut|nhieu ma|toan thi truong|toan san|top)\b", words):
        return None
    known = {e["ticker"] for e in context["entities"] if e.get("ticker")
             and "market" in e.get("services", ())}

    def symbols(s):
        return known.intersection(re.findall(r"\b[A-Z][A-Z0-9]{2,9}\b", s))

    tickers = symbols(original)
    if len(tickers) != 1 or symbols(part) != tickers:
        return None
    ticker = next(iter(tickers))
    if any(e.ticker and e.ticker != ticker for e in task.entities):
        return None
    if request.context.ticker and request.context.ticker.upper() != ticker:
        return None
    cue = parse_price_request(original)
    if cue.wants_intraday or cue.invalid_date or cue.force_refresh or cue.wants_today:
        return None
    months = re.findall(r"\bthang\s+(\d{1,2})(?:\s*[/.-]\s*|\s+nam\s+)(\d{4})\b", q)
    if months:
        if len(months) != 1 or cue.date_tokens:
            return None
        month, year = map(int, months[0])
        if not 1 <= month <= 12 or year < 1900:
            return None
        start, end = date(year, month, 1), date(year, month, monthrange(year, month)[1])
    elif len(cue.date_tokens) == 1 and cue.requested_date and not cue.is_date_range:
        if parse_price_request(part).requested_date != cue.requested_date:
            return None
        start = end = cue.requested_date
    elif len(cue.date_tokens) == 2 and cue.is_date_range:
        if not re.search(r"\b(?:den|toi|to|until|through)\b", q):
            return None
        start, end = [parse_price_request(token).requested_date for token in cue.date_tokens]
    else:
        window = market_calendar_month(original, clock)
        if not window:
            return None
        start, end = window
    if not start or not end or not 0 <= (end - start).days <= 92:
        return None
    return PriceWindow(ticker, basis, start, end)


def load_prices(settings, local_engine, window, clock):
    dsn = getattr(settings, "ssi_parquet_read_dsn", None)
    engine = external_engine(dsn) if dsn else local_engine
    try:
        return _read_window(engine, window, clock)
    finally:
        if dsn:
            engine.dispose()


def _read_window(engine, window, clock):
    with Session(engine) as db:
        return db.execute(text("""
            SELECT d.*, f.loaded_at FROM market_ssi.ssi_daily_latest d
            JOIN market_ssi.ssi_files f USING (ticker, sha256)
            WHERE d.ticker=:ticker AND d.session_date BETWEEN :start AND :end
              AND f.loaded_at<=:clock AND d.session_date<=:cutoff
            ORDER BY d.session_date
        """), dict(ticker=window.ticker, start=window.start, end=window.end,
                   clock=clock, cutoff=clock.astimezone(VN).date())).mappings().all()


def bind_prices(window, rows, projections, catalog):
    """Only typed, server-sourced values enter the SQL projection, never the prompt."""
    if not rows or len({r["sha256"] for r in rows}) != 1:
        raise ValueError("Missing or inconsistent SSI revision")
    if len({r["session_date"] for r in rows}) != len(rows):
        raise ValueError("Duplicate SSI sessions")
    if window.basis not in BASIS:
        raise ValueError("Unknown SSI basis")
    suffix = BASIS[window.basis][0]
    series = []
    for row in rows:
        day = row["session_date"]
        prices = tuple(row[f"{key}_{suffix}"] for key in OHLC)
        if (row["ticker"] != window.ticker or not window.start <= day <= window.end
                or any(p is None or not p.is_finite() or p <= 0 for p in prices)):
            raise ValueError("Invalid SSI price")
        opening, high, low, closing = prices
        if not low <= min(opening, closing) <= max(opening, closing) <= high:
            raise ValueError("Inconsistent SSI price")
        series.append((day, *prices))
    source = values(column("day", Date), *(column(k, Numeric) for k in OHLC),
                    name="s").data(series)
    statement = select(source)
    daily = str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    # Instruments have already been restricted by ticker, universe and publication time.
    instruments = projections["instruments"]
    bars = f"""SELECT i.id AS instrument_id, '1D' AS timeframe,
        CAST(v.day AS timestamp) AT TIME ZONE 'Asia/Ho_Chi_Minh' AS ts,
        v.open, v.high, v.low, v.close, '{window.basis}' AS adjustment_type
        FROM ({instruments}) AS i CROSS JOIN ({daily}) AS v"""
    tables = catalog["tables"]
    fields = {"instrument_id", "timeframe", "ts", "adjustment_type", *OHLC}
    spec = tables["price_bars"]
    bars_spec = {**spec, "columns": {k: v for k, v in spec["columns"].items() if k in fields}}
    limited = {**catalog, "daily_price_basis": window.basis,
               "tables": {"instruments": tables["instruments"], "price_bars": bars_spec}}
    return {"instruments": instruments, "price_bars": bars}, limited
