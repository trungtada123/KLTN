"""No-network checks for pooled credentials at the actual worker HTTP boundary."""

import json
import time
from pathlib import Path
from runpy import run_path
from types import SimpleNamespace

import pytest
from app.core import gemini_pool

requests = pytest.importorskip("requests")
ROOT = Path(__file__).resolve().parents[3]
ARTIFACT_ROOT = next(
    (parent / "experiments" for parent in ROOT.parents
     if (parent / "experiments/exports/FinAgent_KLTN_Handoff_20261106").is_dir()),
    ROOT.parent / "experiments",
)
ADAPTER = run_path(str(ROOT / "scripts/financial-r2/worker_pool.py"))
URL = "https://generativelanguage.googleapis.com/v1beta/models/gemini-test:generateContent"
BODY = {
    "contents": [{"parts": [{"text": "same source context"}]}],
    "generationConfig": {"temperature": 0, "maxOutputTokens": 2048},
}


def response(status, payload, headers=None):
    result = requests.Response()
    result.status_code = status
    result.encoding = "utf-8"
    result._content = json.dumps(payload).encode("utf-8")
    result.headers.update(headers or {})
    return result


def complete():
    return response(
        200,
        {
            "modelVersion": "gemini-test-stable",
            "usageMetadata": {"promptTokenCount": 10},
            "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "answer"}]}}],
        },
    )


class FakeSession:
    trust_env = False

    def __init__(self, actions):
        self.actions = list(actions)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        action = self.actions.pop(0)
        if isinstance(action, Exception):
            raise action
        return action

    def close(self):
        pass


def configured(tmp_path, actions, credentials=None, **kwargs):
    credentials = credentials or [
        gemini_pool.Credential("alpha", "secret-alpha123", "project-a"),
        gemini_pool.Credential("beta", "secret-beta456", "project-b"),
    ]
    pool = gemini_pool.CredentialPool(credentials, tmp_path / "state.sqlite3")
    pool.unavailable_type = gemini_pool.PoolUnavailable
    delegate = FakeSession(actions)
    session = ADAPTER["PooledSession"](
        delegate,
        pool,
        credentials,
        tmp_path / "receipts",
        **kwargs,
    )
    return session, delegate, pool, credentials


def test_429_fails_over_without_changing_model_body_or_leaking_secrets(tmp_path):
    rate_error = response(
        429, {"error": {"code": 429, "message": "secret-alpha123"}}, {"Retry-After": "60"}
    )
    session, delegate, pool, credentials = configured(tmp_path, [rate_error, complete()])
    session.input_token_estimate = 100
    result = session.post(
        URL,
        headers={"x-goog-api-key": "unused-legacy"},
        json=BODY,
        timeout=18,
        allow_redirects=False,
    )
    assert result.status_code == 200
    assert [call[1]["headers"]["x-goog-api-key"] for call in delegate.calls] == [
        item.key for item in credentials
    ]
    assert all(call[0] == URL and call[1]["json"] == BODY for call in delegate.calls)
    assert all(call[1]["allow_redirects"] is False for call in delegate.calls)
    receipts = list((tmp_path / "receipts").glob("*.json"))
    assert len(receipts) == 2
    assert sorted(json.loads(path.read_text())["http_status"] for path in receipts) == [200, 429]
    all_receipts = "".join(path.read_text() for path in receipts)
    assert all(item.key not in all_receipts for item in credentials)
    assert all(item.key not in json.dumps(pool.snapshot()) for item in credentials)
    lease = pool.acquire(model="gemini-test", workload="financial")
    assert lease.alias == "beta"  # project-a cooldown survives completed generation
    pool.finish(lease, status_code=200)


@pytest.mark.parametrize(
    "status,payload,disabled",
    [
        (401, {}, True),
        (403, {"error": {"details": [{
            "@type": "type.googleapis.com/google.rpc.ErrorInfo",
            "domain": "googleapis.com",
            "reason": "API_KEY_IP_ADDRESS_BLOCKED",
        }]}}, False),
    ],
)
def test_credential_failures_reach_a_later_eligible_project(tmp_path, status, payload, disabled):
    credentials = [
        gemini_pool.Credential(alias, "fake-" + alias, project)
        for alias, project in [
            ("alpha", "project-a"), ("beta", "project-b"),
            ("gamma", "project-b"), ("delta", "project-d"),
        ]
    ]
    session, delegate, pool, _ = configured(
        tmp_path, [response(status, payload), response(429, {}), complete()],
        credentials=credentials,
    )
    assert session.post(URL, json=BODY, timeout=18).status_code == 200
    assert [call[1]["headers"]["x-goog-api-key"] for call in delegate.calls] == [
        "fake-alpha", "fake-beta", "fake-delta",
    ]
    assert all(call[0] == URL and call[1]["json"] == BODY for call in delegate.calls)
    assert pool.snapshot()["credentials"][0]["disabled"] is disabled
    alternate = pool.acquire(model="gemini-test", workload="main")
    assert alternate.alias == "delta"
    pool.finish(alternate, status_code=200)


@pytest.mark.parametrize("status", [400, 403, 404])
def test_request_errors_do_not_walk_the_key_list(tmp_path, status):
    session, delegate, _, _ = configured(
        tmp_path,
        [response(status, {"error": {"code": status, "message": "bad request"}})],
    )
    assert session.post(URL, json=BODY, timeout=18).status_code == status
    assert len(delegate.calls) == 1


def test_two_physical_attempt_limit_and_shared_deadline(tmp_path):
    current = [0.0]
    session, delegate, _, _ = configured(
        tmp_path,
        [response(503, {"error": {"code": 503}}), complete()],
        clock=lambda: current[0],
    )
    original = delegate.post

    def timed_post(*args, **kwargs):
        value = original(*args, **kwargs)
        current[0] += 3
        return value

    delegate.post = timed_post
    assert session.post(URL, json=BODY, timeout=8).status_code == 200
    assert [call[1]["timeout"] for call in delegate.calls] == [8, 5]
    assert len(list((tmp_path / "receipts").glob("*.json"))) == 2


def test_503_stays_bounded_even_with_more_eligible_credentials(tmp_path):
    credentials = [
        gemini_pool.Credential(alias, "fake-" + alias, alias)
        for alias in ("alpha", "beta", "gamma")
    ]
    overload = response(503, {"error": {"code": 503}})
    session, delegate, pool, _ = configured(
        tmp_path, [overload, overload, complete()], credentials=credentials, sleep=lambda _: None,
    )
    assert session.post(URL, json=BODY, timeout=18).status_code == 503
    assert [call[1]["headers"]["x-goog-api-key"] for call in delegate.calls] == [
        "fake-alpha", "fake-beta",
    ]
    assert not any(item["disabled"] for item in pool.snapshot()["credentials"])


def test_quota_failover_still_runs_after_provider_backoff(tmp_path):
    credentials = [
        gemini_pool.Credential(alias, "fake-" + alias, alias)
        for alias in ("alpha", "beta", "gamma")
    ]
    session, delegate, _, _ = configured(
        tmp_path, [response(503, {}), response(429, {}), complete()],
        credentials=credentials, sleep=lambda _: None,
    )
    assert session.post(URL, json=BODY, timeout=18).status_code == 200
    assert [call[1]["headers"]["x-goog-api-key"] for call in delegate.calls] == [
        "fake-alpha", "fake-beta", "fake-gamma",
    ]


def test_no_more_network_calls_when_first_attempt_uses_whole_deadline(tmp_path):
    current = [0.0]
    session, delegate, _, _ = configured(
        tmp_path,
        [response(503, {"error": {"code": 503}}), complete()],
        clock=lambda: current[0],
    )
    original = delegate.post

    def timed_post(*args, **kwargs):
        value = original(*args, **kwargs)
        current[0] = 9
        return value

    delegate.post = timed_post
    assert session.post(URL, json=BODY, timeout=8).status_code == 503
    assert len(delegate.calls) == 1


def test_session_physical_call_budget_is_durable(tmp_path):
    session, delegate, pool, credentials = configured(tmp_path, [complete()], call_limit=1)
    assert session.post(URL, json=BODY).status_code == 200
    restarted = ADAPTER["PooledSession"](
        delegate,
        pool,
        credentials,
        tmp_path / "receipts",
        call_limit=1,
    )
    assert restarted.post(URL, json=BODY).status_code == 429
    assert len(delegate.calls) == 1


@pytest.mark.parametrize("network_failure", [False, True])
def test_single_credential_can_retry_transient_failure_after_short_backoff(
    tmp_path,
    network_failure,
):
    failure = (
        requests.ConnectionError("transient secret-alpha123")
        if network_failure
        else response(503, {"error": {"code": 503}})
    )
    session, delegate, _, _ = configured(
        tmp_path,
        [failure, complete()],
        credentials=[gemini_pool.Credential("alpha", "secret-alpha123", "project-a")],
    )
    assert session.post(URL, json=BODY, timeout=4).status_code == 200
    assert len(delegate.calls) == 2
    assert all(
        "secret-alpha123" not in path.read_text() for path in (tmp_path / "receipts").glob("*.json")
    )


def test_retry_after_longer_than_deadline_does_not_sleep_or_retry(tmp_path):
    sleeps = []
    session, delegate, _, _ = configured(
        tmp_path,
        [response(503, {"error": {"code": 503}}, {"Retry-After": "60"})],
        sleep=sleeps.append,
    )
    assert session.post(URL, json=BODY, timeout=4).status_code == 503
    assert len(delegate.calls) == 1
    assert sleeps == []


@pytest.mark.parametrize("contents", ['{"deadline_epoch": 0}', "malformed deadline"])
def test_invalid_or_expired_host_deadline_never_calls_provider(tmp_path, monkeypatch, contents):
    marker = tmp_path / "deadline.json"
    marker.write_text(contents)
    monkeypatch.setenv("FINAGENT_GEMINI_POOL_DEADLINE_FILE", str(marker))
    session, delegate, _, _ = configured(tmp_path, [complete()])
    with pytest.raises(requests.Timeout, match="deadline"):
        session.post(URL, json=BODY)
    assert delegate.calls == []


def test_host_deadline_caps_remaining_generation_time(tmp_path, monkeypatch):
    marker = tmp_path / "deadline.json"
    marker.write_text(json.dumps({"deadline_epoch": time.time() + 1}))
    monkeypatch.setenv("FINAGENT_GEMINI_POOL_DEADLINE_FILE", str(marker))
    session, delegate, _, _ = configured(tmp_path, [complete()])
    assert session.post(URL, json=BODY, timeout=18).status_code == 200
    assert 0 < delegate.calls[0][1]["timeout"] <= 1


def test_status_reports_pool_attempts_only_for_opted_in_provider(tmp_path):
    class Provider:
        def __init__(self, session):
            self.transport = SimpleNamespace(session=session)

        def status(self):
            return {
                "requested_model": "gemini-test",
                "key_rotation": False,
                "semantic_retries": False,
                "calls_total": 1,
            }

    session, _, _, _ = configured(
        tmp_path,
        [response(429, {"error": {"code": 429}}), complete()],
    )
    assert session.post(URL, json=BODY).status_code == 200
    ADAPTER["install_provider_status"](Provider)
    ADAPTER["install_provider_status"](Provider)  # idempotent wrapping
    result = Provider(session).status()
    assert result == {
        "requested_model": "gemini-test",
        "key_rotation": True,
        "semantic_retries": False,
        "calls_total": 1,
        "credential_pool": "shared_project_v1",
        "physical_http_attempts": 2,
    }
    assert Provider(FakeSession([])).status() == {
        "requested_model": "gemini-test",
        "key_rotation": False,
        "semantic_retries": False,
        "calls_total": 1,
    }


def test_transport_preserves_research_receipts_with_no_nested_retry(tmp_path):
    source = ARTIFACT_ROOT / (
        "exports/FinAgent_KLTN_Handoff_20261106/workspace/"
        "finagent_v1_1/scripts/citation_transport_v1.py"
    )
    if not source.is_file():
        pytest.skip("Frozen research transport is not installed on this machine")
    module = SimpleNamespace(**run_path(str(source)))
    credentials = [
        {"alias": "alpha", "key": "secret-alpha123", "project": "project-a"},
        {"alias": "beta", "key": "secret-beta456", "project": "project-b"},
    ]
    pool = ADAPTER["install_pool"](
        module,
        gemini_pool,
        json.dumps(credentials),
        tmp_path / "state.sqlite3",
    )
    delegate = FakeSession(
        [
            response(429, {"error": {"code": 429}}, {"Retry-After": "60"}),
            complete(),
        ]
    )
    output = tmp_path / "provider"
    transport = module.PersistentGeminiTransport(
        "legacy-key",
        output,
        {"model": "gemini-test", "max_calls": 100, "external_discovery_call_reservation": 0},
        session=delegate,
    )
    result = transport.load_or_run(BODY, "record-one", 100)
    assert result["api_ok"] and result["text"] == "answer"
    assert len(delegate.calls) == 2
    assert transport.policy["max_attempts"] == 1
    assert len(list((output / "records/record-one").glob("attempt_*_started.json"))) == 1
    assert len(list((output / "pool_attempts").glob("*.json"))) == 2
    # Immutable terminal replay never makes a third provider call.
    assert transport.load_or_run(BODY, "record-one", 100) == result
    assert len(delegate.calls) == 2
    # An invalid request must fail that generation, never poison the whole
    # worker with the frozen transport's former persistent provider-fatal flag.
    delegate.actions.extend(
        [
            response(400, {"error": {"code": 400, "message": "unsupported request"}}),
            complete(),
        ]
    )
    failed = transport.load_or_run(BODY, "record-two", 100)
    assert not failed["api_ok"]
    # Reconstruct the atomic terminal/snapshot crash gap without requerying.
    transport.state["terminal_sha256"].pop("record-two")
    assert transport.load_or_run(BODY, "record-two", 100) == failed
    assert transport.load_or_run(BODY, "record-three", 100)["api_ok"]
    assert len(delegate.calls) == 4
    assert transport.snapshot()["fatal_provider_status"] is None
    assert all(item["key"] not in json.dumps(pool.snapshot()) for item in credentials)


def frozen_transport_module():
    source = ARTIFACT_ROOT / (
        "exports/FinAgent_KLTN_Handoff_20261106/workspace/"
        "finagent_v1_1/scripts/citation_transport_v1.py"
    )
    if not source.is_file():
        pytest.skip("Frozen research transport is not installed on this machine")
    return SimpleNamespace(**run_path(str(source)))


@pytest.mark.parametrize("service_mode", [False, True])
def test_worker_lifetime_is_not_a_service_request_budget(tmp_path, monkeypatch, service_mode):
    """Exercise the real frozen transport beyond 90 minutes AND its call cap."""
    module = frozen_transport_module()
    current = [time.time()]
    marker = tmp_path / "host-turn.json"
    marker.write_text(json.dumps({"deadline_epoch": time.time() + 15}))
    monkeypatch.setenv("FINAGENT_GEMINI_POOL_DEADLINE_FILE", str(marker))
    config = json.dumps([
        {"alias": "alpha", "key": "secret-alpha123", "project": "project-a"},
    ])
    ADAPTER["install_pool"](
        module, gemini_pool, config, tmp_path / "pool.sqlite3", service_mode=service_mode,
    )
    delegate = FakeSession([complete(), complete()])
    policy = {"model": "gemini-test", "max_calls": 1, "external_discovery_call_reservation": 0}
    output = tmp_path / "provider"
    transport = module.PersistentGeminiTransport(
        "legacy-key", output, policy, session=delegate, clock=lambda: current[0],
    )
    created, deadline = transport.state["created_epoch"], transport.state["deadline_epoch"]
    current[0] += 5401
    if not service_mode:
        with pytest.raises(module.BudgetStop, match="PERSISTED_DEADLINE_EXHAUSTED"):
            transport.load_or_run(BODY, "first", 100)
        assert delegate.calls == []
        return
    first = transport.load_or_run(BODY, "first", 100)
    assert first["api_ok"]
    assert transport.load_or_run(BODY, "second", 100)["api_ok"]
    assert transport.state["calls_total"] == 2 > policy["max_calls"]
    assert transport.state["created_epoch"] == created
    assert transport.state["deadline_epoch"] == deadline  # no rewriting sealed history
    assert len(delegate.calls) == 2
    assert all(1 < call[1]["timeout"] <= 15 for call in delegate.calls)
    # Restart/replay preserves immutable receipts and does not query again.
    restarted = module.PersistentGeminiTransport(
        "legacy-key", output, policy, session=delegate, clock=lambda: current[0],
    )
    assert restarted.load_or_run(BODY, "first", 100) == first
    assert len(delegate.calls) == 2
    restarted.state["fatal_provider_status"] = "MODEL_CONFOUND"
    with pytest.raises(module.FatalModelConfound):
        restarted.load_or_run(BODY, "third", 100)
    assert len(delegate.calls) == 2


@pytest.mark.parametrize("marker_kind", ["missing_env", "missing_file", "malformed", "expired"])
def test_service_requires_a_valid_current_host_turn_deadline(tmp_path, monkeypatch, marker_kind):
    monkeypatch.delenv("FINAGENT_GEMINI_POOL_DEADLINE_FILE", raising=False)
    if marker_kind != "missing_env":
        marker = tmp_path / "deadline.json"
        monkeypatch.setenv("FINAGENT_GEMINI_POOL_DEADLINE_FILE", str(marker))
        if marker_kind == "malformed":
            marker.write_text("invalid")
        elif marker_kind == "expired":
            marker.write_text('{"deadline_epoch": 0}')
    session, delegate, _, _ = configured(tmp_path, [complete()], service_mode=True)
    with pytest.raises(requests.Timeout):
        session.post(URL, json=BODY, timeout=0.001)
    assert delegate.calls == []


def test_service_keeps_durable_project_quota_after_process_lifetime_cap(tmp_path, monkeypatch):
    module = frozen_transport_module()
    marker = tmp_path / "host-turn.json"
    marker.write_text(json.dumps({"deadline_epoch": time.time() + 15}))
    monkeypatch.setenv("FINAGENT_GEMINI_POOL_DEADLINE_FILE", str(marker))
    config = json.dumps([
        {"alias": "alpha", "key": "secret-alpha123", "project": "project-a", "rpd": 1},
    ])
    pool = ADAPTER["install_pool"](
        module, gemini_pool, config, tmp_path / "pool.sqlite3", service_mode=True,
    )
    delegate = FakeSession([complete()])
    transport = module.PersistentGeminiTransport(
        "legacy-key", tmp_path / "provider",
        {"model": "gemini-test", "max_calls": 1, "external_discovery_call_reservation": 0},
        session=delegate,
    )
    assert transport.load_or_run(BODY, "first", 100)["api_ok"]
    assert not transport.load_or_run(BODY, "second", 100)["api_ok"]
    assert len(delegate.calls) == 1
    assert pool.snapshot()["credentials"][0]["group_attempts_last_24h"] == 1
