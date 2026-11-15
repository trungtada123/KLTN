import json
import multiprocessing
import sqlite3
from datetime import UTC, datetime

import pytest
from app.core.gemini_pool import (
    Credential,
    CredentialPool,
    PoolUnavailable,
    parse_credentials,
)


class Clock:
    def __init__(self, value=1_800_000_000.0):
        self.value = value

    def __call__(self):
        return self.value


def credentials(**kwargs):
    return [
        Credential("a", "fake-secret-a", project="project-a", **kwargs),
        Credential("b", "fake-secret-b", project="project-b", **kwargs),
    ]


def take(pool, **kwargs):
    return pool.acquire(model="gemini-test", workload="main", **kwargs)


def test_round_robin_cursor_and_attempts_survive_restart(tmp_path):
    path = tmp_path / "pool.sqlite3"
    pool = CredentialPool(credentials(), path)
    first = take(pool)
    assert first.alias == "a"
    pool.finish(first, status_code=200)
    recreated = CredentialPool(credentials(), path)
    second = take(recreated)
    assert second.alias == "b"
    recreated.finish(second, status_code=200)
    assert take(recreated).alias == "a"
    assert recreated.snapshot()["credentials"][0]["group_attempts_last_24h"] == 2


def test_429_cools_shared_project_model_not_other_project_or_model(tmp_path):
    clock = Clock()
    items = credentials() + [Credential("c", "fake-secret-c", project="project-a")]
    pool = CredentialPool(items, tmp_path / "state", clock=clock)
    lease = take(pool)
    outcome = pool.finish(lease, status_code=429, headers={"Retry-After": "7"})
    assert outcome.retryable and outcome.retry_after_seconds == 7
    other_project = take(pool)
    assert other_project.alias == "b"
    pool.finish(other_project, status_code=200)
    with pytest.raises(PoolUnavailable) as unavailable:
        take(pool, exclude=("b",))
    assert unavailable.value.retry_after_seconds == 7
    another_model = pool.acquire(model="gemini-other", workload="main", exclude=("b",))
    assert another_model.alias in {"a", "c"}
    pool.finish(another_model, status_code=200)
    clock.value += 7
    assert take(pool, exclude=("b",)).alias in {"a", "c"}


def test_unknown_projects_are_one_conservative_group(tmp_path):
    pool = CredentialPool([Credential("a", "fake-a"), Credential("b", "fake-b")], tmp_path / "pool")
    lease = take(pool)
    pool.finish(lease, status_code=429)
    with pytest.raises(PoolUnavailable):
        take(pool)


def test_google_retryinfo_and_daily_reset_survive_new_pool(tmp_path):
    clock = Clock(datetime(2026, 11, 8, 20, tzinfo=UTC).timestamp())
    path = tmp_path / "pool"
    pool = CredentialPool(credentials(), path, clock=clock)
    lease = take(pool)
    outcome = pool.finish(
        lease,
        status_code=429,
        error_payload={
            "error": {
                "details": [
                    {
                        "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                        "violations": [
                            {"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}
                        ],
                    },
                    {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "3s"},
                ]
            }
        },
    )
    assert outcome.reason == "daily_quota"
    assert outcome.retry_after_seconds == 12 * 3600  # midnight Pacific, Nov 9
    pool = CredentialPool(credentials(), path, clock=clock)
    assert take(pool).alias == "b"
    with pytest.raises(PoolUnavailable):
        take(pool, exclude=("b",))


def test_short_rate_retryinfo_duration_is_honored(tmp_path):
    pool = CredentialPool(credentials(), tmp_path / "pool")
    outcome = pool.finish(
        take(pool),
        status_code=429,
        error_payload={"error": {"details": [{"retryDelay": {"seconds": "2", "nanos": 5e8}}]}},
    )
    assert outcome.retry_after_seconds == 2.5


def test_generic_quota_exceeded_reason_does_not_turn_minute_limit_into_daily(tmp_path):
    pool = CredentialPool(credentials(), tmp_path / "pool")
    outcome = pool.finish(
        take(pool),
        status_code=429,
        error_payload={
            "error": {
                "details": [
                    {"reason": "QUOTA_EXCEEDED"},
                    {"violations": [{"quotaId": "GenerateRequestsPerMinutePerProjectPerModel"}]},
                    {"retryDelay": "3s"},
                ]
            }
        },
    )
    assert outcome.reason == "rate_limit"
    assert outcome.retry_after_seconds == 3


@pytest.mark.parametrize(
    "status,payload",
    [
        (401, {}),
        (400, {"error": {"details": [{"reason": "API_KEY_INVALID"}]}}),
        (403, {"error": {"message": "Your API key was reported as leaked"}}),
    ],
)
def test_invalid_key_disabled_but_new_key_same_alias_is_eligible(tmp_path, status, payload):
    path = tmp_path / "pool"
    pool = CredentialPool(credentials(), path)
    first = take(pool)
    assert pool.finish(first, status_code=status, error_payload=payload).retryable
    assert pool.snapshot()["credentials"][0]["disabled"]
    assert take(pool).alias == "b"
    rotated = [Credential("a", "replacement-key", project="project-a")]
    assert take(CredentialPool(rotated, path)).alias == "a"


@pytest.mark.parametrize("status", [400, 403, 404, 422])
def test_noncredential_client_error_does_not_rotate_or_disable(tmp_path, status):
    pool = CredentialPool(credentials(), tmp_path / "pool")
    result = pool.finish(
        take(pool),
        status_code=status,
        error_payload={"error": {"message": "Request is not permitted for this model"}},
    )
    assert not result.retryable
    assert not pool.snapshot()["credentials"][0]["disabled"]


def test_structured_key_restriction_pauses_only_one_key_for_this_model(tmp_path):
    clock = Clock()
    items = [Credential("a", "one", project="shared"), Credential("b", "two", project="shared")]
    pool = CredentialPool(items, tmp_path / "state", clock=clock)
    outcome = pool.finish(
        take(pool), status_code=403, error_payload={"error": {"details": [{
            "@type": "type.googleapis.com/google.rpc.ErrorInfo",
            "domain": "googleapis.com",
            "reason": "API_KEY_HTTP_REFERRER_BLOCKED",
        }]}},
    )
    assert outcome.reason == "credential_access_denied"
    assert outcome.credential_failover
    assert not any(item["disabled"] for item in pool.snapshot()["credentials"])
    alternate = take(pool)
    assert alternate.alias == "b"
    pool.finish(alternate, status_code=200)
    with pytest.raises(PoolUnavailable):
        take(pool, exclude=("b",))
    another_model = pool.acquire(model="gemini-other", workload="main")
    assert another_model.alias == "a"
    pool.finish(another_model, status_code=200)
    clock.value += outcome.retry_after_seconds
    assert take(pool).alias == "a"


@pytest.mark.parametrize("status", [None, 500, 502, 503, 504])
def test_transient_error_is_not_project_quota_exhaustion(tmp_path, status):
    clock = Clock()
    items = [Credential("a", "one", project="shared"), Credential("b", "two", project="shared")]
    pool = CredentialPool(items, tmp_path / "pool", clock=clock)
    result = pool.finish(take(pool), status_code=status)
    assert result.reason == "provider_unavailable"
    assert take(pool).alias == "b"
    clock.value += 1
    assert take(pool).alias == "a"


def test_single_credential_can_recover_after_bounded_provider_cooldown(tmp_path):
    clock = Clock()
    pool = CredentialPool(credentials()[:1], tmp_path / "pool", clock=clock)
    attempts = pool.attempts(provider_retries=1)
    lease = attempts.acquire(pool, model="gemini-test", workload="main")
    outcome = pool.finish(lease, status_code=503, headers={"Retry-After": "1"})
    assert attempts.retry_delay(lease, outcome) == 1
    clock.value += 1.01
    retried = attempts.acquire(pool, model="gemini-test", workload="main")
    assert retried.alias == lease.alias
    assert attempts.retry_delay(retried, pool.finish(retried, status_code=503)) is None


def test_inflight_lease_skipped_and_expired_lease_recovers_after_crash(tmp_path):
    clock = Clock()
    path = tmp_path / "pool"
    pool = CredentialPool(credentials(), path, clock=clock)
    first = take(pool, lease_seconds=3)
    second = take(CredentialPool(credentials(), path, clock=clock))
    assert first.alias != second.alias
    with pytest.raises(PoolUnavailable):
        take(pool)
    clock.value += 3
    assert take(pool).alias == first.alias


def test_shared_project_rpm_cannot_be_multiplied_by_two_keys(tmp_path):
    clock = Clock()
    pool = CredentialPool(
        [
            Credential("a", "one", project="shared", rpm=1),
            Credential("b", "two", project="shared", rpm=10),
        ],
        tmp_path / "pool",
        clock=clock,
    )
    pool.finish(take(pool), status_code=200)
    with pytest.raises(PoolUnavailable) as error:
        take(pool)
    assert error.value.retry_after_seconds == 60
    clock.value += 60
    assert take(pool).alias == "b"


def test_actual_input_tokens_reconcile_estimate_and_every_attempt_counts(tmp_path):
    path = tmp_path / "pool"
    pool = CredentialPool(credentials(tpm=100), path)
    first = take(pool, estimated_tokens=100)
    pool.finish(first, status_code=200, error_payload={"usageMetadata": {"promptTokenCount": 5}})
    second = take(pool, exclude=("b",), estimated_tokens=95)
    pool.finish(second, status_code=503)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT tokens FROM attempts ORDER BY id").fetchall() == [(5,), (95,)]
    assert pool.snapshot()["credentials"][0]["group_attempts_last_24h"] == 2


def test_workload_scope_and_exclude_accept_alias_and_digest(tmp_path):
    items = [
        Credential("a", "one", workloads=("main",)),
        Credential("b", "two", workloads=("financial",)),
    ]
    pool = CredentialPool(items, tmp_path / "pool")
    financial = pool.acquire(model="gemini-test", workload="financial")
    assert financial.alias == "b"
    with pytest.raises(PoolUnavailable):
        take(pool, exclude=(items[0].identity,))


def test_no_keys_in_repr_state_or_validation_errors(tmp_path):
    secret = "only-fake-secret-sensitive-value"
    pool = CredentialPool([Credential("safe-alias", secret)], tmp_path / "pool")
    lease = take(pool)
    assert secret not in repr(pool.credentials)
    assert secret not in repr(lease)
    assert secret not in json.dumps(pool.snapshot())
    assert secret.encode() not in (tmp_path / "pool").read_bytes()
    with pytest.raises(ValueError) as error:
        parse_credentials(json.dumps([{"alias": "bad alias", "key": secret}]))
    assert secret not in str(error.value)


@pytest.mark.parametrize(
    "config",
    [
        "{}",
        "[]",
        '[{"alias":"a","key":""}]',
        '[{"alias":"a","key":"one","unexpected":true}]',
        '[{"alias":"a","key":"one","rpm":false}]',
        '[{"alias":"a","key":"one","workloads":"main"}]',
        '[{"alias":"a","key":"one"},{"alias":"b","key":"one"}]',
        '[{"alias":"a","key":"one"},{"alias":"a","key":"two"}]',
    ],
)
def test_invalid_configuration_rejected_without_echo(config):
    with pytest.raises(ValueError, match="Invalid Gemini credential-pool configuration"):
        parse_credentials(config)


def test_parse_supported_configuration():
    items = parse_credentials('[{"alias":"a","key":"fake","project":"p","workloads":["main"]}]')
    assert items[0].workloads == ("main",)


def _process_attempt(path, barrier, queue):
    pool = CredentialPool([Credential("a", "fake-secret", rpm=1)], path)
    barrier.wait(timeout=10)
    try:
        lease = take(pool)
        pool.finish(lease, status_code=200)
        queue.put("reserved")
    except PoolUnavailable:
        queue.put("limited")


def test_concurrent_processes_cannot_both_spend_last_rpm_slot(tmp_path):
    context = multiprocessing.get_context("spawn")
    barrier = context.Barrier(2)
    queue = context.Queue()
    processes = [
        context.Process(target=_process_attempt, args=(str(tmp_path / "pool"), barrier, queue))
        for _ in range(2)
    ]
    try:
        for process in processes:
            process.start()
        results = sorted(queue.get(timeout=15) for _ in processes)
        assert results == ["limited", "reserved"]
        for process in processes:
            process.join(timeout=15)
            assert process.exitcode == 0
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(timeout=5)
