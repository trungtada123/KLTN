"""Thu moi 200 outcomes bang production verbalizer frozen, truoc joint lock."""

import argparse
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import importlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import re
import sys
import tempfile
import time
from urllib.parse import urlsplit


OWN = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
initial_cache = OWN / ".runtime_cache"
initial_cache.mkdir(exist_ok=True)
sys.pycache_prefix = tempfile.mkdtemp(prefix="row_verbalization_bootstrap_", dir=initial_cache)
sys.path.insert(0, str(OWN / "src"))
sys.path.insert(0, str(OWN / "scripts"))

import measure_source_row_description as measure
import continue_baseline_outcomes_r5 as outcomes
import run_live_baseline_r5 as live
from finagent_v11.baseline import project_saved_record
from finagent_v11.frozen_generation_r5 import generate_frozen_plans
from finagent_v11.frozen_reference_r5 import verify_frozen_package
from finagent_v11.storage import digest, read_json, read_jsonl, write_json, write_jsonl


DATASETS = measure.DATASETS
ARMS = measure.ARMS
RUN_ORDER = (("sawaco_dev", "control"), ("acb_dev2", "row_description"),
             ("sawaco_dev", "row_description"), ("acb_dev2", "control"))
SOURCE = OWN / "runs/source_row_description_20261022_a"
SOURCE_LOCK_SHA256 = "c198fb559634dac365ef8caf92e9e1f077369876b253105c53b647d985b0825c"
PROTOCOL = OWN / "docs/source_row_verbalization_protocol_20261022.md"
EVALUATOR = OWN / "scripts/evaluate_source_row_verbalization.py"
CLASSIFICATION = "FRESH_200_FROZEN_PRODUCTION_VERBALIZATIONS_ON_LOCKED_RESEARCH_BACKEND_NOT_END_TO_END"
BACKEND_FILES = ("structure_candidates.jsonl", "atomic_rankings.jsonl", *measure.LAYER_FILES)
POLICY = {"classification": CLASSIFICATION, "datasets": list(DATASETS), "arms": list(ARMS),
    "qa_count_per_set": 50, "terminal_outcomes_required": 200, "run_order": [list(x) for x in RUN_ORDER],
    "generation": "EXACT_FROZEN_PRODUCTION_CELL18", "fresh_generation_each_arm": True,
    "same_saw_plans_shared_answers": False, "joint_lock_before_gold": True,
    "api_parse_failures_retained_in_full_denominator": True, "selective_retry": False,
    "json_repair": False, "added_retries": 0, "guard": "DIAGNOSTIC_ONLY",
    "operational_schedule": {"rolling_requests": 12, "rolling_seconds": 60,
        "minimum_interval_seconds": 5.2, "max_actual_http_calls": 1200,
        "max_wall_seconds": 3600, "server_cooldown": "MAX_RETRY_INFO_AND_RETRY_AFTER",
        "token_policy": "ACTUAL_USAGE_TELEMETRY_ONLY_NO_ESTIMATES"},
    "semantic_accuracy": None, "production_release_approved": False,
    "new_raw_retrieval": False, "new_atomic_scoring": False, "new_embeddings": False}
ADAPTER_HASHES = {
    "evaluate_live_baseline_r5_research_inputs_addendum.py": "b539c3ea80ba52b2fe4281bd64b02ffa5ae8c2fbb3277dcc8beabba47ef81afb",
    "evaluate_live_baseline_r5_table_container_addendum.py": "c818b00ad6112ac745d224ff15e8a5b874a03a5c5e18aac310c3caa83fdc906e"}


def require(condition, message):
    if not condition:
        raise ValueError("SOURCE_ROW_VERBALIZATION: " + message)


class GenerationBoundaryFailure(BaseException):
    """Isolation failures must not be swallowed as ordinary provider errors."""


def now():
    return datetime.now(timezone.utc).isoformat()


def local_path(value):
    text = str(value).replace("\\", "/")
    if os.name == "nt" and re.match(r"^/mnt/[a-zA-Z]/", text):
        text = text[5] + ":/" + text[7:]
    elif os.name != "nt" and re.match(r"^[a-zA-Z]:/", text):
        text = "/mnt/" + text[0].lower() + text[2:]
    return Path(text).resolve()


def boundary(output):
    output = Path(output)
    output = (OWN / output).resolve() if not output.is_absolute() else output.resolve()
    require(output.parent == OWN / "runs" and output.name.startswith("source_row_verbalization_"), "output boundary")
    return output


def _sealed_path(root, relative, pin):
    path = (root / relative).resolve()
    require(not Path(relative).is_absolute() and path != root and path.is_relative_to(root)
        and not measure.sensitive_path(path) and not path.is_symlink(), "unsafe backend artifact")
    require(isinstance(pin, dict) and digest(path) == pin.get("sha256")
        and path.stat().st_size == pin.get("size_bytes"), "backend artifact drift: " + relative)
    return path


def load_locked_backend(project_root=OWN.parent, source=SOURCE):
    """Doc metadata va intermediate da khoa; khong doc Gold/final answers cu."""
    project, source = Path(project_root).resolve(), local_path(source)
    require(project == OWN.parent and source == SOURCE.resolve(), "accepted backend boundary")
    lock_path, prereg_path, access_path = [source / name for name in
        ("prediction_lock.json", "preregistration.json", "access_log.json")]
    require(digest(lock_path) == SOURCE_LOCK_SHA256, "accepted backend lock drift")
    lock = read_json(lock_path)
    require(lock.get("PREDICTIONS_LOCKED") is True and lock.get("gold_reads_before_lock") == 0
        and lock.get("classification") == measure.CLASSIFICATION, "backend isolation lock invalid")
    require(digest(prereg_path) == lock.get("preregistration_sha256")
        and digest(access_path) == lock.get("access_log_sha256"), "backend metadata drift")
    prereg, access = read_json(prereg_path), read_json(access_path)
    require(access.get("gold_content_reads") == 0 and access.get("denied_events") == [], "backend access invalid")
    inputs = {str(lock_path): SOURCE_LOCK_SHA256, str(prereg_path): digest(prereg_path), str(access_path): digest(access_path)}
    for relative, pin in lock.get("attempt_artifacts", {}).items():
        inputs[str(_sealed_path(source, relative, pin))] = pin["sha256"]
    require(len(lock.get("attempt_artifacts", {})) == 39, "backend artifact matrix changed")
    frozen, frozen_pins = verify_frozen_package(project)
    inputs[str(frozen / "FINAL_PIPELINE_MANIFEST.json")] = digest(frozen / "FINAL_PIPELINE_MANIFEST.json")
    inputs.update({str(frozen / name): expected for name, expected in frozen_pins.items()})
    implementation = {str(local_path(name)): expected for name, expected in prereg["implementation_pins"].items()}
    measure.verify_pins(implementation)
    contexts, qa_ids = {}, {}
    for dataset in DATASETS:
        questions = read_jsonl(source / dataset / "questions.jsonl")
        require(measure.questions_from_raw(questions) == questions, "backend question schema")
        qa_ids[dataset] = [row["qa_id"] for row in questions]
        context = prereg["datasets"][dataset]
        paths = {}
        for name in ("upstream/tables_reconstructed.json", "upstream/chunks_c1.jsonl",
                     "upstream/source_registry.jsonl", "upstream/document_manifest.json"):
            path = local_path(context["paths"][name])
            expected = prereg["input_pins"].get(context["paths"][name])
            require(expected and not measure.sensitive_path(path) and digest(path) == expected,
                "canonical source dependency drift")
            inputs[str(path)] = expected
            paths[name] = str(path)
        paths["raw_top5.jsonl"] = str(source / dataset / "raw_top5.jsonl")
        contexts[dataset] = {"paths": paths, "gold_path": str(local_path(context["gold_path"])),
            "gold_sha256": context["gold_sha256"], "source_document_id": context["source_document_id"]}
        for arm in ARMS:
            for name in BACKEND_FILES:
                rows = read_jsonl(source / dataset / arm / name)
                measure.validate_layers(rows, questions, name)
            plans = read_jsonl(source / dataset / arm / "structured_answer_plans.jsonl")
            require(len(plans) == 50, "backend plans incomplete")
    measure.validate_arm_matrix(lock["backend_result_sets"], qa_ids)
    return {"source": source, "lock": lock, "preregistration": prereg, "inputs": inputs,
        "implementation_pins": implementation, "frozen_root": frozen, "frozen_pins": frozen_pins,
        "datasets": contexts, "qa_ids": qa_ids,
        "backend_gate_reference": {"status": "PASS_PREVIOUSLY_REPORTED_RESEARCH_GATE",
            "path": str(OWN / "runs/source_row_description_20261022_eval_addendum_a/evaluation/report_manifest.json"),
            "metadata_only_not_inference_input": True, "report_content_read_in_generation": False}}


def implementation_pins():
    paths = {Path(__file__).resolve(), PROTOCOL, EVALUATOR,
        OWN / "scripts/measure_source_row_description.py", OWN / "scripts/source_row_description.py",
        OWN / "scripts/continue_baseline_outcomes_r5.py", OWN / "scripts/resume_live_baseline_r5.py",
        OWN / "scripts/verify_live_baseline_checkpoint_r5.py", OWN / "scripts/run_live_baseline_r5.py",
        OWN / "scripts/run_capability_r2.py"}
    paths.update((OWN / "src").rglob("*.py"))
    for name, expected in ADAPTER_HASHES.items():
        path = OWN / "scripts" / name
        require(digest(path) == expected, "accepted evaluation adapter drift")
        paths.add(path)
    return {str(path): digest(path) for path in sorted(paths)}


def merge_pins(*groups):
    result = {}
    for group in groups:
        for name, expected in group.items():
            require(name not in result or result[name] == expected, "conflicting expected pins")
            result[name] = expected
    return result


class GenerationGuard(measure.PolicyGuard):
    """Cho phep socket chi trong original requests; luon cam child processes."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.active_http = False
        self.network_events = []

    def network(self, event, args):
        socket_events = {"socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.sendmsg"}
        if event in {"subprocess.Popen", "os.system"} or (event in socket_events and not self.active_http):
            self.denied.append({"event": event, "reason": "OUTSIDE_FROZEN_HTTP_OR_CHILD_PROCESS"})
            raise PermissionError("network outside frozen HTTP and child processes disabled")
        if event in socket_events:
            self.network_events.append({"event": event, "inside_original_requests": True})


class RequestScheduler:
    """Chi thay thoi diem goi; khong them retry, sua request hay response."""

    def __init__(self, output, *, secret, guard=None, clock=time.monotonic, sleeper=time.sleep,
                 wall_clock=time.time, max_calls=1200, max_wall_seconds=3600):
        self.output, self.secret, self.guard = Path(output), secret, guard
        self.clock, self.sleeper, self.wall_clock = clock, sleeper, wall_clock
        self.max_calls, self.max_wall_seconds = max_calls, max_wall_seconds
        self.started, self.starts = clock(), deque()
        self.last_start, self.cooldown_until = None, 0
        self.actual_calls = self.observed_attempts = self.suppressed_attempts = 0
        self.circuit_open = False
        self.calls = []

    def _redact(self, value):
        if isinstance(value, str):
            return value.replace(self.secret, "[REDACTED]") if self.secret else value
        if isinstance(value, dict):
            return {str(key): self._redact(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._redact(item) for item in value]
        return value

    def snapshot(self):
        return {"classification": "OPERATIONS_ONLY_REQUEST_TIMING_AND_OBSERVATION",
            "observed_transport_attempts": self.observed_attempts, "actual_http_calls": self.actual_calls,
            "actual_http_calls_are_delegated_requests_not_socket_count": True,
            "suppressed_attempts": self.suppressed_attempts, "circuit_open": self.circuit_open,
            "elapsed_seconds": self.clock() - self.started, "calls": self.calls,
            "schedule": POLICY["operational_schedule"], "added_retries": 0,
            "request_payloads_headers_responses_modified": False, "secret_value_persisted": False}

    def _persist(self, receipt):
        directory = self.output / "http_calls"
        directory.mkdir(exist_ok=True)
        write_json(directory / f"call_{receipt['sequence']:04d}.json", self._redact(receipt))

    def _cooldown(self, response, payload):
        delay = 0.0
        header = getattr(response, "headers", {}).get("retry-after")
        if header:
            try:
                delay = max(0.0, float(header))
            except (TypeError, ValueError):
                try:
                    delay = max(0.0, parsedate_to_datetime(header).timestamp() - self.wall_clock())
                except (TypeError, ValueError, OverflowError):
                    pass
        error = payload.get("error", {}) if isinstance(payload, dict) else {}
        for detail in error.get("details", []) if isinstance(error, dict) else []:
            if isinstance(detail, dict) and str(detail.get("@type", "")).endswith("google.rpc.RetryInfo"):
                raw = detail.get("retryDelay")
                try:
                    seconds = float(str(raw).removesuffix("s")) if not isinstance(raw, dict) else (
                        float(raw.get("seconds", 0)) + float(raw.get("nanos", 0)) / 1e9)
                    delay = max(delay, seconds)
                except (TypeError, ValueError, OverflowError):
                    pass
        return max(0.0, delay)

    def call(self, method, original, *args, **kwargs):
        self.observed_attempts += 1
        url = str(args[0] if args else kwargs.get("url", ""))
        parsed = urlsplit(url)
        require(parsed.scheme == "https" and parsed.netloc == "generativelanguage.googleapis.com"
            and not parsed.query and not parsed.fragment and (method == "get" and parsed.path == "/v1beta/models"
            or method == "post" and re.fullmatch(r"/v1beta/models/[A-Za-z0-9._-]+:generateContent", parsed.path)),
            "unregistered production URL")
        current = self.clock()
        while self.starts and self.starts[0] <= current - 60:
            self.starts.popleft()
        wait_until = max(current, self.cooldown_until,
            self.last_start + 5.2 if self.last_start is not None else current,
            self.starts[0] + 60 if len(self.starts) >= 12 else current)
        reason = ("BUDGET" if self.actual_calls >= self.max_calls else
            "WALL" if wait_until - self.started >= self.max_wall_seconds else None)
        if self.circuit_open or reason:
            self.circuit_open = True
            self.suppressed_attempts += 1
            raise RuntimeError("FROZEN_OPERATIONAL_" + (reason or "CIRCUIT") + "_EXHAUSTED")
        delay = wait_until - current
        while delay > 0:
            self.sleeper(min(delay, 30))
            delay = wait_until - self.clock()
        started = self.clock()
        require(started - self.started < self.max_wall_seconds, "global wall budget")
        self.starts.append(started)
        self.last_start = started
        self.actual_calls += 1
        receipt = {"sequence": self.actual_calls, "method": method.upper(), "started_elapsed_seconds": started - self.started,
            "url": url, "requested_model": parsed.path.split("/models/", 1)[-1].split(":", 1)[0] if method == "post" else None,
            "timeout_seconds": kwargs.get("timeout"), "request_json_sha256": hashlib.sha256(
                json.dumps(kwargs["json"], ensure_ascii=False, sort_keys=True).encode()).hexdigest() if "json" in kwargs else None}
        self.calls.append(receipt)
        if self.guard:
            self.guard.active_http = True
        try:
            response = original(*args, **kwargs)
        except Exception as error:
            receipt["error_type"] = type(error).__name__
            raise
        else:
            try:
                receipt["http_status"] = response.status_code
                payload = response.json()
                if isinstance(payload, dict):
                    receipt["actual_model_version"] = self._redact(payload.get("modelVersion"))
                    receipt["usage_metadata"] = self._redact(payload.get("usageMetadata"))
                if response.status_code == 429:
                    cooldown = self._cooldown(response, payload)
                    self.cooldown_until = max(self.cooldown_until, self.clock() + cooldown)
                    receipt["provider_cooldown_seconds"] = cooldown
            except Exception as error:
                receipt["observation_error_type"] = type(error).__name__
            return response
        finally:
            if self.guard:
                self.guard.active_http = False
            receipt["elapsed_seconds"] = self.clock() - started
            self._persist(receipt)
            if self.guard and self.guard.denied:
                raise GenerationBoundaryFailure("GENERATION_ISOLATION_BOUNDARY_DENIED")


@contextmanager
def scheduled_requests(scheduler, requests_module=None):
    requests = requests_module or importlib.import_module("requests")
    original_get, original_post = requests.get, requests.post
    def get(*args, **kwargs):
        return scheduler.call("get", original_get, *args, **kwargs)
    def post(*args, **kwargs):
        return scheduler.call("post", original_post, *args, **kwargs)
    requests.get, requests.post = get, post
    try:
        yield
    finally:
        requests.get, requests.post = original_get, original_post


def validate_terminal_matrix(items, qa_ids):
    measure.validate_arm_matrix(items, qa_ids)
    for item in items:
        answers = item.get("answers")
        require(isinstance(answers, list) and len(answers) == 50
            and [row.get("qa_id") for row in answers] == item["qa_ids"], "terminal outcome matrix incomplete")
    return sum(len(item["answers"]) for item in items)


def read_backend_layers(directory):
    directory = Path(directory)
    records = {name: read_jsonl(directory / name) for name in BACKEND_FILES}
    records["raw_top5.jsonl"] = read_jsonl(directory.parent / "raw_top5.jsonl")
    return records


def _copy_backend(backend, output):
    source = backend["source"]
    for dataset in DATASETS:
        for name in ("questions.jsonl", "raw_top5.jsonl", "row_edits.jsonl"):
            target = output / dataset / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as handle:
                handle.write((source / dataset / name).read_bytes())
        for arm in ARMS:
            for name in (*BACKEND_FILES, "provenance.json"):
                target = output / dataset / arm / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as handle:
                    handle.write((source / dataset / arm / name).read_bytes())


def _project(directory, dataset_directory, plans, answers):
    candidates = {row["qa_id"]: row for row in read_jsonl(directory / "structure_candidates.jsonl")}
    rankings = {row["qa_id"]: row for row in read_jsonl(directory / "atomic_rankings.jsonl")}
    raw = {row["qa_id"]: row for row in read_jsonl(dataset_directory / "raw_top5.jsonl")}
    result = []
    for plan, answer in zip(plans, answers):
        qa_id = plan["qa_id"]
        row = project_saved_record(plan, answer, candidates[qa_id],
            {"raw_top5.jsonl": raw[qa_id], "atomic_rankings.jsonl": rankings[qa_id]})
        row["projection_classification"] = "FRESH_PROSE_ON_LOCKED_BACKEND_STRUCTURED_CLAIMS_NOT_FINAL_ANSWER_VERIFICATION"
        result.append(row)
    return result


def run(output, *, preflight=False):
    output, project = boundary(output), OWN.parent
    require(not output.exists(), "new append-only attempt required; no resume or selective retry")
    output.mkdir()
    guard = scheduler = None
    stage, items = "VERIFY_LOCKED_BACKEND", []
    secret = None
    try:
        backend = load_locked_backend(project)
        code = implementation_pins()
        code = merge_pins(backend["implementation_pins"], code)
        pins = merge_pins(backend["inputs"], code)
        runtime = {name: importlib.metadata.version(name) for name in ("requests", "urllib3", "certifi")}
        runtime.update(python=platform.python_version(), platform=sys.platform)
        # Credentials and dependency imports precede the active read boundary.
        requests = importlib.import_module("requests")
        if not preflight:
            secret = live.load_secret()
        guard = GenerationGuard(project, pins, output, read_roots=[Path(sys.prefix), Path(sys.base_prefix), OWN / ".venv",
            backend["frozen_root"] / ".venv"])
        guard.install()
        measure.verify_pins(pins, guard)
        prereg = {"timestamp": now(), "policy": POLICY, "backend_source": str(backend["source"]),
            "backend_lock_sha256": SOURCE_LOCK_SHA256, "input_pins": backend["inputs"],
            "implementation_pins": code, "datasets": backend["datasets"],
            "qa_ids": backend["qa_ids"], "runtime_versions": runtime,
            "source_backend_runtime_versions": backend["preregistration"]["runtime_versions"],
            "backend_gate_reference": backend["backend_gate_reference"],
            "previous_dev_gold_opened_in_prior_evaluation_process": True,
            "this_generation_process_gold_content_reads": 0, "gold_content_reads": 0,
            "fresh_final_generation_count_planned": 200, "secret_loaded_before_guard": not preflight,
            "secret_value_persisted": False, "preflight_only": preflight,
            "isolation_scope": "CLOSED_PYTHON_FLOW_NOT_OS_SANDBOX",
            "metadata_bootstrap_before_guard": "SEALED_BACKEND_METADATA_RUNTIME_REQUESTS_AND_SECRET_LOADER_ONLY"}
        _copy_backend(backend, output)
        write_json(output / "preregistration.json", prereg)
        pins[str(output / "preregistration.json")] = digest(output / "preregistration.json")
        if preflight:
            write_json(output / "preflight.json", {"status": "PREFLIGHT_ONLY_NO_API_NO_SECRET",
                "gold_content_reads": 0, "api_calls": 0, "new_generation_outcomes": 0,
                "all_four_backend_sets_verified": True})
            return {"status": "PREFLIGHT_ONLY_NO_API_NO_SECRET", "output": str(output)}
        scheduler = RequestScheduler(output, secret=secret, guard=guard)
        with scheduled_requests(scheduler, requests):
            for dataset, arm in RUN_ORDER:
                stage = "GENERATE_" + dataset + "_" + arm
                require(not scheduler.circuit_open, "operational circuit already open")
                directory = output / dataset / arm
                plans = read_jsonl(directory / "structured_answer_plans.jsonl")
                print("VERBALIZATION_SET", dataset, arm, "50", flush=True)
                guard.hash_only = True
                try:
                    generated = generate_frozen_plans(plans, directory / "generation",
                        project_root=project, api_key=secret)
                    outcomes.validate_outcomes(plans, generated["answers"])
                    bundle = outcomes.generation_bundle(project, output / dataset, arm, plans, seals={}, events=[])
                finally:
                    guard.hash_only = False
                require(bundle["answers"] == generated["answers"], "persisted outcomes changed")
                predictions = _project(directory, output / dataset, plans, generated["answers"])
                write_jsonl(directory / "predictions.jsonl", predictions)
                item = {"dataset": dataset, "arm": arm, "qa_count": 50, "qa_ids": backend["qa_ids"][dataset],
                    "path": str(directory / "predictions.jsonl"), "sha256": digest(directory / "predictions.jsonl"),
                    "generation_manifest_sha256": digest(directory / "generation/generation_manifest.json"),
                    "answers": generated["answers"], "outcome_counts": bundle["counts"],
                    "gemini_generation_complete": bundle["manifest"]["gemini_generation_complete"]}
                items.append(item)
                write_json(output / f"checkpoint_{len(items):02d}.json", {"completed_sets": [
                    {key: value for key, value in item.items() if key != "answers"} for item in items],
                    "operational_runtime": scheduler.snapshot(), "gold_content_reads": 0,
                    "selective_retry_performed": False})
        stage = "JOINT_LOCK_200"
        require(validate_terminal_matrix(items, backend["qa_ids"]) == 200, "joint outcomes incomplete")
        require(not scheduler.circuit_open, "operational budget exhausted; attempt remains blocked")
        measure.verify_pins(pins, guard)
        require(guard.gold_content_reads == 0 and guard.denied == [], "generation isolation gate failed")
        secret_bytes = secret.encode("utf-8")
        require(not any(secret_bytes in path.read_bytes() for path in output.rglob("*") if path.is_file()),
            "secret literal detected in own output; joint lock refused")
        secret = None
        write_json(output / "operational_runtime.json", scheduler.snapshot())
        counts = {dataset + "/" + arm: next(item["outcome_counts"] for item in items
            if item["dataset"] == dataset and item["arm"] == arm) for dataset, arm in RUN_ORDER}
        access = {"events": guard.events, "denied_events": guard.denied,
            "network_events": guard.network_events, "gold_content_reads": 0, "gold_reads_before_lock": 0,
            "fpt_content_reads": 0, "secret_value_persisted": False,
            "old_final_answers_read": False, "evaluation_content_read": False,
            "frozen_evaluator_source_reads": "HASH_ONLY_FOR_PACKAGE_INTEGRITY",
            "actual_http_calls": scheduler.actual_calls, "observed_transport_attempts": scheduler.observed_attempts}
        write_json(output / "access_log.json", access)
        artifacts = measure.artifact_pins(output)
        write_json(output / "prediction_lock.json", {"PREDICTIONS_LOCKED": True, "timestamp": now(),
            "classification": CLASSIFICATION, "qa_count": 200, "terminal_outcomes": 200,
            "gold_reads_before_lock": 0, "this_generation_process_gold_content_reads": 0,
            "backend_lock_sha256": SOURCE_LOCK_SHA256, "generation_outcomes_materialized": True,
            "all_generation_successful": all(item["gemini_generation_complete"] for item in items),
            "gemini_generation_complete": all(item["gemini_generation_complete"] for item in items),
            "result_sets": [{key: value for key, value in item.items() if key != "answers"} for item in items],
            "outcome_counts": counts, "attempt_artifacts": artifacts,
            "preregistration_sha256": digest(output / "preregistration.json"),
            "access_log_sha256": digest(output / "access_log.json"),
            "selective_retry_performed": False, "production_release_approved": False})
        return {"status": "PREDICTIONS_LOCKED_200_NOT_EVALUATED", "qa_count": 200,
            "gemini_generation_complete": all(item["gemini_generation_complete"] for item in items), "output": str(output)}
    except BaseException as error:
        if guard:
            guard.active_http = False
        write_json(output / "failure.json", {"status": "BLOCKED_INCOMPLETE_NOT_SCORED", "stage": stage,
            "error_type": type(error).__name__, "exception_message_persisted": False,
            "completed_sets": [{key: value for key, value in item.items() if key != "answers"} for item in items],
            "gold_content_reads": guard.gold_content_reads if guard else 0,
            "denied_events": guard.denied if guard else [], "secret_value_persisted": False,
            "operational_runtime": scheduler.snapshot() if scheduler else None})
        raise
    finally:
        secret = None
        if guard:
            guard.active_http = False
            guard.active = False


def verify_generation_lock(output, project_root=OWN.parent):
    """Verify full locked prediction matrix before any evaluator opens Gold."""
    output = boundary(output)
    require(not (output / "failure.json").exists() and not (output / "preflight.json").exists(), "failed/preflight attempt")
    prereg, lock, access = [read_json(output / name) for name in
        ("preregistration.json", "prediction_lock.json", "access_log.json")]
    require(prereg.get("policy") == POLICY and lock.get("classification") == CLASSIFICATION
        and lock.get("PREDICTIONS_LOCKED") is True and lock.get("qa_count") == lock.get("terminal_outcomes") == 200
        and lock.get("gold_reads_before_lock") == 0 and access.get("gold_content_reads") == 0
        and access.get("denied_events") == [] and prereg.get("backend_lock_sha256") == SOURCE_LOCK_SHA256
        and lock.get("backend_lock_sha256") == SOURCE_LOCK_SHA256, "joint lock policy invalid")
    require(digest(output / "preregistration.json") == lock.get("preregistration_sha256")
        and digest(output / "access_log.json") == lock.get("access_log_sha256"), "lock metadata drift")
    measure.verify_pins(prereg["input_pins"])
    measure.verify_pins(prereg["implementation_pins"])
    require(all(prereg["implementation_pins"].get(name) == expected for name, expected in implementation_pins().items()),
        "runner/evaluator/protocol not pinned before generation")
    measure.verify_artifact_pins(output, lock["attempt_artifacts"])
    backend, items, layers = load_locked_backend(project_root), [], {}
    for item in lock.get("result_sets", []):
        dataset, arm = item["dataset"], item["arm"]
        require(dataset in DATASETS and arm in ARMS, "unknown result set")
        directory = output / dataset / arm
        records = read_backend_layers(directory)
        plans = records["structured_answer_plans.jsonl"]
        bundle = outcomes.generation_bundle(project_root, output / dataset, arm, plans, seals={}, events=[])
        answers = bundle["answers"]
        predictions = read_jsonl(directory / "predictions.jsonl")
        require(predictions == _project(directory, output / dataset, plans, answers), "prediction projection changed")
        require(local_path(item["path"]) == directory / "predictions.jsonl"
            and digest(directory / "predictions.jsonl") == item["sha256"]
            and digest(directory / "generation/generation_manifest.json") == item["generation_manifest_sha256"], "result set pins drift")
        records["generation/final_answers.jsonl"] = answers
        records["predictions.jsonl"] = predictions
        layers[dataset, arm] = records
        items.append({**item, "answers": answers})
    require(validate_terminal_matrix(items, backend["qa_ids"]) == 200, "terminal outcomes incomplete")
    return {"preregistration": prereg, "lock": lock, "access": access,
        "items": items, "layers": layers, "backend": backend}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--stage", choices=("preflight", "predict"), default="predict")
    parser.add_argument("--preflight", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = run(args.output, preflight=args.preflight or args.stage == "preflight")
    except BaseException as error:
        print(json.dumps({"status": "BLOCKED_INCOMPLETE_NOT_SCORED", "error_type": type(error).__name__,
            "exception_message_persisted": False}), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
