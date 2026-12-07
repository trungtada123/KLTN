"""Refresh/orchestration controls with simulated SSI/SQL boundaries, not live quality tests."""

import asyncio
import time
from datetime import UTC, datetime, timedelta
from threading import Event
from types import SimpleNamespace

import pytest
from app.contexts.query.application.query_plan import QueryTask
from app.contexts.query.infrastructure import market_task_service as module
from app.contexts.query.infrastructure.market_task_service import (
    MarketRefreshCoordinator,
    MarketTaskService,
)
from app.core.gemini_pool_budget import _deadline
from app.workers import market as worker

NOW = datetime(2026, 7, 3, 16, tzinfo=UTC)


def task(tickers=("AAA",), **changes):
    return QueryTask.model_validate({
        "task_id": "m", "service": "market", "operation": "quote",
        "interpreted_question": "Retrieve the confirmed Market request.",
        "entities": [{"mention": ticker, "ticker": ticker, "entity_id": ticker}
                     for ticker in tickers],
        "metrics": ["price_bars.close"], "time_scope": {"kind": "latest_available"},
        **changes,
    })


class Engine:
    disposed = False

    async def dispose(self):
        self.disposed = True


class Session:
    def __init__(self, *_args, **_kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        pass

    def scalar(self, _statement):
        return "public"


class AsyncSession:
    def __init__(self, *_args):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        pass

    async def run_sync(self, callback):
        return callback(object())

    async def commit(self):
        pass


@pytest.fixture
def harness(monkeypatch):
    state = SimpleNamespace(fetches=[], writes=[], quotes=[], providers=[], sql=[],
                            fetch_failures={}, persist_partial=False, quote_failures={},
                            fetch_error=None, quote_error=None, fetch_wait=None,
                            sql_wait=None, clients=0)
    state.persist_gate, state.persist_entered, state.persist_done = None, Event(), Event()
    monkeypatch.setattr(module, "create_async_engine", lambda *_args, **_kwargs: Engine())
    monkeypatch.setattr(module, "Session", Session)
    monkeypatch.setattr(module, "AsyncSession", AsyncSession)

    async def fetch(_client, tickers, *, history_days, available_at):
        state.fetches.append((tickers, history_days, available_at))
        if state.fetch_wait:
            await state.fetch_wait.wait()
        if state.fetch_error:
            raise state.fetch_error
        return {ticker: [object()] for ticker in tickers if ticker not in state.fetch_failures}, (
            dict(state.fetch_failures)
        )

    def persist(_db, **kwargs):
        state.persist_entered.set()
        if state.persist_gate:
            state.persist_gate.wait(1)
        state.writes.append(kwargs)
        successes = sorted(kwargs["histories"])
        state.persist_done.set()
        return {"revision_id": "mdr-test", "feature_build_id": "mfb-test",
                "dataset_snapshot_id": "market-ssi-v3-test", "coverage_complete": not state.persist_partial,
                "failed_tickers": kwargs["failed_tickers"], "successful_tickers": successes}

    async def quotes(_engine, _client, tickers, *, provider):
        state.quotes.append((tickers, provider))
        if state.quote_error:
            raise state.quote_error
        return {"quote_tickers": [ticker for ticker in tickers
                                  if ticker not in state.quote_failures],
                "quote_failures": dict(state.quote_failures)}

    def resolve(_session, **kwargs):
        state.providers.append(kwargs)
        return SimpleNamespace(as_of=kwargs["as_of"], snapshot_id=None)

    async def execute(requested, **kwargs):
        state.sql.append((requested, kwargs))
        if state.sql_wait:
            await state.sql_wait.wait()
        return {"status": "COMPLETE", "entities": {}}

    async def client():
        state.clients += 1
        return object()

    monkeypatch.setattr(worker, "_fetch_histories", fetch)
    monkeypatch.setattr(worker, "_persist_history", persist)
    monkeypatch.setattr(worker, "_sync_initial_quotes", quotes)
    monkeypatch.setattr(module, "resolve_market_scope", resolve)
    monkeypatch.setattr(module, "execute_market_sql_task", execute)
    monkeypatch.setattr(module, "publish_market_query_scope", lambda _db, _scope: "market-sql-test")
    monkeypatch.setattr(module, "load_market_query_scope", lambda _db, identity, as_of=None:
                        SimpleNamespace(snapshot_id=identity, as_of=as_of or NOW))

    def build(**kwargs):
        settings = kwargs.pop("settings", SimpleNamespace(
            database_url="postgresql+psycopg://test-source/test", ssi_live_enabled=True,
            ssi_fcdata_protocol="v3", gemini_pool_turn_timeout_seconds=40,
        ))
        return MarketTaskService(settings=settings, sync_engine=object(), gateway=object(),
                                 client_provider=client, now=lambda: NOW, **kwargs)

    state.build = build
    return state


@pytest.mark.asyncio
async def test_explicit_live_history_uses_only_refreshed_revision_and_requested_tickers(harness, monkeypatch):
    observed = {}
    scoped = module.MarketDataScope(
        NOW, ("ssi-fcdata-v3",), ("mdr-test",), ("mfb-test",), "catalog-scope", "market-ssi-v3-test",
    )

    def bind(_db, refresh, boundary, tickers):
        assert refresh["provider"] == "ssi-fcdata-v3" and refresh["mode"] == "updated"
        assert refresh["revision_id"] == "mdr-test" and boundary == NOW
        assert tickers == ("AAA", "BBB")
        return scoped

    def projections(scope, *, schema, tickers):
        assert scope is scoped and schema == "public" and tickers == ("AAA", "BBB")
        assert not scope.include_unrevisioned_observations
        return {"price_bars": "CURRENT_SSI_REVISION"}

    async def query(**kwargs):
        observed.update(kwargs)
        return {"rows": [], "row_count": 0}

    monkeypatch.setattr(module, "_fresh_history_scope", bind)
    monkeypatch.setattr(module, "build_market_projection_sql", projections)
    monkeypatch.setattr(module, "execute_market_query", query)
    request = task(("BBB", "AAA"), constraints={"source_mode": "live", "refresh": True})
    result = await harness.build().execute(request.model_copy(update={"operation": "query"}), user_id="tester")

    assert result["status"] == "source_limited", result
    assert observed["projections"] == {"price_bars": "CURRENT_SSI_REVISION"}
    assert result["market_query"]["source_context"]["history_revision_id"] == "mdr-test"
    assert result["market_query"]["source_context"]["tickers"] == ["AAA", "BBB"]
    assert harness.fetches[0][0] == ("AAA", "BBB")


@pytest.mark.asyncio
async def test_failed_explicit_live_history_cannot_read_published_old_scope(harness, monkeypatch):
    harness.fetch_error = RuntimeError("provider_failed")

    def old_scope(*_args, **_kwargs):
        raise AssertionError("Explicit SSI refresh failure must not read only the stored scope")

    monkeypatch.setattr(module, "_fresh_history_scope", old_scope)
    monkeypatch.setattr(module, "load_market_query_scope", old_scope)
    request = task(constraints={"source_mode": "live", "refresh": True})
    result = await harness.build().execute(request.model_copy(update={"operation": "query"}), user_id="tester")

    assert result["status"] == "unavailable" and result["reason"] == "market_live_history_unavailable"
    assert result["source_update"]["mode"] == "refresh_failed" and result["source_update"]["attempted"] is True
    assert not harness.sql


@pytest.mark.asyncio
async def test_question_led_dispatch_replays_existing_durable_market_scope(harness, monkeypatch):
    requested_at = NOW - timedelta(days=40)
    snapshot_id = "market-sql-existing-scope"
    scope = SimpleNamespace(snapshot_id=snapshot_id, as_of=requested_at)
    captured = {}

    def load(_session, identity, *, as_of):
        assert identity == snapshot_id and as_of is None
        return scope

    def projections(source, *, schema):
        assert source is scope and schema == "public"
        return {"price_bars": object()}

    async def query(**kwargs):
        captured.update(kwargs)
        return {"rows": [], "row_count": 0}

    monkeypatch.setattr(module, "load_market_query_scope", load)
    monkeypatch.setattr(module, "build_market_projection_sql", projections)
    monkeypatch.setattr(module, "execute_market_query", query)
    result = await harness.build().execute(
        task(operation="query"), user_id="tester", snapshot_id=snapshot_id,
    )

    assert result["status"] == "source_limited" and result["dataset_snapshot_id"] == snapshot_id
    assert result["market_query"]["source_context"] == {
        "history_snapshot_id": snapshot_id, "history_as_of": requested_at.isoformat(),
        "observation_as_of": requested_at.isoformat(), "observations_immutable": True,
    }
    assert captured["calendar_anchor"] == requested_at
    assert not harness.fetches


@pytest.mark.parametrize("phase", ["generating_sql", "reviewing_sql"])
@pytest.mark.parametrize("has_data", [True, False])
async def test_explicit_close_provider_recovery_keeps_pinned_scope_and_model_audit(
    harness, monkeypatch, phase, has_data
):
    boundary = NOW - timedelta(days=30)
    scope = SimpleNamespace(snapshot_id="market-full-v3-pinned", as_of=boundary)
    requested = task(
        operation="query", quote_kind="daily_close",
        time_scope={"kind": "date", "date": "2026-06-02"},
    )
    confirmed = requested.model_copy(update={"operation": "quote"})
    calls = []

    def projections(source, *, schema):
        assert source is scope and schema == "public"
        return {"price_bars": "PINNED_HISTORY_PROJECTION"}

    async def unavailable(**kwargs):
        assert kwargs["calendar_anchor"] == boundary
        assert kwargs["projections"]["price_bars"] == "PINNED_HISTORY_PROJECTION"
        kwargs["trace"].update(
            status="FAILED", phase=phase, provider_reason="provider_unavailable",
            provider_status_codes=[503], error_type="GeminiUnavailable",
            raw_sql="UNACCEPTED_MODEL_SQL", sql_origin="model",
        )
        raise module.GeminiUnavailable(
            "PRIVATE_PROVIDER_BODY_SENTINEL", provider_status_codes=(503,),
        )

    async def scoped_close(selected, **kwargs):
        calls.append((selected, kwargs))
        assert selected is confirmed
        assert kwargs["scope"] is scope
        assert kwargs["calendar_anchor"] == boundary
        assert kwargs["prefer_scoped_sql"] is True
        assert kwargs["user_id"] == "owner"
        kwargs["trace"].update(
            status="COMPLETED" if has_data else "COMPLETED_COVERAGE_ONLY",
            sql_generation=("NOT_REQUIRED_TYPED_DAILY_CLOSE" if has_data
                            else "NOT_REQUIRED_VERIFIED_SOURCE_LIMIT"),
            source_sql="SCOPED_CLOSE_SELECT",
        )
        return {
            "status": "COMPLETE" if has_data else "SOURCE_LIMITED",
            "entities": {"AAA": {
                "status": "ANSWERABLE" if has_data else "NO_DATA",
                "value": "100" if has_data else None,
                "inputs": [{"date": "2026-06-02", "value": "100"}] if has_data else [],
            }},
        }

    monkeypatch.setattr(module, "build_market_projection_sql", projections)
    monkeypatch.setattr(module, "execute_market_query", unavailable)
    monkeypatch.setattr(module, "execute_market_sql_task", scoped_close)
    service = harness.build(pinned_scope=scope)
    try:
        result = await service.execute(
            requested, user_id="owner", snapshot_id=scope.snapshot_id,
            fallback_close=confirmed,
        )
    finally:
        await service.close()

    assert len(calls) == 1
    assert result["status"] == ("complete" if has_data else "source_limited")
    assert result["dataset_snapshot_id"] == scope.snapshot_id
    assert result["source_update"] == {"mode": "fixed_source_replay", "attempted": False}
    assert result["claims"] == [] and "market_query" not in result
    assert result["market"]["entities"]["AAA"]["value"] == ("100" if has_data else None)
    assert result["sql_trace"]["model_attempt"] == {
        "phase": phase, "provider_reason": "provider_unavailable",
        "provider_status_codes": [503], "error_type": "GeminiUnavailable",
    }
    assert result["sql_trace"]["fallback_reason"] == "model_close_unavailable"
    assert "raw_sql" not in result["sql_trace"] and "sql_origin" not in result["sql_trace"]
    assert "PRIVATE_PROVIDER_BODY_SENTINEL" not in str(result)
    assert not harness.fetches and not harness.writes and harness.clients == 0


async def test_question_led_provider_failure_without_explicit_close_has_no_scoped_recovery(
    harness, monkeypatch
):
    scope = SimpleNamespace(snapshot_id="market-full-v3-pinned", as_of=NOW)

    async def unavailable(**kwargs):
        kwargs["trace"].update(phase="generating_sql", provider_status_codes=[503])
        raise module.GeminiUnavailable("PRIVATE_PROVIDER_BODY_SENTINEL")

    async def forbidden_recovery(*args, **kwargs):
        raise AssertionError("An unconfirmed query cannot recover as a daily closing price")

    monkeypatch.setattr(module, "build_market_projection_sql", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(module, "execute_market_query", unavailable)
    monkeypatch.setattr(module, "execute_market_sql_task", forbidden_recovery)
    service = harness.build(pinned_scope=scope)
    try:
        result = await service.execute(task(operation="query"), user_id="owner")
    finally:
        await service.close()

    assert result["status"] == "unavailable" and result["reason"] == "market_ai_unavailable"
    assert result["sql_trace"]["provider_status_codes"] == [503]
    assert "fallback_reason" not in result["sql_trace"]
    assert "market" not in result and "market_query" not in result
    assert "PRIVATE_PROVIDER_BODY_SENTINEL" not in str(result)
    assert not harness.fetches and not harness.writes and harness.clients == 0


@pytest.mark.asyncio
async def test_completed_refresh_reuse_keeps_actual_receipt_and_force_refresh_bypasses(harness):
    service = harness.build()
    first = await service._refresh(task())
    reused = await service._refresh(task())
    assert first["mode"] == "updated" and first["coverage_complete"]
    assert reused["mode"] == "recent_refresh_reused" and reused["attempted"] is False
    assert reused["revision_id"] == first["revision_id"]
    assert reused["received_at"] == first["received_at"]
    await service._refresh(task(constraints={"refresh": True}))
    assert len(harness.fetches) == 2
    assert not service.refresh_coordinator.slots


async def test_autonomous_mode_reads_shared_cache_without_per_question_upstream(
    harness, monkeypatch
):
    service=harness.build()
    service.settings.market_auto_enabled=True
    runtime=SimpleNamespace(data={'phase':'ready'},heartbeat_at=NOW)
    monkeypatch.setattr(Session,'get',lambda self,*args:runtime,raising=False)
    response=await service._refresh(task())
    assert response['mode']=='collector_cache' and response['attempted'] is False
    assert harness.clients==0 and harness.fetches==[]


async def test_autonomous_cold_start_does_not_launch_ad_hoc_ingestion(harness,monkeypatch):
    service=harness.build()
    service.settings.market_auto_enabled=True
    monkeypatch.setattr(Session,'get',lambda self,*args:None,raising=False)
    response=await service._refresh(task())
    assert response['mode']=='collector_waiting'
    assert harness.clients==0 and harness.fetches==[]


@pytest.mark.asyncio
async def test_deeper_later_history_and_indicator_window_cannot_reuse_shorter_fetch(harness):
    service = harness.build()
    await service._refresh(task())
    deeper = task(operation="history", time_scope={"kind": "rolling", "count": 500,
                                                   "unit": "trading_sessions"})
    await service._refresh(deeper)
    indicator = task(operation="indicator", metrics=["sma"], parameters={"period": 700})
    await service._refresh(indicator)
    assert [item[1] for item in harness.fetches] == [400, 1030, 1430]


@pytest.mark.asyncio
async def test_quote_source_kind_cannot_be_suppressed_by_recent_daily_history(harness):
    service = harness.build()
    await service._refresh(task())
    quote = task(metrics=["quote_events.price"], quote_kind="latest_available")
    receipt = await service._refresh(quote)
    assert len(harness.fetches) == 2 and len(harness.quotes) == 1
    assert receipt["source_kind"] == "daily_summary_snapshot"
    assert receipt["mode"] == "updated"


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["history", "persistence", "quote"])
async def test_partial_fetch_is_not_cached_as_complete(harness, failure):
    service = harness.build()
    requested = task(("AAA", "BBB"))
    if failure == "history":
        harness.fetch_failures = {"BBB": "source unavailable"}
    elif failure == "persistence":
        harness.persist_partial = True
    else:
        requested = task(("AAA", "BBB"), metrics=["quote_events.price"])
        harness.quote_failures = {"BBB": "summary unavailable"}
    first = await service._refresh(requested)
    second = await service._refresh(requested)
    assert first["mode"] == second["mode"] == "refresh_failed"
    assert first["coverage_complete"] is False
    assert len(harness.fetches) == 2
    assert not service.refresh_coordinator.completed


@pytest.mark.asyncio
async def test_failed_forced_refresh_invalidates_old_success_receipt(harness):
    service = harness.build()
    await service._refresh(task())
    harness.fetch_error = OSError("private provider diagnostic")
    result = await service._refresh(task(constraints={"refresh": True}))
    assert result["mode"] == "refresh_failed"
    assert not service.refresh_coordinator.completed
    assert "private provider diagnostic" not in str(result)
    harness.fetch_error = None
    assert (await service._refresh(task()))["mode"] == "updated"


@pytest.mark.asyncio
async def test_quote_failure_preserves_completed_history_revision_without_caching(harness):
    service = harness.build()
    harness.quote_error = OSError("summary unavailable")
    result = await service._refresh(task(metrics=["quote_events.price"]))
    assert result["mode"] == "refresh_failed"
    assert result["revision_id"] == "mdr-test"
    assert result["received_at"] == NOW.isoformat()
    assert result["coverage_complete"] is False
    assert not service.refresh_coordinator.completed


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol,provider", [("v3", "ssi-fcdata-v3"), ("v2", "ssi-fcdata-v2")])
async def test_scope_and_worker_persistence_use_configured_protocol(harness, protocol, provider):
    service = harness.build()
    service.settings.ssi_fcdata_protocol = protocol
    result = await service.execute(task(), user_id="owner")
    assert result["status"] == "complete"
    assert harness.writes[0]["provider"] == provider
    assert harness.writes[0]["protocol"] == protocol
    assert harness.providers[0]["providers"] == [provider]


@pytest.mark.asyncio
async def test_explicit_adjusted_basis_is_scoped_without_claiming_unadjusted_refresh(harness):
    service = harness.build()
    result = await service.execute(task(parameters={"adjustment": "adjusted"}), user_id="owner")
    assert harness.providers[0]["adjustment_type"] == "adjusted"
    assert result["source_update"]["reason"] == "adjusted_source_refresh_not_supported"
    assert not harness.fetches


@pytest.mark.asyncio
async def test_historical_knowledge_boundary_never_fetches_current_source(harness):
    service = harness.build()
    old = NOW - timedelta(days=20)
    result = await service.execute(task(), user_id="owner", as_of=old)
    assert result["source_update"] == {"mode": "historical", "attempted": False}
    assert harness.providers[0]["as_of"] == old
    assert harness.clients == 0 and not harness.fetches


@pytest.mark.asyncio
async def test_old_snapshot_without_universe_pin_is_not_resolved_or_refreshed(harness):
    service = harness.build()
    result = await service.execute(task(), user_id="owner", snapshot_id="old-snapshot")
    assert result["reason"] == "snapshot_universe_pin_required"
    assert not harness.fetches and not harness.providers and not harness.sql


@pytest.mark.asyncio
async def test_pinned_replay_is_labelled_and_cannot_ignore_conflicting_request_scope(harness):
    pin = SimpleNamespace(as_of=NOW, snapshot_id="fixed-snapshot")
    service = harness.build(pinned_scope=pin)
    result = await service.execute(task(), user_id="owner")
    assert result["source_update"]["mode"] == "fixed_source_replay"
    assert harness.sql[0][1]["scope"] is pin
    conflict = await service.execute(task(), user_id="owner", snapshot_id="different-snapshot")
    assert conflict["reason"] == "pinned_scope_context_mismatch"
    assert len(harness.sql) == 1 and not harness.fetches


@pytest.mark.asyncio
async def test_two_request_services_can_share_coordinator_and_close_only_their_engine(harness):
    coordinator = MarketRefreshCoordinator()
    services = [harness.build(refresh_coordinator=coordinator) for _ in range(2)]
    await asyncio.gather(*(service._refresh(task()) for service in services))
    assert len(harness.fetches) == 1
    await services[0].close()
    assert services[0].async_engine.disposed
    assert coordinator.completed and not coordinator.slots


def test_cache_lru_and_expiration_are_bounded_and_receipts_cannot_be_mutated():
    clock = [1.0]
    coordinator = MarketRefreshCoordinator(max_entries=2, ttl_seconds=3, clock=lambda: clock[0])
    for key in [("a",), ("b",), ("c",)]:
        coordinator.remember(key, {"coverage_complete": True, "nested": {"revision": "source"}})
    assert list(coordinator.completed) == [("b",), ("c",)]
    coordinator.recent(("b",))["nested"]["revision"] = "tampered"
    assert coordinator.recent(("b",))["nested"]["revision"] == "source"
    clock[0] = 4
    assert coordinator.recent(("b",)) is None and not coordinator.completed


@pytest.mark.asyncio
async def test_active_lock_map_is_bounded_and_released_on_cancellation():
    coordinator = MarketRefreshCoordinator(max_entries=1)
    async with coordinator.hold(("a",)):
        with pytest.raises(RuntimeError, match="capacity"):
            async with coordinator.hold(("b",)):
                pytest.fail("resource limit must reject another distinct key")
        waiter = asyncio.create_task(coordinator.hold(("a",)).__aenter__())
        await asyncio.sleep(0)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
    assert coordinator.slots == {}


@pytest.mark.asyncio
async def test_external_cancellation_propagates_without_cache_success(harness):
    service = harness.build()
    harness.fetch_wait = asyncio.Event()
    pending = asyncio.create_task(service.execute(task(), user_id="owner"))
    while not harness.fetches:
        await asyncio.sleep(0)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert not harness.writes
    assert not service.refresh_coordinator.completed and not service.refresh_coordinator.slots


@pytest.mark.asyncio
async def test_cancelled_persistence_may_finish_but_never_caches_or_launches_sql(harness):
    service = harness.build()
    harness.persist_gate = Event()
    pending = asyncio.create_task(service.execute(task(), user_id="owner"))
    async with asyncio.timeout(1):
        while not harness.persist_entered.is_set():
            await asyncio.sleep(.001)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    harness.persist_gate.set()
    assert await asyncio.to_thread(harness.persist_done.wait, 1)
    assert not service.refresh_coordinator.completed
    assert not harness.sql


@pytest.mark.asyncio
async def test_remaining_turn_budget_covers_refresh_and_no_late_sql(harness):
    service = harness.build()
    harness.fetch_wait = asyncio.Event()
    token = _deadline.set(time.monotonic() + .03)
    try:
        result = await service.execute(task(), user_id="owner")
    finally:
        _deadline.reset(token)
    assert result["status"] == "unavailable"
    assert result["source_update"]["mode"] == "refresh_failed"
    assert result["source_update"]["attempted"] is True
    assert not harness.sql and not service.refresh_coordinator.completed


@pytest.mark.asyncio
async def test_explicit_deadline_also_bounds_sql_phase(harness):
    service = harness.build(pinned_scope=SimpleNamespace(as_of=NOW, snapshot_id=None))
    harness.sql_wait = asyncio.Event()
    result = await service.execute(task(), user_id="owner", deadline=time.monotonic() + .03)
    assert result["status"] == "unavailable"
    assert result["source_update"]["mode"] == "fixed_source_replay"
    assert result["sql_trace"]["status"] == "TIMED_OUT"


@pytest.mark.asyncio
@pytest.mark.parametrize("error,status", [
    (ValueError("wrong measure"), "review_required"),
    (OSError("credential-bearing database diagnostic"), "unavailable"),
])
async def test_sql_failure_retains_generated_trace_and_source_receipt(
    harness, monkeypatch, error, status
):
    async def fail(_task, **kwargs):
        kwargs["trace"].update(raw_sql="SELECT forbidden_candidate", rows=[{"value": "input"}])
        raise error

    monkeypatch.setattr(module, "execute_market_sql_task", fail)
    result = await harness.build().execute(task(), user_id="owner")
    assert result["status"] == status
    assert result["source_update"]["mode"] == "updated"
    assert result["sql_trace"]["raw_sql"] == "SELECT forbidden_candidate"
    assert result["sql_trace"]["rows"] == [{"value": "input"}]
    assert "credential-bearing" not in str(result)


@pytest.mark.asyncio
async def test_scope_failure_also_keeps_failed_refresh_receipt(harness, monkeypatch):
    harness.fetch_error = OSError("SSI unavailable")

    def fail(*_args, **_kwargs):
        raise LookupError("No published scope")

    monkeypatch.setattr(module, "resolve_market_scope", fail)
    result = await harness.build().execute(task(), user_id="owner")
    assert result["status"] == "unavailable"
    assert result["source_update"]["mode"] == "refresh_failed"
    assert result["sql_trace"]["error_type"] == "LookupError"


@pytest.mark.asyncio
@pytest.mark.parametrize("requested", [
    task(operation="fundamental", metrics=["market_fundamentals.pe"]),
    task(metrics=["quote_events.price"], quote_kind="matched_trade"),
    task(time_scope={"kind": "date", "date": "2000-01-01"}),
])
async def test_unsupported_refresh_never_claims_live_or_spends_provider_calls(harness, requested):
    receipt = await harness.build()._refresh(requested)
    assert receipt["mode"] == "stored" and receipt["attempted"] is False
    assert not harness.fetches and harness.clients == 0


@pytest.mark.parametrize("metric,pinned", [("price_bars.close", True),
                                         ("market_features.rsi14", True),
                                         ("quote_events.price", False)])
async def test_autonomous_history_reuses_published_snapshot_but_live_quotes_do_not(
    harness, monkeypatch, metric, pinned
):
    service = harness.build()
    service.settings.market_auto_enabled = True
    sid = "market-full-v3-current"
    runtime = SimpleNamespace(data={"phase": "ready", "snapshot_id": sid}, heartbeat_at=NOW)
    monkeypatch.setattr(Session, "get", lambda self, model, identity:
                        runtime if model is module.MarketRuntimeRecord else object(), raising=False)

    monkeypatch.setattr(module, "_latest_collector_snapshot", lambda *args: SimpleNamespace(snapshot_id=sid, manifest={}))

    def resolve(_db, **kwargs):
        harness.providers.append(kwargs)
        return SimpleNamespace(snapshot_id=kwargs.get("snapshot_id"), as_of=NOW)

    monkeypatch.setattr(module, "resolve_market_scope", resolve)
    response = await service.execute(task(metrics=[metric]), user_id="owner")
    assert response["status"] == "complete"
    assert harness.providers[-1].get("snapshot_id") == (sid if pinned else None)
    assert response["dataset_snapshot_id"] == (sid if pinned else "ssi-live-observation")
    assert not harness.fetches and not harness.writes


async def test_fundamentals_do_not_copy_unrelated_historical_price_revisions(harness, monkeypatch):
    def forbidden_snapshot(*args, **kwargs):
        raise ValueError("unrelated price revision hash exceeded row budget")

    monkeypatch.setattr(module, "publish_market_query_scope", forbidden_snapshot)
    result = await harness.build().execute(
        task(operation="fundamental", metrics=["market_fundamentals.pe"]), user_id="owner",
    )
    assert result["status"] == "complete"
    assert result["dataset_snapshot_id"] == "ssi-live-observation"
    assert result["source_update"]["reason"] == "fundamental_refresh_not_supported"


async def test_question_result_limit_is_reported_as_a_limit_without_fabricated_rows(harness, monkeypatch):
    service = harness.build()

    async def oversized(*args, **kwargs):
        raise module.MarketQueryResultLimit("result too large")

    monkeypatch.setattr(service, "_execute_question", oversized)
    result = await service.execute(task(operation="query"), user_id="owner")
    assert result["status"] == "source_limited"
    assert result["reason"] == "market_result_display_limit"
    assert "market_query" not in result and not result.get("claims")


@pytest.mark.parametrize("exception,reason", [
    (module.GeminiUnavailable, "market_ai_unavailable"),
    (module.GeminiRateLimitError, "market_ai_rate_limited"),
])
async def test_model_failure_is_distinguished_from_missing_market_source(harness, monkeypatch, exception, reason):
    service = harness.build()

    async def unavailable(*args, **kwargs):
        raise exception("PRIVATE_PROVIDER_BODY_SENTINEL")

    monkeypatch.setattr(service, "_execute_question", unavailable)
    result = await service.execute(task(operation="query"), user_id="owner")
    assert result["status"] == "unavailable"
    assert result["reason"] == reason
    assert "Dịch vụ AI" in result["answer"]
    assert "PRIVATE_PROVIDER_BODY_SENTINEL" not in str(result)
    assert "market_query" not in result and not result.get("claims")


@pytest.mark.parametrize("published", ["market-full-v3-previous", None])
async def test_backfilling_uses_last_published_history_or_reports_waiting_not_row_budget(
    harness, monkeypatch, published
):
    service = harness.build()
    service.settings.market_auto_enabled = True
    runtime = SimpleNamespace(data={"phase": "backfilling", "snapshot_id": None}, heartbeat_at=NOW)
    monkeypatch.setattr(Session, "get", lambda self, model, key: runtime, raising=False)
    monkeypatch.setattr(module, "_latest_collector_snapshot", lambda *args: (
        SimpleNamespace(snapshot_id=published, manifest={}) if published else None
    ))

    def resolve(_db, **kwargs):
        harness.providers.append(kwargs)
        return SimpleNamespace(snapshot_id=kwargs.get("snapshot_id"), as_of=NOW)

    monkeypatch.setattr(module, "resolve_market_scope", resolve)
    result = await service.execute(task(), user_id="owner")
    if published:
        assert result["status"] == "complete"
        assert result["dataset_snapshot_id"] == published
        assert harness.providers[-1]["snapshot_id"] == published
    else:
        assert result["status"] == "source_limited"
        assert result["reason"] == "collector_snapshot_not_published"
        assert not harness.sql


async def test_recovered_exact_close_uses_published_history_with_collector_off(harness, monkeypatch):
    service = harness.build()
    service.settings.market_auto_enabled = False
    snapshot_id = "market-full-v3-existing"
    monkeypatch.setattr(module, "_latest_collector_snapshot", lambda _db, slug, _boundary: (
        SimpleNamespace(snapshot_id=snapshot_id, manifest={}) if slug == module.FULL_SNAPSHOT_SLUG else None
    ))

    def resolve(_db, **kwargs):
        harness.providers.append(kwargs)
        return SimpleNamespace(snapshot_id=kwargs["snapshot_id"], as_of=NOW)

    monkeypatch.setattr(module, "resolve_market_scope", resolve)
    requested = task(quote_kind="daily_close", time_scope={"kind": "date", "date": "2026-07-01"})
    result = await service.execute(requested, user_id="owner", prefer_scoped_sql=True)
    assert result["status"] == "complete"
    assert result["dataset_snapshot_id"] == snapshot_id
    assert result["source_update"] == {"mode": "historical", "attempted": False}
    assert not harness.fetches
    assert harness.sql[0][1]["prefer_scoped_sql"]


def test_reconciled_publication_serves_named_stock_at_vietnam_session_boundary(monkeypatch):
    whole = SimpleNamespace(manifest={"history_end": "2026-11-20"})
    reconciled = SimpleNamespace(manifest={
        "history_end": "2026-12-04",
        "symbols": {
            "AAA": {"status": "ready", "asset_type": "Stock", "start": "2026-11-19T17:00:00+00:00",
                    "end": "2026-12-03T17:00:00+00:00"},
        },
    })
    snapshots = {module.FULL_SNAPSHOT_SLUG: whole, module.RECONCILED_SNAPSHOT_SLUG: reconciled}
    monkeypatch.setattr(module, "_latest_collector_snapshot", lambda _db, slug, _boundary: snapshots[slug])
    lookup = task(
        quote_kind="daily_close", time_scope={"kind": "date", "date": "2026-12-04"},
    )
    assert module._collector_history(None, NOW, lookup) == (reconciled, ("AAA",))
    assert module._collector_history(None, NOW) == (whole, ())
    missing = lookup.model_copy(update={"entities": task(("BBB",)).entities})
    assert module._collector_history(None, NOW, missing) == (whole, ())



@pytest.mark.parametrize("member_status", ["ready", "retry"])
def test_named_price_comparison_requires_a_common_reconciled_close(monkeypatch, member_status):
    from app.contexts.query.application.query_recovery import bind_collector_comparison

    boundary = datetime(2026, 12, 7, 12, tzinfo=UTC)
    context = {"entities": [
        {"id": ticker, "ticker": ticker, "services": ["market"], "aliases": [alias]}
        for ticker, alias in (("AAA", "Công ty Alpha"), ("BBB", "Ngân hàng Beta"))
    ]}
    lookup = bind_collector_comparison(
        "So sánh diễn biến giá AAA và Ngân hàng Beta trong một tháng qua",
        context,
        as_of=boundary,
    )
    assert lookup is not None
    assert lookup.time_scope.start.isoformat() == "2026-11-07"
    assert lookup.time_scope.end.isoformat() == "2026-12-07"
    assert bind_collector_comparison(
        "So sánh diễn biến giá toàn thị trường trong một tháng qua", context, as_of=boundary,
    ) is None

    whole = SimpleNamespace(manifest={"history_end": "2026-12-04"})
    member = {"status": "ready", "asset_type": "Stock",
              "start": "2025-01-01T00:00:00+07:00", "end": "2026-12-07T00:00:00+07:00"}
    reconciled = SimpleNamespace(manifest={
        "history_end": "2026-12-07",
        "symbols": {"AAA": member, "BBB": {**member, "status": member_status}},
    })
    snapshots = {module.FULL_SNAPSHOT_SLUG: whole, module.RECONCILED_SNAPSHOT_SLUG: reconciled}
    monkeypatch.setattr(module, "_latest_collector_snapshot", lambda _db, slug, _boundary: snapshots[slug])
    expected = (reconciled, ("AAA", "BBB")) if member_status == "ready" else (whole, ())
    assert module._collector_history(None, boundary, lookup) == expected
