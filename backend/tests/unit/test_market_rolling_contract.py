"""Offline contract countercontrols; these do not measure model/source quality."""

from datetime import UTC, date, datetime, time
from decimal import Decimal

import pytest
from app.contexts.query.application.market_sql_results import (
    VN,
    MarketSqlResultError,
    reference_inputs,
    validate_market_rows,
)
from app.contexts.query.application.query_plan import QueryTask, TimeScope
from app.contexts.query.infrastructure.market_sql_execution import _requested_date_bounds
from app.contexts.query.infrastructure.market_task_service import _history_days
from pydantic import ValidationError

AS_OF = datetime(2024, 2, 20, 12, tzinfo=UTC)


def task(**updates):
    value = {
        "task_id": "m",
        "service": "market",
        "operation": "aggregate",
        "interpreted_question": "Requested measure over a counted source window",
        "entities": [{"mention": "AAA", "ticker": "AAA", "entity_id": "AAA"}],
        "metrics": ["price_bars.volume"],
        "aggregation": "mean",
        "time_scope": {
            "kind": "rolling",
            "count": 2,
            "unit": "trading_sessions",
            "end": "2024-02-08",
        },
    }
    value.update(updates)
    return QueryTask.model_validate(value)


def source_rows():
    return [
        {
            "id": str(day),
            "ticker": "AAA",
            "instrument_id": "AAA",
            "ts": date(2024, 2, day),
            "volume": Decimal(day * 10),
            "close": Decimal(day),
            "high": Decimal(day + 10),
            "low": Decimal(day - 5),
        }
        for day in (5, 6, 7, 8, 9, 12, 13, 16)
    ]


@pytest.mark.parametrize(
    "scope",
    [
        {"end": "2024-02-08"},
        {"date": "2024-02-08"},
        {"date": "2024-02-08", "end": "2024-02-08"},
        {"start": "2024-02-06", "end": "2024-02-08"},
        {},
    ],
)
def test_counted_window_keeps_unambiguous_explicit_or_latest_anchor(scope):
    window = TimeScope(kind="rolling", count=3, unit="trading_sessions", **scope)
    assert window.count == 3
    for key, value in scope.items():
        assert getattr(window, key).isoformat() == value


@pytest.mark.parametrize(
    "scope",
    [
        {"kind": "rolling", "count": 2, "unit": "trading_sessions", "start": "2024-02-01"},
        {
            "kind": "rolling",
            "count": 2,
            "unit": "trading_sessions",
            "date": "2024-02-08",
            "end": "2024-02-09",
        },
        {
            "kind": "rolling",
            "count": 2,
            "unit": "trading_sessions",
            "date": "2024-02-08",
            "start": "2024-02-01",
            "end": "2024-02-08",
        },
        {
            "kind": "rolling",
            "count": 2,
            "unit": "trading_sessions",
            "start": "2024-02-09",
            "end": "2024-02-08",
        },
        {"kind": "rolling", "unit": "trading_sessions", "end": "2024-02-08"},
        {"kind": "rolling", "count": 2, "end": "2024-02-08"},
        {"kind": "date_range", "end": "2024-02-08"},
        {"kind": "date_range", "start": "2024-02-01"},
    ],
)
def test_rolling_exception_does_not_relax_other_required_boundaries(scope):
    with pytest.raises(ValidationError):
        TimeScope.model_validate(scope)


@pytest.mark.parametrize(
    "count,end,expected",
    [(2, "2024-02-08", [7, 8]), (3, "2024-02-09", [7, 8, 9]), (2, "2024-02-11", [8, 9])],
)
@pytest.mark.parametrize("reverse", [False, True])
def test_session_selection_filters_end_before_count_and_ignores_source_order(
    count, end, expected, reverse
):
    requested = task(
        time_scope={"kind": "rolling", "count": count, "unit": "trading_sessions", "end": end}
    )
    source = source_rows()
    if reverse:
        source.reverse()
    reference = reference_inputs(requested, source, AS_OF)["AAA"]
    assert reference["status"] == "ANSWERABLE"
    assert reference["required_rows"] == count
    assert [row["date"].day for row in reference["inputs"]] == expected


def test_each_issuer_gets_its_own_n_sessions_before_explicit_end():
    requested = task(entities=[{"mention": ticker, "ticker": ticker} for ticker in ("AAA", "BBB")])
    source = source_rows()
    source += [
        {**row, "ticker": "BBB", "instrument_id": "BBB"}
        for row in source_rows()
        if row["ts"].day != 8
    ]
    references = reference_inputs(requested, source, AS_OF)
    assert [row["date"].day for row in references["AAA"]["inputs"]] == [7, 8]
    assert [row["date"].day for row in references["BBB"]["inputs"]] == [6, 7]


@pytest.mark.parametrize("anchor_field", ["end", "date"])
def test_calendar_days_preserve_calendar_gaps_instead_of_counting_sessions(anchor_field):
    calendar = task(
        time_scope={
            "kind": "rolling",
            "count": 3,
            "unit": "calendar_days",
            anchor_field: "2024-02-12",
        }
    )
    sessions = task(
        time_scope={
            "kind": "rolling",
            "count": 3,
            "unit": "trading_sessions",
            anchor_field: "2024-02-12",
        }
    )
    calendar_rows = reference_inputs(calendar, source_rows(), AS_OF)["AAA"]["inputs"]
    session_rows = reference_inputs(sessions, source_rows(), AS_OF)["AAA"]["inputs"]
    assert [row["date"].day for row in calendar_rows] == [12]
    assert [row["date"].day for row in session_rows] == [8, 9, 12]


def test_calendar_anchor_is_request_time_and_as_of_remains_source_eligibility():
    requested = task(time_scope={"kind": "rolling", "count": 2, "unit": "calendar_days"})
    old_cutoff = datetime(2024, 2, 9, 18, tzinfo=UTC)
    source = [row for row in source_rows() if row["ts"] <= old_cutoff.date()]
    reference = reference_inputs(
        requested, source, old_cutoff, calendar_anchor=datetime(2024, 2, 12, 12, tzinfo=UTC)
    )["AAA"]
    assert reference["status"] == "NO_DATA"
    assert reference["inputs"] == []
    with pytest.raises(MarketSqlResultError, match="outside data-time scope"):
        reference_inputs(requested, source_rows(), old_cutoff)


def test_explicit_calendar_end_wins_over_calendar_anchor_and_latest_source_day():
    requested = task(
        time_scope={"kind": "rolling", "count": 3, "unit": "calendar_days", "end": "2024-02-09"}
    )
    reference = reference_inputs(requested, source_rows(), AS_OF, calendar_anchor=AS_OF)["AAA"]
    assert [row["date"].day for row in reference["inputs"]] == [7, 8, 9]


def test_paired_rolling_envelope_cannot_reach_earlier_to_fill_missing_sessions():
    requested = task(
        time_scope={
            "kind": "rolling",
            "count": 3,
            "unit": "trading_sessions",
            "start": "2024-02-08",
            "end": "2024-02-09",
        }
    )
    references = reference_inputs(requested, source_rows(), AS_OF)
    assert references["AAA"]["status"] == "INSUFFICIENT_COVERAGE"
    assert [row["date"].day for row in references["AAA"]["inputs"]] == [8, 9]
    result = validate_market_rows(requested, [], references, aggregate=True)
    assert result["status"] == "SOURCE_LIMITED"
    assert result["entities"]["AAA"]["value"] is None


def test_null_inside_counted_window_cannot_be_replaced_by_an_older_non_null_row():
    source = source_rows()
    source[3]["volume"] = None
    reference = reference_inputs(task(), source, AS_OF)["AAA"]
    assert reference["status"] == "MISSING_METRIC"
    assert [row["date"].day for row in reference["inputs"]] == [7, 8]


def test_sql_using_later_dates_is_rejected_against_explicit_end():
    requested = task()
    output = {
        "ticker": "AAA",
        "value": 145,
        "sample_count": 2,
        "start_date": "2024-02-13",
        "end_date": "2024-02-16",
    }
    with pytest.raises(MarketSqlResultError, match="requested dates"):
        validate_market_rows(
            requested, [output], reference_inputs(requested, source_rows(), AS_OF), aggregate=True
        )


def test_return_count_requires_the_extra_baseline_inside_the_anchored_window():
    requested = task(operation="return", metrics=["price_bars.close"], aggregation="none")
    reference = reference_inputs(requested, source_rows(), AS_OF)["AAA"]
    assert reference["required_rows"] == 3
    assert [row["date"].day for row in reference["inputs"]] == [6, 7, 8]


@pytest.mark.parametrize("family,period,required", [("sma", 2, 2), ("rsi", 2, 3)])
def test_parameterized_indicator_inputs_stay_at_or_before_rolling_end(family, period, required):
    requested = task(
        operation="indicator",
        metrics=[family],
        aggregation="none",
        parameters={"period": period},
        time_scope={
            "kind": "rolling",
            "count": required,
            "unit": "trading_sessions",
            "end": "2024-02-08",
        },
    )
    reference = reference_inputs(requested, source_rows(), AS_OF)["AAA"]
    assert len(reference["inputs"]) == required
    assert reference["inputs"][-1]["date"] == date(2024, 2, 8)


@pytest.mark.parametrize(
    "scope,lower,upper",
    [
        (
            {"kind": "rolling", "count": 2, "unit": "trading_sessions", "end": "2024-02-08"},
            None,
            "2024-02-08",
        ),
        (
            {"kind": "rolling", "count": 2, "unit": "trading_sessions", "date": "2024-02-08"},
            None,
            "2024-02-08",
        ),
        (
            {
                "kind": "rolling",
                "count": 2,
                "unit": "trading_sessions",
                "start": "2024-02-06",
                "end": "2024-02-08",
            },
            "2024-02-06",
            "2024-02-08",
        ),
        (
            {"kind": "rolling", "count": 3, "unit": "calendar_days", "end": "2024-02-12"},
            "2024-02-10",
            "2024-02-12",
        ),
        ({"kind": "rolling", "count": 3, "unit": "calendar_days"}, "2024-02-18", "2024-02-20"),
        (
            {
                "kind": "rolling",
                "count": 3,
                "unit": "calendar_days",
                "start": "2024-02-11",
                "end": "2024-02-12",
            },
            "2024-02-11",
            "2024-02-12",
        ),
    ],
)
def test_projection_bounds_preserve_the_same_requested_window(scope, lower, upper):
    observed_lower, observed_upper = _requested_date_bounds(task(time_scope=scope), AS_OF)
    assert observed_lower == (
        datetime.combine(date.fromisoformat(lower), time.min, VN) if lower else None
    )
    assert observed_upper == datetime.combine(date.fromisoformat(upper), time.max, VN)


def test_exact_intraday_source_kind_and_original_date_bounds_are_preserved():
    requested = task(
        operation="quote",
        metrics=["quote_events.price"],
        aggregation="none",
        quote_kind="matched_trade",
        time_scope={"kind": "date", "date": "2024-02-08"},
    )
    source = [
        {
            "ticker": "AAA", "provider": "ssi-fcdata-v3", "channel": "ssi_v3_trade",
            "event_time": datetime(2024, 2, 8, hour, tzinfo=UTC), "price": price,
        }
        for hour, price in ((1, 10), (2, 12))
    ]
    reference = reference_inputs(requested, source, AS_OF)["AAA"]
    assert reference["inputs"][0]["value"] == Decimal(12)
    assert reference["inputs"][0]["source_row"]["event_time"].hour == 2
    assert _requested_date_bounds(requested, AS_OF) == (
        datetime(2024, 2, 8, tzinfo=VN),
        datetime.combine(date(2024, 2, 8), time.max, VN),
    )


@pytest.mark.parametrize(
    "unit,count,padding", [("trading_sessions", 250, 530), ("calendar_days", 500, 510)]
)
@pytest.mark.parametrize("anchor_field", ["end", "date"])
def test_refresh_lookback_reaches_historical_anchor_plus_requested_window(
    unit, count, padding, anchor_field
):
    anchor = date(2021, 6, 1)
    requested = task(
        time_scope={
            "kind": "rolling",
            "count": count,
            "unit": unit,
            anchor_field: anchor.isoformat(),
        }
    )
    assert _history_days(requested, AS_OF) == (AS_OF.astimezone(VN).date() - anchor).days + padding


def test_small_latest_window_preserves_existing_default_backfill_budget():
    requested = task(time_scope={"kind": "rolling", "count": 3, "unit": "trading_sessions"})
    assert _history_days(requested, AS_OF) == 400


def test_mixed_metric_single_aggregation_is_rejected_before_dispatch():
    with pytest.raises(ValidationError, match="one metric and aggregation"):
        task(metrics=["price_bars.high", "price_bars.low"], aggregation="max")


@pytest.mark.parametrize("tickers", [("AAA", "BBB"), ("FPT", "VCB")])
def test_multi_issuer_comparison_with_one_metric_remains_one_valid_task(tickers):
    result = task(
        operation="compare", entities=[{"mention": ticker, "ticker": ticker} for ticker in tickers]
    )
    assert [entity.ticker for entity in result.entities] == list(tickers)
    assert result.metrics == ["price_bars.volume"]
    assert result.aggregation == "mean"


def test_independent_metric_aggregations_remain_two_verifiable_results():
    high = task(task_id="highest", metrics=["price_bars.high"], aggregation="max")
    low = task(task_id="lowest", metrics=["price_bars.low"], aggregation="min")
    for requested, expected in ((high, Decimal(18)), (low, Decimal(2))):
        references = reference_inputs(requested, source_rows(), AS_OF)
        output = {
            "ticker": "AAA",
            "value": expected,
            "sample_count": 2,
            "start_date": "2024-02-07",
            "end_date": "2024-02-08",
        }
        result = validate_market_rows(requested, [output], references, aggregate=True)
        assert result["entities"]["AAA"]["value"] == expected


def test_missing_metric_clarification_and_other_domain_metric_lists_remain_valid():
    incomplete = task(metrics=[], aggregation="none", missing_fields=["metric"])
    assert incomplete.metrics == []
    financial = task(
        service="financial",
        operation="lookup",
        metrics=["metric A", "metric B"],
        aggregation="none",
    )
    assert financial.metrics == ["metric A", "metric B"]
    news = task(
        service="news", operation="verify", metrics=["topic A", "topic B"], aggregation="none"
    )
    assert news.constraints.topics == ["topic A", "topic B"]
