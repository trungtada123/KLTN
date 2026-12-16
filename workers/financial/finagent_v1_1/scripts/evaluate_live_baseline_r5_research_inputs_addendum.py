"""Post-lock evaluation inputs from the pinned, working v1 command path."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import importlib
import json
from pathlib import Path
import sys


OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
sys.path.insert(0, str(OWN / "scripts"))

import evaluate_live_baseline_r5_table_container_addendum as table_adapter
from finagent_v11.frozen_reference_r5 import _frozen_imports, verify_frozen_package
from finagent_v11.storage import digest, read_jsonl, write_json


TRACE_PATH = "landingai_parser/phase8/evidence/calculation_traces.jsonl"
TRACE_SHA256 = "4e78f17843292203d5a9fe629007ffabc09f83d4e9dc953b179198b7e14b7d55"
CLASSIFICATION = "POST_LOCK_CANONICAL_DEV_EVALUATION_INPUTS_NOT_INFERENCE_OR_METRIC_CHANGE"


def require(condition, message):
    if not condition:
        raise ValueError("RESEARCH_INPUTS_EVALUATION_ADDENDUM: " + message)


def unique_ids(rows, key):
    require(isinstance(rows, list) and all(isinstance(row, dict) for row in rows), "invalid rows")
    ids = [row.get(key) for row in rows]
    require(all(isinstance(value, str) and value for value in ids) and len(ids) == len(set(ids)),
            "missing or duplicate IDs")
    return ids


def build_gold_specs(traces, gold_rows, helpers):
    gold_ids, trace_ids = unique_ids(gold_rows, "id"), unique_ids(traces, "qa_id")
    require(set(trace_ids).issubset(gold_ids), "foreign calculation trace IDs")
    gold_by_qa = {row["id"]: row for row in gold_rows}
    specs = {}
    # The helper calls and fields are the exact working DEV command composition.
    for trace in traces:
        qa_id = trace["qa_id"]
        operation = helpers.gold_operation(qa_id, trace, gold_by_qa)
        specs[qa_id] = {"gold_operation": operation,
            "gold_evidence_ids": helpers.gold_evidence_ids_from_trace(trace),
            "gold_role_map": helpers.gold_role_map(trace, operation),
            "expected_result": helpers.expected_result_from_trace(qa_id, trace, gold_by_qa)}
    return specs


def build_canonical_heldout_specs(gold_rows, helpers):
    traces = []
    for qa in gold_rows:
        calculation = qa.get("calculation")
        if calculation is None:
            continue
        require(isinstance(calculation, dict), "invalid canonical calculation")
        inputs, evidence = calculation.get("inputs"), calculation.get("input_evidence")
        require(isinstance(inputs, dict) and inputs and isinstance(evidence, dict)
                and set(inputs) == set(evidence), "canonical input/evidence symbols differ")
        operands = []
        for symbol, value in inputs.items():
            locator = evidence[symbol]
            require(isinstance(locator, dict) and isinstance(locator.get("source_unit_id"), str)
                    and locator["source_unit_id"], "canonical input source ID missing")
            operands.append({**locator, "role": symbol, "value": value})
        traces.append({**calculation, "qa_id": qa["id"], "inputs": operands})
    return build_gold_specs(traces, gold_rows, helpers)


def research_evaluator(original, traces, expected_ids, helpers, observations, *, serializer=None):
    require(set(expected_ids) == {"sawaco_dev", "acb_dev2"}, "two registered datasets required")
    expected_sets = {name: set(ids) for name, ids in expected_ids.items()}
    require(all(len(ids) == len(expected_sets[name]) for name, ids in expected_ids.items())
            and expected_sets["sawaco_dev"].isdisjoint(expected_sets["acb_dev2"]), "invalid dataset IDs")

    def evaluate(gold_rows, *args, **kwargs):
        ids = set(unique_ids(gold_rows, "id"))
        matches = [name for name, registered in expected_sets.items() if ids == registered]
        require(len(matches) == 1, "Gold IDs differ from the registered dataset")
        require("calculation_gold_specs" not in kwargs, "conflicting calculation specs")
        dataset = matches[0]
        if dataset == "sawaco_dev":
            kwargs["calculation_gold_specs"] = build_gold_specs(traces, gold_rows, helpers)
        else:
            kwargs["calculation_gold_specs"] = build_canonical_heldout_specs(gold_rows, helpers)
        observations.append({"dataset": dataset, "gold_qa_count": len(gold_rows),
            "canonical_dev_specs_supplied": dataset == "sawaco_dev",
            "canonical_heldout_input_evidence_projection": dataset == "acb_dev2",
            "calculation_spec_count": len(kwargs["calculation_gold_specs"]),
            "original_metric_function_called": True})
        result = original(gold_rows, *args, **kwargs)
        return serializer(result) if serializer is not None else result

    return evaluate


def read_reference_traces(project_root, expected_ids):
    path = Path(project_root).resolve() / TRACE_PATH
    require(path.is_file() and digest(path) == TRACE_SHA256, "canonical DEV trace hash drift")
    traces = read_jsonl(path)
    ids = unique_ids(traces, "qa_id")
    require(set(ids).issubset(expected_ids), "canonical trace IDs differ from registered DEV questions")
    return traces, {"path": str(path), "sha256": TRACE_SHA256, "qa_ids": ids, "trace_count": len(traces),
        "post_lock_gold_derived_evaluation_input": True, "used_for_inference": False,
        "working_reference": "finagent_final/src/finagent/commands.py:130"}


def legacy_target_builder(original, observations):
    def build(evidence, **kwargs):
        if evidence.get("source_type") == "table_cell":
            evidence = {**evidence, "source_type": "table"}
            observations.append({"from": "table_cell", "to": "table", "canonical_locator_changed": False})
        return original(evidence, **kwargs)
    return build


@contextmanager
def legacy_table_evidence_binding(observations):
    targets = importlib.import_module("finagent.evaluation.gold_targets")
    saved = targets.build_evidence_target
    targets.build_evidence_target = legacy_target_builder(saved, observations)
    try:
        yield
    finally:
        targets.build_evidence_target = saved


def frozen_evaluation_modules(project_root):
    root, pins = verify_frozen_package(project_root)
    names = ("src/finagent/commands.py", "src/finagent/evaluation/benchmark.py",
             "src/finagent/evaluation/calculation.py", "src/finagent/evaluation/gold_targets.py",
             "src/finagent/verbalization/common.py")
    require(all(name in pins and digest(root / name) == pins[name] for name in names),
            "working evaluation source drift")
    with _frozen_imports(root, pins):
        benchmark = importlib.import_module("finagent.evaluation.benchmark")
        calculation = importlib.import_module("finagent.evaluation.calculation")
        common = importlib.import_module("finagent.verbalization.common")
    return benchmark, calculation, common.json_safe, {"source_files": {str(root / name): pins[name] for name in names},
        "composition": "EXACT_COMMANDS_DEV_GOLD_SPEC_HELPER_CALLS_AND_KEYWORD",
        "metric_implementation_changed": False}


def run(project_root, output, research_audit_output, table_audit_output, *, failed_evaluation_logs=None):
    project, output, audit, table_audit = (Path(path).resolve() for path in
        (project_root, output, research_audit_output, table_audit_output))
    require(project == OWN.parent and output.parent == OWN / "runs"
            and output.name.startswith("live_baseline_r5_"), "registered baseline boundary required")
    require(audit.parent == OWN / "runs" and audit.name.startswith("live_baseline_r5_research_inputs_addendum_20261021_")
            and not audit.exists() and audit != output and audit != table_audit, "new external research audit required")
    original = table_adapter.load_original_evaluator()
    barrier = original.validate_pre_gold(project, output)
    for item, predictions in barrier["pending"]:
        original.verify_projection(predictions, barrier["layers"][item["dataset"]])
    upstream = original.verify_upstream_integrity(project, output, barrier["preregistration"], barrier["lock"])
    benchmark, helpers, serializer, source_receipt = frozen_evaluation_modules(project)
    expected_ids = {dataset: [row["qa_id"] for row in barrier["questions"][dataset]]
                    for dataset in original.DATASETS}
    traces, trace_receipt = read_reference_traces(project, expected_ids["sawaco_dev"])
    logs = failed_evaluation_logs or [
        OWN / "runs/continuation_r5_outcomes_20261021_a/evaluate_baseline.stderr.log",
        OWN / "runs/evaluation_diagnostics_20261021/baseline_evaluation_failure_2.md"]
    previous = []
    for name in logs:
        path = Path(name).resolve()
        require(path.is_file() and path.is_relative_to(OWN / "runs") and not path.is_relative_to(output),
                "previous evaluation evidence path unavailable")
        previous.append({"path": str(path), "sha256": digest(path),
            "evidence_kind": "ROOT_TRANSCRIPTION_OF_TOOL_OUTPUT" if path.suffix == ".md" else "ORIGINAL_RUNTIME_STDERR"})
    source_pins = {str(Path(__file__).resolve()): digest(__file__),
                   str(Path(table_adapter.__file__).resolve()): digest(table_adapter.__file__)}
    receipt = {"schema_version": "live_baseline_r5_research_inputs_addendum_v1", "classification": CLASSIFICATION,
        "recorded_at": datetime.now(timezone.utc).isoformat(), "stage": "POST_LOCK_BEFORE_EVALUATOR_RETRY",
        "baseline_output": str(output), "prediction_lock_sha256": digest(output / "prediction_lock.json"),
        "preregistration_sha256": digest(output / "preregistration.json"), "source_pins": source_pins,
        "frozen_evaluation_source": source_receipt, "canonical_dev_calculation_traces": trace_receipt,
        "upstream_verified_before_trace_read": upstream, "previous_failures": previous,
        "previous_evaluation_already_opened_gold": True, "all_prediction_gates_passed_before_trace_read": True,
        "source_gold_annotations_used_only_after_lock_for_evaluation": True,
        "pre_gold_preregistration_claim": False, "gold_or_predictions_modified": False,
        "legacy_target_evidence_enum_projection": {"table_cell": "table"},
        "enum_projection_scope": "LEGACY_TARGET_BUILDER_ONLY_CANONICAL_GOLD_AND_ALL_OTHER_METRICS_UNCHANGED",
        "heldout_calculation_projection": "NATIVE_INPUTS_AND_INPUT_EVIDENCE_TO_LIST_FOR_EXACT_FROZEN_HELPERS",
        "unrecognized_symbol_roles": "NOT_INVENTED_FROZEN_HELPER_RETURNS_NO_ROLE_MAPPING",
        "serialization": "EXACT_FROZEN_COMMON_JSON_SAFE_AFTER_METRIC_AGGREGATION_NAN_AS_NULL_NOT_ZERO",
        "old_expected_hashes_refreshed": False, "new_inference_or_api_calls": 0,
        "table_audit_output": str(table_audit), "evaluation_retry_result": "UNKNOWN_AT_RECEIPT_WRITE"}
    audit.mkdir()
    write_json(audit / "research_input_receipt.json", receipt)
    with (audit / "README.md").open("x", encoding="utf-8", newline="\n") as handle:
        handle.write("# Phu Luc Dau Vao Evaluation Tu Code V1\n\n"
            "Chi sau lock 100 outcomes va cac gate projection/upstream moi doc canonical DEV calculation traces. "
            "Dung dung helper composition cua commands.py frozen; ACB giu nguyen duong metric tu Gold da khoa. "
            "Khong sua Gold, predictions, operation detector hoac metric. Day la adapter sau lock, "
            "sau lan Gold-open truoc, khong phai preregistration inference truoc Gold. "
            "Ket qua retry chua biet luc ghi receipt; ket qua thuc te duoc tra o stdout.\n")
    for path, expected in source_pins.items():
        require(digest(path) == expected, "adapter source drift before evaluation")
    saved, observations, enum_observations = benchmark.evaluate_layers, [], []
    benchmark.evaluate_layers = research_evaluator(saved, traces, expected_ids, helpers, observations,
                                                  serializer=serializer)
    try:
        with legacy_table_evidence_binding(enum_observations):
            result = table_adapter.run(project, output, table_audit,
                                       failed_evaluation_log=Path(previous[0]["path"]))
    finally:
        benchmark.evaluate_layers = saved
    return {**result, "research_input_audit_output": str(audit), "research_input_observations": observations,
            "research_input_classification": CLASSIFICATION,
            "legacy_target_enum_projection_count": len(enum_observations)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--research-audit-output", type=Path, required=True)
    parser.add_argument("--table-audit-output", type=Path, required=True)
    parser.add_argument("--failed-evaluation-log", type=Path, action="append")
    args = parser.parse_args()
    try:
        result = run(args.project_root, args.output, args.research_audit_output, args.table_audit_output,
                     failed_evaluation_logs=args.failed_evaluation_log)
    except Exception as error:
        print(json.dumps({"status": "RESEARCH_INPUT_ADAPTER_FAILED", "error_type": type(error).__name__}), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
