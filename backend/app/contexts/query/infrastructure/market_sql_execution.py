"""Real generated SQL execution inside a bounded, scoped read-only transaction."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from datetime import datetime, timedelta
from datetime import time as day_time
from typing import Any

from app.contexts.market.application.data_catalog import MarketDataScope, build_data_catalog
from app.contexts.market.infrastructure.sql_projections import build_market_projection_sql
from app.contexts.query.application.market_sql_results import (
    VN,
    MarketSqlResultError,
    is_exact_close_comparison,
    is_opening_gap,
    market_subtraction_dates,
    opening_gap_results,
    reference_inputs,
    requested_metric,
    validate_market_rows,
)
from app.contexts.query.application.query_plan import QueryTask
from app.contexts.query.infrastructure.gemini_text_to_sql import (
    GeminiRateLimitError,
    GeminiUnavailable,
)
from app.contexts.query.infrastructure.market_sql_ast import prepare_market_sql
from app.contexts.query.infrastructure.market_sql_generation import (
    generate_market_sql,
    market_sql_result_mode,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine


def _hash(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, default=str, ensure_ascii=False).encode()
    ).hexdigest()


def _requested_date_bounds(
    task: QueryTask, calendar_anchor: datetime
) -> tuple[datetime | None, datetime | None]:
    """Bound logical source tables by request dates before model SQL runs."""
    if operands := market_subtraction_dates(task):
        return (
            datetime.combine(min(operands), day_time.min, VN),
            datetime.combine(max(operands), day_time.max, VN),
        )
    lower, upper = None, None
    requested_time = task.time_scope
    if requested_time.kind == "date":
        target = requested_time.date
        upper = datetime.combine(target, day_time.max, VN)
        if task.operation not in {"indicator", "return"} and not is_opening_gap(task):
            lower = datetime.combine(target, day_time.min, VN)
    elif requested_time.kind in {"date_range", "calendar_period"}:
        lower = datetime.combine(requested_time.start, day_time.min, VN)
        upper = datetime.combine(requested_time.end, day_time.max, VN)
    elif requested_time.kind == "comparison" and task.operation == "return":
        days = [interval.date for interval in requested_time.intervals]
        if len(days) != 2 or any(day is None for day in days) or days[0] >= days[1]:
            raise MarketSqlResultError("Return comparison needs two chronological exact dates")
        lower = datetime.combine(days[0], day_time.min, VN)
        upper = datetime.combine(days[1], day_time.max, VN)
    elif requested_time.kind == "rolling":
        anchor = requested_time.end or requested_time.date
        if requested_time.unit == "calendar_days":
            anchor = anchor or calendar_anchor.astimezone(VN).date()
            start = anchor - timedelta(days=requested_time.count - 1)
            if requested_time.start is not None:
                start = max(start, requested_time.start)
            lower = datetime.combine(start, day_time.min, VN)
        elif requested_time.start is not None:
            lower = datetime.combine(requested_time.start, day_time.min, VN)
        if anchor is not None:
            upper = datetime.combine(anchor, day_time.max, VN)
    return lower, upper


def _matched_trade_projection(projection: str, clock_time: str | None) -> str:
    # The scoped transaction sets the exchange time zone before this cast.
    local_time = "p.event_time::time"
    sql = f"SELECT p.* FROM ({projection}) AS p WHERE {local_time} <> TIME '00:00:00'"
    if clock_time:
        start = day_time.fromisoformat(clock_time)
        end = start.replace(second=59, microsecond=999999)
        sql += f" AND {local_time} BETWEEN TIME '{start.isoformat()}' AND TIME '{end.isoformat()}'"
    return sql


async def _bounded_rows(connection, sql: str, *, cap: int, byte_cap: int) -> list[dict[str, Any]]:
    """DB timeout is separately set before this fetch; cap never replaces it."""
    result = await connection.execute(text(sql))
    columns = list(result.keys())
    if len(columns) != len(set(columns)):
        raise MarketSqlResultError("SQL returned duplicate output column names")
    rows = result.fetchmany(cap + 1)
    if len(rows) > cap:
        raise MarketSqlResultError("SQL result exceeds the row budget; answer is incomplete")
    data = [dict(zip(columns, row, strict=True)) for row in rows]
    if any(
        len(str(value).encode()) > 65536
        for row in data
        for value in row.values()
        if value is not None
    ):
        raise MarketSqlResultError("SQL result cell exceeds its byte budget")
    if len(json.dumps(data, default=str, ensure_ascii=False).encode()) > byte_cap:
        raise MarketSqlResultError("SQL result exceeds the byte budget; answer is incomplete")
    return data


def _scoped_market_result(task, source, source_sql, references, audit, reason):
    """Derive the typed result from the actual read-only SQL rows already loaded."""
    rows = [
        {"ticker": ticker, "date": item["date"], "value": item["value"],
         "event_time": item.get("event_time")}
        for ticker, reference in references.items() if reference["status"] == "ANSWERABLE"
        for item in reference["inputs"]
    ]
    result = validate_market_rows(task, rows, references, aggregate=False)
    audit.update(
        source_sql=source_sql, executed_sql=source_sql, sql_sha256=_hash(source_sql),
        sql_generation=reason, input_rows=references, rows=source, rows_sha256=_hash(source),
        status="COMPLETED", sql_origin="scoped", result=result,
    )
    return result


async def execute_market_sql_task(
    task: QueryTask,
    *,
    engine: AsyncEngine,
    scope: MarketDataScope,
    gateway,
    user_id: str,
    calendar_anchor: datetime,
    statement_timeout_ms: int = 5000,
    generation_timeout_seconds: float = 18,
    prefer_scoped_sql: bool = False,
    max_rows: int = 1000,
    trace: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Preserve actual model SQL/rows; validation failures are never gold answers.

    ``scope`` is server-resolved and pins universe/revisions/cutoff. The caller
    enforces its whole-turn deadline; this layer additionally bounds generation,
    DB statements, reference input rows and output bytes. No caller history
    session/transaction is reused for SQL execution.
    """
    if not 10 <= statement_timeout_ms <= 30000 or not 1 <= max_rows <= 1000:
        raise ValueError("Invalid SQL execution resource limits")
    if calendar_anchor.tzinfo is None:
        raise ValueError("Calendar anchor must be timezone-aware")
    audit = trace if trace is not None else {}
    audit.update(task=task.model_dump(mode="json"), scope=scope.manifest(), status="STARTED")
    started = time.perf_counter()
    table, metric = requested_metric(task)
    opening_gap = is_opening_gap(task)
    subtraction_days = market_subtraction_dates(task)
    close_comparison = is_exact_close_comparison(task)
    matched_trade = task.quote_kind == "matched_trade"
    daily_close = (
        task.operation == "quote" and task.quote_kind == "daily_close"
        and table == "price_bars" and metric == "close"
        and task.time_scope.kind in {"date", "latest_available", "unspecified"}
    )
    tickers = [entity.ticker for entity in task.entities if entity.ticker]
    if not tickers or task.missing_fields:
        raise MarketSqlResultError("An executable task requires confirmed identity and slots")
    try:
        if task.quote_kind == "minute_close":
            # The Text-to-SQL catalog currently projects daily bars only.
            result = {
                "status": "SOURCE_LIMITED",
                "entities": {
                    ticker: {"status": "NO_MINUTE_SOURCE", "value": None, "inputs": []}
                    for ticker in tickers
                },
            }
            audit.update(
                status="COMPLETED_COVERAGE_ONLY",
                result=result,
                sql_generation="NOT_REQUIRED_UNSUPPORTED_MINUTE_SOURCE",
            )
            return result
        async with engine.connect() as connection:
            async with connection.begin():
                await connection.exec_driver_sql(
                    "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
                )
                await connection.exec_driver_sql(
                    f"SET LOCAL statement_timeout = '{statement_timeout_ms}ms'"
                )
                await connection.exec_driver_sql("SET LOCAL lock_timeout = '1000ms'")
                await connection.exec_driver_sql("SET LOCAL TIME ZONE 'Asia/Ho_Chi_Minh'")
                schema = await connection.scalar(text("SELECT current_schema()"))
                audit["database_boundary"] = dict(
                    schema=schema,
                    read_only=await connection.scalar(text("SHOW transaction_read_only")),
                    isolation=await connection.scalar(text("SHOW transaction_isolation")),
                    statement_timeout=await connection.scalar(text("SHOW statement_timeout")),
                )
                if audit["database_boundary"]["read_only"] != "on":
                    raise MarketSqlResultError("Database transaction is not read-only")
                # Request date is a server boundary as well as model intent.
                # Derived measures can need bars before the exact target date.
                lower, upper = _requested_date_bounds(task, calendar_anchor)
                projections = build_market_projection_sql(
                    scope, schema=schema, tickers=tickers, start=lower, end=upper,
                    matched_trades_only=matched_trade,
                )
                exact_days = subtraction_days or (
                    tuple(interval.date for interval in task.time_scope.intervals)
                    if close_comparison else ()
                )
                if exact_days:
                    dates_sql = ", ".join(f"DATE '{day.isoformat()}'" for day in exact_days)
                    projections[table] = (
                        f"SELECT p.* FROM ({projections[table]}) AS p "
                        f"WHERE p.ts::date IN ({dates_sql})"
                    )
                if matched_trade:
                    projections = {
                        **projections,
                        "quote_events": _matched_trade_projection(
                            projections["quote_events"], task.time_scope.clock_time,
                        ),
                    }
                if opening_gap:
                    # Preserve multiple bars on a local session date so
                    # the calculation can detect ambiguous source bars.
                    source_sql = (
                        "SELECT ticker, id, instrument_id, revision_id, ts, open, close, "
                        "timeframe, adjustment_type, available_at FROM ("
                        "SELECT i.ticker, p.*, DENSE_RANK() OVER ("
                        "PARTITION BY p.instrument_id ORDER BY p.ts::date DESC) AS session_rank "
                        f"FROM ({projections[table]}) AS p "
                        f"JOIN ({projections['instruments']}) AS i ON i.id=p.instrument_id"
                        ") AS ranked WHERE session_rank <= 2 ORDER BY ticker, ts, id LIMIT 10001"
                    )
                    audit.update(
                        source_sql=source_sql,
                        executed_sql=source_sql,
                        sql_sha256=_hash(source_sql),
                        sql_generation="NOT_REQUIRED_TYPED_OPENING_GAP",
                        calculation_method=(
                            "(target_open - previous_observed_close) "
                            "* 100 / previous_observed_close"
                        ),
                    )
                elif daily_close:
                    source_sql = (
                        "SELECT * FROM (SELECT i.ticker, p.*, DENSE_RANK() OVER ("
                        "PARTITION BY p.instrument_id ORDER BY p.ts::date DESC) AS session_rank "
                        f"FROM ({projections[table]}) AS p "
                        f"JOIN ({projections['instruments']}) AS i ON i.id=p.instrument_id"
                        ") AS ranked WHERE session_rank = 1 ORDER BY ticker, ts, id LIMIT 10001"
                    )
                elif (
                    matched_trade and table == "quote_events" and task.operation == "quote"
                    and task.time_scope.kind in {"unspecified", "latest_available", "date"}
                ):
                    # Bound the verification read to the last timestamp per instrument.
                    # Keep all trades at that timestamp so a conflict cannot be hidden.
                    source_sql = (
                        f"WITH scoped_trades AS ({projections[table]}), latest_trade_times AS ("
                        "SELECT instrument_id, MAX(event_time) AS event_time "
                        "FROM scoped_trades GROUP BY instrument_id) "
                        "SELECT i.ticker, p.* FROM scoped_trades AS p "
                        "JOIN latest_trade_times USING (instrument_id, event_time) "
                        f"JOIN ({projections['instruments']}) AS i ON i.id=p.instrument_id "
                        "ORDER BY p.instrument_id, p.event_time, p.id LIMIT 10001"
                    )
                else:
                    # Verification prices stay out of the SQL generation prompt.
                    source_sql = (
                        f"SELECT i.ticker, p.* FROM ({projections[table]}) AS p "
                        f"JOIN ({projections['instruments']}) AS i "
                        "ON i.id=p.instrument_id LIMIT 10001"
                    )
                input_start = time.perf_counter()
                source = await _bounded_rows(connection, source_sql, cap=10000, byte_cap=8000000)
                audit["source_load_seconds"] = time.perf_counter() - input_start
                revisions = await _bounded_rows(
                    connection, projections["market_data_revisions"], cap=10000, byte_cap=2000000
                )
                audit["revisions"] = revisions
                if opening_gap:
                    audit.update(rows=source, rows_sha256=_hash(source))
                    result = opening_gap_results(task, source, scope.as_of)
                    audit.update(
                        status="COMPLETED",
                        input_rows={
                            ticker: {
                                key: output[key] for key in ("status", "inputs", "required_rows")
                            }
                            for ticker, output in result["entities"].items()
                        },
                        result=result,
                    )
                    return result
                references = reference_inputs(
                    task, source, scope.as_of, calendar_anchor=calendar_anchor
                )
                if daily_close:
                    # Duplicated daily bars cannot silently choose a value for a session.
                    counts = {}
                    for row in source:
                        ticker = row["ticker"]
                        counts[ticker] = counts.get(ticker, 0) + 1
                    for ticker, reference in references.items():
                        if counts.get(ticker, 0) > 1:
                            reference.update(status="AMBIGUOUS_SESSION", inputs=[])
                    if prefer_scoped_sql:
                        return _scoped_market_result(
                            task, source, source_sql, references, audit,
                            "NOT_REQUIRED_TYPED_DAILY_CLOSE",
                        )
                if close_comparison and prefer_scoped_sql:
                    return _scoped_market_result(
                        task, source, source_sql, references, audit,
                        "NOT_REQUIRED_TYPED_CLOSE_COMPARISON",
                    )
                audit["input_rows"] = references
                if all(reference["status"] != "ANSWERABLE" for reference in references.values()):
                    # Source capability is checked by real scoped DB reads,
                    # not inferred from a model's empty/invalid query. There
                    # is no financial number to generate when every requested
                    # metric/period is absent or has insufficient coverage.
                    result = {
                        "status": "SOURCE_LIMITED",
                        "entities": {
                            ticker: {**reference, "value": None}
                            for ticker, reference in references.items()
                        },
                    }
                    audit.update(
                        status="COMPLETED_COVERAGE_ONLY",
                        result=result,
                        source_sql=source_sql,
                        sql_generation="NOT_REQUIRED_VERIFIED_SOURCE_LIMIT",
                    )
                    return result
                scoped_allowed = table == "price_bars" and task.operation in {
                    "quote", "history", "aggregate", "compare", "return", "indicator",
                    "calculate",
                }
                if subtraction_days or prefer_scoped_sql and (scoped_allowed or matched_trade):
                    return _scoped_market_result(
                        task, source, source_sql, references, audit, "NOT_REQUIRED_TYPED_SQL",
                    )
                availability = {
                    "scope": scope.manifest(),
                    "calendar_anchor": calendar_anchor.isoformat(),
                    "timezone": "Asia/Ho_Chi_Minh",
                    "requested_tickers": tickers,
                    "items": [
                        {
                            "ticker": ticker,
                            "bar_count": len(reference["inputs"]),
                            "required_bars": reference["required_rows"],
                            "enough_bars": reference["status"] == "ANSWERABLE",
                            "available_dates": [
                                row["date"].isoformat() for row in reference["inputs"]
                            ],
                        }
                        for ticker, reference in references.items()
                    ],
                }
                catalog = build_data_catalog()
                audit["catalog_sha256"] = _hash(catalog)
                generation_start = time.perf_counter()
                try:
                    async with asyncio.timeout(generation_timeout_seconds):
                        raw_sql = await generate_market_sql(
                            task, catalog, availability, user_id, gateway
                        )
                except (TimeoutError, GeminiRateLimitError, GeminiUnavailable) as exc:
                    if not scoped_allowed:
                        raise
                    audit["sql_generation_failure"] = type(exc).__name__
                    return _scoped_market_result(
                        task, source, source_sql, references, audit, "SCOPED_SQL_PROVIDER_FALLBACK",
                    )
                audit.update(
                    raw_sql=raw_sql, generation_seconds=time.perf_counter() - generation_start
                )
                prepared = prepare_market_sql(raw_sql, projections, max_rows=max_rows)
                audit.update(
                    executed_sql=prepared.executed_sql,
                    sql_sha256=_hash(prepared.executed_sql),
                    qualified_sql=prepared.qualified_sql,
                    column_lineage=prepared.column_lineage,
                    source_columns=prepared.source_columns,
                )
                if table not in prepared.referenced_tables:
                    raise MarketSqlResultError("SQL did not query the requested metric source")
                if f"{table}.{metric}" not in prepared.column_lineage.get("value", ()):
                    raise MarketSqlResultError("SQL value has no lineage to the requested measure")
                if matched_trade and "quote_events.event_time" not in prepared.column_lineage.get(
                    "event_time", (),
                ):
                    raise MarketSqlResultError("SQL timestamp has no lineage to the matched trade")
                execute_start = time.perf_counter()
                sql_rows = await _bounded_rows(
                    connection, prepared.executed_sql, cap=max_rows, byte_cap=1000000
                )
                audit.update(
                    rows=sql_rows,
                    rows_sha256=_hash(sql_rows),
                    database_seconds=time.perf_counter() - execute_start,
                )
                result = validate_market_rows(
                    task,
                    sql_rows,
                    references,
                    aggregate=market_sql_result_mode(task) == "aggregate",
                )
                audit.update(status="COMPLETED", result=result)
                return result
    except Exception as exc:
        audit.update(status="FAILED", error_type=type(exc).__name__)
        if isinstance(exc, (ValueError, MarketSqlResultError)):
            audit["error"] = str(exc)[:2000]
        raise
    finally:
        audit["total_seconds"] = time.perf_counter() - started
