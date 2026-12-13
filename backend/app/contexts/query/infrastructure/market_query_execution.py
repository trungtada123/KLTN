"""Execute question-led SQL without selecting operands or replacing model SQL."""
from __future__ import annotations

import asyncio
import re
from collections.abc import Callable, Mapping
from datetime import date, datetime, time, timedelta
from time import monotonic

from app.contexts.market.application.price_request import fold_price_text
from app.contexts.query.application.market_sql_results import VN, source_day
from app.contexts.query.application.query_plan import MarketReturnWinnerDependency, QueryTask
from app.contexts.query.infrastructure.market_query_generation import (
    MarketQueryDraft, generate_market_query, market_calendar_month,
)
from app.contexts.query.infrastructure.market_sql_ast import prepare_market_sql
from app.contexts.query.infrastructure.market_sql_execution import _bounded_rows, _hash
from app.contexts.query.infrastructure.market_sql_generation import _public_catalog
from app.contexts.query.infrastructure.gemini_text_to_sql import GeminiUnavailable, GeminiRateLimitError
from app.contexts.query.application.progress import report_progress
from app.core.config import get_settings
from app.core.operations_status import record_gemini_stage
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError


class MarketQueryResultLimit(ValueError):
    """Do not let repair silently shrink a requested complete result."""


_CLOSE_EXTREME = re.compile(
    r"\b(?:dong cua (?:cao|thap) nhat|(?:dinh|day) (?:gia )?dong cua|"
    r"(?:highest|lowest|peak) clos(?:e|ing price)|closing (?:high|low))\b"
)
_INTRADAY_EXTREME = re.compile(
    r"\b(?:gia (?:cao|thap) nhat|trong phien|intraday|high of the session|low of the session)\b"
)
_PUBLIC_NOTE_DATE = re.compile(
    r"(?<!\d)(?:(\d{4})-(\d{1,2})-(\d{1,2})|(\d{1,2})/(\d{1,2})/(\d{4}))(?!\d)"
)
_INTERNAL_ANCHOR_LABEL = re.compile(r"\bcalendar[ _-]+anchor\b", re.IGNORECASE)
_MARKET_OBSERVATION_TIME = {"price_bars": "ts", "market_features": "ts", "quote_events": "event_time"}


def _note_dates(text: str) -> set[date]:
    dates = set()
    for year, month, day, day_first, month_first, year_last in _PUBLIC_NOTE_DATE.findall(text):
        try:
            dates.add(date(int(year or year_last), int(month or month_first), int(day or day_first)))
        except ValueError:
            continue
    return dates


def _public_market_notes(
    draft: MarketQueryDraft, question: str, calendar_anchor: datetime, rows: list[dict],
    calendar_window: tuple[date, date] | None = None,
) -> tuple[str, list[str]]:
    """Model-generated source notes cannot introduce unsupported calendar dates."""
    allowed_dates = _note_dates(question) | _note_dates(draft.sql) | {calendar_anchor.astimezone(VN).date()}
    for column in draft.columns:
        if column.kind == "date":
            for row in rows:
                allowed_dates.update(_note_dates(str(row.get(column.name, ""))))

    def is_grounded(note: str) -> bool:
        note_dates = _note_dates(note)
        return (
            not _INTERNAL_ANCHOR_LABEL.search(note) and note_dates <= allowed_dates
            and (calendar_window is None
                 or all(calendar_window[0] <= day <= calendar_window[1] for day in note_dates))
        )

    return (
        draft.interpretation if is_grounded(draft.interpretation) else "",
        [note for note in draft.assumptions if is_grounded(note)],
    )


def _calendar_market_projections(
    projections: dict[str, str], window: tuple[date, date]
) -> dict[str, str]:
    start = datetime.combine(window[0], time.min, VN).isoformat()
    stop = datetime.combine(window[1] + timedelta(days=1), time.min, VN).isoformat()
    bounded = dict(projections)
    for relation, timestamp in _MARKET_OBSERVATION_TIME.items():
        if relation not in projections:
            continue
        bounded[relation] = (
            f"SELECT * FROM ({projections[relation]}) AS observed "
            f"WHERE observed.{timestamp} >= TIMESTAMPTZ '{start}' "
            f"AND observed.{timestamp} < TIMESTAMPTZ '{stop}'"
        )
    return bounded


def _check_calendar_result(draft: MarketQueryDraft, rows: list[dict], window: tuple[date, date]) -> None:
    start, stop = window
    for column in draft.columns:
        if column.kind != "date":
            continue
        for row in rows:
            value = row[column.name]
            if isinstance(value, str) and len(value) > 10:
                timestamp = datetime.fromisoformat(value)
                value = timestamp if timestamp.tzinfo else timestamp.date()
            if value is not None and not start <= source_day(value) <= stop:
                raise ValueError("Market result dates must stay within the requested calendar window.")


_TRADED_SHARES = re.compile(
    r"\b(?:(?:bao nhieu|so luong) (?:co phieu|cp|don vi)(?: [a-z0-9]{3})? "
    r"(?:duoc |da )?(?:giao dich|khop lenh)|(?:giao dich|khop lenh) "
    r"(?:duoc )?bao nhieu (?:co phieu|cp|don vi)|khoi luong (?:giao dich|khop lenh)|"
    r"trading volume|(?:number of |how many )?shares (?:were )?traded)\b"
)
_COUNT_GROUPS = re.compile(
    r"\b(?:(?:bao nhieu|so|dem) (?:luong )?(?:phien|ngay|ma|lan|lenh|doanh nghiep)|"
    r"(?:how many|number of) (?:sessions|days|tickers|orders))\b"
)


def _check_traded_shares(question: str, prepared) -> None:
    """Reject a row count masquerading as volume before model review and execution."""
    text = fold_price_text(question)
    if (
        re.search(r"\b(?:bao nhieu|so luong) (?:lenh khop|giao dich khop lenh)\b", text)
        and "price_bars" in prepared.referenced_tables
        and prepared.counted_outputs
    ):
        raise ValueError(
            "Bars are not individual executions. Use a verified trade count if available, "
            "otherwise report insufficient data."
        )
    if _COUNT_GROUPS.search(text) or re.search(
        r"\b(?:tren (?:san|thi truong|hose|hnx|upcom)|toan (?:san|thi truong))\b", text,
    ):
        return
    shares = _TRADED_SHARES.search(text)
    turnover = re.search(r"\b(?:gia tri (?:giao dich|khop lenh)|trading value)\b", text)
    if shares and turnover:
        return  # These may include calculations with different result units.
    sources = set(prepared.source_columns)
    if turnover and "price_bars.volume" in sources and sources.issubset({
        "price_bars.volume", "price_bars.ts", "price_bars.timeframe", "price_bars.adjustment_type",
        "price_bars.instrument_id", "instruments.ticker", "instruments.currency",
    }):
        raise ValueError("Return trading value in currency, not a volume in shares.")
    if not shares:
        return
    if "price_bars.value" in sources and "price_bars.volume" not in sources:
        raise ValueError("Return price_bars.volume in shares, not monetary turnover.")
    if not prepared.counted_outputs or any(
        name not in prepared.counted_outputs and "price_bars.volume" in lineage
        for name, lineage in prepared.column_lineage.items()
    ):
        return
    raise ValueError(
        "A count of records or non-null values is not traded shares. Return price_bars.volume "
        "in shares at the requested granularity, applying the requested aggregation if needed."
    )


def _check_closing_extreme(question: str, sources: tuple[str, ...]) -> None:
    """Check lineage when the question explicitly asks for a closing-price extreme."""
    normalized = fold_price_text(question)
    if not _CLOSE_EXTREME.search(normalized) or _INTRADAY_EXTREME.search(normalized):
        return
    if "price_bars.close" not in sources or {"price_bars.high", "price_bars.low"}.intersection(sources):
        raise ValueError(
            "The requested highest or lowest closing price must use price_bars.close for the extreme "
            "price, its trading date and all derived changes. Do not substitute the intraday high or low."
        )


def _label_daily_close(result, roles, basis):
    """Only label direct, verified close columns, never a derived measure."""
    if not roles or roles.get("measure") != "price_bars.close" or not result["rows"]:
        return
    if basis not in {"adjusted", "unadjusted"}:
        return
    labels = {"metric": "Giá đóng cửa đã điều chỉnh" if basis == "adjusted" else "Giá đóng cửa gốc",
              "timeframe": "Khung thời gian", "adjustment": "Cơ sở điều chỉnh giá",
              "day": "Ngày giao dịch", "currency": "Đơn vị tiền tệ", "ticker": "Mã chứng khoán"}
    columns = {col["name"]: col for col in result["columns"]}
    for role, label in labels.items():
        col = columns.get(roles.get(role))
        if col is not None:
            col["description"] = label
    if roles.get("metric") in columns and all(
        row.get(roles.get("currency")) == "VND" for row in result["rows"]
    ):
        columns[roles["metric"]]["unit"] = "đồng/cổ phiếu"


def _check_daily_basis(sql, basis):
    if basis not in {"adjusted", "unadjusted"}:
        return
    from sqlglot import exp, parse_one

    # The server has already filtered the projection. Never let a model
    # silently make it empty by requiring a conflicting price basis.
    if "adjustment_type" not in sql.lower():
        return
    tree = parse_one(sql, read="postgres")
    names = {"adjustment_type"}
    # Track aliases through derived tables or CTEs as well as direct filters.
    for alias in reversed(list(tree.find_all(exp.Alias))):
        if any(col.name.lower() in names for col in alias.find_all(exp.Column)):
            names.add(alias.alias.lower())
    for condition in tree.find_all(exp.Predicate, exp.Where, exp.Having, exp.Join):
        if any(col.name.lower() in names for col in condition.find_all(exp.Column)):
            raise ValueError(f"Remove the adjustment_type predicate. Daily history is already scoped to {basis}.")


def _repair_feedback(error):
    if isinstance(error, MarketQueryResultLimit):
        return None
    if isinstance(error, ValueError):
        return {"stage": "sql_validation", "message": str(error)[:300]}
    code = getattr(getattr(error, "orig", None), "sqlstate", None)
    messages = {
        "42601": "PostgreSQL syntax error",
        "42703": "Undefined column; use columns in the supplied public schema",
        "42883": "Unsupported function or incompatible argument types",
        "42804": "Incompatible data types",
        "42803": "Invalid grouping or aggregation",
        "22012": "Division by zero; preserve undefined values with NULLIF",
        "22003": "Numeric result exceeds the selected numeric type",
        "57014": "Statement timeout; avoid repeated scans, filter eligible instruments early and use a direct join where equivalent. Preserve the requested ranking universe and all measures.",
    }
    if code in messages:
        return {"stage": "postgres_execution", "sqlstate": code, "message": messages[code]}
    return None


def _endpoint_columns_feedback(prepared):
    columns = prepared.same_session_columns
    if columns.get("measure") == "price_bars.close" and {
        "ticker", "day", "metric", "currency", "adjustment", "timeframe",
    } <= columns.keys():
        return None
    return {
        "stage": "sql_validation",
        "message": "Observed endpoints need one direct instruments/price_bars ID join. "
                   "Select ticker, local session date, close, currency, adjustment_type and timeframe "
                   "from their source columns. Keep each requested 1D price as its own row.",
    }


async def _session_range_result(connection, task, projections, calendar_anchor, audit):
    scope = task.time_scope
    ticker = task.entities[0].ticker
    params = {"ticker": ticker, "cutoff": scope.end or calendar_anchor.astimezone(VN).date(),
              "sessions": scope.count}
    sql = f"""
        WITH requested_instrument AS (
            SELECT id, COUNT(*) OVER () AS matches
            FROM ({projections['instruments']}) AS i WHERE ticker = :ticker
        ), recent_sessions AS (
            SELECT p.ts::date AS session_date,
                   CASE WHEN COUNT(*) = 1 AND MIN(p.open) > 0 AND MIN(p.high) >= MIN(p.low)
                        THEN (MIN(p.high) - MIN(p.low)) * 100 / NULLIF(MIN(p.open), 0)
                   END AS range_percent
            FROM ({projections['price_bars']}) AS p
            JOIN requested_instrument AS i ON i.id = p.instrument_id AND i.matches = 1
            WHERE p.ts::date <= :cutoff
            GROUP BY p.ts::date ORDER BY p.ts::date DESC LIMIT :sessions
        )
        SELECT MIN(session_date) AS start_date, MAX(session_date) AS end_date,
               AVG(range_percent) AS average_percent, COUNT(range_percent) AS used_sessions
        FROM recent_sessions
    """
    report_progress("market", "running", "Đang tính biên độ từ các phiên SSI đã công bố")
    values = (await connection.execute(text(sql), params)).mappings().one()
    row = {"ticker": ticker, **values, "requested_sessions": scope.count}
    audit.update(
        sql_origin="scoped", sql_generation="NOT_REQUIRED_TYPED_SESSION_RANGE",
        executed_sql=sql, sql_parameters=params, sql_sha256=_hash(sql),
        calculation_method="mean((high - low) * 100 / open)",
        status="COMPLETED", phase="completed", rows=[row], rows_sha256=_hash([row]),
    )
    return {
        "columns": [
            {"name": name, "description": label, "unit": unit, "kind": kind}
            for name, label, unit, kind in (
                ("ticker", "Mã", "", "text"),
                ("start_date", "Phiên đầu", "", "date"),
                ("end_date", "Phiên cuối", "", "date"),
                ("average_percent", "Biên độ bình quân", "%", "number"),
                ("used_sessions", "Số phiên đã tính", "phiên", "number"),
                ("requested_sessions", "Số phiên yêu cầu", "phiên", "number"),
            )
        ],
        "rows": [row], "row_count": 1, "verification": "scoped_session_range",
        "interpretation": "Bình quân tỷ lệ (giá cao nhất − giá thấp nhất) / giá mở cửa × 100.",
        "assumptions": ["Phiên có biên độ 0% được tính. Phiên thiếu giá hoặc có giá mở cửa "
                        "không hợp lệ bị loại khỏi phép tính."],
    }


async def execute_market_query(*, question: str, engine, projections: dict[str, str],
                               catalog: dict, calendar_anchor: datetime, gateway, user_id: str,
                               trace: dict | None = None, max_rows: int = 500,
                               session_range: QueryTask | None = None,
                               endpoint_contract: MarketReturnWinnerDependency | None = None,
                               history_projection: Callable[[tuple[str, ...]], Mapping[str, str]] | None = None,
                               deadline: float | None = None):
    """The caller supplies trusted public projections and the assigned question.

    Safety, output shape and resource checks do not determine the business query.
    Execution provenance is not a promise of semantic correctness for every question.
    No provider/validation failure is replaced by hand-written answer SQL.
    """
    if not 1 <= max_rows <= 1000:
        raise ValueError("Invalid Market result row budget")
    audit = trace if trace is not None else {}
    public = _public_catalog(catalog, include_market_metadata=True)
    schema = {table: {name: column.get("type", {}).get("sql", "TEXT")
                      for name, column in definition["columns"].items()}
              for table, definition in public["tables"].items()}
    if not schema.keys() <= projections.keys():
        raise ValueError("All public Market relations must be available")
    public_projections = {name: projections[name] for name in schema}
    calendar_window = None if session_range is not None else market_calendar_month(question, calendar_anchor)
    calendar_metadata = None
    permitted_literals = set()
    if calendar_window:
        public_projections = _calendar_market_projections(public_projections, calendar_window)
        calendar_metadata = {"start_inclusive": calendar_window[0].isoformat(),
                             "end_inclusive": calendar_window[1].isoformat()}
        permitted_literals = {*calendar_window, calendar_window[1] + timedelta(days=1)}

    def scoped_history(tickers):
        scoped = history_projection(tickers)
        return _calendar_market_projections(scoped, calendar_window) if calendar_window else scoped

    def prepare(draft):
        prepared = prepare_market_sql(
            draft.sql, public_projections, schema=schema, max_rows=max_rows,
            allow_cross_join=True, allow_lateral=True,
            history_projection=scoped_history if history_projection else None,
        )
        _check_daily_basis(draft.sql, catalog.get("daily_price_basis"))
        if prepared.output_columns != tuple(column.name for column in draft.columns):
            raise ValueError("SQL columns disagree with the declared result schema")
        _check_traded_shares(question, prepared)
        if calendar_window and _note_dates(draft.sql) - permitted_literals:
            raise ValueError(
                "Use the full requested_calendar_window. The server already restricts observations to that "
                "window. Do not replace its start or end with another calendar date."
            )
        return prepared

    audit.update(status="STARTED", mode="question_led_text_to_sql", sql_origin="model")
    if calendar_metadata:
        audit["requested_calendar_window"] = calendar_metadata
    model_attempts = {}
    audit["model_attempts"] = model_attempts

    async def generate(phase, *, previous_draft=None, feedback=None):
        attempts = []
        model_attempts[phase] = attempts
        try:
            draft = await generate_market_query(
                market_question=question, catalog=catalog, calendar_anchor=calendar_anchor,
                gateway=gateway, user_id=user_id,
                previous_draft=previous_draft, repair_feedback=feedback, audit=attempts,
                review=phase == "review", endpoint_contract=endpoint_contract,
                admitted=pair_reserved and phase in {"generation", "review"},
            )
        except (TimeoutError, ValueError, GeminiRateLimitError, GeminiUnavailable) as exc:
            status = {
                TimeoutError: "timeout", GeminiRateLimitError: "rate_limited", ValueError: "rejected",
            }
            outcome = next((name for kind, name in status.items() if isinstance(exc, kind)), "failed")
            model = attempts[-1]["model"] if attempts else get_settings().gemini_model
            record_gemini_stage(f"sql_{phase}", outcome, error=exc, model=model)
            raise
        model = attempts[-1]["model"] if attempts else get_settings().gemini_model
        record_gemini_stage(f"sql_{phase}", "ok", model=model)
        return draft

    def trace_prepared(prepared):
        audit.update(executed_sql=prepared.executed_sql, column_lineage=prepared.column_lineage,
                     source_columns=prepared.source_columns)
        audit.pop("same_session_columns", None)
        if prepared.same_session_columns:
            audit["same_session_columns"] = prepared.same_session_columns

    pair_reserved = False
    try:
        # Reserve the mandatory draft and review together, before checking out
        # a connection. Repairs still require a separate admission.
        reserve = getattr(gateway, "reserve_market_calls", None)
        if session_range is None and reserve is not None:
            audit["phase"] = "waiting_for_sql_budget"
            report_progress("market", "running", "Đang chờ lượt sinh và duyệt SQL")
            await reserve(user_id, 2)
            pair_reserved = True
        async with engine.connect() as connection:
            async with connection.begin():
                await connection.exec_driver_sql(
                    "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                await connection.exec_driver_sql("SET LOCAL statement_timeout = '5000ms'")
                await connection.exec_driver_sql("SET LOCAL lock_timeout = '1000ms'")
                await connection.exec_driver_sql("SET LOCAL TIME ZONE 'Asia/Ho_Chi_Minh'")
                read_only = await connection.scalar(text("SHOW transaction_read_only"))
                if read_only != "on":
                    raise ValueError("Market SQL transaction must be read-only")
                audit["database_boundary"] = {"read_only": read_only}
                if session_range is not None:
                    return await _session_range_result(
                        connection, session_range, public_projections, calendar_anchor, audit,
                    )
                audit["phase"] = "generating_sql"
                report_progress("market", "running", "AI đang sinh SQL từ câu hỏi và schema")
                draft = await generate("generation")
                audit["initial_sql"] = draft.sql
                try:
                    prepared = prepare(draft)
                    feedback = _endpoint_columns_feedback(prepared) if endpoint_contract else None
                except ValueError as error:
                    prepared = None
                    feedback = _repair_feedback(error)
                if feedback:
                    audit["initial_validation_feedback"] = feedback
                audit["phase"] = "reviewing_sql"
                report_progress("market", "running", "AI đang rà soát SQL theo yêu cầu")
                reviewed = await generate("review", previous_draft=draft, feedback=feedback)
                audit["model_review"] = {"performed": True, "sql_changed": reviewed.sql != draft.sql}
                if reviewed != draft:
                    prepared = None
                draft = reviewed
                audit["repairs"] = []
                provisional = None
                for attempt in range(2):
                    audit.update(raw_sql=draft.sql, interpretation=draft.interpretation,
                                 assumptions=draft.assumptions)
                    try:
                        audit["phase"] = "validating_sql"
                        if prepared is None:
                            prepared = prepare(draft)
                        _check_closing_extreme(question, prepared.source_columns)
                        trace_prepared(prepared)
                        # A failed PG statement must be rolled back before model
                        # repair; the outer read-only snapshot remains unchanged.
                        async with connection.begin_nested():
                            audit["phase"] = "executing_sql"
                            report_progress("market", "running", "Đang thực thi SQL trên dữ liệu thị trường")
                            try:
                                rows = await _bounded_rows(connection, prepared.executed_sql,
                                                           cap=max_rows, byte_cap=1000000)
                                if calendar_window:
                                    _check_calendar_result(draft, rows, calendar_window)
                            except ValueError as exc:
                                if "budget" in str(exc):
                                    raise MarketQueryResultLimit("Market SQL result exceeds this turn's display budget") from None
                                raise
                    except (ValueError, DBAPIError) as exc:
                        feedback = _repair_feedback(exc)
                        if attempt or feedback is None:
                            if provisional is None:
                                raise
                            break
                    else:
                        feedback = _endpoint_columns_feedback(prepared) if endpoint_contract else None
                        if feedback is None:
                            provisional = None
                            break
                        if attempt:
                            break
                        if rows:
                            provisional = draft, prepared, rows
                    audit["repairs"].append({"failed_sql": draft.sql, "feedback": feedback})
                    audit["phase"] = "repairing_sql"
                    report_progress("market", "running", "AI đang sửa SQL theo lỗi kiểm tra")
                    # Leave room for the second PostgreSQL statement and returning the first one.
                    repair_timeout = (max(0, deadline - monotonic() - 5.5)
                                      if provisional is not None and deadline is not None else None)
                    try:
                        async with asyncio.timeout(repair_timeout):
                            draft = await generate("repair", previous_draft=draft, feedback=feedback)
                    except (TimeoutError, ValueError, GeminiUnavailable, GeminiRateLimitError) as exc:
                        if provisional is None:
                            raise
                        audit["endpoint_repair_error"] = type(exc).__name__
                        break
                    prepared = None
                if provisional is not None:
                    draft, prepared, rows = provisional
                    trace_prepared(prepared)
                    audit.update(raw_sql=draft.sql, interpretation=draft.interpretation,
                                 assumptions=draft.assumptions)
                    audit["endpoint_repair_preserved_market"] = True
                if endpoint_contract:
                    audit["endpoint_columns_verified"] = _endpoint_columns_feedback(prepared) is None
                interpretation, assumptions = _public_market_notes(
                    draft, question, calendar_anchor, rows, calendar_window
                )
                result = {"columns": [column.model_dump() for column in draft.columns],
                          "rows": rows, "row_count": len(rows),
                          "interpretation": interpretation,
                          "assumptions": assumptions,
                          "verification": "read_only_sql_execution"}
                _label_daily_close(result, audit.get("same_session_columns"), catalog.get("daily_price_basis"))
                if calendar_metadata:
                    result["requested_calendar_window"] = calendar_metadata
                audit.update(status="COMPLETED", phase="completed", rows=rows, rows_sha256=_hash(rows))
                return result
    except Exception as exc:
        audit.update(status="FAILED", error_type=type(exc).__name__)
        if isinstance(exc, (GeminiUnavailable, GeminiRateLimitError)):
            reasons = {
                "Gemini response exceeded its output budget": "model_output_budget",
                "Gemini response was empty": "model_empty_response",
                "Gemini provider unavailable": "provider_unavailable",
                "Gemini response không hợp lệ": "model_invalid_response",
                "Gemini credential configuration unavailable": "provider_configuration",
            }
            audit["provider_reason"] = exc.reason or reasons.get(str(exc), "provider_unavailable")
            audit["provider_status_codes"] = list(getattr(exc, "provider_status_codes", ()))
            audit["provider_transport_errors"] = list(getattr(exc, "provider_transport_errors", ()))
        if isinstance(exc, ValueError):
            audit["validation_error"] = str(exc)[:1000]
        raise
