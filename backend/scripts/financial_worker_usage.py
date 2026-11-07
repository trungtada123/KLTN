"""Use measured input tokens for completed calls in a separately staged worker."""

from __future__ import annotations

import json
import os
import runpy
import sys
from pathlib import Path

ACCOUNTING = "provider_prompt_tokens_v1"


def measured_reservations(records: Path, rolling: list[dict]) -> list[dict]:
    """Keep estimates for errors, missing usage and requests still in flight."""
    by_call = {row["call_index"]: dict(row) for row in rolling}
    if not by_call:
        return []
    for path in records.glob("*/attempt_*_response.json"):
        with path.open(encoding="utf-8") as stream:
            receipt = json.load(stream)
        row = by_call.get(receipt.get("call_index"))
        if row is None or receipt.get("started_epoch") != row["started_epoch"]:
            continue
        usage = receipt.get("usage_metadata")
        prompt_count = usage.get("promptTokenCount") if isinstance(usage, dict) else None
        if receipt.get("http_status") == 200 and type(prompt_count) is int and prompt_count > 0:
            started_path = path.with_name(path.name.replace("_response.json", "_started.json"))
            with started_path.open(encoding="utf-8") as stream:
                started = json.load(stream)
            keys = ("call_index", "started_epoch", "request_sha256", "record_id", "attempt_index")
            if all(started[key] == receipt.get(key) for key in keys):
                row["reserved_input_tokens"] = prompt_count
    return list(by_call.values())


def apply_usage_accounting(transport_module, interactive_timeout: float | None = None) -> None:
    class MeasuredUsageTransport(transport_module.PersistentGeminiTransport):
        def __init__(self, api_key, output, policy=None, *args, **kwargs):
            # Include the mode in the sealed policy hash. The research transport
            # will refuse to resume these journals under a different policy.
            sealed = {**(policy or {}), "input_accounting": ACCOUNTING}
            if interactive_timeout is not None:
                sealed.update(
                    max_attempts=1, request_timeout_seconds=interactive_timeout,
                    interactive_max_pacing_seconds=7,
                )
            super().__init__(api_key, output, sealed, *args, **kwargs)

        def _wait_until(self, until):
            limit = self.policy.get("interactive_max_pacing_seconds")
            if limit is not None and until - self._now() > limit:
                raise transport_module.BudgetStop("INTERACTIVE_PROVIDER_PACING_LIMIT")
            super()._wait_until(until)

        def _reconcile_receipts(self):
            super()._reconcile_receipts()
            measured = measured_reservations(self.records, self.state["rolling"])
            if measured != self.state["rolling"]:
                self.state["rolling"] = measured
                self._snapshot()

    transport_module.PersistentGeminiTransport = MeasuredUsageTransport


def main() -> None:
    entrypoint = Path(__file__).resolve()
    bundle = entrypoint.parents[1]
    sys.path.insert(0, str(bundle))
    from integration.portability import activate_bundle

    activate_bundle(bundle)
    import citation_transport_v1

    timeout = os.environ.get("FINAGENT_INTERACTIVE_PROVIDER_TIMEOUT")
    apply_usage_accounting(citation_transport_v1, float(timeout) if timeout else None)
    explicit = entrypoint.with_name("financial_worker_explicit.py")
    if explicit.is_file():
        from integration.financial_worker_explicit import apply_explicit_interpretation

        apply_explicit_interpretation()
    runpy.run_path(str(entrypoint.with_name("worker_before_usage.py")), run_name="__main__")


if __name__ == "__main__":
    main()
