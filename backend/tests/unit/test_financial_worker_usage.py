import json
from pathlib import Path
from runpy import run_path
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/financial_worker_usage.py"
worker = run_path(str(SCRIPT))
measured_reservations = worker["measured_reservations"]


def test_interactive_transport_limits_provider_attempts_and_pacing():
    class BudgetStop(Exception):
        pass

    class BaseTransport:
        def __init__(self, _key, _output, policy):
            self.policy = policy

        def _now(self):
            return 10

        def _wait_until(self, until):
            self.waited_until = until

    module = SimpleNamespace(PersistentGeminiTransport=BaseTransport, BudgetStop=BudgetStop)
    policy = {"max_attempts": 2, "request_timeout_seconds": 120}
    worker["apply_usage_accounting"](module, interactive_timeout=18)
    transport = module.PersistentGeminiTransport("key", "output", policy)
    assert transport.policy["max_attempts"] == 1
    assert transport.policy["request_timeout_seconds"] == 18
    assert policy["max_attempts"] == 2
    transport._wait_until(16.5)
    assert transport.waited_until == 16.5
    with pytest.raises(BudgetStop, match="PACING_LIMIT"):
        transport._wait_until(30)


@pytest.mark.parametrize(
    ("http_status", "prompt_count", "same_request", "reserved"),
    [
        (200, 13_578, True, 13_578),
        (200, 55_000, True, 55_000),
        (200, None, True, 48_363),
        (200, 0, True, 48_363),
        (200, True, True, 48_363),
        (200, 13_578, False, 48_363),
        (503, 13_578, True, 48_363),
    ],
)
def test_only_matching_completed_calls_release_reserved_tokens(
    tmp_path, http_status, prompt_count, same_request, reserved,
):
    rolling = [
        {"call_index": 1, "started_epoch": 101, "reserved_input_tokens": 48_363},
        {"call_index": 2, "started_epoch": 112, "reserved_input_tokens": 48_633},
    ]
    folder = tmp_path / "a"
    folder.mkdir()
    started = {
        "record_id": "a", "attempt_index": 1, "call_index": 1,
        "started_epoch": 101, "request_sha256": "x",
    }
    (folder / "attempt_01_started.json").write_text(json.dumps(started))
    receipt = {
        **started, "request_sha256": "x" if same_request else "y", "http_status": http_status,
        "usage_metadata": {"promptTokenCount": prompt_count, "cachedContentTokenCount": 1},
    }
    (folder / "attempt_01_response.json").write_text(json.dumps(receipt))
    measured = measured_reservations(tmp_path, rolling)
    assert [row["reserved_input_tokens"] for row in measured] == [reserved, 48_633]
    assert rolling[0]["reserved_input_tokens"] == 48_363
