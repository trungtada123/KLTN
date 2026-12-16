"""Typed Market task: bounded SSI ingestion, fixed DB scope, generated SQL."""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time as wall_time
from zoneinfo import ZoneInfo

from app.contexts.market.application.data_catalog import (
    MarketDataScope,
    build_data_catalog,
    resolve_market_scope,
)
from app.contexts.market.infrastructure.full_market_store import FULL_SNAPSHOT_SLUG, RECONCILED_SNAPSHOT_SLUG
from app.contexts.market.infrastructure.sql_projections import build_market_projection_sql
from app.contexts.query.infrastructure.market_query_execution import MarketQueryResultLimit, execute_market_query
from app.contexts.query.infrastructure.gemini_text_to_sql import GeminiUnavailable, GeminiRateLimitError
from app.contexts.query.application.market_sql_results import requested_metric
from app.contexts.query.application.query_plan import MarketReturnWinnerDependency, QueryTask
from app.contexts.query.infrastructure.market_scope_store import (
    load_market_query_scope,
    publish_market_query_scope,
)
from app.contexts.query.infrastructure.market_sql_execution import execute_market_sql_task
from app.core.gemini_pool_budget import remaining_budget
from app.db.models import (
    DatasetSnapshotRecord,
    InstrumentRecord,
    MarketDataRevisionRecord,
    MarketFeatureBuildRecord,
    MarketFullSnapshotRecord,
    MarketRuntimeRecord,
    MarketSymbolSyncRecord,
    PriceBarRecord,
    UniverseMembershipRecord,
    UniverseVersionRecord,
)
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import Session

VN = ZoneInfo("Asia/Ho_Chi_Minh")
_REFRESH_SECONDS = 20
_MAX_HISTORY_DAYS = 3660


def _adjusted(settings):
    return getattr(settings, "ssi_v3_adjusted_history", False)


def _daily_basis(provider, enabled=True):
    return "adjusted" if enabled and provider == "ssi-fcdata-v3" else "unadjusted"


def _wants_raw(task):
    from app.contexts.market.application.price_request import fold_price_text

    question = task.interpreted_question.split("\n\nNgữ cảnh yêu cầu Market:")[0].casefold()
    return task.parameters.adjustment == "unadjusted" or bool(re.search(
        r"\b(?:gia (?:dong cua |mo cua |giao dich |cao nhat |thap nhat )?(?:goc|thuc te|nguyen ban)|"
        r"(?:chua|khong) dieu chinh|truoc (?:khi |va sau )?dieu chinh|unadjusted|raw price)\b",
        fold_price_text(question),
    ))


def _no_raw():
    return {"status": "source_limited", "reason": "original_price_unavailable",
            "answer": "Chưa xác minh được giá giao dịch gốc "
                      "cho yêu cầu này. Hãy hỏi riêng từng mã và ngày phiên.", "claims": [],
            "source_update": {"mode": "stored", "attempted": False}}


def _latest_collector_snapshot(db, slug, boundary):
    return db.scalar(
        select(MarketFullSnapshotRecord)
        .join(DatasetSnapshotRecord, DatasetSnapshotRecord.id == MarketFullSnapshotRecord.snapshot_id)
        .where(DatasetSnapshotRecord.status == "published",
               DatasetSnapshotRecord.slug == slug,
               DatasetSnapshotRecord.as_of <= boundary)
        .order_by(DatasetSnapshotRecord.as_of.desc(), DatasetSnapshotRecord.version.desc())
        .limit(1)
    )


def _covers_stock_history(manifest, ticker, start, end):
    member = manifest.get("symbols", {}).get(ticker, {})
    return (
        member.get("status") == "ready" and member.get("asset_type") == "Stock"
        and member.get("start") and member.get("end")
        and datetime.fromisoformat(member["start"]).astimezone(VN).date() <= start
        and datetime.fromisoformat(member["end"]).astimezone(VN).date() >= end
    )


def _collector_history(db, boundary, lookup=None, *, adjusted=False):
    full = _latest_collector_snapshot(db, FULL_SNAPSHOT_SLUG, boundary)
    if (
        lookup is None or lookup.metrics != ["price_bars.close"]
        or lookup.parameters.adjustment == ("unadjusted" if adjusted else "adjusted") or lookup.parameters.top_n is not None
        or lookup.constraints.source_mode not in {"auto", "live"}
    ):
        return full, ()
    scope = lookup.time_scope
    tickers = tuple(dict.fromkeys(entity.ticker for entity in lookup.entities))
    if not tickers or None in tickers:
        return full, ()
    exact_close = lookup.operation == "quote" and lookup.quote_kind == "daily_close" and (
        scope.kind == "date" and len(tickers) == 1
    )
    comparison = lookup.operation in {"compare", "return", "history"} and len(tickers) >= 2 and (
        scope.kind in {"date_range", "rolling", "latest_available"}
    )
    if not (exact_close or comparison):
        return full, ()
    full_manifest = full.manifest if full else {}
    full_end = full_manifest.get("history_end")
    requested_end = scope.date or scope.end or boundary.astimezone(VN).date()
    if full_end and full_end >= requested_end.isoformat():
        return full, ()
    reconciled = _latest_collector_snapshot(db, RECONCILED_SNAPSHOT_SLUG, boundary)
    if not reconciled or not (reconciled_end := reconciled.manifest.get("history_end")):
        return full, ()
    if full_end and reconciled_end <= full_end:
        return full, ()
    last_session = date.fromisoformat(reconciled_end)
    if exact_close and last_session < requested_end:
        return full, ()
    end = min(requested_end, last_session)
    for ticker in tickers:
        if exact_close:
            start = requested_end
        elif scope.start:
            start = scope.start
        else:
            first = full_manifest.get("symbols", {}).get(ticker, {}).get("start")
            if not first:
                return full, ()
            start = datetime.fromisoformat(first).astimezone(VN).date()
        if start > end or not _covers_stock_history(reconciled.manifest, ticker, start, end):
            return full, ()
    return reconciled, tickers


@dataclass
class _RefreshSlot:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    users: int = 0


class MarketRefreshCoordinator:
    """Bounded per-event-loop single-flight and successful-refresh receipts.

    Hosts may inject one coordinator from app state into per-request services.
    It stores no answer, question, credential or SQL, and is not global across
    event loops. Closing a service does not discard a shared coordinator.
    """

    def __init__(self, *, max_entries=128, ttl_seconds=15, max_parallel=4, clock=None):
        if max_entries < 1 or ttl_seconds <= 0 or max_parallel < 1:
            raise ValueError("Refresh resource limits must be positive")
        self.max_entries, self.ttl_seconds = max_entries, ttl_seconds
        self.clock = clock or time.monotonic
        self.completed: OrderedDict[tuple, tuple[float, dict]] = OrderedDict()
        self.slots: dict[tuple, _RefreshSlot] = {}
        self.parallel = asyncio.Semaphore(max_parallel)

    def recent(self, key) -> dict | None:
        now = self.clock()
        for expired in [
            item for item, (at, _) in self.completed.items() if now - at >= self.ttl_seconds
        ]:
            self.completed.pop(expired, None)
        if key not in self.completed:
            return None
        at, receipt = self.completed[key]
        self.completed.move_to_end(key)
        return {
            **deepcopy(receipt),
            "mode": "recent_refresh_reused",
            "attempted": False,
            "cache_age_seconds": max(0, now - at),
            "max_age_seconds": self.ttl_seconds,
        }

    def remember(self, key, receipt):
        if receipt.get("coverage_complete") is not True:
            return
        self.completed[key] = self.clock(), deepcopy(receipt)
        self.completed.move_to_end(key)
        while len(self.completed) > self.max_entries:
            self.completed.popitem(last=False)

    @asynccontextmanager
    async def hold(self, key):
        slot = self.slots.get(key)
        if slot is None:
            if len(self.slots) >= self.max_entries:
                raise RuntimeError("market_refresh_capacity_exhausted")
            slot = self.slots[key] = _RefreshSlot()
        slot.users += 1
        try:
            async with slot.lock:
                yield
        finally:
            slot.users -= 1
            if not slot.users:
                self.slots.pop(key, None)


def _history_days(task: QueryTask, now: datetime) -> int:
    """Convert typed retrieval requirements into a bounded provider lookback."""
    today = now.astimezone(VN).date()
    days = 400
    padding = 10
    if task.operation == "indicator":
        padding = max(400, (task.parameters.period or 0) * 2 + 30)
    boundaries = [task.time_scope.start, task.time_scope.date]
    boundaries += [item.date or item.start for item in task.time_scope.intervals]
    for boundary in filter(None, boundaries):
        days = max(days, (today - boundary).days + padding)
    if task.time_scope.count:
        count = task.time_scope.count
        window_padding = padding
        if task.time_scope.unit == "trading_sessions":
            window_padding = max(window_padding, count * 2 + 30)
        elif task.time_scope.unit == "calendar_days":
            window_padding = max(window_padding, count + 10)
        days = max(days, window_padding)
        if task.time_scope.kind == "rolling":
            anchor = task.time_scope.end or task.time_scope.date
            if anchor is not None:
                days = max(days, (today - anchor).days + window_padding)
    return max(days, padding)


def _fresh_history_scope(
    session: Session, refresh: dict, boundary: datetime, tickers: tuple[str, ...],
) -> MarketDataScope | None:
    revision = session.scalar(select(MarketDataRevisionRecord).where(
        MarketDataRevisionRecord.id == refresh["revision_id"],
        MarketDataRevisionRecord.provider == refresh["provider"],
        MarketDataRevisionRecord.retrieved_at <= boundary,
        MarketDataRevisionRecord.status == "published",
    ))
    if revision is None:
        return None
    # Only an exact, single-basis refresh is eligible, including for replay.
    bases = set(session.scalars(select(PriceBarRecord.adjustment_type).where(
        PriceBarRecord.revision_id == revision.id,
        PriceBarRecord.timeframe == "1D",
    ).distinct()))
    if len(bases) != 1:
        return None
    basis = bases.pop()
    # A universe supplies instrument identities only. Every requested ticker
    # must be present in the exact SSI revision before we let SQL see it.
    universe_id = session.scalar(
        select(UniverseVersionRecord.id)
        .join(UniverseMembershipRecord,
              UniverseMembershipRecord.universe_version_id == UniverseVersionRecord.id)
        .join(InstrumentRecord, InstrumentRecord.id == UniverseMembershipRecord.instrument_id)
        .join(PriceBarRecord, PriceBarRecord.instrument_id == InstrumentRecord.id)
        .where(
            UniverseVersionRecord.status == "published",
            UniverseVersionRecord.effective_at <= boundary,
            InstrumentRecord.ticker.in_(tickers),
            PriceBarRecord.revision_id == revision.id,
            PriceBarRecord.timeframe == "1D",
            PriceBarRecord.adjustment_type == basis,
            PriceBarRecord.ts <= boundary,
            PriceBarRecord.available_at <= boundary,
        )
        .group_by(UniverseVersionRecord.id, UniverseVersionRecord.effective_at)
        .having(func.count(func.distinct(InstrumentRecord.ticker)) == len(tickers))
        .order_by(UniverseVersionRecord.effective_at.desc(), UniverseVersionRecord.id)
        .limit(1)
    )
    if universe_id is None:
        return None
    feature_build_id = session.scalar(select(MarketFeatureBuildRecord.id).where(
        MarketFeatureBuildRecord.id == refresh.get("feature_build_id"),
        MarketFeatureBuildRecord.input_revision_set_hash == revision.content_hash,
        MarketFeatureBuildRecord.published_at <= boundary,
        MarketFeatureBuildRecord.status == "published",
    ))
    return MarketDataScope(
        as_of=boundary,
        providers=(revision.provider,),
        adjustment_type=basis,
        revision_ids=(revision.id,),
        feature_build_ids=(feature_build_id,) if feature_build_id else (),
        universe_id=universe_id,
        # The refresh publication excludes unrelated unrevisioned observations.
        snapshot_id=refresh["dataset_snapshot_id"],
    )


class MarketTaskService:
    def __init__(
        self,
        *,
        settings,
        sync_engine,
        gateway,
        client_provider: Callable[[], Awaitable[object]],
        pinned_scope=None,
        now=None,
        refresh_coordinator: MarketRefreshCoordinator | None = None,
    ):
        self.settings = settings
        self.sync_engine = sync_engine
        self.async_engine = create_async_engine(settings.database_url, pool_pre_ping=True)
        self.gateway = gateway
        self.client_provider = client_provider
        self.pinned_scope = pinned_scope
        self.now = now or (lambda: datetime.now(UTC))
        self.refresh_coordinator = refresh_coordinator or MarketRefreshCoordinator()

    async def close(self):
        await self.async_engine.dispose()

    async def _refresh(self, task: QueryTask, *, progress: dict | None = None) -> dict:
        """Reuse worker normalization/persistence; cache only a fully read window.

        A cancelled persistence thread can still finish its idempotent DB write.
        Its result never becomes a successful-refresh receipt after cancellation.
        Stored data keeps actual availability timestamps when later queried.
        """
        if self.pinned_scope is not None:
            return {"mode": "fixed_source_replay", "attempted": False}
        tickers = tuple(sorted({entity.ticker for entity in task.entities if entity.ticker}))
        if not tickers:
            return {"mode": "unavailable", "attempted": False, "reason": "unresolved_instrument"}
        if not self.settings.ssi_live_enabled:
            return {"mode": "stored", "attempted": False, "reason": "live_source_disabled"}
        table, _metric = requested_metric(task)
        if table == "market_fundamentals":
            return {
                "mode": "stored",
                "attempted": False,
                "reason": "fundamental_refresh_not_supported",
            }
        if task.parameters.adjustment == "adjusted":
            return {
                "mode": "stored",
                "attempted": False,
                "reason": "adjusted_source_refresh_not_supported",
            }
        if task.quote_kind in {"minute_close", "matched_trade"}:
            return {
                "mode": "stored",
                "attempted": False,
                "reason": "requested_intraday_refresh_not_supported",
            }
        if getattr(self.settings, "market_auto_enabled", False):

            def cached_source():
                with Session(self.sync_engine) as db:
                    runtime = db.get(MarketRuntimeRecord, "full-market")
                    if runtime is None:
                        return {
                            "mode": "collector_waiting",
                            "attempted": False,
                            "reason": "autonomous_collector_starting",
                        }
                    queued = 0
                    if task.constraints.refresh:
                        states = db.scalars(
                            select(MarketSymbolSyncRecord)
                            .join(InstrumentRecord)
                            .where(InstrumentRecord.ticker.in_(tickers))
                        ).all()
                        for state in states:
                            state.quality = {**(state.quality or {}), "refresh_requested": True}
                            state.next_retry_at = self.now()
                            queued += 1
                        db.commit()
                    return {
                        "mode": "collector_cache",
                        "attempted": False,
                        "refresh_queued": queued,
                        "collector_phase": runtime.data.get("phase"),
                        "heartbeat_at": runtime.heartbeat_at.isoformat(),
                        "reason": "autonomous_collector_owns_source_updates",
                    }

            cached = await asyncio.to_thread(cached_source)
            if cached is not None:
                return cached
        from app.workers.market import (
            _fetch_histories,
            _persist_history,
            _protocol,
            _provider,
            _sync_initial_quotes,
        )

        now = self.now()
        days = _history_days(task, now)
        if days > _MAX_HISTORY_DAYS:
            return {
                "mode": "stored",
                "attempted": False,
                "reason": "requested_backfill_exceeds_source_budget",
                "maximum_calendar_days": _MAX_HISTORY_DAYS,
                "required_calendar_days": days,
            }
        protocol = _protocol(self.settings)
        provider = _provider(protocol)
        source_kind = "daily_summary_snapshot" if table == "quote_events" else "daily_history"
        database_identity = hashlib.sha256(self.settings.database_url.encode()).hexdigest()
        key = (
            database_identity,
            protocol,
            provider,
            tickers,
            source_kind,
            days,
            now.astimezone(VN).date().isoformat(),
        )
        attempted = False
        failures, outcome = {}, {}
        received = None
        try:
            async with asyncio.timeout(remaining_budget(_REFRESH_SECONDS)):
                async with self.refresh_coordinator.hold(key):
                    cached = self.refresh_coordinator.recent(key)
                    if not task.constraints.refresh and cached is not None:
                        return cached
                    async with self.refresh_coordinator.parallel:
                        self.refresh_coordinator.completed.pop(key, None)
                        attempted = True
                        if progress is not None:
                            progress.update(mode="refresh_in_progress", attempted=True)
                        client = await self.client_provider()
                        received = self.now()
                        histories, failures = await _fetch_histories(
                            client, tickers, history_days=days, available_at=received
                        )

                        def persist():
                            with Session(
                                self.sync_engine, autoflush=False, expire_on_commit=False
                            ) as db:
                                return _persist_history(
                                    db,
                                    histories=histories,
                                    tickers=tickers,
                                    history_days=days,
                                    retrieved_at=received,
                                    failed_tickers=failures,
                                    provider=provider,
                                    protocol=protocol,
                                )

                        outcome = await asyncio.to_thread(persist)
                        quote = None
                        if table == "quote_events":
                            quote = await _sync_initial_quotes(
                                self.sync_engine, client, tickers, provider=provider
                            )
                        complete = (
                            outcome.get("coverage_complete") is True
                            and not failures
                            and not outcome.get("failed_tickers")
                            and set(outcome.get("successful_tickers", ())) == set(tickers)
                            and (
                                quote is None
                                or (
                                    not quote.get("quote_failures")
                                    and set(quote.get("quote_tickers", ())) == set(tickers)
                                )
                            )
                        )
                        receipt = {
                            "mode": "updated" if complete else "refresh_failed",
                            "attempted": True,
                            "received_at": received.isoformat(),
                            "revision_id": outcome.get("revision_id"),
                            "feature_build_id": outcome.get("feature_build_id"),
                            "dataset_snapshot_id": outcome.get("dataset_snapshot_id"),
                            "provider": provider,
                            "protocol": protocol,
                            "source_kind": source_kind,
                            "history_days": days,
                            "coverage_complete": complete,
                            "failed_tickers": sorted(
                                set(failures)
                                | set(outcome.get("failed_tickers", ()))
                                | set((quote or {}).get("quote_failures", ()))
                            ),
                            "quote_update": quote,
                        }
                        if not complete:
                            receipt["reason"] = "incomplete_provider_refresh"
                        self.refresh_coordinator.remember(key, receipt)
                        return receipt
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return {
                "mode": "refresh_failed",
                "attempted": attempted,
                "error_type": type(exc).__name__,
                "coverage_complete": False,
                "provider": provider,
                "protocol": protocol,
                "source_kind": source_kind,
                "history_days": days,
                "revision_id": outcome.get("revision_id"),
                "received_at": received.isoformat() if received else None,
                "failed_tickers": sorted(set(failures) | set(outcome.get("failed_tickers", ()))),
            }

    async def execute(
        self,
        task: QueryTask,
        *,
        user_id: str,
        as_of=None,
        snapshot_id=None,
        deadline=None,
        prefer_scoped_sql: bool = False,
        fallback_close: QueryTask | None = None,
        session_range: bool = False,
        audit_sink: dict | None = None,
        endpoint_contract: MarketReturnWinnerDependency | None = None,
        collector_lookup: QueryTask | None = None,
        ssi_window=None,
    ) -> dict:
        if as_of is not None and as_of.tzinfo is None:
            raise ValueError("Market knowledge boundary must be timezone-aware")
        budget = remaining_budget(self.settings.gemini_pool_turn_timeout_seconds)
        if deadline is not None:
            budget = min(budget, max(0, deadline - time.monotonic()))
        refresh = {"mode": "not_started", "attempted": False}
        trace = audit_sink if audit_sink is not None else {}
        trace.update(task=task.model_dump(mode="json"), status="STARTED")
        try:
            async with asyncio.timeout(budget):
                return await self._execute(
                    task,
                    user_id,
                    as_of,
                    snapshot_id,
                    refresh,
                    trace,
                    prefer_scoped_sql,
                    fallback_close,
                    session_range,
                    endpoint_contract,
                    time.monotonic() + budget if endpoint_contract is not None else None,
                    collector_lookup,
                    ssi_window,
                )
        except TimeoutError:
            if refresh.get("mode") in {"not_started", "refresh_in_progress"}:
                refresh.update(
                    mode="refresh_failed",
                    error_type="TaskDeadlineExceeded",
                    coverage_complete=False,
                )
            trace.update(status="TIMED_OUT", error_type="TimeoutError")
            return {
                "status": "unavailable",
                "reason": "market_task_deadline_exhausted",
                "answer": "Chưa hoàn tất truy vấn thị trường trong thời gian cho phép.",
                "source_update": refresh,
                "sql_trace": trace,
            }
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            trace.update(status="FAILED", error_type=type(exc).__name__)
            if isinstance(exc, (GeminiUnavailable, GeminiRateLimitError)):
                limited = isinstance(exc, GeminiRateLimitError)
                phase = trace.get("phase")
                if phase == "reviewing_sql" and trace.get("initial_sql"):
                    message = "AI đã tạo truy vấn SQL. Dịch vụ rà soát chưa phản hồi thành công, nên truy vấn chưa chạy. "
                elif phase == "repairing_sql":
                    message = "AI chưa hoàn tất việc sửa truy vấn sau khi kiểm tra SQL. "
                elif phase == "generating_sql":
                    message = "Dịch vụ AI chưa hoàn tất bước tạo SQL. "
                else:
                    message = "Dịch vụ AI chưa hoàn tất bước tạo hoặc kiểm tra SQL. "
                if limited:
                    message += (
                        "Google Gemini trả HTTP 429 do giới hạn lượt gọi. "
                        if exc.status_code == 429 else "Astro Fi đã chạm giới hạn cấp lượt gọi AI. "
                    )
                elif exc.reason == "credential_busy":
                    message += "Khóa Gemini đang bận và lượt này đã hết thời gian chờ khóa. "
                return {
                    "status": "unavailable",
                    "reason": "market_ai_rate_limited" if limited else "market_ai_unavailable",
                    "error_type": type(exc).__name__,
                    "answer": message + "Chưa có kết quả thị trường cho yêu cầu này; vui lòng thử lại sau.",
                    "source_update": refresh, "sql_trace": trace,
                }
            if isinstance(exc, MarketQueryResultLimit):
                return {"status": "source_limited", "reason": "market_result_display_limit",
                        "answer": "Kết quả SQL vượt giới hạn hiển thị của một lượt. "
                                  "Cần giới hạn số dòng hoặc chia khoảng dữ liệu; chưa trả một phần như kết quả đầy đủ.",
                        "source_update": refresh, "sql_trace": trace}
            return {
                "status": "review_required" if isinstance(exc, ValueError) else "unavailable",
                "reason": "market_sql_or_scope_failed",
                "error_type": type(exc).__name__,
                "answer": "Chưa xác minh được truy vấn và kết quả thị trường cho yêu cầu này.",
                "source_update": refresh,
                "sql_trace": trace,
            }

    async def _execute(
        self,
        task,
        user_id,
        as_of,
        snapshot_id,
        refresh,
        trace,
        prefer_scoped_sql=False,
        fallback_close=None,
        session_range=False,
        endpoint_contract=None,
        deadline=None,
        collector_lookup=None,
        ssi_window=None,
    ):
        from app.workers.market import _protocol
        if ssi_window:
            if (self.pinned_scope is not None or snapshot_id or as_of or session_range
                    or endpoint_contract or task.constraints.refresh or task.operation != "query"
                    or not getattr(self.settings, "ssi_parquet_enabled", False)):
                raise ValueError("Cannot override a pinned Market source")
            return await self._execute_question(
                task, user_id, None, None, refresh, trace, None, False, ssi_window=ssi_window,
            )

        if (self.pinned_scope is None and (_adjusted(self.settings) or getattr(self.settings, "ssi_parquet_enabled", False))
                and _protocol(self.settings) == "v3"
                and task.quote_kind not in {"minute_close", "matched_trade"}
                and _wants_raw(task)):
            return _no_raw()
        if task.operation == "query" or session_range:
            return await self._execute_question(
                task, user_id, as_of, snapshot_id, refresh, trace, fallback_close, session_range,
                endpoint_contract, deadline, collector_lookup,
            )
        if self.pinned_scope is not None:
            pin = self.pinned_scope
            if (
                (snapshot_id is not None and snapshot_id != pin.snapshot_id)
                or (as_of is not None and as_of != pin.as_of)
                or (
                    task.parameters.adjustment != "unspecified"
                    and task.parameters.adjustment != pin.adjustment_type
                )
            ):
                return {
                    "status": "source_limited",
                    "reason": "pinned_scope_context_mismatch",
                    "source_update": {"mode": "fixed_source_replay", "attempted": False},
                }
            refresh.update(mode="fixed_source_replay", attempted=False)
            scope = pin
        else:
            # Old snapshot hashes pin cutoff/revisions/builds but NOT universe.
            # Until a versioned universe pin exists, never resolve today's (or a
            # backdated replacement) universe under an old snapshot's name.
            full_snapshot = False
            if snapshot_id and snapshot_id.startswith((FULL_SNAPSHOT_SLUG + "-", RECONCILED_SNAPSHOT_SLUG + "-")):
                with Session(self.sync_engine) as db:
                    full_snapshot = db.get(MarketFullSnapshotRecord, snapshot_id) is not None
            if (
                snapshot_id is not None
                and not snapshot_id.startswith("market-sql-")
                and not full_snapshot
            ):
                return {
                    "status": "source_limited",
                    "reason": "snapshot_universe_pin_required",
                    "answer": "Bộ dữ liệu này chưa cố định universe cho Text-to-SQL.",
                    "source_update": {"mode": "historical", "attempted": False},
                }
            scoped_dated_close = (
                prefer_scoped_sql and task.operation == "quote" and task.quote_kind == "daily_close"
                and task.time_scope.kind == "date"
            )
            if as_of is not None or snapshot_id is not None or scoped_dated_close:
                refresh.update(mode="historical", attempted=False)
            else:
                refresh.update(await self._refresh(task, progress=refresh))
            collector_enabled = getattr(self.settings, "market_auto_enabled", False)
            if (
                snapshot_id is None
                and (collector_enabled or scoped_dated_close)
                and requested_metric(task)[0] in {"price_bars", "market_features"}
                and task.parameters.adjustment != ("unadjusted" if _adjusted(self.settings) else "adjusted")
            ):
                # Heartbeats can temporarily lose their pointer during backfill.
                # Publication records, rather than worker state, own history.
                with Session(self.sync_engine) as current:
                    candidate, tickers = _collector_history(current, as_of or self.now(), task if as_of is None else None, adjusted=_adjusted(self.settings))
                    if candidate is not None:
                        snapshot_id = candidate.snapshot_id
                if tickers:
                    refresh.update(mode="collector_reconciled_history", history_tickers=list(tickers))
                if candidate is None and collector_enabled:
                    return {
                        "status": "source_limited",
                        "reason": "collector_snapshot_not_published",
                        "answer": "Chưa có snapshot lịch sử đã công bố phù hợp với mốc yêu cầu.",
                        "source_update": refresh,
                    }
                if candidate is not None:
                    full_snapshot = True
            from app.workers.market import _protocol, _provider

            async with AsyncSession(self.async_engine) as db:
                scope = await db.run_sync(
                    lambda session: (
                        load_market_query_scope(session, snapshot_id, as_of=as_of)
                        if snapshot_id and not full_snapshot
                        else resolve_market_scope(
                            session,
                            providers=[_provider(_protocol(self.settings))],
                            as_of=as_of or self.now(),
                            **({"snapshot_id": snapshot_id} if full_snapshot else {}),
                            adjustment_type=(
                                task.parameters.adjustment
                                if task.parameters.adjustment != "unspecified"
                                else _daily_basis(_provider(_protocol(self.settings)), _adjusted(self.settings))
                            ),
                        )
                    )
                )
        # Daily bars/indicators get a durable universe+revision pin before SQL.
        # Live quotes/fundamentals without a history revision cannot be promised
        # as immutable price snapshots; retain their exact rows in the trace.
        dataset_id = snapshot_id
        if (
            requested_metric(task)[0] in {"price_bars", "market_features"}
            and scope.snapshot_id is None
        ):
            async with AsyncSession(self.async_engine) as db:
                dataset_id = await db.run_sync(
                    lambda session: publish_market_query_scope(session, scope)
                )
                await db.commit()
                scope = await db.run_sync(
                    lambda session: load_market_query_scope(session, dataset_id)
                )
        result = await execute_market_sql_task(
            task,
            engine=self.async_engine,
            scope=scope,
            gateway=self.gateway,
            user_id=user_id,
            calendar_anchor=self.now(),
            prefer_scoped_sql=prefer_scoped_sql,
            trace=trace,
        )
        return {
            "status": "complete" if result["status"] == "COMPLETE" else "source_limited",
            "market": result,
            "sql_trace": trace,
            "source_update": refresh,
            "dataset_snapshot_id": dataset_id or scope.snapshot_id or "ssi-live-observation",
        }

    async def _execute_question(
        self, task, user_id, as_of, snapshot_id, refresh, trace, fallback_close, session_range,
        endpoint_contract=None, deadline=None, collector_lookup=None, ssi_window=None,
    ):
        """Use a bounded SSI refresh or the public scope for generated SQL."""
        explicit_snapshot = snapshot_id is not None or self.pinned_scope is not None
        refresh_requested = (
            not explicit_snapshot and as_of is None
            and task.constraints.refresh and task.constraints.source_mode in {"auto", "live"}
            and task.entities and len(task.metrics) == 1
        )
        targeted_history = bool(
            refresh_requested
            and not getattr(self.settings, "market_auto_enabled", False)
            and task.parameters.top_n is None and endpoint_contract is None
            and requested_metric(task)[0] in {"price_bars", "market_features"}
        )
        if refresh_requested:
            refresh.update(await self._refresh(task, progress=refresh))
        boundary = as_of or self.now()
        tickers = ()
        if targeted_history:
            if refresh["mode"] != "updated" or not all(refresh.get(key) for key in (
                "attempted", "coverage_complete", "provider", "revision_id", "dataset_snapshot_id",
            )):
                return {
                    "status": "unavailable" if refresh.get("attempted") else "source_limited",
                    "reason": "market_live_history_unavailable",
                    "answer": "Chưa xác minh được dữ liệu lịch sử từ SSI trong lượt cập nhật này.",
                    "source_update": refresh,
                }
            tickers = tuple(sorted({entity.ticker for entity in task.entities if entity.ticker}))
            with Session(self.sync_engine) as db:
                scope = _fresh_history_scope(db, refresh, boundary, tickers)
            if scope is None:
                return {
                    "status": "source_limited",
                    "reason": "market_live_history_scope_unavailable",
                    "answer": "Lịch sử SSI vừa nhận chưa đủ phạm vi các mã được yêu cầu.",
                    "source_update": refresh,
                }
        elif self.pinned_scope is not None:
            scope = self.pinned_scope
            if snapshot_id not in {None, scope.snapshot_id} or (as_of and as_of != scope.as_of):
                raise ValueError("Pinned Market source context mismatch")
        else:
            with Session(self.sync_engine) as db:
                if snapshot_id is None:
                    lookup = collector_lookup if (
                        as_of is None and not refresh_requested and not session_range and endpoint_contract is None
                        and task.parameters.adjustment != ("unadjusted" if _adjusted(self.settings) else "adjusted")
                        and task.constraints.source_mode in {"auto", "live"}
                    ) else None
                    candidate, tickers = _collector_history(db, boundary, lookup, adjusted=_adjusted(self.settings))
                    if candidate is not None:
                        snapshot_id = candidate.snapshot_id
                    if tickers:
                        refresh.update(mode="collector_reconciled_history", history_tickers=list(tickers))
                if snapshot_id is None:
                    if refresh["mode"] == "not_started":
                        refresh.update(mode="collector_waiting", attempted=False)
                    return {"status": "source_limited", "reason": "collector_snapshot_not_published",
                            "answer": "Chưa có bộ dữ liệu Market đã công bố để truy vấn.",
                            "source_update": refresh}
                if snapshot_id.startswith("market-sql-"):
                    scope = load_market_query_scope(db, snapshot_id, as_of=as_of)
                elif db.get(MarketFullSnapshotRecord, snapshot_id) is not None:
                    scope = resolve_market_scope(db, providers=["ssi-fcdata-v3"], as_of=boundary,
                                                  snapshot_id=snapshot_id,
                                                  adjustment_type=_daily_basis("ssi-fcdata-v3", _adjusted(self.settings)))
                else:
                    return {
                        "status": "source_limited", "reason": "snapshot_universe_pin_required",
                        "answer": "Bộ dữ liệu này chưa cố định universe cho Text-to-SQL.",
                        "source_update": {"mode": "historical", "attempted": False},
                    }
        basis = getattr(scope, "adjustment_type", None) if _adjusted(self.settings) else None
        if ssi_window:
            basis = ssi_window.basis
            tickers = (ssi_window.ticker,)
        elif basis == "adjusted" and _wants_raw(task):
            return _no_raw()
        if not ssi_window and basis and task.parameters.adjustment == "adjusted" and basis != "adjusted":
            return {"status": "source_limited", "reason": "adjusted_price_unavailable",
                    "answer": "Nguồn đang chọn chưa có giá đã điều chỉnh."}
        with Session(self.sync_engine) as db:
            schema = db.scalar(text("SELECT current_schema()"))
        projection_limits = {"tickers": tickers} if tickers else {}
        reconciled_day = (
            collector_lookup.time_scope.date
            if refresh["mode"] == "collector_reconciled_history" and collector_lookup else None
        )
        if reconciled_day:
            projection_limits.update(
                start=datetime.combine(reconciled_day, wall_time.min, VN),
                end=datetime.combine(reconciled_day, wall_time.max, VN),
            )
        projections = build_market_projection_sql(scope, schema=schema, **projection_limits)
        catalog = {**build_data_catalog(), "daily_price_basis": basis}
        dataset = scope.snapshot_id or "market-observation"
        if ssi_window:
            from app.contexts.query.infrastructure.ssi_price_window import bind_prices, load_prices

            prices = await asyncio.to_thread(load_prices, self.settings, self.sync_engine, ssi_window, boundary)
            if not prices:
                return {"status": "source_limited", "reason": "ssi_parquet_missing_session",
                        "answer": "Kho SSI chưa có giá cho khoảng thời gian được hỏi."}
            projections, catalog = bind_prices(ssi_window, prices, projections, catalog)
            dataset = "ssi-parquet-" + prices[0]["sha256"]
            refresh.update(mode="stored", attempted=False)
        if not explicit_snapshot and not tickers:
            # Historical bars retain the publication pin. Live observation tables
            # use the request cutoff, and are explicitly reported separately.
            observation_scope = replace(scope, as_of=boundary, snapshot_id=None)
            observations = build_market_projection_sql(observation_scope, schema=schema, latest_observations=True)
            for name in ("quote_events", "market_fundamentals", "market_data_revisions"):
                projections[name] = observations[name]
        if refresh["mode"] == "not_started":
            refresh.update(mode="fixed_source_replay" if explicit_snapshot else "collector_cache", attempted=False)
        calendar_anchor = scope.as_of if explicit_snapshot else boundary
        exact_task = {"session_range": task} if session_range else {}
        if not tickers and not session_range:
            # Preserve the publication pin and all prior bars for indicator validation.
            def scoped_history(symbols):
                return build_market_projection_sql(scope, schema=schema, tickers=symbols)

            exact_task["history_projection"] = scoped_history
        if endpoint_contract is not None:
            exact_task.update(endpoint_contract=endpoint_contract, deadline=deadline)
        try:
            result = await execute_market_query(question=task.interpreted_question,
                engine=self.async_engine, projections=projections, catalog=catalog,
                calendar_anchor=calendar_anchor, gateway=self.gateway, user_id=user_id, trace=trace,
                **exact_task)
        except (GeminiUnavailable, GeminiRateLimitError):
            if fallback_close is None:
                raise
            model_attempt = {field: trace[field] for field in (
                "phase", "provider_reason", "provider_status_codes", "error_type",
            ) if field in trace}
            trace.clear()
            trace.update(fallback_reason="model_close_unavailable", model_attempt=model_attempt)
            result = await execute_market_sql_task(
                fallback_close, engine=self.async_engine, scope=scope, gateway=self.gateway,
                user_id=user_id, calendar_anchor=calendar_anchor, prefer_scoped_sql=True, trace=trace,
            )
            return {
                "status": "complete" if result["status"] == "COMPLETE" else "source_limited",
                "market": result, "claims": [], "sql_trace": trace, "source_update": refresh,
                "dataset_snapshot_id": scope.snapshot_id or "ssi-market-observation",
            }
        result["source_context"] = {"history_snapshot_id": scope.snapshot_id,
            "history_as_of": scope.as_of.isoformat(), "observation_as_of":
                (scope.as_of if explicit_snapshot else boundary).isoformat(),
            "observations_immutable": explicit_snapshot or bool(tickers)}
        if basis:
            result["source_context"]["daily_price_basis"] = basis
        if ssi_window:
            result["source_context"].update(history_snapshot_id=dataset, history_as_of=boundary.isoformat(),
                                            tickers=list(tickers), universe_snapshot_id=scope.snapshot_id)
        if targeted_history:
            result["source_context"].update(
                history_revision_id=refresh["revision_id"], provider=refresh["provider"],
                tickers=list(tickers),
            )
        if refresh["mode"] == "collector_reconciled_history":
            result["source_context"].update(tickers=list(tickers))
            if reconciled_day:
                result["source_context"].update(trading_date=reconciled_day.isoformat())
        complete = bool(result["rows"]) and (
            not session_range or result["rows"][0]["used_sessions"] == task.time_scope.count
        )
        return {"status": "complete" if complete else "source_limited",
                "market_query": result, "claims": [],
                "sql_trace": trace, "source_update": refresh,
                "dataset_snapshot_id": dataset}
