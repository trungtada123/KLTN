from datetime import UTC, date, datetime, time
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest
from app.contexts.market.application.data_catalog import MarketDataScope
from app.contexts.query.application.market_sql_results import (
    VN,
    is_opening_gap,
    opening_gap_results,
)
from app.contexts.query.application.query_plan import QueryTask
from app.contexts.query.infrastructure import market_sql_execution as execution

AS_OF = datetime(2026, 11, 11, tzinfo=UTC)


def task(day=None):
    return QueryTask.model_validate(
        {
            "task_id": "t",
            "service": "market",
            "operation": "compare",
            "interpreted_question": "Compare opening percentage changes",
            "entities": [{"mention": ticker, "ticker": ticker} for ticker in ("HPG", "FPT")],
            "metrics": ["price_bars.open"],
            "time_scope": {"kind": "date", "date": date(2026, 11, day)} if day else {},
            "parameters": {
                "comparison": "percent_change",
                "baseline": "previous_trading_session",
            },
        }
    )


def bar(ticker, day, *, opening="100", close="101", hour=0):
    return {
        "ticker": ticker,
        "instrument_id": ticker,
        "id": f"{ticker}/{day}/{hour}",
        "revision_id": "revision-1",
        "ts": datetime(2026, 11, day, hour, tzinfo=VN).astimezone(UTC),
        "open": opening,
        "close": close,
    }


def test_gap_uses_the_target_open_and_previous_observed_close():
    previous = bar("HPG", 6, opening="85", close="100")
    target = bar("HPG", 9, opening="102.125", close="120")
    result = opening_gap_results(
        task(9),
        [
            target,
            bar("HPG", 5, close="90"),
            bar("HPG", 10, opening="99"),
            previous,
            bar("FPT", 6, close="80"),
            bar("FPT", 9, opening="78"),
        ],
        AS_OF,
    )
    assert result["status"] == "COMPLETE"
    hpg, fpt = (result["entities"][ticker] for ticker in ("HPG", "FPT"))
    assert hpg["value"] == Decimal("2.125")
    assert fpt["value"] == Decimal("-2.5")
    assert hpg["inputs"] == [
        {
            "date": date(2026, 11, 6),
            "value": Decimal(100),
            "metric": "close",
            "role": "previous_close",
            "source_row": previous,
        },
        {
            "date": date(2026, 11, 9),
            "value": Decimal("102.125"),
            "metric": "open",
            "role": "target_open",
            "source_row": target,
        },
    ]


def test_exact_target_is_not_replaced_and_latest_does_not_realign_stale_ticker():
    source = [bar("HPG", 6), bar("HPG", 9), bar("FPT", 5), bar("FPT", 6)]
    exact = opening_gap_results(task(9), source, AS_OF)
    assert exact["status"] == "SOURCE_LIMITED"
    assert exact["entities"]["FPT"]["status"] == "NO_DATA"
    assert exact["entities"]["FPT"]["inputs"] == []
    latest = opening_gap_results(task(), source, AS_OF)
    assert [latest["entities"][ticker]["inputs"][-1]["date"].day for ticker in ("HPG", "FPT")] == [
        9,
        6,
    ]


@pytest.mark.parametrize(
    ("price", "status"),
    [
        (None, "MISSING_METRIC"),
        ("0", "INVALID_METRIC"),
        ("-1", "INVALID_METRIC"),
        ("NaN", "INVALID_METRIC"),
    ],
)
def test_bad_previous_close_cannot_fall_back_to_an_older_bar(price, status):
    result = opening_gap_results(
        task(), [bar("HPG", 5), bar("HPG", 6, close=price), bar("HPG", 9)], AS_OF
    )
    hpg = result["entities"]["HPG"]
    assert hpg["status"] == status
    assert hpg["value"] is None
    assert hpg["inputs"][0]["date"] == date(2026, 11, 6)


def test_duplicate_session_and_missing_baseline_are_source_limited():
    result = opening_gap_results(
        task(), [bar("HPG", 6), bar("HPG", 9), bar("HPG", 9, hour=1), bar("FPT", 9)], AS_OF
    )
    assert result["status"] == "SOURCE_LIMITED"
    assert result["entities"]["HPG"]["status"] == "AMBIGUOUS_SESSION"
    assert result["entities"]["FPT"]["status"] == "INSUFFICIENT_COVERAGE"
    assert [row["role"] for row in result["entities"]["FPT"]["inputs"]] == ["target_open"]


def test_raw_opening_price_comparison_keeps_exact_date_lower_bound():
    payload = task(9).model_dump()
    payload["parameters"]["comparison"] = "side_by_side"
    raw_comparison = QueryTask.model_validate(payload)
    assert not is_opening_gap(raw_comparison)
    assert execution._requested_date_bounds(raw_comparison, AS_OF)[0] == datetime.combine(
        date(2026, 11, 9), time.min, VN
    )


async def test_opening_gap_runs_scoped_read_only_sql_without_model_generation(monkeypatch):
    engine = MagicMock()
    connection = engine.connect.return_value.__aenter__.return_value
    connection.begin = MagicMock()
    connection.exec_driver_sql = AsyncMock()
    connection.scalar = AsyncMock(side_effect=["public", "on", "repeatable read", "5s"])
    source = [bar("HPG", 6, close="100"), bar("HPG", 9, opening="104")]
    bounded_rows = AsyncMock(side_effect=[source, [{"id": "revision-1"}]])
    generate = AsyncMock()
    monkeypatch.setattr(execution, "_bounded_rows", bounded_rows)
    monkeypatch.setattr(execution, "generate_market_sql", generate)
    scope = MarketDataScope(AS_OF, ("ssi-test",), ("revision-1",), (), "universe-1")
    trace = {}

    result = await execution.execute_market_sql_task(
        task(9), engine=engine, scope=scope, gateway=None, user_id="owner", calendar_anchor=AS_OF,
        trace=trace, prefer_scoped_sql=True,
    )

    generate.assert_not_awaited()
    connection.exec_driver_sql.assert_any_await(
        "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
    )
    sql = bounded_rows.await_args_list[0].args[1]
    assert "DENSE_RANK() OVER (PARTITION BY p.instrument_id ORDER BY p.ts::date DESC)" in sql
    assert "revision-1" in sql
    assert "universe-1" in sql
    assert "session_rank <= 2" in sql
    assert execution._requested_date_bounds(task(9), AS_OF) == (
        None, datetime.combine(date(2026, 11, 9), time.max, VN)
    )
    assert trace["source_sql"] == trace["executed_sql"] == sql
    assert trace["rows"] == source
    assert trace["sql_generation"] == "NOT_REQUIRED_TYPED_OPENING_GAP"
    assert result["entities"]["HPG"]["value"] == Decimal(4)


@pytest.mark.parametrize(
    "target, expected", [(9, "ANSWERABLE"), (10, "NO_DATA"), (None, "AMBIGUOUS_SESSION")],
)
async def test_typed_daily_close_uses_scoped_sql_and_keeps_source_gaps(
    monkeypatch, target, expected,
):
    requested = QueryTask.model_validate({
        **task(target).model_dump(), "operation": "quote", "metrics": ["price_bars.close"],
        "quote_kind": "daily_close", "parameters": {},
    })
    engine = MagicMock()
    connection = engine.connect.return_value.__aenter__.return_value
    connection.begin = MagicMock()
    connection.exec_driver_sql = AsyncMock()
    connection.scalar = AsyncMock(side_effect=["public", "on", "repeatable read", "5s"])
    source = [bar("HPG", 9, close="104")]
    if target is None:
        source.append(bar("HPG", 9, close="105", hour=1))
    read_rows = AsyncMock(side_effect=[source, [{"id": "revision-1"}]])
    generate = AsyncMock()
    monkeypatch.setattr(execution, "_bounded_rows", read_rows)
    monkeypatch.setattr(execution, "generate_market_sql", generate)
    scope = MarketDataScope(AS_OF, ("ssi-test",), ("revision-1",), (), "universe-1")
    trace = {}

    result = await execution.execute_market_sql_task(
        requested, engine=engine, scope=scope, gateway=None, user_id="owner", calendar_anchor=AS_OF,
        trace=trace, prefer_scoped_sql=True,
    )

    generate.assert_not_awaited()
    connection.exec_driver_sql.assert_any_await(
        "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
    )
    assert "session_rank = 1" in read_rows.await_args_list[0].args[1]
    assert trace["sql_generation"] == "NOT_REQUIRED_TYPED_DAILY_CLOSE"
    assert result["entities"]["HPG"]["status"] == expected
    assert result["entities"]["HPG"]["value"] == (Decimal(104) if target == 9 else None)
    assert result["entities"]["FPT"]["status"] == "NO_DATA"


async def test_minute_quote_reports_missing_capability_without_daily_fallback(monkeypatch):
    payload = task(9).model_dump()
    payload.update(
        operation="quote", metrics=["price_bars.close"], quote_kind="minute_close",
        parameters={"comparison": "none"},
    )
    requested = QueryTask.model_validate(payload)
    engine = MagicMock()
    generate = AsyncMock()
    monkeypatch.setattr(execution, "generate_market_sql", generate)
    scope = MarketDataScope(AS_OF, ("ssi-fcdata-v3",), ("revision-1",), (), "universe-1")
    trace = {}

    result = await execution.execute_market_sql_task(
        requested, engine=engine, scope=scope, gateway=None, user_id="owner",
        calendar_anchor=AS_OF, trace=trace,
    )

    assert result["status"] == "SOURCE_LIMITED"
    assert result["entities"]["HPG"] == {
        "status": "NO_MINUTE_SOURCE", "value": None, "inputs": [],
    }
    assert trace["sql_generation"] == "NOT_REQUIRED_UNSUPPORTED_MINUTE_SOURCE"
    engine.connect.assert_not_called()
    generate.assert_not_awaited()


async def test_matched_quote_bounds_reference_read_to_latest_exchange_minute(monkeypatch):
    payload = task(9).model_dump()
    payload.update(
        operation="quote", metrics=["quote_events.price"], quote_kind="matched_trade",
        parameters={}, entities=[{"mention": "HPG", "ticker": "HPG"}],
        time_scope={"kind": "date", "date": "2026-11-09", "clock_time": "14:00"},
    )
    requested = QueryTask.model_validate(payload)
    engine = MagicMock()
    connection = engine.connect.return_value.__aenter__.return_value
    connection.begin = MagicMock()
    connection.exec_driver_sql = AsyncMock()
    connection.scalar = AsyncMock(side_effect=["public", "on", "repeatable read", "5s"])
    event_time = datetime(2026, 11, 9, 7, 0, 29, tzinfo=UTC)
    trade = {
        "id": 1, "ticker": "HPG", "instrument_id": "HPG", "price": 104,
        "event_time": event_time, "provider": "ssi-fcdata-v3", "channel": "ssi_v3_trade",
    }
    observed = {
        "ticker": "HPG", "date": date(2026, 11, 9), "value": 104, "event_time": event_time,
    }
    bounded_rows = AsyncMock(side_effect=[[trade], [], [observed]])
    generate = AsyncMock(return_value=(
        "SELECT DISTINCT ON (i.ticker) i.ticker, p.event_time::date AS date, "
        "p.price AS value, p.event_time FROM quote_events p "
        "JOIN instruments i ON i.id=p.instrument_id WHERE i.ticker='HPG' "
        "ORDER BY i.ticker, p.event_time DESC, p.id DESC"
    ))
    monkeypatch.setattr(execution, "_bounded_rows", bounded_rows)
    monkeypatch.setattr(execution, "generate_market_sql", generate)
    scope = MarketDataScope(AS_OF, ("ssi-fcdata-v3",), ("revision-1",), (), "universe-1")
    trace = {}
    result = await execution.execute_market_sql_task(
        requested, engine=engine, scope=scope, gateway=None, user_id="owner",
        calendar_anchor=AS_OF, trace=trace,
    )
    source_query = bounded_rows.await_args_list[0].args[1]
    assert "MAX(event_time)" in source_query
    assert "JOIN latest_trade_times USING (instrument_id, event_time)" in source_query
    for sql in (source_query, trace["executed_sql"]):
        assert "BETWEEN" in sql and "'14:00:00'" in sql and "'14:00:59.999999'" in sql
        assert "ssi_v3_trade" in sql
    assert trace["column_lineage"]["event_time"] == ("quote_events.event_time",)
    assert result["entities"]["HPG"]["value"] == Decimal(104)
    assert result["entities"]["HPG"]["inputs"][0]["source_row"] == trade


async def test_default_daily_close_executes_the_generated_sql_and_checks_its_rows(monkeypatch):
    requested = QueryTask.model_validate({
        **task(9).model_dump(), "operation": "quote", "metrics": ["price_bars.close"],
        "quote_kind": "daily_close", "parameters": {},
    })
    engine = MagicMock()
    connection = engine.connect.return_value.__aenter__.return_value
    connection.begin = MagicMock()
    connection.exec_driver_sql = AsyncMock()
    connection.scalar = AsyncMock(side_effect=["public", "on", "repeatable read", "5s"])
    rows = AsyncMock(side_effect=[
        [bar("HPG", 9, close="104")], [{"id": "revision-1"}],
        [{"ticker": "HPG", "date": date(2026, 11, 9), "value": Decimal("104")}],
    ])
    sql = ("SELECT i.ticker, p.ts::date AS date, p.close AS value "
           "FROM price_bars p JOIN instruments i ON i.id=p.instrument_id "
           "WHERE i.ticker IN ('HPG','FPT') AND p.ts::date=DATE '2026-11-09'")
    generate = AsyncMock(return_value=sql)
    monkeypatch.setattr(execution, "_bounded_rows", rows)
    monkeypatch.setattr(execution, "generate_market_sql", generate)
    scope = MarketDataScope(AS_OF, ("ssi-test",), ("revision-1",), (), "universe-1")
    trace = {}
    result = await execution.execute_market_sql_task(
        requested, engine=engine, scope=scope, gateway=object(), user_id="owner",
        calendar_anchor=AS_OF, trace=trace,
    )
    generate.assert_awaited_once()
    assert trace["raw_sql"] == sql
    assert trace["column_lineage"]["value"] == ("price_bars.close",)
    assert result["entities"]["HPG"]["value"] == Decimal("104")
    assert rows.await_count == 3
