"""Independent small arithmetic fixtures; not real-model quality scores."""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from app.contexts.query.application.market_sql_results import (
    MarketSqlResultError,
    reference_inputs,
    requested_metric,
    validate_market_rows,
)
from app.contexts.query.application.query_plan import QueryTask

ASOF = datetime(2024, 2, 12, tzinfo=UTC)


def task(**changes):
    return QueryTask.model_validate(
        dict(
            task_id="t",
            service="market",
            operation="quote",
            interpreted_question="Test request",
            entities=[{"mention": "AAA", "entity_id": "AAA", "ticker": "AAA"}],
            metrics=["price_bars.close"],
            time_scope={"kind": "latest_available"},
            **changes,
        )
    )


def rows(metric="close", values=(10, 12, 8)):
    return [
        {"id": n, "revision_id": "r1", "ticker": "AAA", "ts": date(2024, 2, day), metric: value}
        for n, (day, value) in enumerate(zip((7, 8, 9), values, strict=True))
    ]


def make_task(**changes):
    base = {
        "task_id": "t",
        "service": "market",
        "operation": "quote",
        "interpreted_question": "Test request",
        "entities": [{"mention": "AAA", "entity_id": "AAA", "ticker": "AAA"}],
        "metrics": ["price_bars.close"],
        "time_scope": {"kind": "latest_available"},
    }
    base.update(changes)
    return QueryTask.model_validate(base)


def quote_event(hour, price, *, day=9, provider="ssi-fcdata-v3", channel="ssi_v3_trade"):
    return {
        "ticker": "AAA", "provider": provider, "channel": channel,
        "event_time": datetime(2024, 2, day, hour, tzinfo=UTC), "price": price,
    }


@pytest.mark.parametrize("provider,channel", [
    ("ssi-fcdata-v3", "ssi_v3_trade"),
    ("ssi-fcdata-v2", "signalr_x_trade"),
])
def test_matched_trade_uses_latest_verified_event_and_exact_time(provider, channel):
    requested = make_task(metrics=["quote_events.price"], quote_kind="matched_trade")
    latest = quote_event(7, 110, provider=provider, channel=channel)
    older_same_price = quote_event(6, 110, provider=provider, channel=channel)
    source = [
        latest, older_same_price,
        quote_event(9, 120, provider=provider, channel="daily_summary_snapshot"),
    ]
    reference = reference_inputs(requested, source, ASOF)
    assert reference["AAA"]["inputs"][0]["source_row"] == latest
    sql = {"ticker": "AAA", "date": date(2024, 2, 9), "value": 110}
    for bad in (sql, {**sql, "event_time": older_same_price["event_time"]}):
        with pytest.raises(MarketSqlResultError, match="verified trade timestamp"):
            validate_market_rows(requested, [bad], reference, aggregate=False)
    result = validate_market_rows(
        requested, [{**sql, "event_time": latest["event_time"]}], reference, aggregate=False,
    )
    assert result["status"] == "COMPLETE"
    assert result["entities"]["AAA"]["inputs"][0]["source_row"] == latest


def test_matched_trade_limits_exact_date_to_verified_events():
    requested = make_task(
        metrics=["quote_events.price"], quote_kind="matched_trade",
        time_scope={"kind": "date", "date": "2024-02-09"},
    )
    source = [
        quote_event(7, 100, day=8),
        quote_event(8, 120, channel="daily_summary_snapshot"),
        quote_event(9, 130, provider="ssi-fcdata-v2"),
        quote_event(17, 140, day=8),  # Synthetic midnight on the requested VN date.
        {**quote_event(11, 150), "event_time": "2024-02-09"},
    ]
    reference = reference_inputs(requested, source, ASOF)
    assert reference["AAA"]["status"] == "NO_DATA"
    result = validate_market_rows(requested, [], reference, aggregate=False)
    assert result["status"] == "SOURCE_LIMITED"
    assert result["entities"]["AAA"]["value"] is None


def test_generic_latest_quote_can_keep_the_daily_summary_source():
    requested = make_task(metrics=["quote_events.price"], quote_kind="latest_available")
    summary = quote_event(17, 120, day=8, channel="daily_summary_snapshot")
    reference = reference_inputs(requested, [summary], ASOF)
    assert reference["AAA"]["status"] == "ANSWERABLE"
    assert reference["AAA"]["inputs"][0]["source_row"] == summary


def test_matched_trade_respects_exchange_minute_and_rejects_conflicting_same_time_prices():
    requested = make_task(
        metrics=["quote_events.price"], quote_kind="matched_trade",
        time_scope={"kind": "date", "date": "2024-02-09", "clock_time": "14:00"},
    )
    current = quote_event(7, 110)
    following = {**quote_event(7, 120), "event_time": datetime(2024, 2, 9, 7, 1, tzinfo=UTC)}
    reference = reference_inputs(requested, [current, following], ASOF)
    assert reference["AAA"]["inputs"][0]["source_row"] == current

    conflicting = {**current, "price": 105}
    reference = reference_inputs(requested, [current, following, conflicting], ASOF)
    assert reference["AAA"]["status"] == "AMBIGUOUS_TRADE_TIME"
    result = validate_market_rows(requested, [], reference, aggregate=False)
    assert result["status"] == "SOURCE_LIMITED"


@pytest.mark.parametrize("wrong", [10, 0, 42])
def test_close_value_must_equal_returned_source_operand(wrong):
    t = make_task()
    ref = reference_inputs(t, rows(), ASOF)
    with pytest.raises(MarketSqlResultError):
        validate_market_rows(
            t, [{"ticker": "AAA", "date": "2024-02-09", "value": wrong}], ref, aggregate=False
        )


def test_calendar_date_without_session_is_not_replaced_by_last_session():
    t = make_task(time_scope={"kind": "date", "date": "2024-02-10"})
    ref = reference_inputs(t, rows(), ASOF)
    assert ref["AAA"]["status"] == "NO_DATA"
    with pytest.raises(MarketSqlResultError):
        validate_market_rows(
            t, [{"ticker": "AAA", "date": "2024-02-09", "value": 8}], ref, aggregate=False
        )


def test_return_accepts_two_exact_comparison_dates():
    requested = make_task(operation="return", time_scope={"kind": "comparison", "intervals": [
        {"date": "2024-02-07"}, {"date": "2024-02-09"},
    ]})
    ref = reference_inputs(requested, rows(), ASOF)
    output = [{"ticker": "AAA", "date": row["date"], "value": row["value"]}
              for row in ref["AAA"]["inputs"]]
    result = validate_market_rows(requested, output, ref, aggregate=False)
    assert result["entities"]["AAA"]["value"] == Decimal(-20)


@pytest.mark.parametrize("end,expected", [("2024-02-09", "ANSWERABLE"),
                                         ("2024-02-10", "NO_DATA")])
def test_calendar_period_return_uses_first_session_but_keeps_exact_target(end, expected):
    requested = make_task(operation="return", parameters={"baseline": "interval_start"},
                     time_scope={"kind": "calendar_period", "start": "2024-02-01", "end": end,
                                 "expression": "từ đầu tháng đến ngày yêu cầu"})
    ref = reference_inputs(requested, rows(), ASOF)["AAA"]
    assert ref["status"] == expected
    if expected == "ANSWERABLE":
        assert [row["date"] for row in ref["inputs"]] == [date(2024, 2, 7), date(2024, 2, 9)]


@pytest.mark.parametrize("n,expected", [(2, Decimal(10)), (3, Decimal(10))])
def test_session_mean_uses_exact_window_and_lineage(n, expected):
    t = make_task(
        operation="aggregate",
        aggregation="mean",
        time_scope={"kind": "rolling", "count": n, "unit": "trading_sessions"},
    )
    ref = reference_inputs(t, rows(), ASOF)
    result = validate_market_rows(
        t,
        [
            {
                "ticker": "AAA",
                "value": expected,
                "sample_count": n,
                "start_date": ref["AAA"]["inputs"][0]["date"],
                "end_date": "2024-02-09",
            }
        ],
        ref,
        aggregate=True,
    )
    assert result["entities"]["AAA"]["value"] == expected
    assert len(result["entities"]["AAA"]["inputs"]) == n


@pytest.mark.parametrize(
    "changed", [{"sample_count": 1}, {"start_date": "2024-02-01"}, {"value": 8}]
)
def test_wrong_aggregate_count_dates_or_operation_are_rejected(changed):
    t = make_task(
        operation="aggregate",
        aggregation="mean",
        time_scope={"kind": "rolling", "count": 2, "unit": "trading_sessions"},
    )
    output = {
        "ticker": "AAA",
        "value": 10,
        "sample_count": 2,
        "start_date": "2024-02-08",
        "end_date": "2024-02-09",
        **changed,
    }
    with pytest.raises(MarketSqlResultError):
        validate_market_rows(t, [output], reference_inputs(t, rows(), ASOF), aggregate=True)


def test_return_preserves_negative_sign_and_source_exact_operands():
    t = make_task(
        operation="return",
        parameters={"baseline": "previous_trading_session", "formula": "percent_change"},
        time_scope={"kind": "date", "date": "2024-02-09"},
    )
    output = [
        {"ticker": "AAA", "date": "2024-02-08", "value": 12},
        {"ticker": "AAA", "date": "2024-02-09", "value": 8},
    ]
    result = validate_market_rows(t, output, reference_inputs(t, rows(), ASOF), aggregate=False)
    assert abs(
        result["entities"]["AAA"]["value"] - Decimal("-33.33333333333333333333333333333333")
    ) < Decimal("1e-30")
    with pytest.raises(MarketSqlResultError):
        validate_market_rows(t, output[:1], reference_inputs(t, rows(), ASOF), aggregate=False)


@pytest.mark.parametrize(("window", "expected", "operands"), [
    ({"kind": "comparison", "intervals": [{"date": "2024-02-07"}, {"date": "2024-02-09"}]},
     Decimal(2), [date(2024, 2, 7), date(2024, 2, 9)]),
    ({"kind": "date_range", "start": "2024-02-07", "end": "2024-02-09"},
     Decimal(-2), [date(2024, 2, 9), date(2024, 2, 7)]),
])
def test_market_absolute_delta_preserves_metric_endpoint_order_and_sign(window, expected, operands):
    t = make_task(
        operation="calculate", metrics=["price_bars.open"],
        parameters={"formula": "subtract"}, time_scope=window,
    )
    source = [{**row, "close": 100 + idx} for idx, row in enumerate(rows("open"))]
    reference = reference_inputs(t, source, ASOF)
    actual = [
        {"ticker": "AAA", "date": "2024-02-09", "value": 8},
        {"ticker": "AAA", "date": "2024-02-07", "value": 10},
    ]
    result = validate_market_rows(t, actual, reference, aggregate=False)
    row = result["entities"]["AAA"]
    assert result["status"] == "COMPLETE" and row["value"] == expected
    assert [item["date"] for item in row["inputs"]] == operands
    assert requested_metric(t) == ("price_bars", "open")
    for wrong in [actual[:1], [actual[0], {**actual[1], "value": 100}],
                  [actual[0], {**actual[1], "date": "2024-02-08"}]]:
        with pytest.raises(MarketSqlResultError):
            validate_market_rows(t, wrong, reference, aggregate=False)


@pytest.mark.parametrize(("source", "status"), [
    (rows()[1:], "INSUFFICIENT_COVERAGE"),
    (rows(values=(10, 12, None)), "MISSING_METRIC"),
    ([*rows(), {**rows()[0], "id": "duplicate"}], "AMBIGUOUS_SESSION"),
])
def test_market_absolute_delta_does_not_substitute_missing_or_duplicate_dates(source, status):
    t = make_task(
        operation="calculate", parameters={"formula": "subtract"},
        time_scope={"kind": "date_range", "start": "2024-02-07", "end": "2024-02-09"},
    )
    reference = reference_inputs(t, source, ASOF)
    output = validate_market_rows(t, [], reference, aggregate=False)
    assert output["status"] == "SOURCE_LIMITED"
    assert output["entities"]["AAA"]["status"] == status
    assert output["entities"]["AAA"]["value"] is None


@pytest.mark.parametrize(("source", "status"), [
    (rows()[1:], "NO_DATA"),
    (rows()[:-1], "NO_DATA"),
    (rows(values=(10, 12, None)), "MISSING_METRIC"),
    (rows(values=(0, 12, 8)), "INVALID_PRICE"),
    ([*rows(), {**rows()[0], "id": "duplicate"}], "AMBIGUOUS_SESSION"),
])
def test_exact_close_comparison_keeps_invalid_or_missing_sessions_unavailable(source, status):
    task = make_task(operation="return", quote_kind="daily_close", time_scope={
        "kind": "comparison", "intervals": [{"date": "2024-02-07"}, {"date": "2024-02-09"}],
    })
    results = validate_market_rows(task, [], reference_inputs(task, source, ASOF), aggregate=False)
    assert results["status"] == "SOURCE_LIMITED"
    assert results["entities"]["AAA"]["status"] == status
    assert results["entities"]["AAA"]["value"] is None


@pytest.mark.parametrize(("formula", "metric", "scope"), [
    ("ratio", "price_bars.close",
     {"kind": "date_range", "start": "2024-02-07", "end": "2024-02-09"}),
    ("subtract", "market_fundamentals.pe",
     {"kind": "date_range", "start": "2024-02-07", "end": "2024-02-09"}),
    ("subtract", "price_bars.close", {"kind": "latest_available"}),
])
def test_unsupported_market_calculations_cannot_fall_through_to_a_quote(formula, metric, scope):
    t = make_task(operation="calculate", metrics=[metric], parameters={"formula": formula},
                  time_scope=scope)
    with pytest.raises(MarketSqlResultError):
        reference_inputs(t, rows(), ASOF)


@pytest.mark.parametrize(
    "family,period,expected", [("sma", 2, Decimal(10)), ("rsi", 2, Decimal(100) / 3)]
)
def test_indicators_compute_from_actual_sql_inputs(family, period, expected):
    t = make_task(
        operation="indicator",
        metrics=[family],
        parameters={"period": period},
        time_scope={"kind": "date", "date": "2024-02-09"},
    )
    ref = reference_inputs(t, rows(), ASOF)
    output = [
        {"ticker": "AAA", "date": r["date"], "value": r["value"]} for r in ref["AAA"]["inputs"]
    ]
    result = validate_market_rows(t, output, ref, aggregate=False)
    assert abs(result["entities"]["AAA"]["value"] - expected) < Decimal("1e-25")


def test_missing_metric_cannot_shift_window_or_coalesce_zero():
    t = make_task(
        operation="aggregate",
        metrics=["price_bars.value"],
        aggregation="mean",
        time_scope={"kind": "rolling", "count": 2, "unit": "trading_sessions"},
    )
    ref = reference_inputs(t, rows("value", (100, None, 200)), ASOF)
    assert ref["AAA"]["status"] == "MISSING_METRIC"
    assert [r["date"] for r in ref["AAA"]["inputs"]] == [date(2024, 2, 8), date(2024, 2, 9)]
    with pytest.raises(MarketSqlResultError):
        validate_market_rows(t, [{"ticker": "AAA", "value": 150}], ref, aggregate=True)


def test_insufficient_200_sessions_is_source_limited_not_mean_of_three():
    t = make_task(
        operation="aggregate",
        aggregation="mean",
        time_scope={"kind": "rolling", "count": 200, "unit": "trading_sessions"},
    )
    ref = reference_inputs(t, rows(), ASOF)
    result = validate_market_rows(
        t, [{"ticker": "AAA", "value": 10, "sample_count": 3}], ref, aggregate=True
    )
    assert result["status"] == "SOURCE_LIMITED"
    assert result["entities"]["AAA"]["value"] is None


@pytest.mark.parametrize("aggregation", ["sum", "mean"])
def test_cumulative_quote_volume_is_not_a_bar_measure(aggregation):
    t = make_task(operation="aggregate", metrics=["quote_events.volume"], aggregation=aggregation)
    with pytest.raises(MarketSqlResultError, match="Cumulative"):
        requested_metric(t)


def test_wrong_company_is_rejected_even_for_same_numeric_value():
    t = make_task()
    with pytest.raises(MarketSqlResultError, match="unrequested ticker"):
        validate_market_rows(
            t,
            [{"ticker": "BBB", "date": "2024-02-09", "value": 8}],
            reference_inputs(t, rows(), ASOF),
            aggregate=False,
        )


def test_duplicate_exchange_ticker_needs_identity_instead_of_arbitrary_selection():
    source = rows()
    for row in source:
        row["instrument_id"] = "exchange1"
    source.append({**source[-1], "instrument_id": "exchange2"})
    with pytest.raises(MarketSqlResultError, match="exchange/instrument"):
        reference_inputs(make_task(), source, ASOF)


def test_normalized_measure_does_not_destroy_original_traded_value():
    source = rows()
    source[-1]["value"] = 123456
    reference = reference_inputs(make_task(), source, ASOF)["AAA"]["inputs"][-1]
    assert reference["value"] == 8
    assert reference["source_row"]["value"] == 123456
