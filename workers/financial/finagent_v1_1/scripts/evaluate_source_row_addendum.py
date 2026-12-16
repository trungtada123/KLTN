"""Evaluation-only recovery using the accepted baseline Gold-schema adapters."""

import argparse
from contextlib import contextmanager
import importlib
import json
from pathlib import Path
import shutil
import sys
import tempfile

OWN = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.pycache_prefix = tempfile.mkdtemp(prefix="row_evaluation_addendum_", dir=OWN / ".runtime_cache")
sys.path.insert(0, str(OWN / "scripts"))
import measure_source_row_description as measurement
ACCEPTED_ADAPTER_HASHES = {
    "evaluate_live_baseline_r5_research_inputs_addendum.py": "b539c3ea80ba52b2fe4281bd64b02ffa5ae8c2fbb3277dcc8beabba47ef81afb",
    "evaluate_live_baseline_r5_table_container_addendum.py": "c818b00ad6112ac745d224ff15e8a5b874a03a5c5e18aac310c3caa83fdc906e"}
for name, expected in ACCEPTED_ADAPTER_HASHES.items():
    measurement.require(measurement.digest(OWN / "scripts" / name) == expected, "accepted evaluation adapter drift")
import evaluate_live_baseline_r5_research_inputs_addendum as adapters

CLASSIFICATION = "POST_LOCK_EVALUATION_SCHEMA_RECOVERY_NOT_INFERENCE_OR_METRIC_CHANGE"


def clone_sealed_prediction(source, destination):
    source, destination = measurement.boundary(source), measurement.boundary(destination)
    measurement.require(not destination.exists() and source != destination, "new evaluation copy required")
    lock = measurement.read_json(source / "prediction_lock.json")
    access = measurement.read_json(source / "access_log.json")
    measurement.require(lock.get("PREDICTIONS_LOCKED") is True and lock.get("gold_reads_before_lock") == 0
        and access.get("gold_content_reads") == 0 and access.get("denied_events") == [], "invalid source lock")
    measurement.require(measurement.digest(source / "access_log.json") == lock["access_log_sha256"], "access drift")
    measurement.require(measurement.digest(source / "preregistration.json") == lock["preregistration_sha256"], "prereg drift")
    files = {**lock["attempt_artifacts"], **{name: {"sha256": measurement.digest(source / name),
        "size_bytes": (source / name).stat().st_size} for name in ("prediction_lock.json", "access_log.json")}}
    for name, pin in files.items():
        target = (source / name).resolve()
        measurement.require(target.is_relative_to(source) and target.is_file()
            and measurement.digest(target) == pin["sha256"]
            and target.stat().st_size == pin["size_bytes"], "sealed source drift")
    destination.mkdir()
    for name in files:
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, target)
        measurement.require(target.read_bytes() == (source / name).read_bytes(), "byte-copy drift")
    return files


@contextmanager
def evaluation_bindings(benchmark, helpers, serializer, traces, expected_ids, observations, allowed):
    original_evaluator, original_guard = benchmark.evaluate_layers, measurement.stage_guard
    def guard_factory(project, output, registered, golds=()):
        return original_guard(project, output, set(registered) | set(allowed), golds=list(golds) + [allowed[0]])
    benchmark.evaluate_layers = adapters.research_evaluator(original_evaluator, traces,
        expected_ids, helpers, observations, serializer=serializer)
    measurement.stage_guard = guard_factory
    try:
        with adapters.legacy_table_evidence_binding(observations):
            yield
    finally:
        measurement.stage_guard = original_guard
        benchmark.evaluate_layers = original_evaluator


def run(source, destination, audit):
    source, destination = measurement.boundary(source), measurement.boundary(destination)
    audit = Path(audit).resolve()
    measurement.require(audit.parent == OWN / "runs" and audit.name.startswith("source_row_evaluation_recovery_")
        and not audit.exists(), "new external recovery audit required")
    failure = source / "evaluation_failure.json"
    measurement.require(failure.is_file(), "retain the original evaluation failure")
    copies = clone_sealed_prediction(source, destination)
    prereg, layers, frozen, pins = measurement.pre_gold_barrier(OWN.parent, destination)
    expected_ids = {d: [r["qa_id"] for r in measurement.read_jsonl(destination / d / "questions.jsonl")]
        for d in measurement.DATASETS}
    traces, trace_receipt = adapters.read_reference_traces(OWN.parent, expected_ids["sawaco_dev"])
    benchmark, helpers, serializer, source_receipt = adapters.frozen_evaluation_modules(OWN.parent)
    extra = [OWN.parent / adapters.TRACE_PATH, Path(__file__).resolve(), Path(adapters.__file__).resolve(),
             Path(adapters.table_adapter.__file__).resolve()]
    extra_pins = {str(p): measurement.digest(p) for p in extra}
    receipt = {"timestamp": measurement.now(), "classification": CLASSIFICATION,
        "original_attempt": str(source), "evaluation_copy": str(destination),
        "prediction_lock_sha256": measurement.digest(source / "prediction_lock.json"),
        "failure_receipt_sha256": measurement.digest(failure), "copied_files": copies,
        "prior_evaluation_already_opened_gold": True, "pre_gold_preregistration_claim": False,
        "evaluation_adapters": extra_pins, "canonical_dev_calculation_trace": trace_receipt,
        "frozen_evaluator_source": source_receipt, "gold_modified": False,
        "predictions_modified": False, "metric_implementation_modified": False,
        "new_inference_calls": 0, "gemini_calls": 0, "result_known_at_receipt_write": False}
    audit.mkdir()
    measurement.write_json(audit / "receipt.json", receipt)
    observations = []
    with evaluation_bindings(benchmark, helpers, serializer, traces, expected_ids, observations, extra):
        result = measurement.evaluate_stage(OWN.parent, destination)
    measurement.verify_pins(prereg["input_pins"])
    measurement.verify_pins(prereg["implementation_pins"])
    for path, expected in extra_pins.items():
        measurement.require(measurement.digest(path) == expected, "post-lock adapter drift")
    for name, pin in copies.items():
        measurement.require(measurement.digest(source / name) == pin["sha256"]
            and measurement.digest(destination / name) == pin["sha256"], "prediction mutation during evaluation")
    measurement.write_json(audit / "result.json", {"status": result["status"],
        "observations": observations, "backend_gate": result["preregistered_backend_gate"],
        "report_manifest_sha256": measurement.digest(destination / "evaluation/report_manifest.json"),
        "evaluation_copy_lock_byte_exact": True, "original_failure_retained": True})
    (audit / "README.md").write_text(
        "# Phụ Lục Khôi Phục Schema Evaluation\n\n"
        "Lần chấm đầu thiếu adapter schema Gold SAWACO đã có trong baseline. "
        "Giữ nguyên receipt lỗi; sao chép byte-exact các predictions đã khóa sang attempt chỉ để chấm. "
        "Dùng lại adapter calculation specs, enum table_cell/table và serializer của baseline đã chấp nhận. "
        "Đây là addendum sau khi Gold đã mở, không phải preregistration trước Gold; không đổi metric, "
        "Gold, predictions hoặc inference. Traces Gold chỉ được dùng sau prediction barrier.\n",
        encoding="utf-8")
    measurement.write_json(audit / "manifest.json", {"classification": CLASSIFICATION,
        "files": measurement.artifact_pins(audit), "self_reference": False})
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--audit", type=Path, required=True)
    args = parser.parse_args()
    result = run(args.source, args.output, args.audit)
    print(json.dumps({"status": result["status"], "gate": result["preregistered_backend_gate"]["passed"]}))
