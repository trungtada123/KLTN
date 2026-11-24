"""Execute question-led SQL without selecting operands or replacing model SQL."""
from __future__ import annotations

import re
from datetime import datetime

from app.contexts.market.application.price_request import fold_price_text
from app.contexts.query.application.market_sql_results import VN
from app.contexts.query.application.query_plan import QueryTask
from app.contexts.query.infrastructure.market_query_generation import generate_market_query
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
        "57014": "Statement timeout; reduce query work while preserving the requested result",
    }
    if code in messages:
        return {"stage": "postgres_execution", "sqlstate": code, "message": messages[code]}
    return None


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
                               session_range: QueryTask | None = None):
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

    def prepare(draft):
        prepared = prepare_market_sql(
            draft.sql, public_projections, schema=schema, max_rows=max_rows,
            allow_cross_join=True, allow_lateral=True,
        )
        if prepared.output_columns != tuple(column.name for column in draft.columns):
            raise ValueError("SQL columns disagree with the declared result schema")
        return prepared

    audit.update(status="STARTED", mode="question_led_text_to_sql", sql_origin="model")
    model_attempts = {}
    audit["model_attempts"] = model_attempts

    async def generate(phase, *, samples, previous_draft=None, feedback=None):
        attempts = []
        model_attempts[phase] = attempts
        try:
            draft = await generate_market_query(
                market_question=question, catalog=catalog, calendar_anchor=calendar_anchor,
                market_samples=samples, gateway=gateway, user_id=user_id,
                previous_draft=previous_draft, repair_feedback=feedback, audit=attempts,
                review=phase == "review",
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

    try:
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
                samples = {}
                audit["phase"] = "sampling_public_market"
                report_progress("market", "running", "Đang đọc schema và mẫu dữ liệu thị trường")
                # Samples explain public market data, not preselected answer operands.
                for table, columns in schema.items():
                    selected = ", ".join('"' + column.replace('"', '""') + '"' for column in columns)
                    samples[table] = await _bounded_rows(
                        connection, f"SELECT {selected} FROM ({projections[table]}) AS sample LIMIT 3",
                        cap=3, byte_cap=100000)
                audit["phase"] = "generating_sql"
                report_progress("market", "running", "AI đang sinh SQL từ câu hỏi và schema")
                draft = await generate("generation", samples=samples)
                audit["initial_sql"] = draft.sql
                try:
                    prepared = prepare(draft)
                    feedback = None
                except ValueError as error:
                    prepared = None
                    feedback = _repair_feedback(error)
                    audit["initial_validation_feedback"] = feedback
                audit["phase"] = "reviewing_sql"
                report_progress("market", "running", "AI đang rà soát SQL theo yêu cầu")
                reviewed = await generate("review", samples=samples, previous_draft=draft, feedback=feedback)
                audit["model_review"] = {"performed": True, "sql_changed": reviewed.sql != draft.sql}
                if reviewed != draft:
                    prepared = None
                draft = reviewed
                audit["repairs"] = []
                for attempt in range(2):
                    audit.update(raw_sql=draft.sql, interpretation=draft.interpretation,
                                 assumptions=draft.assumptions)
                    try:
                        audit["phase"] = "validating_sql"
                        if prepared is None:
                            prepared = prepare(draft)
                        _check_closing_extreme(question, prepared.source_columns)
                        audit.update(executed_sql=prepared.executed_sql,
                                     column_lineage=prepared.column_lineage,
                                     source_columns=prepared.source_columns)
                        audit.pop("same_session_columns", None)
                        if prepared.same_session_columns:
                            audit["same_session_columns"] = prepared.same_session_columns
                        # A failed PG statement must be rolled back before model
                        # repair; the outer read-only snapshot remains unchanged.
                        async with connection.begin_nested():
                            audit["phase"] = "executing_sql"
                            report_progress("market", "running", "Đang thực thi SQL trên dữ liệu thị trường")
                            try:
                                rows = await _bounded_rows(connection, prepared.executed_sql,
                                                           cap=max_rows, byte_cap=1000000)
                            except ValueError as exc:
                                if "budget" in str(exc):
                                    raise MarketQueryResultLimit("Market SQL result exceeds this turn's display budget") from None
                                raise
                        break
                    except (ValueError, DBAPIError) as exc:
                        feedback = _repair_feedback(exc)
                        if attempt or feedback is None:
                            raise
                        audit["repairs"].append({"failed_sql": draft.sql, "feedback": feedback})
                        audit["phase"] = "repairing_sql"
                        report_progress("market", "running", "AI đang sửa SQL theo lỗi kiểm tra")
                        draft = await generate("repair", samples=samples, previous_draft=draft, feedback=feedback)
                        prepared = None
                result = {"columns": [column.model_dump() for column in draft.columns],
                          "rows": rows, "row_count": len(rows),
                          "interpretation": draft.interpretation,
                          "assumptions": draft.assumptions,
                          "verification": "read_only_sql_execution"}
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
            audit["provider_reason"] = ("rate_limited" if isinstance(exc, GeminiRateLimitError)
                                        else reasons.get(str(exc), "provider_unavailable"))
            audit["provider_status_codes"] = list(getattr(exc, "provider_status_codes", ()))
            audit["provider_transport_errors"] = list(getattr(exc, "provider_transport_errors", ()))
        if isinstance(exc, ValueError):
            audit["validation_error"] = str(exc)[:1000]
        raise
