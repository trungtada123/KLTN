"""Pilot DEV 8 cau x 4 arms; exact cell20 engine, khong cham Gold."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import importlib
import json
from pathlib import Path
import sys
import tempfile
import time


OWN = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
(OWN / ".runtime_cache").mkdir(exist_ok=True)
sys.pycache_prefix = tempfile.mkdtemp(prefix="source_cardinality_pilot_", dir=OWN / ".runtime_cache")
sys.path.insert(0, str(OWN / "scripts"))
sys.path.insert(0, str(OWN / "src"))

import measure_source_cardinality as offline
import source_row_s1_pilot as adapter
import run_source_row_verbalization as sealed
from finagent_v11.storage import digest, read_json, read_jsonl, write_json, write_jsonl


m = offline.m
PROTOCOL = OWN / "docs/source_cardinality_pilot_protocol_20261022.md"
EVALUATOR = OWN / "scripts/evaluate_source_cardinality_pilot.py"
BACKEND = OWN / "runs/source_cardinality_20261022_a"
CLASSIFICATION = "FRESH_32_CELL20_DIAGNOSTIC_OUTCOMES_ON_LOCKED_DEV_BACKEND_NOT_PRODUCTION"
POSITIONS = (1, 25, 41, 46)
COOLDOWN_RUN = OWN / "runs/source_row_verbalization_20261022_b"
COOLDOWN_PINS = {
    str(COOLDOWN_RUN / "preregistration.json"): "706d6b36c05c6c6a1598c5fec754fe5a1171d5b3bdd30ba99e216f3ba2d683eb",
    str(COOLDOWN_RUN / "http_calls/call_0131.json"): "0c5389d4ac848ec1b1fab9b9ffcb5980e08d9f5835ceafea753f29d397942958"}
POLICY = {"classification": CLASSIFICATION, "unique_questions": 8, "terminal_outcomes": 32,
    "arms": list(adapter.ARMS), "positions_one_based": list(POSITIONS),
    "selection": "FIXED_DEV_MECHANISM_DIAGNOSTIC_NOT_RANDOM_ACCURACY_SAMPLE",
    "engine": "EXACT_CELL20_ABLATION_ANSWER_ONLY_NOT_PRODUCTION_CELL18",
    "raw_arm": "NEW_RAW_TOP5_DIAGNOSTIC_NOT_HISTORICAL_S1",
    "model_selection": "ONE_STRICT_PREFERRED_MODEL_DISCOVERY_SHARED_ALL_ARMS",
    "max_actual_http_calls": 80, "max_wall_seconds": 900,
    "rolling_requests": 12, "rolling_seconds": 60, "minimum_interval_seconds": 5.2,
    "preserve_api_json_terminal_failures": True, "selective_rerun": False,
    "added_retries": 0, "added_json_repair": False, "key_rotation": False,
    "gold_before_joint_lock": False, "production_release_approved": False,
    "new_embeddings": False, "new_retrieval": False, "old_answers_reused": False}


class PilotBoundaryFailure(BaseException):
    """The frozen engine must not swallow a global operational boundary."""


def boundary(output):
    target = Path(output)
    target = (OWN / target).resolve() if not target.is_absolute() else target.resolve()
    m.require(target.parent == OWN / "runs" and target.name.startswith("source_cardinality_pilot_"),
              "pilot output boundary")
    return target


def selection_from_questions(rows_by_dataset):
    selected = []
    for dataset in m.DATASETS:
        rows = rows_by_dataset[dataset]
        m.require(m.questions_from_raw(rows) == rows, "canonical questions schema")
        for position in POSITIONS:
            selected.append({"dataset": dataset, "position_one_based": position, **rows[position - 1]})
    m.require(len(selected) == len({r["qa_id"] for r in selected}) == 8, "pilot unique questions")
    return selected


def run_order(selection):
    result = []
    for index, question in enumerate(selection):
        arms = list(adapter.ARMS[index % len(adapter.ARMS):] + adapter.ARMS[:index % len(adapter.ARMS)])
        result.extend({"dataset": question["dataset"], "qa_id": question["qa_id"], "arm": arm} for arm in arms)
    return result


def validate_terminal_matrix(rows, order):
    m.require(isinstance(rows, list) and len(rows) == len(order) == 32, "32 terminal outcomes required")
    expected = [(r["dataset"], r["qa_id"], r["arm"]) for r in order]
    actual = [(r.get("dataset"), r.get("qa_id"), r.get("arm")) for r in rows]
    m.require(actual == expected and len(set(actual)) == 32, "terminal outcome order/matrix differs")
    models = {r.get("selected_model") for r in rows}
    m.require(len(models) == 1 and None not in models, "same selected model required")
    for row in rows:
        raw = row.get("historical_output")
        m.require(isinstance(raw, dict) and raw.get("qa_id") == row["qa_id"]
            and raw.get("model") == row["selected_model"] and raw.get("api_ok") in (True, False)
            and isinstance(raw.get("answer_text"), str)
            and row.get("terminal_status") in {"ANSWERED", "EMPTY", "API_FAILURE", "PARSE_FAILURE"},
            "invalid preserved frozen terminal output")
        m.require(row.get("test_double") is False and row.get("json_repair_added") is False
            and row.get("production_guard_used") is False, "non-live or changed answer contract")
    return len(rows)


def cooldown_receipt(pins=COOLDOWN_PINS, wall_time=None):
    """Only the old preregistration and call131 receipt; never old answers."""
    names = list(pins)
    m.require(len(names) == 2, "cooldown evidence requires two pinned metadata files")
    for name, expected in pins.items():
        m.require(digest(name) == expected, "cooldown evidence drift")
    prereg_path = next(Path(name) for name in names if Path(name).name == "preregistration.json")
    receipt_path = next(Path(name) for name in names if Path(name).name == "call_0131.json")
    prereg, receipt = read_json(prereg_path), read_json(receipt_path)
    m.require(receipt.get("http_status") == 429 and receipt.get("sequence") == 131,
              "cooldown source is not the accepted HTTP429 receipt")
    start = datetime.fromisoformat(prereg["timestamp"]).timestamp()
    estimated_response = start + float(receipt["started_elapsed_seconds"]) + float(receipt["elapsed_seconds"])
    conservative_response = max(estimated_response, receipt_path.stat().st_mtime)
    deadline = conservative_response + float(receipt["provider_cooldown_seconds"])
    current = time.time() if wall_time is None else wall_time
    return {"source_pins": dict(pins), "http_status": 429,
        "provider_cooldown_seconds": receipt["provider_cooldown_seconds"],
        "conservative_response_utc": datetime.fromtimestamp(conservative_response, timezone.utc).isoformat(),
        "not_before_utc": datetime.fromtimestamp(deadline, timezone.utc).isoformat(),
        "checked_at_utc": datetime.fromtimestamp(current, timezone.utc).isoformat(),
        "remaining_seconds": max(0, deadline - current), "provider_quota_type": "UNKNOWN",
        "timestamp_basis": "MAX_PREREG_PLUS_MONOTONIC_ELAPSED_AND_RECEIPT_FILESYSTEM_MTIME_CONSERVATIVE",
        "no_old_answers_read": True, "no_quota_reset_assumption": True}


class StrictPilotScheduler(sealed.RequestScheduler):
    def __init__(self, output, *, secret, **kwargs):
        super().__init__(output, secret=secret, max_calls=80, max_wall_seconds=900, **kwargs)

    def call(self, method, original, *args, **kwargs):
        try:
            return super().call(method, original, *args, **kwargs)
        except (RuntimeError, ValueError) as error:
            raise PilotBoundaryFailure("PILOT_OPERATIONAL_OR_REQUEST_BOUNDARY_STOP") from error

    def snapshot(self):
        value = super().snapshot()
        value["schedule"] = {"rolling_requests": 12, "rolling_seconds": 60,
            "minimum_interval_seconds": 5.2, "max_actual_http_calls": 80,
            "max_wall_seconds": 900, "server_cooldown": "MAX_RETRY_INFO_AND_RETRY_AFTER"}
        value["budget_boundary_is_base_exception"] = True
        value["max_wall_budget_bounds_request_start_not_inflight_request_timeout"] = True
        return value


def backend_inputs(backend):
    backend = offline.boundary(backend)
    prereg, lock = offline.verify_lock(backend)
    pins = {str(backend / name): digest(backend / name)
            for name in ("prediction_lock.json", "preregistration.json", "access_log.json")}
    for name, pin in lock["attempt_artifacts"].items():
        path = (backend / name).resolve()
        m.require(path.is_relative_to(backend) and not m.sensitive_path(path), "unsafe backend artifact")
        pins[str(path)] = pin["sha256"]
    pins = sealed.merge_pins(pins, prereg["input_pins"])
    return backend, prereg, lock, pins


def implementation_pins(require_evaluator=True):
    paths = {Path(__file__).resolve(), Path(adapter.__file__).resolve(), Path(offline.__file__).resolve(),
             PROTOCOL, OWN / "scripts/cardinality_source_catalog_v1.py",
             OWN / "tests/test_source_row_s1_pilot.py", OWN / "tests/test_run_source_cardinality_pilot.py"}
    if require_evaluator:
        m.require(EVALUATOR.is_file(), "post-lock evaluator must be pinned before live API")
    if EVALUATOR.exists():
        paths.add(EVALUATOR)
    return {str(path): digest(path) for path in sorted(paths)}


def render_payload(backend, *, project_root=OWN.parent):
    questions = {dataset: read_jsonl(backend / dataset / "questions.jsonl") for dataset in m.DATASETS}
    selection = selection_from_questions(questions)
    plans, variant, candidates, rankings, raw = [], [], [], [], []
    for dataset in m.DATASETS:
        directory = backend / dataset
        plans.extend(read_jsonl(directory / "control/structured_answer_plans.jsonl"))
        variant.extend(read_jsonl(directory / "source_cardinality/structured_answer_plans.jsonl"))
        candidates.extend(read_jsonl(directory / "structure_candidates.jsonl"))
        rankings.extend(read_jsonl(directory / "atomic_rankings.jsonl"))
        raw.extend(read_jsonl(directory / "raw_top5.jsonl"))
    prepared = adapter.build_inputs(plans, candidates, rankings, raw, [r["qa_id"] for r in selection],
                                    variant_plans=variant, project_root=project_root)
    by_qa = {r["qa_id"]: r for r in selection}
    prompts = [{**row, "dataset": by_qa[row["qa_id"]]["dataset"],
                "question": by_qa[row["qa_id"]]["question"]} for row in prepared["prompts"]]
    m.require(len(prompts) == 32, "exact32 prompts required")
    return prepared, selection, prompts


def _access(guard, scheduler=None):
    return {"events": guard.events, "denied_events": guard.denied, "gold_content_reads": guard.gold_content_reads,
        "gold_reads_before_lock": guard.gold_content_reads, "fpt_content_reads": 0,
        "old_final_answers_read": False, "evaluation_content_read": False,
        "secret_value_persisted": False, "network_events": guard.network_events,
        "frozen_evaluator_source_reads": "HASH_ONLY_FOR_PACKAGE_INTEGRITY",
        "actual_http_calls": scheduler.actual_calls if scheduler else 0,
        "observed_transport_attempts": scheduler.observed_attempts if scheduler else 0,
        "isolation_scope": "CLOSED_PYTHON_FLOW_NOT_OS_SANDBOX"}


def run(output, *, backend=BACKEND, preflight=False):
    output = boundary(output)
    m.require(not output.exists(), "new append-only pilot attempt required")
    output.mkdir()
    guard = scheduler = session = None
    secret, stage, rows = None, "VERIFY_BACKEND", []
    try:
        backend, backend_prereg, backend_lock, inputs = backend_inputs(backend)
        identity = adapter.verify_source(OWN.parent)
        frozen_root = OWN.parent / "finagent_final"
        inputs = sealed.merge_pins(inputs, COOLDOWN_PINS,
            {str(OWN.parent / adapter.CONTRACT_RELATIVE): adapter.CONTRACT_SHA256},
            {str(frozen_root / name): pin for name, pin in identity["frozen_package_pins"].items()},
            {str(frozen_root / "FINAL_PIPELINE_MANIFEST.json"): adapter.MANIFEST_SHA256})
        code = sealed.merge_pins(backend_prereg["implementation_pins"], implementation_pins(not preflight))
        all_pins = sealed.merge_pins(inputs, code)
        requests = importlib.import_module("requests")
        importlib.import_module("numpy.testing")
        if not preflight:
            secret = sealed.live.load_secret()
            m.require(isinstance(secret, str) and bool(secret.strip()), "Gemini key not available")
        guard = sealed.GenerationGuard(OWN.parent, all_pins, output,
            read_roots=[Path(sys.prefix), Path(sys.base_prefix), OWN / ".venv", frozen_root / ".venv"])
        guard.install()
        m.verify_pins(all_pins, guard)
        stage = "RENDER_GOLD_FREE_PROMPTS"
        guard.hash_only = True
        try:
            # Recheck the sealed offline subset after activating the access audit.
            offline.verify_lock(backend)
            prepared, selection, prompts = render_payload(backend)
            if not preflight:
                session = adapter.create_session(prepared, api_key=secret, project_root=OWN.parent)
        finally:
            guard.hash_only = False
        order = run_order(selection)
        cooldown = cooldown_receipt()
        prereg = {"timestamp": m.now(), "policy": POLICY, "backend_output": str(backend),
            "backend_lock_sha256": digest(backend / "prediction_lock.json"),
            "input_pins": inputs, "implementation_pins": code, "pilot_selection": selection,
            "run_order": order, "arms": list(adapter.ARMS), "source_contexts": backend_prereg["datasets"],
            "identity": identity, "cooldown_evidence": cooldown,
            "previous_dev_gold_exposure": True, "gold_content_reads_this_generation_process": 0,
            "secret_loaded_before_guard": not preflight, "secret_value_persisted": False,
            "preflight_only": preflight, "prepared_payload_sha256": prepared["payload_sha256"],
            "historical_s1_uses_atomic_not_raw": True, "semantic_accuracy": None}
        write_json(output / "preregistration.json", prereg)
        write_json(output / "prepared_inputs.json", prepared)
        write_jsonl(output / "prompts.jsonl", prompts)
        write_json(output / "identity.json", identity)
        write_json(output / "cooldown_verification.json", cooldown)
        if preflight:
            m.verify_pins(all_pins, guard)
            m.require(guard.gold_content_reads == 0 and not guard.denied, "preflight isolation failure")
            write_json(output / "access_log.json", _access(guard))
            write_json(output / "preflight.json", {"status": "PREFLIGHT_PASS_NO_API_NO_SECRET",
                "unique_questions": 8, "prompts_rendered": 32, "api_calls": 0,
                "gold_content_reads": 0, "old_answers_read": False,
                "cooldown_pending_seconds": cooldown["remaining_seconds"]})
            return {"status": "PREFLIGHT_PASS_NO_API_NO_SECRET", "prompts": 32, "output": str(output)}
        stage = "CHECK_PROVIDER_COOLDOWN"
        if cooldown["remaining_seconds"] > 0:
            raise PilotBoundaryFailure("RECORDED_PROVIDER_COOLDOWN_STILL_ACTIVE")
        scheduler = StrictPilotScheduler(output, secret=secret, guard=guard)
        by_qa = {r["qa_id"]: r for r in selection}
        checkpoint_directory = output / "outcomes"
        checkpoint_directory.mkdir()
        def persist(answer):
            row = {**answer, "dataset": by_qa[answer["qa_id"]]["dataset"],
                   "question": by_qa[answer["qa_id"]]["question"]}
            next_expected = order[len(rows)]
            m.require(all(row[key] == next_expected[key] for key in ("dataset", "qa_id", "arm")),
                      "unexpected outcome order")
            write_json(checkpoint_directory / f"outcome_{len(rows) + 1:03d}.json", row)
            rows.append(row)
            print("PILOT_OUTCOME", len(rows), row["dataset"], row["qa_id"], row["arm"],
                  row["terminal_status"], flush=True)
        with sealed.scheduled_requests(scheduler, requests):
            stage = "MODEL_DISCOVERY"
            discovery = session.prepare()
            write_json(output / "model_discovery.json", discovery)
            for item in order:
                stage = "GENERATE_" + item["qa_id"] + "_" + item["arm"]
                session.run_one(item["qa_id"], item["arm"], on_outcome=persist)
        stage = "JOINT_LOCK_32"
        validate_terminal_matrix(rows, order)
        m.require(not scheduler.circuit_open and guard.gold_content_reads == 0 and not guard.denied,
                  "pilot operational/isolation gate")
        m.verify_pins(all_pins, guard)
        write_jsonl(output / "final_answers.jsonl", rows)
        runtime = scheduler.snapshot()
        runtime["observed_ablation_transport_calls"] = session.transport.calls
        write_json(output / "operational_runtime.json", runtime)
        write_json(output / "access_log.json", _access(guard, scheduler))
        write_json(output / "report_status.json", {"status": "PREDICTIONS_LOCKED_32_NOT_EVALUATED",
            "outcome_counts": dict(Counter(r["terminal_status"] for r in rows)),
            "qa_count": 32, "unique_questions": 8, "answer_accuracy": None,
            "production_release_approved": False})
        m.require(not any(secret.encode("utf-8") in path.read_bytes()
                          for path in output.rglob("*") if path.is_file()), "secret literal persisted")
        write_json(output / "prediction_lock.json", {"PREDICTIONS_LOCKED": True, "timestamp": m.now(),
            "classification": CLASSIFICATION, "qa_count": 32, "unique_questions": 8,
            "terminal_outcomes": 32, "gold_reads_before_lock": 0,
            "terminal_failures_retained": True, "all_generation_successful": all(
                r["historical_output"]["api_ok"] for r in rows),
            "backend_lock_sha256": prereg["backend_lock_sha256"],
            "preregistration_sha256": digest(output / "preregistration.json"),
            "access_log_sha256": digest(output / "access_log.json"),
            "attempt_artifacts": m.artifact_pins(output), "selective_rerun": False,
            "production_release_approved": False})
        return {"status": "PREDICTIONS_LOCKED_32_NOT_EVALUATED", "qa_count": 32,
                "unique_questions": 8, "output": str(output)}
    except BaseException as error:
        if guard:
            guard.active_http = False
        write_json(output / "failure.json", {"status": "BLOCKED_PILOT_NOT_SCORED", "stage": stage,
            "error_type": type(error).__name__, "exception_message_persisted": False,
            "terminal_outcomes_preserved": len(rows), "missing_outcomes_fabricated": 0,
            "gold_content_reads": guard.gold_content_reads if guard else 0,
            "denied_events": guard.denied if guard else [], "secret_value_persisted": False,
            "operational_runtime": scheduler.snapshot() if scheduler else None,
            "last_ablation_transport_calls": session.transport.calls[-4:] if session else []})
        if guard and not (output / "access_log.json").exists():
            write_json(output / "access_log.json", _access(guard, scheduler))
        raise
    finally:
        secret = None
        if guard:
            guard.active_http = False
            guard.active = False


def verify_generation_lock(output):
    """Read only the immutable prediction subset, never its post-lock evaluations."""
    output = boundary(output)
    m.require(not (output / "failure.json").exists() and not (output / "preflight.json").exists(),
              "incomplete/preflight pilot")
    prereg, lock, access = [read_json(output / name) for name in
                           ("preregistration.json", "prediction_lock.json", "access_log.json")]
    m.require(prereg.get("policy") == POLICY and lock.get("classification") == CLASSIFICATION
        and lock.get("PREDICTIONS_LOCKED") is True and lock.get("qa_count") == lock.get("terminal_outcomes") == 32
        and lock.get("unique_questions") == 8 and lock.get("gold_reads_before_lock") == 0
        and access.get("gold_content_reads") == 0 and access.get("denied_events") == [], "pilot joint lock invalid")
    m.require(digest(output / "preregistration.json") == lock["preregistration_sha256"]
        and digest(output / "access_log.json") == lock["access_log_sha256"], "pilot lock metadata drift")
    m.verify_pins(prereg["input_pins"])
    m.verify_pins(prereg["implementation_pins"])
    m.require(all(prereg["implementation_pins"].get(name) == pin for name, pin in implementation_pins().items()),
              "controller/adapter/evaluator/protocol was not pinned before API")
    for name, pin in lock["attempt_artifacts"].items():
        path = (output / name).resolve()
        m.require(not Path(name).is_absolute() and path.is_relative_to(output)
            and digest(path) == pin["sha256"] and path.stat().st_size == pin["size_bytes"], "pilot artifact drift")
    rows, prompts = read_jsonl(output / "final_answers.jsonl"), read_jsonl(output / "prompts.jsonl")
    prepared = read_json(output / "prepared_inputs.json")
    m.require(prepared["payload_sha256"] == prereg["prepared_payload_sha256"], "prepared payload differs")
    validate_terminal_matrix(rows, prereg["run_order"])
    m.require(len(prompts) == len({(r["qa_id"], r["arm"]) for r in prompts}) == 32, "prompt matrix differs")
    prompt_by_key = {(r["qa_id"], r["arm"]): r for r in prompts}
    for index, row in enumerate(rows, 1):
        m.require(read_json(output / "outcomes" / f"outcome_{index:03d}.json") == row, "checkpoint differs")
        prompt = prompt_by_key[row["qa_id"], row["arm"]]
        m.require(row["user_prompt_sha256"] == prompt["user_prompt_sha256"]
            == adapter.sha(prompt["user_prompt"].encode("utf-8")) and
            row["system_prompt_sha256"] == prompt["system_prompt_sha256"]
            == adapter.sha(prompt["system_prompt"].encode("utf-8")), "rendered prompt differs")
    backend, backend_prereg, backend_lock, _ = backend_inputs(prereg["backend_output"])
    m.require(digest(backend / "prediction_lock.json") == prereg["backend_lock_sha256"]
        == lock["backend_lock_sha256"], "offline backend lock differs")
    return {"preregistration": prereg, "lock": lock, "access": access, "items": rows,
            "rows": rows, "answers": rows, "outcomes": rows, "prompts": prompts, "prepared": prepared,
            "selection": prereg["pilot_selection"], "backend": backend,
            "backend_preregistration": backend_prereg, "backend_lock": backend_lock}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("preflight", "predict"), required=True)
    parser.add_argument("--backend", type=Path, default=BACKEND)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = run(args.output, backend=args.backend, preflight=args.stage == "preflight")
    except BaseException as error:
        print(json.dumps({"status": "BLOCKED_PILOT_NOT_SCORED", "error_type": type(error).__name__,
                          "exception_message_persisted": False}), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
