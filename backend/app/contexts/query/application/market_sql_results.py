"""Validate SQL outputs against the requested operation and scoped source rows.

The checks do not substitute reference values for a failed model query. The
caller must retain model SQL/rows and report a validation failure separately.
This is runtime verification; acceptance gold remains independently calculated
from captured provider packets, not from this module.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, localcontext
from typing import Any
from zoneinfo import ZoneInfo

from app.contexts.market.domain.models import SSI_TRADE_CHANNELS
from app.contexts.query.application.query_plan import QueryTask

VN = ZoneInfo("Asia/Ho_Chi_Minh")
_EARLIEST_EVENT_TIME = datetime.min.replace(tzinfo=UTC)
BAR_COLUMNS = frozenset({"open", "high", "low", "close", "volume", "value"})
FUNDAMENTAL_COLUMNS = frozenset({"pe", "pb", "eps", "roe", "market_cap", "dividend_yield"})


class MarketSqlResultError(ValueError):
    """The model query did not complete the scoped, confirmed request."""


def source_day(value: Any) -> date:
    if isinstance(value, datetime):
        return (
            value.replace(tzinfo=UTC).astimezone(VN).date()
            if value.tzinfo is None
            else value.astimezone(VN).date()
        )
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def decimal_number(value: Any) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise MarketSqlResultError("A missing/non-numeric source value is not zero")
    try:
        result = Decimal(str(value))
    except Exception as exc:
        raise MarketSqlResultError("SQL returned a non-numeric measure") from exc
    if not result.is_finite():
        raise MarketSqlResultError("SQL returned a non-finite measure")
    return result


def _event_time(value: Any) -> datetime | None:
    if value is None:
        return None
    try:
        timestamp = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return timestamp if timestamp.utcoffset() is not None else None


def _scoped_trade_time(source: dict[str, Any], as_of: datetime) -> datetime | None:
    channel = SSI_TRADE_CHANNELS.get(source.get("provider"))
    timestamp = _event_time(source.get("event_time"))
    if (
        channel is not None
        and source.get("channel") == channel
        and timestamp is not None
        and timestamp <= as_of
        and timestamp.astimezone(VN).time() != time.min
    ):
        return timestamp
    return None


def is_opening_gap(task: QueryTask) -> bool:
    return (
        task.service == "market"
        and task.operation == "compare"
        and task.metrics == ["price_bars.open"]
        and task.aggregation == "none"
        and task.parameters.comparison == "percent_change"
        and task.parameters.baseline == "previous_trading_session"
    )


def is_exact_close_comparison(task: QueryTask) -> bool:
    return (
        task.service == "market" and task.operation == "return"
        and task.metrics == ["price_bars.close"] and task.quote_kind == "daily_close"
        and task.time_scope.kind == "comparison" and task.parameters.baseline == "unspecified"
    )


def market_subtraction_dates(task: QueryTask) -> tuple[date, date] | None:
    """Return exact minuend/subtrahend days for supported Market calculations."""
    if task.operation != "calculate":
        return None
    if (
        task.service != "market" or task.parameters.formula != "subtract"
        or task.parameters.comparison not in {"none", "difference"}
        or task.depends_on or task.quote_kind in {"matched_trade", "minute_close"}
    ):
        raise MarketSqlResultError("Unsupported Market calculation")
    scope = task.time_scope
    if scope.kind == "comparison" and len(scope.intervals) == 2:
        left, right = (interval.date for interval in scope.intervals)
    elif scope.kind == "date_range":
        left, right = scope.end, scope.start
    else:
        left, right = None, None
    if left is None or right is None or left == right:
        raise MarketSqlResultError("Market subtraction needs two distinct exact source dates")
    return left, right


def opening_gap_results(
    task: QueryTask, source_rows: list[dict[str, Any]], as_of: datetime
) -> dict[str, Any]:
    """Calculate the opening change from each instrument's reported daily bars."""
    if not is_opening_gap(task) or task.time_scope.kind not in {
        "date",
        "latest_available",
        "unspecified",
    }:
        raise MarketSqlResultError("Opening gap requires an exact date or latest available session")
    target = task.time_scope.date if task.time_scope.kind == "date" else None
    grouped: dict[str, list[tuple[date, dict[str, Any]]]] = {
        entity.ticker: [] for entity in task.entities if entity.ticker
    }
    for row in source_rows:
        day = source_day(row["ts"])
        if day > source_day(as_of):
            raise MarketSqlResultError("Reference input is outside data-time scope")
        ticker = str(row["ticker"]).upper()
        if ticker not in grouped:
            raise MarketSqlResultError("Source returned an unrequested ticker")
        if target is None or day <= target:
            grouped[ticker].append((day, row))

    outputs = {
        ticker: _opening_gap_entity(rows, target) for ticker, rows in grouped.items()
    }
    return {
        "status": "COMPLETE"
        if outputs and all(row["status"] == "ANSWERABLE" for row in outputs.values())
        else "SOURCE_LIMITED",
        "entities": outputs,
    }


def _opening_gap_entity(
    rows: list[tuple[date, dict[str, Any]]], target: date | None
) -> dict[str, Any]:
    if len({row.get("instrument_id") for _, row in rows}) > 1:
        raise MarketSqlResultError(
            "Ticker maps to more than one exchange/instrument; clarify identity"
        )
    by_day: dict[date, list[dict[str, Any]]] = defaultdict(list)
    for day, row in rows:
        by_day[day].append(row)
    days = sorted(by_day)[-2:]
    inputs: list[dict[str, Any]] = []
    value = None
    if not days or (target is not None and days[-1] != target):
        status = "NO_DATA"
    elif any(len(by_day[day]) != 1 for day in days):
        status = "AMBIGUOUS_SESSION"
    else:
        operands = [(days[-1], "open", "target_open")]
        if len(days) == 2:
            operands.insert(0, (days[0], "close", "previous_close"))
        for day, metric, role in operands:
            source = by_day[day][0]
            raw_value = source.get(metric)
            try:
                price = decimal_number(raw_value) if raw_value is not None else None
            except MarketSqlResultError:
                price = None
            inputs.append(
                {"date": day, "value": price, "metric": metric, "role": role, "source_row": source}
            )
        if len(inputs) < 2:
            status = "INSUFFICIENT_COVERAGE"
        elif any(row["source_row"].get(row["metric"]) is None for row in inputs):
            status = "MISSING_METRIC"
        elif any(row["value"] is None or row["value"] <= 0 for row in inputs):
            status = "INVALID_METRIC"
        else:
            status = "ANSWERABLE"
            previous_close, target_open = (row["value"] for row in inputs)
            with localcontext() as context:
                context.prec = 34
                value = (target_open - previous_close) * Decimal(100) / previous_close
    return {
        "status": status,
        "value": value,
        "observations": [row["source_row"] for row in inputs],
        "inputs": inputs,
        "required_rows": 2,
        "sample_count": len(inputs),
        "metric": "opening_gap",
    }


def requested_metric(task: QueryTask) -> tuple[str, str]:
    if task.operation == "return" or (
        task.operation == "indicator"
        and task.metrics
        and task.metrics[0].rsplit(".", 1)[-1] in {"sma", "rsi"}
    ):
        return "price_bars", "close"
    if len(task.metrics) != 1:
        raise MarketSqlResultError(
            "This SQL result contract requires one requested metric per task"
        )
    label = task.metrics[0]
    column = label.rsplit(".", 1)[-1].casefold()
    if market_subtraction_dates(task) is not None:
        if (
            column not in BAR_COLUMNS
            or ("." in label and not label.startswith("price_bars."))
            or task.constraints.table not in {None, "price_bars"}
        ):
            raise MarketSqlResultError("Market subtraction needs a single daily bar metric")
        return "price_bars", column
    if label.startswith("quote_events."):
        if column not in {"price", "volume"} or task.aggregation not in {"none", "max"}:
            raise MarketSqlResultError("Cumulative quote observations cannot be summed/averaged")
        return "quote_events", column
    if label.startswith("market_features."):
        from app.contexts.market.application.data_catalog import PUBLIC_MODELS

        if column not in PUBLIC_MODELS["market_features"].__table__.columns:
            raise MarketSqlResultError("Unknown persisted feature column")
        return "market_features", column
    if column in BAR_COLUMNS:
        return "price_bars", column
    if column in FUNDAMENTAL_COLUMNS:
        return "market_fundamentals", column
    if column in {"price", "quote"}:
        return "quote_events", "price"
    raise MarketSqlResultError("Requested Market metric is not in the verified catalog")


def _window(
    task: QueryTask, rows: list[dict[str, Any]], calendar_anchor: datetime
) -> tuple[list[dict[str, Any]], int | None]:
    if operands := market_subtraction_dates(task):
        return [row for day in operands for row in rows if row["date"] == day], len(operands)
    scope = task.time_scope
    rows = sorted(
        rows,
        key=lambda row: (row["date"], _event_time(row.get("event_time")) or _EARLIEST_EVENT_TIME),
    )
    required = None
    if scope.kind == "date":
        if task.operation in {"indicator", "return"}:
            if not any(row["date"] == scope.date for row in rows):
                return [], None
            rows = [row for row in rows if row["date"] <= scope.date]
        else:
            rows = [row for row in rows if row["date"] == scope.date]
    elif scope.kind in {"date_range", "calendar_period"}:
        if scope.start is None or scope.end is None:
            raise MarketSqlResultError("An unresolved calendar period cannot execute")
        rows = [row for row in rows if scope.start <= row["date"] <= scope.end]
    elif scope.kind == "rolling":
        anchor = scope.end or scope.date
        if anchor is not None:
            rows = [row for row in rows if row["date"] <= anchor]
        if scope.start is not None:
            rows = [row for row in rows if row["date"] >= scope.start]
        if scope.unit == "trading_sessions":
            required = scope.count
            if required is None:
                raise MarketSqlResultError("Missing requested session count")
            if task.operation == "return":
                required += 1
            rows = rows[-required:]
        elif scope.unit == "calendar_days" and scope.count:
            end = anchor or source_day(calendar_anchor)
            start = end - timedelta(days=scope.count - 1)
            rows = [row for row in rows if start <= row["date"] <= end]
        else:
            raise MarketSqlResultError("Rolling calendar unit needs resolved date boundaries")
    elif scope.kind == "comparison" and task.operation == "return":
        days = [interval.date for interval in scope.intervals]
        if len(days) != 2 or any(day is None for day in days) or days[0] >= days[1]:
            raise MarketSqlResultError("Return comparison needs two chronological exact dates")
        if any(not any(row["date"] == day for row in rows) for day in days):
            return [], None
        rows = [row for row in rows if row["date"] in days]
    elif scope.kind not in {"unspecified", "latest_available"}:
        raise MarketSqlResultError("Unresolved time scope cannot execute SQL")
    if task.operation == "indicator" and task.metrics[0].rsplit(".", 1)[-1] in {"sma", "rsi"}:
        period = task.parameters.period
        family = task.metrics[0].rsplit(".", 1)[-1].casefold() if task.metrics else ""
        if family not in {"sma", "rsi"} or not period:
            raise MarketSqlResultError("Indicator family/period is not resolved")
        required = period + (1 if family == "rsi" else 0)
        rows = rows[-required:]
    elif task.operation == "return":
        if task.parameters.baseline == "previous_trading_session":
            rows, required = rows[-2:], 2
        elif scope.kind in {"date_range", "calendar_period"}:
            first_session = scope.kind == "calendar_period" and task.parameters.baseline == "interval_start"
            if (not rows or rows[-1]["date"] != scope.end
                    or (not first_session and rows[0]["date"] != scope.start)):
                return [], None
            rows, required = ([rows[0], rows[-1]] if len(rows) > 1 else rows), 2
        elif scope.kind == "comparison":
            required = 2
        elif scope.kind != "rolling":
            raise MarketSqlResultError(
                "Return needs explicit endpoints or a trading-session baseline"
            )
    elif task.operation in {"quote", "fundamental"} or (
        task.operation == "compare" and task.aggregation == "none"
    ):
        rows = rows[-1:]
    return rows, required


def reference_inputs(
    task: QueryTask,
    source_rows: list[dict[str, Any]],
    as_of: datetime,
    *,
    calendar_anchor: datetime | None = None,
) -> dict[str, dict[str, Any]]:
    """Select scoped input rows for verification, preserving their source IDs."""
    _table, metric = requested_metric(task)
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for source in source_rows:
        timestamp = source.get("ts", source.get("event_time", source.get("as_of")))
        if task.quote_kind == "matched_trade":
            timestamp = _scoped_trade_time(source, as_of)
            if timestamp is None:
                continue
            clock = task.time_scope.clock_time
            if clock and timestamp.astimezone(VN).strftime("%H:%M") != clock:
                continue
        day = source_day(timestamp)
        if day > source_day(as_of):
            raise MarketSqlResultError("Reference input is outside data-time scope")
        value = source.get(metric)
        grouped[str(source["ticker"]).upper()].append(
            {
                **source,
                "source_row": source,
                "date": day,
                "value": decimal_number(value) if value is not None else None,
                "metric": metric,
            }
        )
    tickers = [entity.ticker for entity in task.entities if entity.ticker]
    if not tickers:
        raise MarketSqlResultError("Company-specific SQL task needs verified tickers")
    result = {}
    for ticker in tickers:
        if len({row.get("instrument_id") for row in grouped[ticker]}) > 1:
            raise MarketSqlResultError(
                "Ticker maps to more than one exchange/instrument; clarify identity"
            )
        selected, required = _window(task, grouped[ticker], calendar_anchor or as_of)
        status = "ANSWERABLE" if selected else "NO_DATA"
        if selected and task.quote_kind == "matched_trade" and task.operation == "quote":
            selected_time = _event_time(selected[-1]["event_time"])
            if any(
                _event_time(row["event_time"]) == selected_time
                and row["value"] != selected[-1]["value"]
                for row in grouped[ticker]
            ):
                selected, status = [], "AMBIGUOUS_TRADE_TIME"
        if ((task.operation == "calculate" or is_exact_close_comparison(task))
                and len({row["date"] for row in selected}) < len(selected)):
            selected, status = [], "AMBIGUOUS_SESSION"
        elif any(row["value"] is None for row in selected):
            status = "MISSING_METRIC"
        elif is_exact_close_comparison(task) and any(row["value"] <= 0 for row in selected):
            status = "INVALID_PRICE"
        if required and len(selected) < required and status != "AMBIGUOUS_SESSION":
            status = "INSUFFICIENT_COVERAGE"
        result[ticker] = {"status": status, "inputs": selected, "required_rows": required}
    return result


def value_of_market_inputs(task: QueryTask, inputs: list[dict[str, Any]]) -> Decimal:
    """Calculate a typed measure from the same source rows used to validate SQL."""
    values = [row["value"] for row in inputs]
    with localcontext() as context:
        context.prec = 34
        if task.operation == "indicator" and task.metrics[0].rsplit(".", 1)[-1] in {"sma", "rsi"}:
            if task.metrics[0].rsplit(".", 1)[-1].casefold() == "sma":
                return sum(values) / len(values)
            changes = [right - left for left, right in zip(values, values[1:], strict=False)]
            gains = sum(max(change, Decimal(0)) for change in changes)
            losses = sum(max(-change, Decimal(0)) for change in changes)
            if not losses:
                # Match the published application's simple-gain/loss variant.
                return Decimal(100)
            return Decimal(100) - Decimal(100) / (Decimal(1) + gains / losses)
        if task.operation == "return":
            if not values[0]:
                raise MarketSqlResultError("Cannot divide by a zero baseline")
            return (values[-1] / values[0] - Decimal(1)) * Decimal(100)
        if operands := market_subtraction_dates(task):
            by_day = {row["date"]: row["value"] for row in inputs}
            if len(inputs) != len(operands) or set(by_day) != set(operands):
                raise MarketSqlResultError("Market subtraction lacks both exact operands")
            return by_day[operands[0]] - by_day[operands[1]]
        if task.aggregation == "mean":
            return sum(values) / len(values)
        if task.aggregation == "sum":
            return sum(values)
        if task.aggregation == "min":
            return min(values)
        if task.aggregation == "max":
            return max(values)
        if task.aggregation == "count":
            return Decimal(len(values))
        return values[-1]


def validate_market_rows(
    task: QueryTask,
    sql_rows: list[dict[str, Any]],
    references: dict[str, dict[str, Any]],
    *,
    aggregate: bool,
) -> dict[str, Any]:
    """Reject incomplete/wrong SQL; never replace its outputs with a gold answer."""
    rows_by_ticker: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in sql_rows:
        if not isinstance(row.get("ticker"), str):
            raise MarketSqlResultError("SQL output requires a ticker per result")
        ticker = row["ticker"].upper()
        if ticker not in references:
            raise MarketSqlResultError("SQL returned an unrequested ticker")
        rows_by_ticker[ticker].append(row)
    outputs = {}
    for ticker, reference in references.items():
        actual = rows_by_ticker[ticker]
        inputs = reference["inputs"]
        if reference["status"] != "ANSWERABLE":
            # Aggregate SQL may faithfully report a smaller sample; it cannot
            # turn it into a completed requested-window answer.
            if not aggregate and actual:
                actual_days = [source_day(row.get("date")) for row in actual]
                if sorted(actual_days) != sorted(row["date"] for row in inputs):
                    raise MarketSqlResultError(
                        "SQL substituted another period for unavailable data"
                    )
            if reference["status"] in {"NO_DATA", "MISSING_METRIC"} and any(
                row.get("value") is not None for row in actual
            ):
                raise MarketSqlResultError(
                    "SQL fabricated a value for an unavailable metric/period"
                )
            outputs[ticker] = {**reference, "value": None}
            continue
        expected = value_of_market_inputs(task, inputs)
        if aggregate:
            if len(actual) != 1:
                raise MarketSqlResultError(
                    "Aggregate SQL must return one result per requested ticker"
                )
            row = actual[0]
            if decimal_number(row.get("sample_count")) != len(inputs):
                raise MarketSqlResultError("SQL used the wrong number of source rows")
            if (
                source_day(row.get("start_date")) != inputs[0]["date"]
                or source_day(row.get("end_date")) != inputs[-1]["date"]
            ):
                raise MarketSqlResultError("SQL aggregate does not cover the requested dates")
            observed = decimal_number(row.get("value"))
            tolerance = Decimal("0.005") if task.aggregation == "mean" else Decimal("0.000001")
            if abs(observed - expected) > tolerance:
                raise MarketSqlResultError("SQL aggregate is not the requested operation/metric")
            value = observed
        else:
            ordered = sorted(actual, key=lambda row: source_day(row.get("date")))
            if len(ordered) != len(inputs):
                raise MarketSqlResultError("SQL omitted requested observations or an operand")
            source_order = (
                sorted(inputs, key=lambda source: source["date"])
                if task.operation == "calculate" else inputs
            )
            for row, source in zip(ordered, source_order, strict=True):
                if (
                    source_day(row.get("date")) != source["date"]
                    or decimal_number(row.get("value")) != source["value"]
                ):
                    raise MarketSqlResultError("SQL changed an operand, metric or requested date")
                if task.quote_kind == "matched_trade" and (
                    _event_time(row.get("event_time")) != _event_time(source["event_time"])
                ):
                    raise MarketSqlResultError("SQL did not return the verified trade timestamp")
            # Derived measures are calculated only from
            # the source-exact input rows actually returned by model SQL.
            value = value_of_market_inputs(
                task,
                [
                    {**source, "value": decimal_number(row["value"])}
                    for row, source in zip(ordered, source_order, strict=True)
                ],
            )
        outputs[ticker] = {
            "status": "ANSWERABLE",
            "value": value,
            "observations": actual,
            "inputs": inputs,
            "sample_count": len(inputs),
            "metric": requested_metric(task)[1],
        }
    return {
        "status": "COMPLETE"
        if all(row["status"] == "ANSWERABLE" for row in outputs.values())
        else "SOURCE_LIMITED",
        "entities": outputs,
    }
