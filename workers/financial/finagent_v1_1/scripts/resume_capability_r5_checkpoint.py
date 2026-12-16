"""Same-task R5 transcript continuation, not a new fully-live API experiment.

Only provider transcripts are replayed. Every request must reappear in exactly
the original order. Source predictions are hash-only dependencies, never input.
"""

import argparse
from collections import defaultdict, deque
from contextlib import contextmanager
from copy import deepcopy
import importlib
import json
from pathlib import Path
import sys


OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "scripts"))
import run_capability_r5_quota_schedule as quota
from finagent_v11.structured_cloud_r4 import canonical_hash, linker_wire_schema
from finagent_v11.storage import write_json

outcome = quota.outcome
CLASSIFICATION = "RESUMED_SAME_TASK_EXACT_PROVIDER_TRANSCRIPT_NOT_ALL_NEW_API"
EXPECTED_SOURCE = OWN / "runs/capability_r5_outcomes_quota_20261021_b"
EXPECTED_SEAL = OWN / "runs/capability_r5_interrupted_audit_20261021_a/checkpoint_seal.json"
EXPECTED_SEAL_SHA256 = "6f84ba097e346822dff4bb60ddfb3ecafe5e5640d1c1822a43355a561d250123"
EXPECTED_PREREG_SHA256 = "14bb3929422a4b1f363812def8843de11ed5baa1bc0821647350271e3e1ca986"
EXPECTED_PIN_COUNTS = (43, 416)
POLICY_PATH = OWN / "configs/capability_r5.json"


def _text(call):
    payload = call.get("provider_response")
    outcome.require(isinstance(payload, dict), "successful provider payload absent")
    candidates = payload.get("candidates")
    outcome.require(isinstance(candidates, list) and len(candidates) == 1
                    and candidates[0].get("finishReason") == "STOP", "provider completion changed")
    parts = candidates[0].get("content", {}).get("parts")
    outcome.require(isinstance(parts, list) and len(parts) < 200, "provider parts truncation risk")
    values = []
    for part in parts:
        outcome.require(isinstance(part, dict), "invalid provider part")
        value = part.get("text", "")
        outcome.require(isinstance(value, str) and len(value) < 30000
                        and "[REDACTED_SECRET]" not in value and "[DEPTH_LIMIT]" not in value,
                        "provider text redaction or truncation risk")
        if not part.get("thought"):
            values.append(value)
    text = "".join(values)
    outcome.require(bool(text) and len(text) <= 60000, "invalid persisted provider text")
    return text


def prepare_checkpoint(checkpoint, source_attempt):
    """Seal-now validation and explicit preload; no source prediction parsing."""
    seal_path = outcome.safe(checkpoint)
    if seal_path.is_dir():
        seal_path /= "checkpoint_seal.json"
    source = outcome.safe(source_attempt)
    outcome.require(seal_path == EXPECTED_SEAL.resolve() and source == EXPECTED_SOURCE.resolve(),
                    "only fixed interrupted checkpoint paths are admitted")
    outcome.require(outcome.digest(seal_path) == EXPECTED_SEAL_SHA256, "fixed checkpoint seal hash drift")
    outcome.require(outcome.digest(source / "preregistration.json") == EXPECTED_PREREG_SHA256,
                    "fixed source preregistration hash drift")
    original_prereg = outcome.read_json(source / "preregistration.json")
    outcome.require(original_prereg.get("stage") == "PRE_GOLD"
                    and original_prereg.get("policy") == outcome.read_json(POLICY_PATH), "original policy drift")
    for label, count in zip(("implementation", "dependency"), EXPECTED_PIN_COUNTS):
        prior_pins = original_prereg.get(label + "_pins")
        outcome.require(isinstance(prior_pins, dict) and len(prior_pins) == count, "original " + label + " pin counts changed")
        for name, expected in prior_pins.items():
            path = outcome.safe(name)
            outcome.require(outcome.digest(path) == expected, "original " + label + " pin drift")
    seal = outcome.read_json(seal_path)
    outcome.require(outcome.safe(seal.get("source_attempt", "")) == source
                    and seal.get("sealed_now_not_historical_write") is True,
                    "checkpoint source/seal-now classification mismatch")
    artifacts = seal.get("artifacts")
    outcome.require(isinstance(artifacts, dict) and artifacts, "checkpoint artifact pins missing")
    pins, files = {str(seal_path): outcome.digest(seal_path)}, {}
    for relative, item in artifacts.items():
        path = outcome.inside(source, relative)
        outcome.require(isinstance(item, dict) and outcome.digest(path) == item.get("sha256")
                        and path.stat().st_size == item.get("size_bytes"), "checkpoint artifact drift: " + relative)
        pins[str(path)] = item["sha256"]
        if path.parent == source / "cloud" and (path.name.startswith("request_") or path.name.startswith("call_")):
            files[path.name] = path.read_bytes()
    outcome.require(pins.get(str(source / "preregistration.json")) == seal.get("preregistration_sha256"),
                    "checkpoint preregistration drift")
    requests = sorted((json.loads(value) for name, value in files.items() if name.startswith("request_")),
                      key=lambda row: row["request_index"])
    calls = sorted((json.loads(value) for name, value in files.items() if name.startswith("call_")),
                   key=lambda row: row["call_index"])
    count, call_count = seal.get("terminal_receipt_count"), seal.get("network_calls")
    outcome.require(type(count) is int and count > 0 and type(call_count) is int
                    and len(requests) == count and len(calls) == call_count,
                    "checkpoint receipt counts mismatch")
    outcome.require([row.get("request_index") for row in requests] == list(range(1, count + 1))
                    and [row.get("call_index") for row in calls] == list(range(1, call_count + 1)),
                    "checkpoint receipt sequence gap")
    grouped = defaultdict(list)
    for call in calls:
        grouped[call["request_index"]].append(call)
    cached, last_total = {}, 0
    for row in requests:
        index, status, fingerprint = row["request_index"], row.get("status"), row.get("request_sha256")
        attempts = grouped[index]
        outcome.require(row.get("circuit_open") is False and row.get("network_attempt_count") == len(attempts)
                        and row.get("network_calls_total") == last_total + len(attempts),
                        "checkpoint request attempt accounting changed")
        last_total += len(attempts)
        outcome.require(all(call.get("request_sha256") == fingerprint and call.get("stage") == row.get("stage")
                            and call.get("requested_model") == row.get("requested_model")
                            and call.get("network_attempt_started") is True for call in attempts),
                        "checkpoint call/request fingerprint mismatch")
        outcome.require([call.get("attempt") for call in attempts] == list(range(1, len(attempts) + 1))
                        and len(attempts) <= 2, "checkpoint attempt order mismatch")
        if status == "EXACT_REQUEST_CACHE_HIT":
            outcome.require(not attempts and fingerprint in cached
                            and row.get("cache_source") == cached[fingerprint][1], "checkpoint cache lineage mismatch")
            row["_replay_text"] = cached[fingerprint][0]
        elif status == "COMPLETE_PENDING_VALIDATION":
            outcome.require(attempts and attempts[-1].get("status") == status
                            and attempts[-1].get("http_status") == 200
                            and row.get("actual_model_version") == attempts[-1].get("actual_model_version"),
                            "checkpoint successful terminal call mismatch")
            row["_replay_text"] = _text(attempts[-1])
            cached[fingerprint] = (row["_replay_text"], index)
        else:
            outcome.require(False, "unregistered checkpoint terminal status")
    orphan_index = seal.get("orphan_request_index")
    orphan = grouped.get(orphan_index, [])
    outcome.require(orphan_index == count + 1 and len(orphan) == 1
                    and orphan[0].get("attempt") == 1 and orphan[0].get("http_status") == 429
                    and orphan[0].get("status") == "HTTP_FAILURE" and orphan[0].get("retryable") is True
                    and orphan[0].get("call_index") == call_count == last_total + 1
                    and {index for index, attempts in grouped.items() if attempts}
                        == set(range(1, count + 2)) - {row["request_index"] for row in requests
                                                     if row["status"] == "EXACT_REQUEST_CACHE_HIT"},
                    "checkpoint orphan interruption boundary mismatch")
    return {"seal_path": seal_path, "seal": seal, "source": source, "pins": pins, "original_prereg": original_prereg,
            "files": files, "requests": requests, "calls": calls, "grouped": dict(grouped), "orphan": orphan[0]}


def checkpoint_addendum(prepared):
    seal = prepared["seal"]
    return {"schema_version": "same_task_checkpoint_resume_r5_v1", "classification": CLASSIFICATION,
            "checkpoint_seal": str(prepared["seal_path"]), "checkpoint_seal_sha256": prepared["pins"][str(prepared["seal_path"])],
            "source_attempt": str(prepared["source"]), "source_pins": prepared["pins"],
            "sealed_now_not_historical_write": True, "original_terminal_request_count": seal["terminal_receipt_count"],
            "original_network_calls": seal["network_calls"], "interrupted_request_index": seal["orphan_request_index"],
            "interrupted_request_not_retried": True, "original_network_budget_including_retained_calls": 1200,
            "source_predictions_used_as_inference_input": False, "fresh_deterministic_embeddings_on_resume": True,
            "transcript_preloaded_before_guard": True, "preload_content_scope": "PINNED_CLOUD_RECEIPTS_ONLY",
            "original_segment_observed_gold_reads": None,
            "original_segment_audit_limitation": "Original process event log was not persisted; pinned flow and receipts do not recover it.",
            "resumed_segment_gold_reads_claim_scope": "NEW_PROCESS_GUARD_ONLY",
            "scientific_policy_unchanged": True, "api_calls_for_replayed_requests": 0,
            "retained_errors_not_repaired": True, "replay_request_order_and_payload_hashes_required": True,
            "original_runner_gemini_calls_field_scope": "RETAINED_PLUS_NEW_SAME_TASK_CALLS",
            "original_runner_network_events_field_scope": "NEW_PROCESS_ONLY",
            "completion_receipt": "checkpoint_resume_completion.json"}


def verify_resume_completion(output, prepared):
    output = Path(output).resolve()
    completion = outcome.read_json(output / "checkpoint_resume_completion.json")
    count, retained = prepared["seal"]["terminal_receipt_count"], prepared["seal"]["network_calls"]
    outcome.require(completion.get("all_original_requests_replayed") is True
                    and completion.get("replayed_request_count") == count
                    and completion.get("retained_network_calls") == retained
                    and completion.get("original_segment_observed_gold_reads") is None,
                    "checkpoint completion declaration missing or changed")
    for name, value in prepared["files"].items():
        outcome.require((output / "cloud" / name).read_bytes() == value, "original cloud bytes changed")
    orphan = outcome.read_json(output / "cloud" / f"request_{count + 1:04d}.json")
    outcome.require(orphan.get("request_index") == count + 1
                    and orphan.get("request_sha256") == prepared["orphan"]["request_sha256"]
                    and orphan.get("status") == "TRANSPORT_FAILED" and orphan.get("error_type") == "ValueError"
                    and orphan.get("network_attempt_count") == 1 and orphan.get("network_calls_total") == retained
                    and orphan.get("interrupted_request_not_retried") is True,
                    "interrupted request failure was changed or retried")
    calls = sorted((outcome.read_json(path) for path in (output / "cloud").glob("call_*.json")),
                   key=lambda row: row["call_index"])
    total = len(calls)
    outcome.require([row.get("call_index") for row in calls] == list(range(1, total + 1))
                    and retained <= total <= 1200 and completion.get("cumulative_network_calls") == total
                    and completion.get("new_process_network_calls") == total - retained
                    and all(row.get("request_index", 0) > count + 1 for row in calls[retained:]),
                    "resume network attempt sequence/budget changed")
    requests = sorted((outcome.read_json(path) for path in (output / "cloud").glob("request_*.json")),
                      key=lambda row: row["request_index"])
    outcome.require([row.get("request_index") for row in requests] == list(range(1, len(requests) + 1))
                    and completion.get("total_logical_requests") == len(requests)
                    and completion.get("replayed_cache_hits") == sum(row.get("status") == "EXACT_REQUEST_CACHE_HIT"
                                                                    for row in prepared["requests"]),
                    "resume request sequence/cache accounting changed")
    by_request = {row["request_index"]: row for row in requests}
    for call in calls[retained:]:
        receipt = by_request.get(call["request_index"], {})
        outcome.require(receipt.get("request_sha256") == call.get("request_sha256")
                        and receipt.get("stage") == call.get("stage")
                        and receipt.get("requested_model") == call.get("requested_model"),
                        "new call/request fingerprints changed")
    return completion


class CheckpointResumeCloud(quota.QuotaScheduleCloud):
    def __init__(self, *args, checkpoint, **kwargs):
        super().__init__(*args, **kwargs)
        self._checkpoint, self._quarantined, self._resume_live = checkpoint, False, False
        self._resume_count = checkpoint["seal"]["terminal_receipt_count"]
        for name, value in checkpoint["files"].items():
            (self.directory / name).write_bytes(value)
        write_json(self.directory.parent / "cloud_resume_provenance.json", {
            **checkpoint_addendum(checkpoint), "new_network_calls_for_replayed_requests": 0,
            "original_call_and_request_receipts_copied_byte_exact": True,
            "latency_of_replayed_requests_is_not_new_api_latency": True})

    def _mismatch(self, condition, message):
        if self._quarantined or not condition:
            self._quarantined = True
            raise RuntimeError("R5_CHECKPOINT_TRANSCRIPT_MISMATCH: " + message)

    def _fold_calls(self, calls):
        for call in calls:
            status = call.get("http_status")
            if status is not None:
                self.consecutive_429 = self.consecutive_429 + 1 if status == 429 else 0

    def assert_resume_complete(self):
        self._mismatch(self._resume_live and self.requests >= self._resume_count + 1,
                       "incomplete transcript cannot be locked")
        write_json(self.directory.parent / "checkpoint_resume_completion.json", {
            "classification": CLASSIFICATION, "all_original_requests_replayed": True,
            "replayed_request_count": self._resume_count,
            "interrupted_request_materialized_as_failure": True,
            "retained_network_calls": self._checkpoint["seal"]["network_calls"],
            "cumulative_network_calls": self.calls,
            "new_process_network_calls": self.calls - self._checkpoint["seal"]["network_calls"],
            "total_logical_requests": self.requests,
            "replayed_cache_hits": sum(row["status"] == "EXACT_REQUEST_CACHE_HIT"
                                       for row in self._checkpoint["requests"]),
            "source_predictions_used_as_inference_input": False,
            "original_segment_observed_gold_reads": None,
            "network_call_fields_in_replayed_predictions_include_original_same_task_segment": True,
            "elapsed_latencies_in_new_prediction_files_are_resumed_process_not_original_live_api_latency": True})
        verify_resume_completion(self.directory.parent, self._checkpoint)

    def propose(self, *, stage, system_prompt, user_prompt, response_schema):
        self._mismatch(not self._quarantined, "transport is quarantined")
        index = self.requests + 1
        if index > self._resume_count + 1:
            self._mismatch(self._resume_live, "live boundary not verified")
            return super().propose(stage=stage, system_prompt=system_prompt, user_prompt=user_prompt,
                                   response_schema=response_schema)
        request = {"stage": stage, "model": self.model, "system_prompt": system_prompt,
                   "user_prompt": user_prompt, "response_schema": response_schema,
                   "temperature": 0, "max_output_tokens": 8192}
        fingerprint = canonical_hash(request)
        expected = (self._checkpoint["requests"][index - 1] if index <= self._resume_count
                    else self._checkpoint["orphan"])
        self._mismatch(expected.get("request_index") == index and expected.get("request_sha256") == fingerprint
                       and expected.get("stage") == stage and expected.get("requested_model") == self.model,
                       "request order/model/payload changed")
        if index <= self._resume_count:
            wire_schema = linker_wire_schema(response_schema) if stage == "metric_link" else response_schema
            hashes = {"system_prompt_sha256": canonical_hash(system_prompt), "user_prompt_sha256": canonical_hash(user_prompt),
                      "schema_sha256": canonical_hash(response_schema), "application_schema_sha256": canonical_hash(response_schema),
                      "wire_schema_sha256": canonical_hash(wire_schema)}
            self._mismatch(all(expected.get(key) == value for key, value in hashes.items())
                           and expected.get("temperature") == 0 and expected.get("max_output_tokens") == 8192,
                           "request component hashes changed")
            calls = self._checkpoint["grouped"].get(index, [])
            self._fold_calls(calls)
            self.requests, self.calls = index, expected["network_calls_total"]
            text = expected["_replay_text"]
            if expected["status"] == "EXACT_REQUEST_CACHE_HIT":
                self._mismatch(fingerprint in self.cache and self.cache[fingerprint] == (text, expected["cache_source"]),
                               "replayed cache state diverged")
                self.cache_hits += 1
            else:
                self.cache[fingerprint] = (text, index)
            return text
        self.requests, self.calls = index, self._checkpoint["seal"]["network_calls"]
        self._fold_calls([expected])
        self._mismatch(self.consecutive_429 == 1, "orphan 429/circuit state changed")
        metadata = expected.get("operational_transport", {})
        delay = max(metadata.get("retry_info_seconds", 0), metadata.get("retry_after_seconds", 0),
                    metadata.get("global_cooldown_seconds", 0))
        self._quota_cooldown_until = self.clock() + delay
        self._quota_starts, self.last_call_started = deque([self.clock()]), self.clock()
        write_json(self.directory / f"request_{index:04d}.json", {
            "request_index": index, "stage": stage, "requested_model": self.model,
            "request_sha256": fingerprint, "status": "TRANSPORT_FAILED", "error_type": "ValueError",
            "disposition": "INTERRUPTION_REQUEST_WALL_EXPIRED_NO_RETRY", "network_attempt_count": 1,
            "network_calls_total": self.calls, "circuit_open": False,
            "interrupted_request_not_retried": True, "classification": CLASSIFICATION,
            "original_terminal_receipt_absent": True, "original_monotonic_request_start_unavailable": True,
            "post_resume_conservative_cooldown_seconds": delay, "secret_persisted": False})
        self._resume_live = True
        raise ValueError("R5_INTERRUPTED_REQUEST_WALL_EXPIRED_NO_RETRY")

    async def _post(self, body, call, remaining):
        self._mismatch(self._resume_live and self.requests > self._resume_count + 1,
                       "new network before entire checkpoint boundary")
        return await super()._post(body, call, remaining)


def adapter_implementation_pins(project):
    path = Path(project).resolve() / "finagent_v1_1/scripts" / Path(__file__).name
    return {str(path): outcome.digest(path)}


@contextmanager
def runner_bindings(runner, project, prepared):
    originals = (runner.verify_baseline_reference, runner.implementation_pins, runner.source_dependencies,
                 runner.r4.StructuredCloudR4, runner._project_controls)
    reference, pins, sources, _class, project_controls = originals
    active = {}

    def new_reference(given_project, baseline):
        admitted = reference(given_project, baseline)
        outcome.require(outcome.canonical(admitted) == outcome.canonical(prepared["original_prereg"].get("baseline_reference")),
                        "original checkpoint baseline reference changed")
        return {**admitted, "checkpoint_resume_addendum": checkpoint_addendum(prepared)}

    def new_sources(given_project, baseline):
        contexts, dependencies, source, ref = sources(given_project, baseline)
        return contexts, {**dependencies, **prepared["pins"]}, source, ref

    def new_class(*args, **kwargs):
        client = CheckpointResumeCloud(*args, checkpoint=prepared, **kwargs)
        active["cloud"] = client
        return client

    def guarded_controls(*args, **kwargs):
        if "cloud" not in active:
            raise RuntimeError("R5_CHECKPOINT_TRANSCRIPT_MISMATCH: cloud boundary absent")
        active["cloud"].assert_resume_complete()
        return project_controls(*args, **kwargs)

    runner.verify_baseline_reference = new_reference
    runner.implementation_pins = lambda: {**pins(), **adapter_implementation_pins(project)}
    runner.source_dependencies, runner.r4.StructuredCloudR4 = new_sources, new_class
    runner._project_controls = guarded_controls
    try:
        yield
    finally:
        (runner.verify_baseline_reference, runner.implementation_pins, runner.source_dependencies,
         runner.r4.StructuredCloudR4, runner._project_controls) = originals


def evaluator_verify_reference(project, prereg, dependencies, questions, controls):
    registered = prereg.get("baseline_reference", {}).get("checkpoint_resume_addendum")
    outcome.require(isinstance(registered, dict), "checkpoint resume addendum missing")
    prepared = prepare_checkpoint(registered.get("checkpoint_seal", ""), registered.get("source_attempt", ""))
    outcome.require(outcome.canonical(registered) == outcome.canonical(checkpoint_addendum(prepared)),
                    "checkpoint resume registration changed")
    outcome.require(all(prereg.get("implementation_pins", {}).get(path) == value
                        for path, value in adapter_implementation_pins(project).items()), "resume adapter was not pinned")
    roots = {Path(path).resolve().parent.parent for path in controls.values()}
    outcome.require(len(roots) == 1, "resume control roots mismatch")
    verify_resume_completion(next(iter(roots)), prepared)
    original = deepcopy(prereg)
    del original["baseline_reference"]["checkpoint_resume_addendum"]
    result = quota.evaluator_verify_reference(project, original, dependencies, questions, controls)
    return {**result, "checkpoint_resume_addendum": registered}


def run_stage(project, output, baseline, stage, checkpoint, source_attempt):
    outcome.verify_core_sources(project)
    prepared = prepare_checkpoint(checkpoint, source_attempt)
    if stage == "evaluate":
        prereg = outcome.read_json(Path(output).resolve() / "preregistration.json")
        outcome.require(outcome.safe(baseline) == outcome.safe(prereg.get("baseline_reference", {}).get("path", "")),
                        "CLI baseline differs from preregistered reference")
        outcome.require(outcome.canonical(prereg.get("baseline_reference", {}).get("checkpoint_resume_addendum"))
                        == outcome.canonical(checkpoint_addendum(prepared)), "CLI checkpoint differs from preregistration")
        evaluator = importlib.import_module("evaluate_capability_r5")
        original = evaluator.verify_baseline_reference
        evaluator.verify_baseline_reference = evaluator_verify_reference
        try:
            return evaluator.evaluate(project, output)
        finally:
            evaluator.verify_baseline_reference = original
    outcome.require(stage in {"preflight", "predict"}, "unsupported checkpoint stage")
    runner = importlib.import_module("run_capability_r5")
    with outcome.runner_bindings(runner, project), quota.runner_bindings(runner, project), runner_bindings(runner, project, prepared):
        result = getattr(runner, stage)(project, output, baseline)
    return {**result, "checkpoint_classification": CLASSIFICATION}


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, default=OWN.parent)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--source-attempt", type=Path, required=True)
    parser.add_argument("--stage", choices=("preflight", "predict", "evaluate"), required=True)
    args = parser.parse_args(argv)
    return run_stage(args.project_root, args.output, args.baseline, args.stage, args.checkpoint, args.source_attempt)


if __name__ == "__main__":
    print(json.dumps(main(), ensure_ascii=False, indent=2))
