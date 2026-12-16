"""Human-approved API scheduling addendum; frozen R5 science stays unchanged.

The original preregistration writer serializes the additive reference once,
before inference. The original predictor and metric functions are reused.
"""

import argparse
from collections import deque
from contextlib import contextmanager
from copy import deepcopy
import importlib
import json
from pathlib import Path
import sys


OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "scripts"))

import r5_outcome_reference_addendum as outcome
# R4 appends transport dependencies only when absent from the pinned ML runtime.
from run_capability_r4 import StructuredCloudR4
from finagent_v11.cloud_intent import _retry_after, _retry_details


APPROVAL = "HUMAN_APPROVED_API_OPERATIONS_ONLY"
CLASSIFICATION = "PROVIDER_QUOTA_SCHEDULING_TRANSPORT_TIMING_CHANGE_ONLY"
TOKEN_POLICY = "ACTUAL_USAGE_TELEMETRY_ONLY_NO_ESTIMATES"
FAILED_ATTEMPT = "capability_r5_outcomes_20261021_a"
PROOF_PINS = {
    "failure.json": "ad59d2c5ec9507e1d2a9772780c529060e7ef22d33af79066cafba72d44169e4",
    "cloud/matrix_budget.json": "a1f5d15d5f05d7cb2c327e5fd14a3b3b104b5572cc7a1c7d8094035e100cc188",
    "cloud/call_0025.json": "dca4c6f7e1218d80b8fdeaf8e343873c55d559eea8c0fc56e3fdf2d209761712",
    "cloud/call_0045.json": "aacfcb593d2036edee5e82d5f3c3ff5e573813788e462482618212d98742bf7b",
    "cloud/call_0065.json": "93ced3c61eef8d6d0fc3badaed448c7993014ef69d46b5ad7f04c0e70f488f5c",
    "cloud/call_0087.json": "18d91451ed004ae43e4692d855a5096d039fa62b52acbcbbed7af6340ca96523",
    "cloud/call_0125.json": "315dcdd9fe28f92e7e366620d48855d84414e37f20578293010abe02f2ad7af4",
    "cloud/call_0126.json": "f0033fe41b37513b65eab6e8c10796d468afe7912108a72aa2b7af183a6bd583",
    "cloud/call_0127.json": "265775cbc98d288056723834ee23800e97cc871ac5550fad0cfdb9ac568b0167",
}


class QuotaScheduleCloud(StructuredCloudR4):
    """Only schedule actual attempts and observe provider usage/error metadata."""

    def _pause(self, delay, deadline):
        now = self.clock()
        starts = getattr(self, "_quota_starts", deque())
        self._quota_starts = starts
        while starts and starts[0] <= now - 60:
            starts.popleft()
        rpm_wait = max(0, starts[0] + 60 - now) if len(starts) >= 15 else 0
        cooldown = max(0, getattr(self, "_quota_cooldown_until", 0) - now)
        return super()._pause(max(delay, rpm_wait, cooldown), deadline)

    async def _post(self, body, call, remaining):
        metadata = {"classification": CLASSIFICATION, "token_usage_policy": TOKEN_POLICY}
        call["operational_transport"] = metadata
        try:
            response = await super()._post(body, call, remaining)
        finally:
            if call.get("network_attempt_started"):
                starts = getattr(self, "_quota_starts", deque())
                self._quota_starts = starts
                starts.append(self.last_call_started)
        try:
            payload = response.json()
        except (ValueError, TypeError):
            payload = None
        now = self.clock()
        if response.status_code == 429:
            retry_info, _daily = _retry_details(payload)
            retry_header = _retry_after(response.headers.get("retry-after"), self.wall_clock()) or 0
            cooldown = max(retry_info, retry_header)
            self._quota_cooldown_until = max(getattr(self, "_quota_cooldown_until", 0), now + cooldown)
            metadata.update(retry_info_seconds=retry_info, retry_after_seconds=retry_header,
                            global_cooldown_seconds=cooldown)
        usage = payload.get("usageMetadata", {}) if isinstance(payload, dict) else {}
        tokens = usage.get("promptTokenCount") if isinstance(usage, dict) else None
        observed = getattr(self, "_quota_token_usage", deque())
        self._quota_token_usage = observed
        while observed and observed[0][0] <= now - 60:
            observed.popleft()
        if response.status_code == 200 and type(tokens) is int and tokens >= 0:
            observed.append((now, tokens))
        metadata["actual_prompt_tokens_last_60_seconds"] = sum(value for _time, value in observed)
        return response


def adapter_implementation_pins(project):
    path = Path(project).resolve() / "finagent_v1_1/scripts" / Path(__file__).name
    return {str(path): outcome.digest(path)}


def operational_addendum(project):
    failed = Path(project).resolve() / "finagent_v1_1/runs" / FAILED_ATTEMPT
    pins = {}
    for relative, expected in PROOF_PINS.items():
        path = outcome.inside(failed, relative)
        outcome.require(outcome.digest(path) == expected, "provider quota proof drift: " + relative)
        pins[str(path)] = expected
    failure = outcome.read_json(failed / "failure.json")
    outcome.require(failure.get("status") == "INCOMPLETE_NOT_SCORED" and failure.get("gemini_calls") == 127
                    and failure.get("completed_sets") == [] and failure.get("gold_reads_before_lock") == 0
                    and failure.get("denied_events") == [], "failed attempt cost/isolation receipt drift")
    return {
        "schema_version": "r5_operational_quota_schedule_v1", "status": APPROVAL,
        "human_approval_text": "Dong y, chi sua lop van hanh API",
        "classification": CLASSIFICATION, "transport_schedule_changed": True,
        "effective_per_request_timing_changed": True,
        "per_request_algorithm_unchanged_flag_superseded_for_timing": True,
        "scientific_algorithms_changed": False, "scientific_policy_unchanged": True,
        "model_prompt_schema_k40_arms_rubric_unchanged": True,
        "max_attempts_per_request": 2, "request_wall_seconds": 90, "request_timeout_seconds": 45,
        "minimum_interval_seconds": 3, "rolling_requests": 15, "rolling_window_seconds": 60,
        "global_cooldown": "MAX_SERVER_RETRY_INFO_RETRY_AFTER_ACROSS_REQUESTS_WITHIN_ORIGINAL_WALL",
        "circuit_rule_unchanged": "THREE_CONSECUTIVE_429_OR_EXISTING_FATAL_STATUS_OR_DAILY_QUOTA",
        "token_usage_policy": TOKEN_POLICY, "observed_input_token_quota_per_minute": 250000,
        "provider_quota_proof": {"pins": pins, "model": "gemini-3.5-flash-lite", "location": "global",
                                 "daily_quota_observed": False, "use": "OPERATIONS_ONLY_NOT_INFERENCE_CONTENT"},
        "failed_attempt": {"path": str(failed), "status": "INCOMPLETE_NOT_SCORED", "network_attempts": 127,
                           "cost_retained": True, "selective_reuse": False},
        "new_attempt_scope": "ENTIRE_MATRIX_APPEND_ONLY_BEFORE_R5_GOLD_METRICS",
    }


@contextmanager
def runner_bindings(runner, project):
    """Apply after the outcome-reference boundary; leave predictor/writer intact."""
    original_reference, original_pins = runner.verify_baseline_reference, runner.implementation_pins
    original_class = runner.r4.StructuredCloudR4

    def reference(given_project, baseline):
        return {**original_reference(given_project, baseline),
                "operational_transport_addendum": operational_addendum(given_project)}

    def pins():
        return {**original_pins(), **adapter_implementation_pins(project)}

    runner.verify_baseline_reference, runner.implementation_pins = reference, pins
    runner.r4.StructuredCloudR4 = QuotaScheduleCloud
    try:
        yield
    finally:
        runner.verify_baseline_reference, runner.implementation_pins = original_reference, original_pins
        runner.r4.StructuredCloudR4 = original_class


def evaluator_verify_reference(project, prereg, dependencies, questions, controls):
    reference = prereg.get("baseline_reference", {})
    registered = reference.get("operational_transport_addendum") if isinstance(reference, dict) else None
    outcome.require(outcome.canonical(registered) == outcome.canonical(operational_addendum(project)),
                    "operational transport addendum missing or changed")
    pins = prereg.get("implementation_pins", {})
    outcome.require(all(pins.get(path) == expected for path, expected in adapter_implementation_pins(project).items()),
                    "operational transport/evaluator boundary was not pinned before predictions")
    original_prereg = deepcopy(prereg)
    del original_prereg["baseline_reference"]["operational_transport_addendum"]
    result = outcome.evaluator_verify_reference(project, original_prereg, dependencies, questions, controls)
    return {**result, "operational_transport_addendum": registered}


def evaluate(project, output):
    outcome.verify_core_sources(project)
    evaluator = importlib.import_module("evaluate_capability_r5")
    original = evaluator.verify_baseline_reference
    evaluator.verify_baseline_reference = evaluator_verify_reference
    try:
        result = evaluator.evaluate(project, output)
    finally:
        evaluator.verify_baseline_reference = original
    return {**result, "operational_transport_boundary": CLASSIFICATION, "old_metric_functions_unchanged": True}


def run_stage(project, output, baseline, stage):
    outcome.require(stage in {"preflight", "predict", "evaluate"}, "unregistered quota schedule stage")
    outcome.verify_core_sources(project)
    if stage == "evaluate":
        prereg = outcome.read_json(Path(output).resolve() / "preregistration.json")
        outcome.require(outcome.safe(baseline) == outcome.safe(prereg.get("baseline_reference", {}).get("path", "")),
                        "CLI baseline differs from preregistered baseline reference")
        return evaluate(project, output)
    runner = importlib.import_module("run_capability_r5")
    with outcome.runner_bindings(runner, project), runner_bindings(runner, project):
        result = getattr(runner, stage)(project, output, baseline)
    return {**result, "operational_transport_boundary": CLASSIFICATION,
            "outcome_reference_boundary": outcome.ADAPTER_CLASSIFICATION,
            "transport_schedule_changed": True, "old_scientific_algorithms_unchanged": True}


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, default=OWN.parent)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--stage", choices=("preflight", "predict", "evaluate"), required=True)
    args = parser.parse_args(argv)
    return run_stage(args.project_root, args.output, args.baseline, args.stage)


if __name__ == "__main__":
    print(json.dumps(main(), ensure_ascii=False, indent=2))
