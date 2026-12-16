"""Post-lock schema adapter for canonical table envelopes; metrics stay frozen."""

import argparse
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import sys


OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
from finagent_v11.storage import digest, write_json


CLASSIFICATION = "POST_LOCK_EVALUATION_INPUT_SCHEMA_ADAPTER_NOT_METRIC_OR_PREDICTION_CHANGE"


def require(condition, message):
    if not condition:
        raise ValueError("TABLE_CONTAINER_EVALUATION_ADDENDUM_R5: " + message)


def table_sequence(value):
    if isinstance(value, list):
        tables = value
    else:
        require(isinstance(value, dict) and isinstance(value.get("tables"), list),
                "tables must be a list or an envelope containing a tables list")
        tables = value["tables"]
        if "total_tables" in value:
            require(type(value["total_tables"]) is int and value["total_tables"] == len(tables),
                    "envelope table count differs")
    require(all(isinstance(row, dict) and isinstance(row.get("table_id"), str)
                and row["table_id"].strip() for row in tables), "invalid table object or table ID")
    identifiers = [row["table_id"] for row in tables]
    require(len(set(identifiers)) == len(identifiers), "duplicate table IDs")
    # Returning the original list preserves every table/cell/header and its order.
    return tables


def table_reader(original_reader, canonical_paths, observations):
    canonical_paths = {Path(path).resolve() for path in canonical_paths}
    require(len(canonical_paths) == 2, "exactly two canonical table paths required")
    def read_json(path):
        value = original_reader(path)
        resolved = Path(path).resolve()
        if resolved not in canonical_paths:
            return value
        tables = table_sequence(value)
        observations.append({"path": str(resolved), "container": "LIST" if isinstance(value, list) else "ENVELOPE_TABLES_LIST",
                             "table_count": len(tables), "table_ids": [row["table_id"] for row in tables],
                             "table_objects_and_order_preserved": True})
        return tables
    return read_json


def load_original_evaluator():
    path = OWN / "scripts/evaluate_live_baseline_r5.py"
    spec = importlib.util.spec_from_file_location("_r5_table_container_original_evaluator", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(project_root, output, audit_output, *, failed_evaluation_log=None):
    project, output, audit = (Path(path).resolve() for path in (project_root, output, audit_output))
    require(project == OWN.parent and output.parent == OWN / "runs"
            and output.name.startswith("live_baseline_r5_"), "registered locked baseline required")
    require(audit.parent == OWN / "runs" and audit.name.startswith("live_baseline_r5_table_container_addendum_20261021_")
            and audit != output and not audit.exists(), "new append-only audit attempt outside baseline required")
    original = load_original_evaluator()
    barrier = original.validate_pre_gold(project, output)
    prereg = barrier["preregistration"]
    original_path = Path(original.__file__).resolve()
    expected_source = prereg["implementation_pins"].get(str(original_path))
    require(expected_source is not None and digest(original_path) == expected_source,
            "original evaluator differs from its preregistered pin")
    paths, table_checks = {}, {}
    for dataset in original.DATASETS:
        config = prereg["dataset_configs"][dataset]
        path = original.resolve(project, config["tables_path"])
        expected = prereg["dependency_pins"].get(str(path))
        require(expected is not None and digest(path) == expected, "canonical table input unpinned or drifted")
        value = original.read_json(path)
        tables = table_sequence(value)
        paths[dataset] = path
        table_checks[dataset] = {"path": str(path), "sha256": expected,
            "source_container": "LIST" if isinstance(value, list) else "ENVELOPE_TABLES_LIST",
            "table_count": len(tables), "table_ids": [row["table_id"] for row in tables],
            "table_objects_and_order_preserved": True, "table_cells_headers_and_values_modified": False}
    require(len(set(paths.values())) == 2, "canonical table paths must be distinct")
    failed_log = Path(failed_evaluation_log).resolve() if failed_evaluation_log else (
        OWN / "runs/continuation_r5_outcomes_20261021_a/evaluate_baseline.stderr.log")
    require(failed_log.is_file() and failed_log.is_relative_to(OWN / "runs")
            and not failed_log.is_relative_to(output), "prior failed evaluation log unavailable/outside audit boundary")
    source_pins = {str(Path(__file__).resolve()): digest(__file__), str(original_path): expected_source}
    audit.mkdir()
    manifest = {"schema_version": "live_baseline_r5_table_container_addendum_v1", "classification": CLASSIFICATION,
        "recorded_at": datetime.now(timezone.utc).isoformat(), "stage": "POST_LOCK_BEFORE_EVALUATOR_RETRY",
        "baseline_output": str(output), "prediction_lock_sha256": digest(output / "prediction_lock.json"),
        "baseline_preregistration_sha256": digest(output / "preregistration.json"),
        "adapter_path": str(Path(__file__).resolve()), "adapter_source_sha256": source_pins[str(Path(__file__).resolve())],
        "original_evaluator_path": str(original_path), "original_evaluator_source_sha256": expected_source,
        "source_pins": source_pins, "canonical_table_inputs": table_checks,
        "old_failed_evaluation_log_path": str(failed_log), "old_failed_evaluation_log_sha256": digest(failed_log),
        "previous_evaluation_already_opened_gold": True,
        "previous_gold_open_basis": "OBSERVED_PRIOR_EVALUATION_FAILURE_AFTER_GOLD_OPEN_NOT_AN_INFERENCE_READ",
        "original_prediction_before_gold_lock_preserved": True, "original_gates_and_metrics_reused": True,
        "expected_original_pins_refreshed": False, "predictions_modified": False, "gold_modified": False,
        "canonical_source_bytes_modified": False, "new_inference_or_api_calls": 0,
        "adapted_read_paths": [str(path) for path in paths.values()],
        "all_other_read_json_calls_delegated_unchanged": True,
        "evaluation_retry_result": "NOT_YET_KNOWN_AT_MANIFEST_WRITE",
        "audit_files_written_outside_locked_baseline_before_evaluator_guard": True,
        "human_report_requirement": "REGISTER_THIS_ADAPTER_PATH_AND_EXTERNAL_AUDIT_MANIFEST_WITH_THE_ORIGINAL_REPORT",
        "limitation": "Input container adaptation only; no metric/projection/source/table-object edits."}
    write_json(audit / "schema_adapter_manifest.json", manifest)
    with (audit / "README.md").open("x", encoding="utf-8", newline="\n") as handle:
        handle.write("# Phụ Lục Container Bảng Khi Đánh Giá\n\n"
            "Adapter chỉ lấy danh sách tables từ envelope tại đúng hai canonical input paths. "
            "Giữ nguyên thứ tự, table IDs, bảng, header, cell và giá trị. Các read_json khác dùng nguyên bản.\n\n"
            "Lần evaluation trước đã mở Gold rồi lỗi schema; không phải inference đọc Gold trước lock. "
            "Không chạy lại inference, không sửa predictions, Gold hoặc metric. "
            "Receipt này được ghi ngoài baseline đã khóa trước khi retry; kết quả retry chưa biết lúc ghi.\n\n"
            f"Adapter: `{Path(__file__).resolve()}`. Manifest: `{audit / 'schema_adapter_manifest.json'}`. "
            "Báo cáo human phải dẫn cả hai đường dẫn này cùng báo cáo evaluator nguyên bản.\n")
    for name, expected in source_pins.items():
        require(digest(name) == expected, "adapter/evaluator source drift before retry")
    original_reader, observations = original.read_json, []
    original.read_json = table_reader(original_reader, paths.values(), observations)
    try:
        result = original.evaluate(project, output)
    finally:
        original.read_json = original_reader
    # The original guard confines writes to baseline. Keep post-call audit in stdout.
    return {**result, "schema_adapter_audit_output": str(audit), "table_input_read_observations": observations,
            "schema_adapter_classification": CLASSIFICATION}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--audit-output", type=Path, required=True)
    parser.add_argument("--failed-evaluation-log", type=Path)
    args = parser.parse_args()
    try:
        result = run(args.project_root, args.output, args.audit_output, failed_evaluation_log=args.failed_evaluation_log)
    except Exception as error:
        print(json.dumps({"status": "EVALUATION_SCHEMA_ADAPTER_FAILED", "error_type": type(error).__name__}), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
