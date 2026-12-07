"""Whole-market discovery, resumption and historical indicator invariants."""

import asyncio
import threading
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from app.contexts.market.application.intraday_recovery import recovered_quotes, recovery_window
from app.contexts.market.application.service import calculate_technicals
from app.contexts.market.application.technical_series import technical_series
from app.contexts.market.domain.models import PriceBar
from app.contexts.market.infrastructure.full_market_client import FullMarketSourceError
from app.workers.full_market import (
    VN,
    FullMarketCollector,
    classify_stock,
    closed_cutoff,
    discover,
    durable_write,
    fetch_history,
    merge_history,
    plan_symbol,
    stock_topics,
)


def bar(day, price, observed=None):
    stamp = datetime(2026, 1, 1, tzinfo=VN) + timedelta(days=day)
    value = Decimal(price)
    return PriceBar("AAA", stamp, value, value, value, value, 100, observed or stamp)


def test_technical_series_matches_every_prefix_without_future_inputs():
    bars = [bar(i, 100 + (i * 17) % 31) for i in range(240)]
    actual = technical_series(bars)
    assert actual == [calculate_technicals(bars[:i]) for i in range(1, 241)]
    assert technical_series(bars[:80]) == actual[:80]


@pytest.mark.parametrize(
    "stamp,expected",
    [
        ("2026-11-16T08:00:00", "2026-11-13"),
        ("2026-11-16T15:14:59", "2026-11-13"),
        ("2026-11-16T15:15:00", "2026-11-16"),
        ("2026-11-14T18:00:00", "2026-11-13"),
    ],
)
def test_cutoff_excludes_open_sessions_and_weekends(stamp, expected):
    assert (
        closed_cutoff(datetime.fromisoformat(stamp).replace(tzinfo=VN)).date().isoformat()
        == expected
    )


@pytest.mark.parametrize("status,revision", [("ready", "revision"), ("no_data", None)])
def test_restart_does_not_refetch_completed_same_session(status, revision):
    now = datetime(2026, 11, 14, 10, tzinfo=UTC)
    end = closed_cutoff(now)
    settings = SimpleNamespace(
        market_history_start=date(2022, 1, 1), market_reconcile_days=7, market_overlap_days=7
    )
    state = dict(
        status=status,
        revision_id=revision,
        last_full_at=now - timedelta(hours=1),
        last_history_end=end.date().isoformat(),
        quality={"checked_from": "2022-01-01"},
    )
    assert plan_symbol(state, now, end, settings) is None
    state["last_full_at"] = now - timedelta(days=8)
    assert plan_symbol(state, now, end, settings)[2] is True


def test_closed_history_is_rechecked_for_late_publication_without_continuous_refetch():
    settings = SimpleNamespace(
        market_history_start=date(2022, 1, 1),
        market_reconcile_days=7,
        market_overlap_days=7,
        market_close_recheck_minutes=60,
        market_close_grace_minutes=240,
    )
    observed = datetime(2026, 11, 13, 15, 16, tzinfo=VN)
    state = {
        "status": "ready",
        "revision_id": "r",
        "last_full_at": observed,
        "last_success_at": observed,
        "last_history_end": "2026-11-13",
        "quality": {"checked_from": "2022-01-01"},
    }
    assert (
        plan_symbol(state, observed + timedelta(minutes=30), closed_cutoff(observed), settings)
        is None
    )
    plan = plan_symbol(state, observed + timedelta(minutes=61), closed_cutoff(observed), settings)
    assert plan is not None and plan[2] is False
    assert (
        plan_symbol(state, observed + timedelta(hours=5), closed_cutoff(observed), settings) is None
    )


def test_history_catchup_starts_at_checkpoint_not_at_current_overlap():
    now = datetime(2026, 12, 4, 17, tzinfo=VN)
    settings = SimpleNamespace(
        market_history_start=date(2022, 1, 1), market_reconcile_days=30, market_overlap_days=7,
    )
    end = closed_cutoff(now)
    state = {
        "status": "ready", "revision_id": "r", "last_history_end": "2026-11-18",
        "last_full_at": now - timedelta(days=20), "quality": {"checked_from": "2022-01-01"},
    }
    start, fetch_from, full = plan_symbol(state, now, end, settings)
    assert start.date() == date(2022, 1, 1)
    assert fetch_from.date() == date(2026, 11, 11) and not full
    state["quality"] = {}
    assert plan_symbol(state, now, end, settings) == (start, start, True)


@pytest.mark.parametrize("stamp", ["2026-09-02T17:00:00", "2026-09-03T08:00:00"])
async def test_confirmed_cutoff_rolls_back_on_exchange_holiday(stamp):
    class HolidaySource:
        async def has_trading_session(self, day):
            return day == date(2026, 9, 1)

    collector = FullMarketCollector(None, None, client=HolidaySource())
    as_of = datetime.fromisoformat(stamp).replace(tzinfo=VN)
    assert (await collector.history_cutoff(as_of)).date() == date(2026, 9, 1)


def test_untyped_board_uses_positive_issuer_metadata_and_excludes_funds():
    stock = {"stockType": None, "icbCode": "3573", "listedShare": "100", "icbName": "Food"}
    assert classify_stock(stock) == (True, "ssi_issuer_sector_and_listing")
    assert classify_stock({**stock, "icbCode": "0573"})[0] is True
    assert classify_stock({**stock, "icbCode": "8995"})[0] is False
    assert classify_stock({**stock, "iNav": "13050"})[0] is False
    assert classify_stock({**stock, "cwUnderlyingSymbol": "SSI"})[0] is False
    assert classify_stock({"stockType": None, "symbol": "ABC"}) == (None, None)


def test_recovery_takes_only_finished_observed_minutes():
    now = datetime(2026, 12, 4, 10, 10, 12, tzinfo=VN)
    start, end = recovery_window(now)
    rows = [
        {"timestamp": datetime(2026, 12, 4, 10, minute, tzinfo=VN).isoformat(),
         "open": "100", "high": "100", "low": "100", "close": "100", "volume": 10}
        for minute in (8, 9, 10)
    ]
    quotes = recovered_quotes("FPT", {"data": rows}, start, end, now)
    assert [q.event_time.astimezone(VN).minute for q in quotes] == [9, 10]
    assert all(q.channel == "ssi_v3_minute_close" and q.available_at == now for q in quotes)
    assert recovery_window(now + timedelta(days=1)) is None


def test_merge_preserves_original_observation_and_replaces_corrected_values():
    original = [bar(0, 100), bar(1, 101), bar(2, 102)]
    observed = datetime(2026, 11, 14, tzinfo=UTC)
    new = [bar(1, 101, observed), bar(2, 103, observed)]
    merged = merge_history(original, new, original[1].timestamp)
    assert len(merged) == 2
    assert merged[0].available_at == original[1].available_at
    assert merged[1].close == 103
    assert merged[1].available_at == observed


class MasterClient:
    async def securities_by_board(self, board):
        rows = [
            {"symbol": f"{board}{i:03}", "board": board, "stockType": "Stock"} for i in range(75)
        ]
        if board == "HOSE":
            rows.append({"symbol": "VN50 GROWTH", "board": board})
            for i, kind in enumerate(
                ["Future", "Bond", "ETF Product", "Investment Fund", "CW Product", "Index"]
            ):
                rows.append({"symbol": f"EX{i}", "board": board, "stockType": kind})
        return {"data": rows}

    async def index_list(self):
        raise AssertionError("Stock collector must not request index lists")


async def test_discovery_keeps_all_stocks_and_excludes_every_other_asset_type():
    master = await discover(MasterClient())
    assert len(master) == 225
    assert "UPCOM074" in master
    assert "VN50 GROWTH" not in master
    assert "VN50GROWTH" not in master and "VNINDEX" not in master
    assert all(m["asset_type"] == "Stock" for m in master.values())


@pytest.mark.parametrize("summary_confirms", [True, False])
async def test_ambiguous_master_rows_require_positive_index_evidence(summary_confirms):
    class Source(MasterClient):
        async def securities_by_board(self, board):
            payload = await super().securities_by_board(board)
            if board == "HOSE":
                payload["data"].extend(
                    {"symbol": symbol, "board": board} for symbol in ("VNINDEX", "VNMIDCAP")
                )
            return payload

        async def index_list(self):
            return [{"index": " VNINDEX ", "board": "HOSE"}, {"index": "VNMIDCAP", "board": "HNX"}]

        async def is_market_index(self, symbol, day):
            assert symbol == "VNMIDCAP"
            return summary_confirms

    if not summary_confirms:
        with pytest.raises(FullMarketSourceError, match="incomplete_stock_master_HOSE"):
            await discover(Source(), closed_day=datetime(2026, 12, 7).date())
    else:
        master = await discover(Source(), closed_day=datetime(2026, 12, 7).date())
        assert len(master) == 225
        assert not {"VNINDEX", "VNMIDCAP"} & master.keys()


def test_stream_topics_cover_all_stocks_without_board_or_other_asset_subscriptions():
    master = {f"X{i:04}": {"asset_type": "Stock"} for i in range(1517)}
    master["VNINDEX"] = {"asset_type": "Index"}
    master["VN30F2612"] = {"asset_type": "Future"}
    topics = stock_topics(master)
    trade = [symbols for topic, symbols in topics.items() if topic.startswith("trade.")]
    assert set().union(*trade) == set(master) - {"VNINDEX", "VN30F2612"}
    assert all(len(symbols) <= 100 for symbols in trade)
    assert not any("VNINDEX" in t or "VN30F2612" in t or t == "trade.hose" for t in topics)


def test_heartbeat_without_new_trade_does_not_keep_streaming_badge_forever():
    collector = FullMarketCollector(None, SimpleNamespace(), client=object())
    now = datetime.now(UTC)
    collector.status.update(stream_state="streaming", last_trade_at=now.isoformat())
    collector.refresh_stream_activity(now + timedelta(seconds=31))
    assert collector.status["stream_state"] == "connected_idle"
    assert collector.status["last_trade_age_seconds"] == 31


async def test_incomplete_discovery_is_rejected_before_persistence():
    class Partial(MasterClient):
        async def securities_by_board(self, board):
            return {"data": []} if board == "UPCOM" else await super().securities_by_board(board)

    with pytest.raises(FullMarketSourceError, match="incomplete_master_UPCOM"):
        await discover(Partial())


async def test_invalid_source_row_is_quarantined_without_fabricating_price():
    good = {
        "symbol": "AAA",
        "timestamp": "2026-01-02T00:00:00+07:00",
        "open": "100",
        "high": "101",
        "low": "99",
        "close": "100",
        "volume": "200",
    }
    bad = {**good, "timestamp": "2026-01-03T00:00:00+07:00", "open": "102"}

    class Client:
        async def ohlc(self, *args):
            return {"data": [good, bad]}

    start = datetime(2026, 1, 1, tzinfo=VN)
    end = datetime(2026, 1, 4, tzinfo=VN)
    bars, quality = await fetch_history(Client(), "AAA", start, end, end)
    assert len(bars) == 1 and bars[0].open == 100
    assert quality["received_count"] == 2
    assert quality["rejected_count"] == 1
    assert quality["status"] == "accepted_with_rejections"
    assert quality["quarantined_rows"][0]["row"] == bad


async def test_all_invalid_rows_are_failure_not_confirmed_no_data():
    class Client:
        async def ohlc(self, *args):
            return {"data": [{"symbol": "AAA", "close": "NaN"}]}

    now = datetime.now(UTC)
    with pytest.raises(FullMarketSourceError, match="all_history_rows_invalid"):
        await fetch_history(Client(), "AAA", now - timedelta(days=400), now, now)


async def test_quote_coalescing_retains_newer_event_before_database_flush():
    collector = FullMarketCollector(None, SimpleNamespace(), client=object())
    collector.master = {"AAA": {"exchange": "HOSE", "source_board": "HOSE"}}
    collector.mapping = {"AAA": "a"}
    now = datetime.now(UTC)

    def event(seconds, price, topic="trade.hose"):
        return SimpleNamespace(
            topic=topic,
            received_at=now,
            content={
                "s": "AAA",
                "t": (now - timedelta(seconds=seconds)).isoformat(),
                "p": price,
                "q": 10,
                "v": 100,
            },
        )

    await collector.on_event(event(2, 100))
    await collector.on_event(event(3, 90))
    await collector.on_event(event(1, 110, "trade.hnx"))
    assert collector.pending["AAA"][1].price == 100
    assert collector.status["out_of_order_events"] == 1


async def test_cancel_waits_for_database_write_before_releasing_ownership():
    started = threading.Event()
    release = threading.Event()
    finished = []

    def write():
        started.set()
        release.wait(3)
        finished.append(True)

    task = asyncio.create_task(durable_write(write))
    assert await asyncio.to_thread(started.wait, 1)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert finished == [True]
