"""Autonomous all-board collector; no fixtures, OTP or Trading requests."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import signal
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from time import perf_counter
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.contexts.market.application.etl_runs import begin_run
from app.contexts.market.application.intraday_recovery import recovered_quotes, recovery_window
from app.contexts.market.infrastructure import full_market_store as store
from app.contexts.market.infrastructure.feature_builds import upgrade_market_feature_builds
from app.contexts.market.infrastructure.full_market_client import (
    FullMarketClient,
    FullMarketSourceError,
)
from app.contexts.market.infrastructure.ssi_normalizers import normalize_ohlc
from app.core.config import Settings
from app.db.models import MarketEtlRunRecord

logger = logging.getLogger(__name__)
VN = ZoneInfo("Asia/Ho_Chi_Minh")
BOARDS = ("HOSE", "HNX", "UPCOM")
MAX_INDEX_SUMMARY_LOOKUPS = 16


class StockTypesUnavailable(FullMarketSourceError):
    def __init__(self, boards, observed_boards, non_stocks):
        super().__init__("incomplete_stock_master_" + boards[0])
        self.boards = boards
        self.observed_boards = observed_boards
        self.non_stocks = non_stocks


def stock_topics(master):
    symbols = sorted(t for t, m in master.items() if m.get("asset_type") == "Stock")
    topics = {}
    for offset in range(0, len(symbols), 100):
        group = symbols[offset : offset + 100]
        for kind in ("trade", "market"):
            topics[kind + "." + "-".join(group)] = frozenset(group)
    return topics


def closed_cutoff(now):
    local = now.astimezone(VN)
    day = local.date() if local.time() >= time(15, 15) else local.date() - timedelta(days=1)
    # Weekends have no cash-market session. Holidays are verified by source data.
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return datetime.combine(day, time(23, 59, 59), VN)


def classify_stock(raw):
    declared = raw.get("stockType")
    if declared:
        return declared == "Stock", "ssi_stock_type"
    # SSI currently leaves stockType empty on the three equity boards.
    # Use positive issuer-sector evidence and explicit non-stock markers.
    code = str(raw.get("icbCode") or "").strip()
    if (
        code in {"8985", "8995"}  # ICB investment funds
        or raw.get("cwUnderlyingSymbol")
        or raw.get("maturityDate")
        or any(ch.isdigit() and ch != "0" for ch in str(raw.get("iNav") or ""))
    ):
        return False, "ssi_instrument_metadata"
    try:
        listed_shares = Decimal(str(raw.get("listedShare")))
    except InvalidOperation:
        return None, None
    if re.fullmatch(r"[0-9]{4}", code) and code != "0000" and raw.get("icbName") and (
        listed_shares.is_finite() and listed_shares > 0
    ):
        return True, "ssi_issuer_sector_and_listing"
    return None, None


async def confirmed_indexes(client, unknown, day):
    listed = set()
    index_list = getattr(client, "index_list", None)
    if index_list:
        try:
            payload = await index_list()
        except FullMarketSourceError:
            payload = []
        rows = payload.get("data") if isinstance(payload, dict) else payload
        if isinstance(rows, list):
            listed = {
                (row["board"].strip().upper(), "".join(row["index"].upper().split()))
                for row in rows if isinstance(row, dict)
                and isinstance(row.get("board"), str) and isinstance(row.get("index"), str)
            }
    confirmed = {(board, symbol) for board, symbol in unknown if (board, symbol) in listed}
    summary = getattr(client, "is_market_index", None)
    if day is not None and summary:
        # SSI uses some longer index codes in SecuritiesByBoard than in IndexList.
        # Bound extra requests when the provider drops metadata on many rows.
        for board, symbol in sorted(unknown - confirmed)[:MAX_INDEX_SUMMARY_LOOKUPS]:
            try:
                if await summary(symbol, day):
                    confirmed.add((board, symbol))
            except FullMarketSourceError:
                continue
    return confirmed


async def discover(client, *, previous_stocks=None, closed_day=None):
    master = {}
    non_stocks = set()
    observed_boards = {}
    unknown = set()
    for board in BOARDS:
        payload = await client.securities_by_board(board)
        rows = payload.get("data") if isinstance(payload, dict) else payload
        if not isinstance(rows, list) or not rows:
            raise FullMarketSourceError("incomplete_master_" + board)
        accepted_on_board = 0
        for raw in rows:
            if not isinstance(raw, dict):
                raise FullMarketSourceError("invalid_master_row")
            ticker = str(raw.get("symbol") or raw.get("Symbol") or "").strip().upper()
            valid_ticker = re.fullmatch(r"[A-Z0-9]{1,16}", ticker) is not None
            declared_boards = {
                str(raw[key]).strip().upper() for key in ("board", "exchange") if raw.get(key)
            }
            if ticker:
                observed_boards.setdefault(ticker, set()).update({board, *declared_boards})
            is_stock, basis = classify_stock(raw)
            if is_stock is not True:
                if is_stock is False:
                    non_stocks.add(ticker)
                elif valid_ticker:
                    unknown.add((board, ticker))
                continue
            actual = str(raw.get("board") or raw.get("exchange") or board).strip().upper()
            if not valid_ticker or declared_boards - {board}:
                raise FullMarketSourceError("invalid_master_symbol")
            if ticker in master:
                raise FullMarketSourceError("duplicate_master_symbol")
            master[ticker] = {
                "exchange": actual,
                "source_board": board,
                "asset_type": "Stock",
                "classification_basis": basis,
                "name": str(
                    raw.get("symbolNameVi")
                    or raw.get("symboNameVi")
                    or raw.get("securityName")
                    or raw.get("symbolNameEn")
                    or ticker
                )[:255],
                "sector": str(raw.get("icbName") or "Unclassified")[:120],
            }
            accepted_on_board += 1
        if not accepted_on_board and not any(exchange == board for exchange, _ in unknown):
            raise FullMarketSourceError("incomplete_stock_master_" + board)
    if unknown:
        indexes = await confirmed_indexes(client, unknown, closed_day)
        non_stocks.update(symbol for _, symbol in indexes)
        unresolved = {board for board, _ in unknown - indexes}
        if unresolved:
            raise StockTypesUnavailable(
                [board for board in BOARDS if board in unresolved], observed_boards, non_stocks
            )
        for board in BOARDS:
            if not any(meta["exchange"] == board for meta in master.values()):
                raise FullMarketSourceError("incomplete_stock_master_" + board)
    if master.keys() & non_stocks:
        raise FullMarketSourceError("conflicting_master_type")
    omitted = (previous_stocks or {}).keys() - master.keys() - non_stocks
    if omitted:
        daily = await client.daily_master(closed_day)
        if not set(BOARDS).issubset(board for board, _ in daily):
            raise FullMarketSourceError("incomplete_daily_master_boards")
        reason = "Prior SSI Stock classification checked against SSI masterdata"
        for ticker in omitted:
            meta = previous_stocks[ticker]
            if (meta["exchange"], ticker) in daily and not (
                observed_boards.get(ticker, set()) - {meta["exchange"]}
            ):
                master[ticker] = {**meta, "inclusion_reason": reason}
    return master


async def reconcile_saved_stocks(client, source, saved_stocks, day):
    """Restrict collection to previously classified stocks with current board evidence."""
    try:
        pairs = await client.daily_master(day)
    except FullMarketSourceError as exc:
        if exc.code != "daily_master_unavailable":
            raise
        pairs = None

    daily_boards = {}
    if pairs is not None:
        if not set(BOARDS).issubset(board for board, _ in pairs):
            raise FullMarketSourceError("incomplete_daily_master_boards")
        for board, ticker in pairs:
            daily_boards.setdefault(ticker, set()).add(board)

    master = {}
    for ticker, meta in saved_stocks.items():
        expected = {meta["exchange"]}
        listed = source.observed_boards.get(ticker, set())
        if ticker in source.non_stocks or listed - expected:
            continue
        if (daily_boards.get(ticker) if pairs is not None else listed) == expected:
            master[ticker] = meta
    if not master:
        raise FullMarketSourceError("no_reconciled_stock_master")
    return master, "daily_master" if pairs is not None else "board_list"


def plan_symbol(state, now, end, settings):
    first_day = settings.market_history_start
    start = datetime.combine(first_day, time.min, VN)
    quality = state.get("quality") or {}
    previous_start = quality.get("checked_from")
    previous_end = state.get("last_history_end")
    if end.date() < first_day or previous_end and previous_end > end.date().isoformat():
        return None
    full = (
        previous_start != first_day.isoformat()
        or not previous_end
        or not state.get("last_full_at")
        or now - store.utc(state["last_full_at"]) >= timedelta(days=settings.market_reconcile_days)
    )
    if state.get("next_retry_at") and store.utc(state["next_retry_at"]) > now:
        return None
    closed_at = end.replace(hour=15, minute=15, second=0, microsecond=0)
    success = state.get("last_success_at")
    close_recheck = (
        closed_at
        <= now
        <= closed_at + timedelta(minutes=getattr(settings, "market_close_grace_minutes", 240))
        and success is not None
        and now - store.utc(success)
        >= timedelta(minutes=getattr(settings, "market_close_recheck_minutes", 60))
    )
    if (
        state.get("last_history_end") == end.date().isoformat()
        and not full
        and state["status"] in {"ready", "no_data"}
        and not close_recheck
        and not quality.get("refresh_requested")
    ):
        return None
    fetch_start = start
    if not full:
        checkpoint = date.fromisoformat(previous_end)
        overlap_start = checkpoint - timedelta(days=settings.market_overlap_days)
        fetch_start = max(start, datetime.combine(overlap_start, time.min, VN))
    return start, fetch_start, full


async def fetch_history(client, ticker, start, end, observed):
    from app.workers.market import _deduplicate_history_bars

    payload = await client.ohlc(ticker, start, end, "1d")
    rows = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise FullMarketSourceError("invalid_history_shape")
    quality = {
        "received_count": len(rows),
        "accepted_count": 0,
        "rejected_count": 0,
        "duplicate_count": 0,
        "excluded_non_trading_count": 0,
        "status": "accepted",
        "reason": None,
    }
    # Explicit all-zero OHLCV observations mean no trades, not a zero price.
    trading = []
    for row in rows:
        zero = False
        if isinstance(row, dict):
            try:
                zero = all(
                    Decimal(str(row[k])) == 0 for k in ["open", "high", "low", "close", "volume"]
                )
            except (KeyError, InvalidOperation, ValueError):
                pass
        if zero:
            quality["excluded_non_trading_count"] += 1
        else:
            trading.append(row)
    if not trading:
        return [], quality
    bars = []
    quarantined = []
    for row in trading:
        try:
            bars.extend(normalize_ohlc({"data": [row]}, ticker=ticker, available_at=observed))
        except (ValueError, TypeError, KeyError):
            quarantined.append({"row": row, "reason": "invalid_ohlcv"})
    if not bars and quarantined:
        raise FullMarketSourceError("all_history_rows_invalid")
    quality["rejected_count"] = len(quarantined)
    if quarantined:
        quality.update(
            status="accepted_with_rejections", reason="invalid_ohlcv", quarantined_rows=quarantined
        )
    ordered = _deduplicate_history_bars(ticker, bars)
    if any(
        not start.date() <= b.timestamp.astimezone(VN).date() <= end.date()
        or b.timestamp > observed
        for b in ordered
    ):
        raise FullMarketSourceError("history_out_of_range")
    quality["accepted_count"] = len(ordered)
    quality["duplicate_count"] = len(bars) - len(ordered)
    return ordered, quality


async def reconcile_history(client, ticker, old, fetched, metrics, start, end, full):
    """Use one provider basis across the entire published history."""
    def prices(b):
        return b.open, b.high, b.low, b.close

    previous = {b.timestamp: prices(b) for b in old if start <= b.timestamp <= end}
    overlap = {b.timestamp: prices(b) for b in fetched}
    common = previous.keys() & overlap.keys()
    changed = any(previous[k] != overlap[k] for k in common)
    if not full and previous and (changed or not common):
        # SSI has already adjusted OHLC. Re-fetch, never multiply a second time.
        fetched, metrics = await fetch_history(client, ticker, start, end, datetime.now(UTC))
        confirmed = {b.timestamp: prices(b) for b in fetched}
        if any(confirmed.get(k) != value for k, value in overlap.items()):
            raise FullMarketSourceError("history_overlap_inconsistent")
        metrics["full_reload_reason"] = "prices_revised" if changed else "no_overlap"
        full = True
    if full and previous:
        if not previous.keys() <= {b.timestamp for b in fetched}:
            raise FullMarketSourceError("history_disappeared")
        if metrics.get("rejected_count") and (changed or metrics.get("full_reload_reason")):
            raise FullMarketSourceError("incomplete_repricing")
    return fetched, metrics, full


def merge_history(old, new, start):
    merged = {b.timestamp: b for b in old if b.timestamp >= start}
    for bar in new:
        previous = merged.get(bar.timestamp)
        if previous and (
            previous.open,
            previous.high,
            previous.low,
            previous.close,
            previous.volume,
            previous.value,
        ) == (bar.open, bar.high, bar.low, bar.close, bar.volume, bar.value):
            bar = replace(bar, available_at=previous.available_at)
        merged[bar.timestamp] = bar
    return [merged[k] for k in sorted(merged)]


async def durable_write(function, *args, **kwargs):
    """Finish an in-flight DB transaction before releasing collector ownership."""
    task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    cancelled = False
    # Parent gather and its cleanup may both cancel a task. Keep shielding the
    # DB thread until it settles even if cancellation arrives more than once.
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    result = task.result()
    if cancelled:
        raise asyncio.CancelledError
    return result



class FullMarketCollector:
    def __init__(self, engine, settings, client=None):
        self.engine = engine
        self.settings = settings
        self.client = client or FullMarketClient(settings)
        self.master = {}
        self.mapping = {}
        self.universe_id = None
        self.limited_cutoff = None
        self.session_checks = {}
        self.pending = {}
        self.recover_minutes = asyncio.Event()
        self.recovery_requested_at = None
        self.live_session_date = None
        self.references = {}
        self.reference_checks = {}
        self.topic_symbols = {}
        self.stop = asyncio.Event()
        self.status = {
            "phase": "starting",
            "stream_state": "not_connected",
            "pid": os.getpid(),
            "received_events": 0,
            "persisted_events": 0,
            "coalesced_events": 0,
            "invalid_events": 0,
            "stream_reconnects": 0,
            "stream_gaps": 0,
            "expected_count": 0,
            "ready_count": 0,
            "no_data_count": 0,
            "failed_count": 0,
            "pending_count": 0,
            "snapshot_id": None,
        }

    def refresh_stream_activity(self, now):
        last = self.status.get("last_trade_at")
        age = max(0, (now - datetime.fromisoformat(last)).total_seconds()) if last else None
        self.status["last_trade_age_seconds"] = age
        if self.status.get("stream_state") == "streaming" and age is not None and age > 30:
            self.status["stream_state"] = "connected_idle"

    async def heartbeat(self):
        while not self.stop.is_set():
            self.refresh_stream_activity(datetime.now(UTC))
            self.status["rest"] = dict(getattr(self.client, "stats", {}))
            try:
                if self.mapping:
                    self.status.update(
                        await asyncio.to_thread(
                            store.coverage, self.engine, list(self.mapping.values())
                        )
                    )
                await durable_write(store.runtime, self.engine, dict(self.status))
            except Exception as exc:
                logger.warning("Market heartbeat failed: %s", type(exc).__name__)
            await asyncio.sleep(2)

    async def history_cutoff(self, now):
        candidate = closed_cutoff(now)
        has_session = getattr(self.client, "has_trading_session", None)
        if has_session is None:
            return candidate
        day = candidate.date()
        self.status["target_history_end"] = day.isoformat()
        for _ in range(20):
            if day.weekday() < 5:
                cached = self.session_checks.get(day)
                if cached is not None and (cached[1] or now < cached[0]):
                    traded = cached[1]
                else:
                    traded = await has_session(day)
                    seconds = 60 if day == now.astimezone(VN).date() else 900
                    self.session_checks[day] = (now + timedelta(seconds=seconds), traded)
                if traded:
                    self.session_checks = {
                        key: value for key, value in self.session_checks.items()
                        if (candidate.date() - key).days < 20
                    }
                    return datetime.combine(day, time(23, 59, 59), VN)
            day -= timedelta(days=1)
        raise FullMarketSourceError("no_confirmed_recent_session")

    async def discovery(self):
        now = datetime.now(UTC)
        day = (await self.history_cutoff(now)).date()
        previous_stocks = await asyncio.to_thread(store.known_stocks, self.engine, day)
        try:
            master = await discover(self.client, previous_stocks=previous_stocks, closed_day=day)
        except StockTypesUnavailable as exc:
            # Suppress a new full snapshot as soon as the current classification is incomplete.
            self.status.update(discovery_state="limited", discovery_untyped_boards=exc.boards)
            self.limited_cutoff = None
            self.status.pop("discovery_basis", None)
            saved_scope = await asyncio.to_thread(store.published_stock_scope, self.engine, now)
            if saved_scope is None:
                raise
            snapshot_id, uid, published_at, saved_stocks = saved_scope
            self.status.update(
                snapshot_id=snapshot_id, universe_published_at=published_at.isoformat()
            )
            master, basis = await reconcile_saved_stocks(self.client, exc, saved_stocks, day)
            mapping = {ticker: meta["instrument_id"] for ticker, meta in master.items()}
            self.limited_cutoff = day
            self.status["discovery_basis"] = basis
        else:
            uid, mapping = await durable_write(store.save_discovery, self.engine, master, now)
            self.status["discovery_state"] = "verified"
            for key in (
                "discovery_untyped_boards", "universe_published_at", "discovery_basis",
                "reconciled_snapshot_id", "reconciled_history_end",
            ):
                self.status.pop(key, None)
        self.status.pop("discovery_error", None)
        self.status["discovery_reconciled_count"] = sum(
            "inclusion_reason" in meta for meta in master.values()
        )
        changed = set(master) != set(self.master)
        self.master, self.mapping, self.universe_id = master, mapping, uid
        self.topic_symbols = {t.lower(): s for t, s in stock_topics(master).items()}
        self.pending = {t: v for t, v in self.pending.items() if t in mapping}
        self.status.update(
            universe_id=uid,
            expected_count=len(master),
            boards={
                board: sum(m["exchange"] == board for m in master.values())
                for board in sorted({m["exchange"] for m in master.values()})
            },
            discovery_at=datetime.now(UTC).isoformat(),
        )
        return changed

    async def refresh_session_references(self, day, now):
        checked = self.reference_checks.get(day)
        if checked is not None and now < checked:
            return
        self.reference_checks = {key: value for key, value in self.reference_checks.items()
                                 if key >= day - timedelta(days=14)}
        self.reference_checks[day] = now + timedelta(minutes=15)
        try:
            rows = await self.client.daily_master_rows(day)
        except FullMarketSourceError as error:
            self.status["reference_error"] = error.code
            return
        count = await durable_write(
            store.store_session_references, self.engine, day, rows,
            self.mapping, self.master, datetime.now(UTC),
        )
        if count:
            self.status.pop("reference_error", None)
            local = now.astimezone(VN)
            interval = timedelta(minutes=30) if day == local.date() and local.time() < time(15, 15) else timedelta(hours=6)
            self.reference_checks[day] = now + interval

    async def cycle(self):
        from app.workers.market import _quality_reason

        now = datetime.now(UTC)
        end = await self.history_cutoff(now)
        self.status["history_end"] = end.date().isoformat()
        limited = self.status.get("discovery_state") == "limited"
        if limited and self.limited_cutoff != end.date():
            self.status["phase"] = "partial"
            return self.status
        if isinstance(self.client, FullMarketClient):
            await self.refresh_session_references(end.date(), now)
            local = now.astimezone(VN)
            if local.date() != end.date() and local.weekday() < 5 and time(8, 30) <= local.time() < time(15, 15):
                await self.refresh_session_references(local.date(), now)
        states = await asyncio.to_thread(
            store.checkpoints, self.engine, list(self.mapping.values())
        )
        jobs = [
            (
                ticker,
                instrument_id,
                states[instrument_id],
                plan_symbol(states[instrument_id], now, end, self.settings),
            )
            for ticker, instrument_id in self.mapping.items()
        ]
        jobs = [job for job in jobs if job[3] is not None]
        self.status["phase"] = "backfilling" if jobs else "checking"
        self.status["cycle_pending"] = len(jobs)
        history_days = (end.date() - self.settings.market_history_start).days + 1
        self.status["history_start"] = self.settings.market_history_start.isoformat()
        quality = {}
        run_id = None
        inserted = 0
        if jobs:
            run_id = await durable_write(
                begin_run,
                self.engine,
                provider=store.PROVIDER,
                tickers=[j[0] for j in jobs],
                history_days=history_days,
                runtime_id="full-market",
            )
            self.status["run_id"] = run_id
            with Session(self.engine) as db:
                receipt = db.get(MarketEtlRunRecord, run_id)
                receipt.requested_start = min(job[3][1] for job in jobs)
                receipt.requested_end = end
                db.commit()
        semaphore = asyncio.Semaphore(self.settings.market_concurrency)

        async def one(job):
            nonlocal inserted
            ticker, instrument_id, state, plan = job
            async with semaphore:
                start, fetch_start, full = plan
                try:
                    fetched, metrics = await fetch_history(
                        self.client, ticker, fetch_start, end, datetime.now(UTC)
                    )
                    old = await asyncio.to_thread(
                        store.old_history, self.engine, ticker, state.get("revision_id")
                    )
                    if getattr(self.settings, "ssi_v3_adjusted_history", False):
                        fetched, metrics, full = await reconcile_history(
                            self.client, ticker, old, fetched, metrics, start, end, full
                        )
                    elif full and not fetched and any(start <= b.timestamp <= end for b in old):
                        raise FullMarketSourceError("history_disappeared")
                    metrics["asset_type"] = self.master[ticker].get("asset_type", "UNKNOWN")
                    observed = datetime.now(UTC)
                    fetched = [replace(b, available_at=observed) for b in fetched]
                    metrics["checked_from"] = start.date().isoformat()
                    metrics["classification_basis"] = self.master[ticker].get("classification_basis")
                    bars = merge_history(old, fetched, start)
                    if not full:
                        previous = state.get("quality") or {}
                        previous_quarantine = previous.get("quarantined_rows", [])
                        # An incremental overlap cannot certify repairs outside
                        # that overlap. Preserve those source-quality warnings
                        # until the scheduled complete reconciliation.
                        if previous_quarantine:
                            verified_dates = {b.timestamp.astimezone(VN).date() for b in fetched}

                            def still_unverified(entry):
                                try:
                                    stamp = datetime.fromisoformat(
                                        str(entry["row"]["timestamp"]).replace("Z", "+00:00")
                                    )
                                    if stamp.tzinfo is None:
                                        stamp = stamp.replace(tzinfo=VN)
                                    return stamp.astimezone(VN).date() not in verified_dates
                                except (KeyError, TypeError, ValueError):
                                    return True

                            combined = {
                                store.fingerprint(q): q
                                for q in [
                                    *(q for q in previous_quarantine if still_unverified(q)),
                                    *metrics.get("quarantined_rows", []),
                                ]
                            }
                            metrics["quarantined_rows"] = list(combined.values())
                            metrics["retained_rejected_count"] = len(combined)
                            if combined:
                                metrics["status"] = "accepted_with_rejections"
                                metrics["reason"] = metrics.get("reason") or "invalid_ohlcv"
                    result = await durable_write(
                        store.store_symbol,
                        self.engine,
                        ticker,
                        instrument_id,
                        bars,
                        end,
                        observed,
                        full=full,
                        quality=metrics,
                        history_days=history_days,
                    )
                    inserted += result["bars_inserted"]
                    metrics["revision_id"] = result.get("revision_id")
                    metrics["feature_build_id"] = result.get("feature_build_id")
                    quality[ticker] = metrics
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    code = (
                        exc.code if isinstance(exc, FullMarketSourceError) else _quality_reason(exc)
                    )
                    count = getattr(self.client, "history_received_counts", {}).get(ticker, 0)
                    quality[ticker] = {
                        "status": "failed",
                        "reason": code,
                        "received_count": count,
                        "accepted_count": 0,
                        "rejected_count": count,
                        "duplicate_count": 0,
                    }
                    await durable_write(
                        store.store_failure,
                        self.engine,
                        instrument_id,
                        code,
                        datetime.now(UTC),
                        self.settings.market_retry_seconds,
                    )
                self.status["cycle_pending"] -= 1
                self.status["cycle_finished"] = len(quality)

        def finish(db, sid=None, error=None):
            if not run_id:
                return
            row = db.get(MarketEtlRunRecord, run_id)
            row.finished_at = datetime.now(UTC)
            row.quality = quality
            for column in (
                "received_count", "accepted_count", "rejected_count", "duplicate_count"
            ):
                setattr(row, column, sum(q.get(column, 0) for q in quality.values()))
            row.bars_inserted = inserted
            row.snapshot_id = sid
            row.status = (
                "failed" if error else "partial"
                if limited or not sid or any(q["status"] != "accepted" for q in quality.values())
                else "complete"
            )
            row.error_code = error

        def finish_unpublished(error=None):
            with Session(self.engine) as db:
                finish(db, error=error)
                db.commit()

        symbol_tasks = [asyncio.create_task(one(job)) for job in jobs]
        try:
            await asyncio.gather(*symbol_tasks)
            if isinstance(self.client, FullMarketClient):
                await durable_write(upgrade_market_feature_builds, self.engine, list(self.mapping.values()))
            states = await asyncio.to_thread(
                store.checkpoints, self.engine, list(self.mapping.values())
            )
            for name, status in (
                ("ready_count", "ready"), ("no_data_count", "no_data"),
                ("failed_count", "retry"), ("pending_count", "pending"),
            ):
                self.status[name] = sum(s["status"] == status for s in states.values())
            self.status["history_rows"] = sum(s["rows"] for s in states.values())
            # Publish and finish the receipt in one transaction, including when
            # the immutable snapshot already exists after an idempotent retry.
            sid = None
            can_publish_reconciled = limited and self.status.get("discovery_basis") == "daily_master"
            if limited and not can_publish_reconciled:
                if run_id:
                    await durable_write(finish_unpublished)
            else:
                sid = await durable_write(
                    store.publish_full, self.engine, self.universe_id, self.mapping, end,
                    finalize=finish, reconciled=can_publish_reconciled,
                    require_session=isinstance(self.client, FullMarketClient),
                )
            self.status["phase"] = "ready" if sid and not limited else "partial"
            if sid and can_publish_reconciled:
                self.status.update(reconciled_snapshot_id=sid, reconciled_history_end=end.date().isoformat())
            elif sid:
                self.status["snapshot_id"] = sid
        except BaseException as exc:
            # gather does not cancel peers when a sibling fails. Settle owned
            # jobs before returning or releasing the collector lease.
            for task in symbol_tasks:
                if not task.done() and not task.cancelling():
                    task.cancel()
            await asyncio.gather(*symbol_tasks, return_exceptions=True)
            self.status["phase"] = "partial"

            if run_id:
                await durable_write(finish_unpublished, type(exc).__name__)
            raise
        return self.status

    async def on_event(self, event):
        from app.workers.market import _stream_v3_trade

        if self.status.get("discovery_state") == "limited" and self.limited_cutoff is None:
            return
        topic = event.topic.lower().split("@")[0]
        content = event.content
        ticker = str(content.get("s", "")).upper()
        if ticker not in self.mapping:
            self.status["unknown_symbols"] = self.status.get("unknown_symbols", 0) + 1
            return
        board = self.master[ticker].get("source_board", self.master[ticker]["exchange"]).lower()
        if topic.startswith("market."):
            if topic not in {
                f"market.{board}",
                f"market.{ticker.lower()}",
            } and ticker not in self.topic_symbols.get(topic, ()):
                return
            try:
                ref = Decimal(str(content.get("ref")))
                if ref.is_finite() and ref > 0:
                    self.references[ticker] = ref
            except InvalidOperation:
                pass
            return
        if topic not in {
            f"trade.{board}",
            f"trade.{ticker.lower()}",
        } and ticker not in self.topic_symbols.get(topic, ()):
            return
        try:
            parsed = _stream_v3_trade(
                SimpleNamespace(
                    topic=f"trade.{ticker}", content=content, received_at=event.received_at
                ),
                set(self.mapping),
            )
        except ValueError:
            self.status["invalid_events"] += 1
            return
        if parsed:
            self.live_session_date = parsed[1].event_time.astimezone(VN).date()
            self.status["received_events"] += 1
            self.status["stream_state"] = "streaming"
            self.status["last_trade_at"] = event.received_at.isoformat()
            if ticker in self.pending:
                previous = self.pending[ticker][1]
                current = parsed[1]
                if (current.event_time, current.volume) < (previous.event_time, previous.volume):
                    self.status["out_of_order_events"] = (
                        self.status.get("out_of_order_events", 0) + 1
                    )
                    return
                self.status["coalesced_events"] += 1
            self.pending[ticker] = parsed

    async def flush_pending(self):
        if not self.pending:
            return
        batch = list(self.pending.values())
        self.pending.clear()
        started = perf_counter()
        try:
            count = await durable_write(
                store.flush_quotes, self.engine, batch, self.mapping, dict(self.references)
            )
            self.status["persisted_events"] += count
            self.status["quote_flushes"] = self.status.get("quote_flushes", 0) + 1
            finished = datetime.now(UTC)
            self.status["quote_flush_duration_ms"] = round((perf_counter() - started) * 1000, 3)
            self.status["quote_queue_to_db_max_ms"] = round(
                max(
                    0,
                    max((finished - item[1].available_at).total_seconds() * 1000 for item in batch),
                ),
                3,
            )
            self.status["quote_flush_last_received_at"] = max(
                item[1].available_at for item in batch
            ).isoformat()
            self.status.pop("quote_error", None)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.status["stream_gaps"] += 1
            self.status["quote_error"] = type(exc).__name__
            for item in batch:
                previous = self.pending.get(item[0])
                if previous is None or (item[1].event_time, item[1].volume) > (
                    previous[1].event_time,
                    previous[1].volume,
                ):
                    self.pending[item[0]] = item

    async def quote_writer(self):
        try:
            while not self.stop.is_set():
                await asyncio.sleep(1)
                await self.flush_pending()
        finally:
            # Persist already received values before graceful ownership handoff.
            await self.flush_pending()
            self.status["unflushed_quotes"] = len(self.pending)
            if self.pending:
                logger.warning("Collector stopped with %d unflushed quotes", len(self.pending))

    async def probe_minute_session(self, start, end):
        tickers = await asyncio.to_thread(
            store.minute_probe_tickers, self.engine, tuple(self.mapping.values())
        )
        sampled = {}
        for ticker in tickers:
            try:
                payload = await self.client.ohlc(ticker, start, end, "1m")
                quotes = recovered_quotes(ticker, payload, start, end, datetime.now(UTC))
            except Exception as exc:
                logger.warning("Market minute probe %s failed: %s", ticker, type(exc).__name__)
                continue
            sampled[ticker] = quotes
            if quotes:
                break
        return sampled

    async def recover_stream_gap(self):
        last_attempt = None
        while not self.stop.is_set():
            try:
                await asyncio.wait_for(self.recover_minutes.wait(), timeout=60)
            except TimeoutError:
                requested = datetime.now(UTC)
                if last_attempt and last_attempt[0].date() == requested.astimezone(VN).date():
                    continue
            else:
                self.recover_minutes.clear()
                requested = self.recovery_requested_at
            window = recovery_window(requested)
            if not window or window == last_attempt:
                continue
            start, end = window
            sampled = {}
            basis = "websocket"
            if self.live_session_date != start.date():
                basis = "index_summary"
                try:
                    confirmed = await self.client.has_trading_session(start.date())
                    if not confirmed:
                        sampled = await self.probe_minute_session(start, end)
                except Exception as exc:
                    logger.warning("Market minute session check failed: %s", type(exc).__name__)
                    self.status["minute_recovery_state"] = "waiting_for_session"
                    continue
                if not confirmed and not any(sampled.values()):
                    self.status["minute_recovery_state"] = "waiting_for_session"
                    continue
                if not confirmed:
                    basis = "ssi_minute_bars"
            last_attempt = window
            self.status.update(minute_recovery_state="running", minute_recovery_basis=basis)
            inserted = 0
            pending = tuple(self.mapping.items())
            for attempt in range(3):
                if attempt:
                    await asyncio.sleep(60 * attempt)
                failures = []
                for ticker, instrument_id in pending:
                    try:
                        # Recovery shares the quota gate with daily history.
                        quotes = sampled.pop(ticker, None)
                        if quotes is None:
                            payload = await self.client.ohlc(ticker, start, end, "1m")
                            quotes = recovered_quotes(ticker, payload, start, end, datetime.now(UTC))
                        inserted += await durable_write(
                            store.store_recovered_quotes, self.engine, instrument_id, quotes
                        )
                    except Exception as exc:
                        logger.warning(
                            "Market minute recovery %s failed: %s", ticker, type(exc).__name__,
                        )
                        failures.append((ticker, instrument_id))
                pending = failures
                if not pending:
                    break
            self.status.update(
                minute_recovery_state="partial" if pending else "complete",
                minute_recovery_failed=len(pending),
                minute_recovery_inserted=inserted,
                minute_recovery_through=end.isoformat(),
            )

    async def stream(self):
        from app.contexts.market.infrastructure.ssi_v3_stream import SsiV3MarketStream

        state_key = "stream_state"
        topics = list(stock_topics(self.master))
        self.status["subscribed_stock_count"] = len(self.master)
        self.status["subscription_topic_count"] = len(topics)
        if not topics:
            self.status[state_key] = "not_applicable"
            return
        failures = 0
        while not self.stop.is_set():
            self.status[state_key] = "connecting"

            async def connected(state):
                self.status[state_key] = state
                now = datetime.now(UTC)
                self.status["stream_connected_at"] = now.isoformat()
                self.recovery_requested_at = now
                self.recover_minutes.set()

            stream_url = getattr(self.settings, "ssi_stream_url", "wss://stream.ssi.com.vn").rstrip(
                "/"
            )
            if not stream_url.endswith("/ws/v3"):
                stream_url += "/ws/v3"
            source = SsiV3MarketStream(self.client.token, stream_url=stream_url, max_reconnects=0)
            try:
                await source.run_topics(
                    topics,
                    self.on_event,
                    on_state=connected,
                )
            except asyncio.CancelledError:
                await source.stop()
                raise
            except Exception as exc:
                self.status[state_key] = "retrying_or_scope_denied"
                self.status["stream_error"] = type(exc).__name__
                failures += 1
                self.status["stream_reconnects"] += 1
                self.status["stream_gaps"] += 1
                # An expired/revoked token is reissued; no OTP operation is sent.
                self.client.current_token = None
                await asyncio.sleep(min(300, 5 * 2 ** min(failures, 6)))

    async def run(self, once=False):
        tasks = [asyncio.create_task(self.heartbeat())]
        stream_tasks = []

        def start_streams():
            return [asyncio.create_task(self.stream())]

        try:
            await self.discovery()
            if not once:
                stream_tasks = start_streams()
                tasks.extend([
                    *stream_tasks,
                    asyncio.create_task(self.quote_writer()),
                    asyncio.create_task(self.recover_stream_gap()),
                ])
            last_discovery = datetime.now(UTC)
            last_prune = datetime.now(UTC)
            while not self.stop.is_set():
                try:
                    await self.cycle()
                    self.status.pop("error_code", None)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.status["phase"] = "retrying"
                    self.status["error_code"] = type(exc).__name__
                await durable_write(store.runtime, self.engine, dict(self.status))
                if once:
                    return self.status
                await asyncio.sleep(60)
                discovery_interval = self.settings.market_discovery_seconds
                if self.status.get("discovery_state") == "limited":
                    discovery_interval = min(discovery_interval, 300)
                if (
                    datetime.now(UTC) - last_discovery
                ).total_seconds() >= discovery_interval:
                    try:
                        changed = await self.discovery()
                        if changed and not once:
                            for task in stream_tasks:
                                task.cancel()
                            await asyncio.gather(*stream_tasks, return_exceptions=True)
                            tasks = [t for t in tasks if t not in stream_tasks]
                            stream_tasks = start_streams()
                            tasks.extend(stream_tasks)
                        last_discovery = datetime.now(UTC)
                    except Exception as exc:
                        self.status["discovery_error"] = getattr(exc, "code", type(exc).__name__)
                        if self.status.get("discovery_state") == "limited":
                            last_discovery = datetime.now(UTC)
                if (datetime.now(UTC) - last_prune).total_seconds() >= 60:
                    await durable_write(
                        store.prune_quotes, self.engine, self.settings.market_quote_retention_days
                    )
                    last_prune = datetime.now(UTC)
        finally:
            self.stop.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.status["phase"] = "stopped"
            self.status["stream_state"] = "stopped"
            await durable_write(store.runtime, self.engine, dict(self.status))
            await self.client.close()


async def run_full_market(once=False):
    settings = Settings()
    engine = create_engine(
        settings.database_url, pool_pre_ping=True, connect_args={"connect_timeout": 5}
    )
    connection = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    if not connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": store.LOCK_ID}):
        connection.close()
        engine.dispose()
        return {"phase": "standby", "reason": "another_collector_owns_database"}
    store.recover_interrupted(engine)
    collector = None
    loop = asyncio.get_running_loop()
    current = asyncio.current_task()

    async def maintain_lock():
        while True:
            await asyncio.sleep(5)
            try:
                await asyncio.to_thread(connection.scalar, text("SELECT 1"))
            except Exception:
                # Losing the lock-owning DB session must stop this collector.
                # The supervisor can then elect a new leader on a fresh session.
                current.cancel()
                return

    lock_task = asyncio.create_task(maintain_lock())
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, current.cancel)
        except NotImplementedError:
            pass
    try:
        while True:
            settings = Settings()
            if (
                settings.market_data_mode not in {"live", "database"}
                or not settings.ssi_live_enabled
                or not settings.ssi_fcdata_api_key
                or not settings.ssi_fcdata_api_secret
            ):
                store.runtime(
                    engine,
                    {
                        "phase": "waiting_configuration",
                        "stream_state": "not_connected",
                        "reason": (
                            "Configure MARKET_DATA_MODE=live, SSI_LIVE_ENABLED=true "
                            "and SSI FCData API credentials."
                        ),
                    },
                )
                if once:
                    return {"phase": "waiting_configuration"}
                await asyncio.sleep(15)
                continue
            if settings.ssi_fcdata_protocol != "v3":
                store.runtime(
                    engine,
                    {
                        "phase": "waiting_configuration",
                        "reason": "Whole-market collector requires SSI v3.",
                    },
                )
                if once:
                    return {"phase": "waiting_configuration"}
                await asyncio.sleep(15)
                continue
            collector = FullMarketCollector(engine, settings)
            try:
                return await collector.run(once)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                error_code = getattr(exc, "code", type(exc).__name__)
                store.runtime(
                    engine,
                    {
                        **collector.status,
                        "phase": "retrying",
                        "stream_state": "not_connected",
                        "error_code": error_code,
                    },
                )
                if once:
                    return {"phase": "failed", "error_code": error_code}
                await asyncio.sleep(30)
    finally:
        lock_task.cancel()
        await asyncio.gather(lock_task, return_exceptions=True)
        connection.close()
        engine.dispose()
