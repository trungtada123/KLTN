"""Resume the same fresh task's deterministic checkpoint; never run embeddings."""

import argparse
from copy import deepcopy
import hashlib
import importlib.metadata
import json
from pathlib import Path
import re
import sys
import time


OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
sys.path.insert(0, str(OWN / "scripts"))

import run_live_baseline_r5 as live_baseline
from finagent_v11.baseline import project_saved_record
from finagent_v11.frozen_generation_r5 import LIVE_CLASSIFICATION, generate_frozen_plans
from finagent_v11.storage import digest, write_json, write_jsonl


DATASETS = live_baseline.DATASETS
SOURCE_ATTEMPT = "live_baseline_r5_20261020_b"
CLASSIFICATION = "RESUMED_SAME_FRESH_TASK_CHECKPOINT_NOT_NEW_EMBEDDINGS"
PROJECTION_COMPATIBILITY = "FRESH_FULL_FROZEN_V1_LIVE_BASELINE_NOT_RECORDED_PREDICTION"
PROVENANCE_BASIS = "ORIGINAL_PREREGISTERED_CODE_AND_PERSISTED_RUNTIME_DECLARATIONS_NOT_RECOVERED_EVENTS"
COPY_ROOT_FILES = frozenset({
    "assignment_audit.jsonl", "atomic_candidates.jsonl", "atomic_rankings.jsonl",
    "bm25_top20.jsonl", "c2_predictions.jsonl", "cardinality_hints.jsonl",
    "constraint_audit.jsonl", "dense_top20.jsonl", "e1_plans.jsonl",
    "inference_trace.jsonl", "integration_auxiliary.jsonl", "operation_predictions.jsonl",
    "p3_predictions.jsonl", "prediction_runtime.json", "raw_bm25_top5.jsonl",
    "raw_dense_top5.jsonl", "raw_top5.jsonl", "rendered_prompt_hashes.jsonl",
    "rrf_rankings.jsonl", "structured_answer_plans.jsonl", "structure_candidates.jsonl",
})
COPY_NESTED_FILES = frozenset({
    "raw_work/raw_mapping.jsonl", "upstream/blocks.jsonl", "upstream/c1_provenance.jsonl",
    "upstream/chunks_c1.jsonl", "upstream/chunks_c3.jsonl", "upstream/document_manifest.json",
    "upstream/source_registry.jsonl", "upstream/tables_reconstructed.json", "upstream/table_cells.jsonl",
})


def require(condition, message):
    if not condition:
        raise ValueError("RESUME_LIVE_BASELINE_R5: " + message)


def boundary(source_attempt, output):
    source_attempt, output = Path(source_attempt), Path(output)
    require(source_attempt.is_absolute() and output.is_absolute(), "absolute attempt paths required")
    source_attempt, output = source_attempt.resolve(), output.resolve()
    require(source_attempt == OWN / "runs" / SOURCE_ATTEMPT, "only the same fresh task checkpoint is allowed")
    require(output.parent == OWN / "runs" and output.name.startswith("live_baseline_r5_resume_20261021_"),
            "new output must be own runs/live_baseline_r5_resume_20261021_*")
    require(not output.exists(), "append-only attempt already exists")
    return source_attempt, output


def verify_checkpoint(project, source_attempt):
    from verify_live_baseline_checkpoint_r5 import verify_checkpoint as verify
    return verify(project, source_attempt)


def resume_implementation_pins():
    paths = (Path(__file__).resolve(), Path(__file__).with_name("verify_live_baseline_checkpoint_r5.py").resolve())
    return {str(path): digest(path) for path in paths}


def runtime_versions():
    return {name: importlib.metadata.version(name) for name in live_baseline.EXPECTED_ML_PACKAGES}


def provenance(*, generation_executed):
    return {
        "classification": CLASSIFICATION, "original_fresh_attempt": SOURCE_ATTEMPT,
        "resumed_from_same_fresh_attempt": True, "embeddings_executed_in_resume_process": False,
        "new_generation_executed_in_resume_process": generation_executed,
        "fresh_live_baseline": True,
        "origin_date": "2026-10-20", "resume_date": "2026-10-21",
        "cached_historical_final_predictions_used": False,
        "original_prediction_runtime_fresh_flags_scope":
            "ORIGINAL_2026_10_20_SAME_CURRENT_TASK_DETERMINISTIC_EMBEDDINGS_NOT_RESUME_PROCESS",
        "inference_provenance_scope": "ORIGINAL_SAME_CURRENT_TASK_FRESH_DETERMINISTIC_RUN_2026_10_20_AND_RESUMED_GENERATION_2026_10_21",
        "schema_semantics": {
            "prediction_runtime.json": "BYTE_EXACT_ORIGINAL_2026_10_20_RUNTIME_DECLARATIONS_NOT_RESUME_PROCESS_EVENTS",
            "fresh_live_baseline": "ORIGINAL_FRESH_SAME_CURRENT_TASK_NOT_NEW_2026_10_21_EMBEDDINGS",
            "projection_classification": "UNCHANGED_EVALUATOR_COMPATIBILITY_FIELD_NOT_A_NEW_EMBEDDING_CLAIM",
        },
        "provenance_basis": PROVENANCE_BASIS,
        "audit_gaps": {"original_runtime_event_log_missing": True,
                       "original_checkpoint_hashes_at_write_missing": True},
        "checkpoint_hash_scope": "SEALED_DURING_RESUME_VERIFICATION_NOT_ORIGINAL_HASHES_AT_WRITE",
        "gold_content_reads_observed_in_resume_process": 0,
        "original_attempt_zero_gold_read_evidence":
            "PINNED_PREREGISTERED_GUARD_CONTROL_FLOW_AND_PERSISTED_DECLARATIONS_NOT_RECOVERED_RUNTIME_EVENTS",
        "original_runtime_events_reconstructed": False,
        "network_calls_scope": "EXTERNAL_NETWORK_AND_API_CALLS_NOT_SOCKET_EVENT_COUNT",
        "runtime_bootstrap_observations_reference": "checkpoint_receipt.json#/runtime_bootstrap",
    }


def validate_checkpoint_result(verified, source_attempt):
    require(isinstance(verified, dict) and verified.get("status") == "CHECKPOINT_VALIDATED_FOR_RESUMPTION",
            "checkpoint verifier did not accept resumption")
    require(Path(verified["source_attempt"]).resolve() == source_attempt, "checkpoint source identity differs")
    original = verified.get("preregistration")
    require(isinstance(original, dict) and original.get("stage") == "PRE_GOLD"
            and original.get("policy") == live_baseline.POLICY,
            "original preregistered full baseline policy differs")
    require(set(original.get("dataset_configs", {})) == set(DATASETS)
            and set(original.get("recorded_parity_inputs", {})) == set(DATASETS),
            "original preregistered dataset matrix incomplete")
    require(set(verified.get("inputs", {})) == set(DATASETS), "checkpoint input matrix incomplete")
    pins, receipt = verified.get("pins"), verified.get("receipt")
    require(isinstance(pins, dict) and pins and isinstance(receipt, dict), "checkpoint pins/receipt absent")
    files = receipt.get("checkpoint_files")
    require(isinstance(files, dict) and files, "checkpoint seal absent")
    for relative, pin in files.items():
        parts = Path(relative).parts if isinstance(relative, str) else ()
        require(len(parts) >= 2 and parts[0] in DATASETS and "\\" not in relative
                and "/".join(parts[1:]) in COPY_ROOT_FILES | COPY_NESTED_FILES,
                "checkpoint copy path outside deterministic allowlist")
        path = (source_attempt / relative).resolve()
        require(path.is_relative_to(source_attempt) and not (source_attempt / relative).is_symlink()
                and isinstance(pin, dict) and re.fullmatch(r"[0-9a-f]{64}", pin.get("sha256", ""))
                and type(pin.get("size_bytes")) is int and pin["size_bytes"] >= 0
                and pins.get(str(path)) == pin["sha256"], "invalid checkpoint seal/path")
    for dataset in DATASETS:
        data = verified["inputs"][dataset]
        ids = live_baseline.question_ids(data["questions"])
        require(ids == data["qa_ids"] and len(data["structured_plans"]) == 50
                and [plan.get("qa_id") for plan in data["structured_plans"]] == ids,
                "checkpoint plans/questions differ")
        require(all(f"{dataset}/{name}" in files for name in (
            "structured_answer_plans.jsonl", "structure_candidates.jsonl", "raw_top5.jsonl",
            "atomic_rankings.jsonl", "prediction_runtime.json")), "generation inputs absent from checkpoint seal")
    require(pins.get(str(source_attempt / "preregistration.json")) is not None,
            "original preregistration seal absent")
    require(isinstance(verified.get("events"), list), "explicit checkpoint reader ledger absent")
    return verified


def merge_pins(*groups):
    merged = {}
    for group in groups:
        require(isinstance(group, dict) and group, "registered pins absent")
        for name, expected in group.items():
            path = Path(name)
            require(path.is_absolute() and re.fullmatch(r"[0-9a-f]{64}", expected), "invalid registered pin")
            require(name not in merged or merged[name] == expected, "conflicting registered pin")
            merged[name] = expected
    return merged


def copy_checkpoint(source_attempt, output, receipt, events):
    for relative, pin in sorted(receipt["checkpoint_files"].items()):
        source, target = source_attempt / relative, output / relative
        value = source.read_bytes()
        events.append({"path": str(source), "access": "read", "phase": "checkpoint_copy",
                       "before_guard_install": True, "not_historical_final_predictions": True})
        require(len(value) == pin["size_bytes"] and hashlib.sha256(value).hexdigest() == pin["sha256"],
                "checkpoint drift before copy")
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as handle:
            handle.write(value)
        require(digest(target) == pin["sha256"], "checkpoint byte copy differs")


def write_context(output, source_attempt, *, preflight):
    text = f"""# Phụ lục phạm vi tiếp tục baseline R5

Phân loại: `{CLASSIFICATION}`.
Nguồn: `{source_attempt}`. Baseline mới của chính tác vụ hiện tại đã chạy phần
deterministic và embeddings ngày 2026-10-20; tiến trình ngày 2026-10-21 tiếp tục
từ checkpoint đó. Không chạy lại embeddings trong tiến trình tiếp tục.

`prediction_runtime.json` được sao chép nguyên byte. Các cờ fresh trong file đó
chỉ mô tả lần chạy gốc ngày 2026-10-20, không phải sự kiện encode mới ngày
2026-10-21. `resume_provenance.json` nêu riêng phạm vi này cho từng dataset.
`fresh_live_baseline=true` nghĩa là baseline fresh ban đầu của cùng tác vụ.
`{PROJECTION_COMPATIBILITY}` là trường tương thích với evaluator nguyên bản.
Tiêu đề hoặc arm có chữ fresh của evaluator không phải bằng chứng embeddings mới;
khi đọc báo cáo evaluator phải đọc kèm phụ lục này.

Không dùng final predictions lịch sử; không sao chép partial generation cũ.
{"Đây chỉ là preflight: không gọi API, không generation, không prediction lock." if preflight else "Generation mới chạy lại toàn bộ 100 QA bằng production cell18 nguyên bản; guard chỉ DIAGNOSTIC_ONLY."}
Không đọc Gold hay đánh giá trong script tiếp tục này. Chỉ tạo joint lock sau
khi cả hai dataset đủ 50 final answers và mọi pin được kiểm tra lại.

Thiếu event log runtime gốc và hash checkpoint ghi ngay lúc tạo ngày 2026-10-20:
không khôi phục được (not recovered). Checkpoint được seal bằng hash kiểm tra
ngày tiếp tục, không phải hash-at-write gốc. Không tái tạo hay bịa sự kiện runtime.
`{PROVENANCE_BASIS}` là cơ sở provenance: mã đã preregister và các khai báo runtime
lưu trên đĩa, không phải log sự kiện gốc đã phục hồi. Zero Gold reads quan sát
trong tiến trình tiếp tục khác với bằng chứng guard/control-flow đã pin của lần
gốc; không coi hai loại bằng chứng là một.

Ledger trước guard chỉ ghi các lần reader verifier và copy checkpoint thực sự
đọc file. Nạp secret và cấu hình runtime dùng helper nguyên bản trước khi cài
guard; ledger này không phải audit toàn hệ điều hành. Không ghi giá trị secret.

`network_calls=0` trong preflight chỉ đếm các lời gọi mạng external/API,
không phải tổng số sự kiện socket. Probe IPv6 cục bộ khi import runtime có thể
tạo socket và bind loopback tạm thời; các quan sát và bộ đếm thực tế nằm tại
`checkpoint_receipt.json#/runtime_bootstrap`. Không diễn giải external/API bằng
0 thành không có sự kiện socket allocation hoặc loopback bind.
"""
    for name in ("README.md", "context_addendum.md"):
        with (output / name).open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(text)


def normalized_predictions(data, answers):
    ids = data["qa_ids"]
    require([row.get("qa_id") for row in answers] == ids, "generation count/order incomplete")
    require(all(row.get("api_ok") is True and row.get("parse_ok", True) is True for row in answers),
            "generation includes failed answers")
    candidates = {row["qa_id"]: row for row in data["structure_candidates"]}
    raw = {row["qa_id"]: row for row in data["raw_top5"]}
    atomic = {row["qa_id"]: row for row in data["atomic_rankings"]}
    rows = []
    for plan, answer in zip(data["structured_plans"], answers):
        identifier = plan["qa_id"]
        value = project_saved_record(plan, answer, candidates[identifier],
            {"raw_top5.jsonl": raw[identifier], "atomic_rankings.jsonl": atomic[identifier]})
        value["reused_projection_adapter_classification"] = value["projection_classification"]
        value["projection_classification"] = PROJECTION_COMPATIBILITY
        rows.append(value)
    return rows


def run(source_attempt, output, *, preflight=False):
    source_attempt, output = boundary(source_attempt, output)
    project, started, guard = OWN.parent, time.perf_counter(), None
    generation_started = False
    output.mkdir()
    try:
        verified = validate_checkpoint_result(verify_checkpoint(project, source_attempt), source_attempt)
        original, receipt = verified["preregistration"], verified["receipt"]
        metadata = provenance(generation_executed=not preflight)
        events = deepcopy(verified["events"])
        # The explicit readers above and here precede the original process guard.
        # Afterwards source checkpoint paths are used only for hash verification.
        if not preflight:
            copy_checkpoint(source_attempt, output, receipt, events)
            for dataset in DATASETS:
                write_json(output / dataset / "resume_provenance.json", {
                    **metadata, "dataset": dataset, "original_prediction_runtime_preserved_byte_exact": True,
                    "original_prediction_runtime_sha256": receipt["checkpoint_files"][
                        f"{dataset}/prediction_runtime.json"]["sha256"]})
        write_json(output / "checkpoint_receipt.json", receipt)
        write_json(output / "checkpoint_reader_events.json", {
            "events": events, "events_are_observed_explicit_reader_calls": True,
            "original_runtime_events_reconstructed": False,
            "scope": "PRE_GUARD_CHECKPOINT_VERIFICATION_AND_COPY_NOT_RUNTIME_BOOTSTRAP_OR_OS_AUDIT"})
        write_context(output, source_attempt, preflight=preflight)
        implementation = merge_pins(original["implementation_pins"], resume_implementation_pins())
        resume_files = {str(output / name): digest(output / name) for name in (
            "checkpoint_receipt.json", "checkpoint_reader_events.json", "README.md", "context_addendum.md")}
        if not preflight:
            resume_files.update({str(output / name): pin["sha256"]
                                 for name, pin in receipt["checkpoint_files"].items()})
        dependencies = merge_pins(original["dependency_pins"], verified["pins"], resume_files)
        all_pins = merge_pins(implementation, dependencies)
        live_baseline.verify_pins(all_pins)
        prereg = {**deepcopy(original), **metadata, "timestamp": live_baseline.now(),
                  "original_preregistration_timestamp": original["timestamp"],
                  "source_attempt": str(source_attempt), "implementation_pins": implementation,
                  "dependency_pins": dependencies,
                  "original_implementation_pins": deepcopy(original["implementation_pins"]),
                  "original_dependency_pins": deepcopy(original["dependency_pins"]),
                  "checkpoint_receipt_sha256": digest(output / "checkpoint_receipt.json"),
                  "checkpoint_reader_events_sha256": digest(output / "checkpoint_reader_events.json"),
                  "secret_value_persisted": False, "gold_content_reads": 0, "fpt_content_reads": 0,
                  "cached_prediction_inputs": False, "cached_same_fresh_task_deterministic_checkpoint_used": True,
                  "preflight_only": preflight}
        if preflight:
            write_json(output / "preregistration.json", prereg)
            write_json(output / "preflight.json", {
                **metadata, "status": "PREFLIGHT_ONLY_NOT_INFERENCE", "model_calls": 0,
                "network_calls": 0, "external_network_calls": 0,
                "input_hashes_passed": True, "secret_loaded": False})
            return {"status": "PREFLIGHT_ONLY_NOT_INFERENCE", "output": str(output),
                    "checkpoint_receipt_sha256": digest(output / "checkpoint_receipt.json")}
        packages = runtime_versions()
        live_baseline.verify_runtime_versions(packages)
        prereg["resume_runtime_packages"] = packages
        secret = live_baseline.load_secret()
        prereg["secret_present"] = True
        write_json(output / "preregistration.json", prereg)
        live_baseline.configure_runtime(project)
        golds = [(project / config["gold_path"]).resolve() for config in original["dataset_configs"].values()]
        guard = live_baseline.LiveBaselineGuard(project, all_pins, output, golds)
        guard.install()
        items, generation_receipts = [], {}
        for dataset in DATASETS:
            data, directory = verified["inputs"][dataset], output / dataset
            print("RESUMED_SAME_FRESH_TASK_NEW_GENERATION", dataset, flush=True)
            guard.generation_enabled = True
            generation_started = True
            try:
                generated = generate_frozen_plans(data["structured_plans"], directory / "generation",
                                                project_root=project, api_key=secret)
            finally:
                guard.generation_enabled = False
            manifest, answers = generated["manifest"], generated["answers"]
            require(manifest.get("status") == "GENERATION_COMPLETE"
                    and manifest.get("classification") == LIVE_CLASSIFICATION
                    and manifest.get("gemini_generation_complete") is True
                    and manifest.get("guard") == "DIAGNOSTIC_ONLY"
                    and manifest.get("guard_can_gate_retry_repair") is False
                    and manifest.get("contract") == "PRODUCTION_CELL18_NOT_ABLATION"
                    and manifest.get("predictions_modified") is False,
                    "exact frozen generation did not complete")
            normalized = normalized_predictions(data, answers)
            write_jsonl(directory / "predictions.jsonl", normalized)
            generation_receipts[dataset] = {key: manifest[key] for key in (
                "status", "gemini_generation_complete", "gemini_network_calls", "actual_model_versions")}
            items.append({"dataset": dataset, "arm": "full_v1_live", "qa_count": 50,
                          "qa_ids": data["qa_ids"], "path": str(directory / "predictions.jsonl"),
                          "sha256": digest(directory / "predictions.jsonl"),
                          "runtime_path": str(directory / "prediction_runtime.json"),
                          "runtime_sha256": digest(directory / "prediction_runtime.json")})
        del secret
        live_baseline.validate_matrix(items)
        live_baseline.verify_pins(all_pins, guard)
        require(guard.gold_reads_before_lock == 0 and not guard.denied, "joint isolation gate failed")
        artifacts = {path.relative_to(output).as_posix(): {
            "sha256": digest(path), "size_bytes": path.stat().st_size}
            for path in sorted(output.rglob("*")) if path.is_file()}
        write_json(output / "access_log.json", {
            **metadata, "events": guard.events, "checkpoint_reader_events": events,
            "checkpoint_reader_events_sha256": digest(output / "checkpoint_reader_events.json"),
            "denied": guard.denied, "denied_events": guard.denied,
            "network_events": guard.network_events, "gold_content_reads": 0, "gold_reads_before_lock": 0,
            "network_calls": sum(item["gemini_network_calls"] for item in generation_receipts.values()),
            "actual_model_versions": sorted({version for item in generation_receipts.values()
                                             for version in item["actual_model_versions"]}),
            "generation_receipts": generation_receipts, "fpt_content_reads": 0,
            "old_predictions_used_for_inference": False, "secret_value_persisted": False,
            "limitation": "Closed Python control flow and explicit pre-guard checkpoint readers, not an OS sandbox."})
        write_json(output / "prediction_lock.json", {
            **metadata, "status": "PREDICTIONS_LOCKED", "PREDICTIONS_LOCKED": True,
            "timestamp": live_baseline.now(), "qa_count": 100, "gold_reads_before_lock": 0,
            "predictions": items, "preregistration_sha256": digest(output / "preregistration.json"),
            "access_log_sha256": digest(output / "access_log.json"), "attempt_artifacts": artifacts,
            "elapsed_seconds": time.perf_counter() - started,
            "gemini_generation_complete": True, "production_release_approved": False})
        guard.predictions_locked = True
        print("RESUMED_BASELINE_PREDICTIONS_LOCKED qa_count=100 gold_reads=0 embeddings_executed=false", flush=True)
        return {"status": "PREDICTIONS_LOCKED_NOT_EVALUATED", "qa_count": 100,
                "classification": CLASSIFICATION, "output": str(output)}
    except Exception as error:
        if guard is not None:
            guard.generation_enabled = False
        write_json(output / "failure.json", {
            **provenance(generation_executed=generation_started), "status": "INCOMPLETE_NOT_SCORED",
            "error_type": type(error).__name__, "exception_message_persisted": False,
            "gold_reads_before_lock": guard.gold_reads_before_lock if guard else 0,
            "denied": guard.denied if guard else [], "elapsed_seconds": time.perf_counter() - started,
            "secret_value_persisted": False})
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-attempt", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--preflight", action="store_true")
    args = parser.parse_args()
    try:
        result = run(args.source_attempt, args.output, preflight=args.preflight)
    except Exception as error:
        print(json.dumps({"status": "INCOMPLETE_NOT_SCORED", "error_type": type(error).__name__,
                          "exception_message_persisted": False}), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
