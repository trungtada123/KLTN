"""Post-lock behavioral parity only; no inference, Gold, evaluation or network."""

import argparse
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import sys


OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
from finagent_v11.baseline import FROZEN_RUN_REGISTRY_SHA256
from finagent_v11.frozen_reference_r5 import verify_frozen_package


DATASETS = ("sawaco_dev", "acb_dev2")
FILES = ("raw_top5.jsonl", "dense_top20.jsonl", "bm25_top20.jsonl", "atomic_rankings.jsonl",
         "inference_trace.jsonl", "structured_answer_plans.jsonl", "e1_plans.jsonl",
         "structure_candidates.jsonl", "rendered_prompt_hashes.jsonl")
SCORE_FIELDS = {"score", "dense_score", "bm25_score", "rrf_score", "raw_score", "relative_score"}
RUNTIME_FIELDS = {"search_latency_ms", "elapsed_seconds", "latency_seconds"}
PRIMARY_BEHAVIOR_FIELDS = {
    "raw_ranked_chunk_ids", "dense_top20_chunk_ids", "bm25_top20_chunk_ids",
    "s2_all_ranked_ids", "s2_ranked_prefix_ids", "trace_ranked_prefix_ids", "route", "answer_mode",
    "operation", "raw_retrieval_k", "atomic_k", "selected_evidence_ids", "operand_ids", "operand_roles",
    "formula", "decimal_result_numeric", "planner_ready", "plan_status", "evidence_ready", "calculation_ready",
    "e1_operation", "e1_formula", "e1_planner_ready", "e1_decimal_result_numeric", "e1_rounded_result_numeric",
}
MISSING = object()
NA = object()


def require(condition, message):
    if not condition:
        raise ValueError("BLOCKED_R5_BEHAVIOR_AUDIT: " + message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def write_json(path, value):
    with Path(path).open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")


class Reader:
    """Explicit closed-flow read ledger, not an OS hostile-code sandbox."""
    def __init__(self):
        self.events = []

    def checked(self, path):
        path = Path(path).resolve()
        parts = [part.casefold() for part in path.parts]
        require(not any(part.startswith("qa_gold") or "fpt" in part for part in parts)
                and path.name != ".env", "Gold/FPT/secret paths prohibited")
        require(not any(part in {"evaluation", "evaluations"} for part in parts)
                or "src" in parts, "evaluation outputs prohibited")
        return path

    def hash(self, path):
        path = self.checked(path)
        self.events.append({"path": str(path), "access": "hash_only"})
        return sha(path.read_bytes())

    def json(self, path):
        path = self.checked(path)
        self.events.append({"path": str(path), "access": "metadata_json"})
        return json.loads(path.read_bytes())

    def jsonl(self, path):
        path = self.checked(path)
        self.events.append({"path": str(path), "access": "post_lock_inference_artifact_jsonl"})
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def inside(root, relative):
    path = (root / relative).resolve()
    require(not Path(relative).is_absolute() and path != root and path.is_relative_to(root), "path escapes root")
    return path


def load_verified_jsonl(reader, path, expected):
    require(reader.hash(path) == expected, "artifact hash drift: " + str(path))
    return reader.jsonl(path)


def verify_gate(project, baseline):
    """All lock/pins/expected lineage checks precede every JSONL body read."""
    project, baseline = Path(project).resolve(), Path(baseline).resolve()
    require(baseline.parent == OWN / "runs" and baseline.name.startswith("live_baseline_r5_"), "baseline boundary")
    reader = Reader()
    lock = reader.json(baseline / "prediction_lock.json")
    require(lock.get("PREDICTIONS_LOCKED") is True and lock.get("fresh_live_baseline") is True
            and lock.get("qa_count") == 100 and lock.get("gold_reads_before_lock") == 0
            and lock.get("gemini_generation_complete") is True, "fresh complete joint 100-QA lock required")
    require(not (baseline / "failure.json").exists(), "failed attempt cannot be audited as accepted")
    for name in ("preregistration", "access_log"):
        require(reader.hash(baseline / (name + ".json")) == lock.get(name + "_sha256"), "lock metadata hash drift")
    prereg, access = reader.json(baseline / "preregistration.json"), reader.json(baseline / "access_log.json")
    require(access.get("gold_content_reads") == 0 and access.get("gold_reads_before_lock", 0) == 0
            and access.get("fpt_content_reads") == 0 and access.get("old_predictions_used_for_inference") is False
            and access.get("denied_events", access.get("denied")) == [], "joint access isolation invalid")
    require(prereg.get("policy", {}).get("revision") == "live_baseline_r5"
            and prereg["policy"].get("datasets") == list(DATASETS), "unregistered baseline policy")
    all_pins = {}
    for field in ("implementation_pins", "dependency_pins"):
        pins = prereg.get(field)
        require(isinstance(pins, dict) and pins, "missing source/dependency pins")
        for name, expected in pins.items():
            path = Path(name).resolve()
            require(path.is_relative_to(project), "dependency outside project")
            require(reader.hash(path) == expected, "source/dependency hash drift")
            all_pins[path] = expected
    frozen, package_pins = verify_frozen_package(project)
    registry_path = frozen / "FINAL_RUN_MANIFEST.json"
    require(reader.hash(registry_path) == FROZEN_RUN_REGISTRY_SHA256, "frozen run registry drift")
    registry = reader.json(registry_path)
    registered = {item["path"]: item["sha256"] for item in registry["artifacts"]}
    artifacts = lock.get("attempt_artifacts")
    require(isinstance(artifacts, dict) and artifacts, "missing fresh artifact pins")
    for relative, pin in artifacts.items():
        path = inside(baseline, relative)
        require(isinstance(pin, dict) and path.is_file() and path.stat().st_size == pin.get("size_bytes")
                and reader.hash(path) == pin.get("sha256"), "fresh sidecar hash drift")
    items = lock.get("predictions")
    require(isinstance(items, list) and len(items) == 2
            and {item.get("dataset") for item in items} == set(DATASETS), "joint matrix incomplete")
    contexts = {}
    for dataset in DATASETS:
        item = next(item for item in items if item["dataset"] == dataset)
        ids = item.get("qa_ids")
        require(item.get("qa_count") == 50 and isinstance(ids, list) and len(ids) == len(set(ids)) == 50,
                "50 unique ordered QA IDs required")
        prediction = baseline / dataset / "predictions.jsonl"
        require(Path(item["path"]).resolve() == prediction and reader.hash(prediction) == item["sha256"],
                "fresh predictions path/hash drift")
        prefix = "runs/dev_regression" if dataset == "sawaco_dev" else "runs/acb_heldout/predictions"
        source_manifest = frozen / prefix / "prediction_manifest.json"
        expected_manifest_sha = registered.get(prefix + "/prediction_manifest.json")
        require(expected_manifest_sha and source_manifest in all_pins
                and reader.hash(source_manifest) == all_pins[source_manifest] == expected_manifest_sha,
                "recorded prediction manifest lineage drift")
        recorded = reader.json(source_manifest)
        require(recorded.get("PREDICTIONS_LOCKED") is True and recorded.get("gold_reads_before_lock") == 0,
                "recorded reference isolation invalid")
        require(recorded.get("qa_count") == 50 and recorded.get("qa_ids") == ids,
                "recorded reference QA ID/order differs from fresh lock")
        recorded_pins = {entry["path"]: entry["sha256"] for entry in recorded["artifacts"]}
        parity = prereg.get("recorded_parity_inputs", {}).get(dataset)
        require(isinstance(parity, dict) and all(name in parity for name in FILES), "recorded parity registry incomplete")
        paths = {}
        for name in FILES:
            fresh = baseline / dataset / name
            expected = frozen / prefix / name
            pin = parity[name]
            require(Path(pin["path"]).resolve() == expected and expected in all_pins
                    and pin.get("sha256") == all_pins[expected] == recorded_pins.get(name),
                    "recorded expected path/hash lineage drift")
            fresh_pin = artifacts.get(dataset + "/" + name)
            require(isinstance(fresh_pin, dict) and reader.hash(fresh) == fresh_pin["sha256"], "fresh layer not pinned")
            require(reader.hash(expected) == pin["sha256"], "expected artifact hash drift")
            paths[name] = {"fresh": str(fresh), "expected": str(expected),
                           "fresh_sha256": fresh_pin["sha256"], "expected_sha256": pin["sha256"]}
        contexts[dataset] = {"qa_ids": ids, "paths": paths}
    return {"reader": reader, "baseline": baseline, "contexts": contexts,
            "prediction_lock_sha256": reader.hash(baseline / "prediction_lock.json"),
            "frozen_source_pins": package_pins, "all_integrity_gates_passed_before_body_reads": True}


def _get(row, *keys):
    for key in keys:
        if not isinstance(row, dict) or key not in row:
            return MISSING
        row = row[key]
    return row


def _ids(row, field, identifier):
    values = _get(row, field)
    if not isinstance(values, list) or any(not isinstance(value, dict) or identifier not in value for value in values):
        return MISSING
    return [value[identifier] for value in values]


def _calc(plan, field):
    calc = _get(plan, "calculation")
    if calc is None and _get(plan, "answer_mode") == "evidence":
        return NA
    return _get(calc, field)


def _operands(plan, mode):
    operands = _calc(plan, "operands")
    if operands is NA or operands is MISSING:
        return operands
    if not isinstance(operands, list):
        return MISSING
    if mode == "ids":
        return [item["evidence_id"] for item in operands] if all(
            isinstance(item, dict) and "evidence_id" in item for item in operands) else MISSING
    if mode == "roles":
        return [{"role": item["role"], "evidence_id": item["evidence_id"]} for item in operands] if all(
            isinstance(item, dict) and "role" in item and "evidence_id" in item for item in operands) else MISSING
    return operands


def _decimal(value):
    if value is MISSING or value is NA:
        return value
    if value is None or isinstance(value, bool):
        return MISSING
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else MISSING
    except InvalidOperation:
        return MISSING


def project(rows):
    trace, plan, atomic, structure = (rows.get(name, {}) for name in (
        "inference_trace.jsonl", "structured_answer_plans.jsonl", "atomic_rankings.jsonl", "structure_candidates.jsonl"))
    ranked = _ids(atomic, "ranked_candidates", "candidate_id")
    window = _get(trace, "retrieval_k")
    prefix = ranked[:window] if isinstance(ranked, list) and type(window) is int and window > 0 else MISSING
    mode, status = _get(plan, "answer_mode"), _get(plan, "status")
    ready = (status == "ready") if status is not MISSING else MISSING
    operation = _get(trace, "predicted_operation")
    if operation is None and _get(trace, "route") == "evidence":
        operation = NA
    e1 = rows.get("e1_plans.jsonl", {})
    e1_calc = NA if _get(plan, "calculation") is None and mode == "evidence" else e1
    e1_field = lambda key: NA if e1_calc is NA else _get(e1_calc, key)
    return {
        "raw_ranked_chunk_ids": _ids(rows.get("raw_top5.jsonl", {}), "results", "chunk_id"),
        "dense_top20_chunk_ids": _ids(rows.get("dense_top20.jsonl", {}), "results", "chunk_id"),
        "bm25_top20_chunk_ids": _ids(rows.get("bm25_top20.jsonl", {}), "results", "chunk_id"),
        "s2_all_ranked_ids": ranked, "s2_ranked_prefix_ids": prefix,
        "trace_ranked_prefix_ids": _get(trace, "retrieved_evidence_ids"),
        "route": _get(trace, "route"), "answer_mode": mode, "operation": operation,
        "raw_retrieval_k": _get(structure, "retrieval_top_k"), "atomic_k": window,
        "selected_evidence_ids": _get(trace, "selected_evidence_ids"),
        "operand_ids": _operands(plan, "ids"), "operand_roles": _operands(plan, "roles"),
        "operand_payload": _operands(plan, "full"), "formula": _calc(plan, "formula"),
        "decimal_result_numeric": _decimal(_calc(plan, "result")),
        "decimal_result_exact_string": _calc(plan, "result"),
        "e1_operation": e1_field("operation"), "e1_formula": e1_field("formula"),
        "e1_operands": e1_field("operands"), "e1_planner_ready": e1_field("planner_ready"),
        "e1_decimal_result_numeric": _decimal(e1_field("result")),
        "e1_decimal_result_exact_string": e1_field("result"),
        "e1_rounded_result_numeric": _decimal(e1_field("rounded_result")),
        "e1_rounded_result_exact_string": e1_field("rounded_result"),
        "planner_ready": _calc(plan, "planner_ready"), "plan_status": status,
        "evidence_ready": ready if mode == "evidence" else NA if mode == "calculation" else MISSING,
        "calculation_ready": ready if mode == "calculation" else NA if mode == "evidence" else MISSING,
        "system_prompt_sha256": _get(rows.get("rendered_prompt_hashes.jsonl", {}), "system_prompt_sha256"),
        "user_prompt_sha256": _get(rows.get("rendered_prompt_hashes.jsonl", {}), "user_prompt_sha256"),
    }


def _without(value, keys):
    if isinstance(value, dict):
        return {key: _without(item, keys) for key, item in value.items() if key not in keys}
    if isinstance(value, list):
        return [_without(item, keys) for item in value]
    return value


def artifact_difference(actual, expected):
    if actual == expected:
        return "OBJECT_EXACT"
    if _without(actual, SCORE_FIELDS) == _without(expected, SCORE_FIELDS):
        return "SCORE_ONLY_DIFFERENCE"
    if _without(actual, RUNTIME_FIELDS) == _without(expected, RUNTIME_FIELDS):
        return "RUNTIME_ONLY_DIFFERENCE"
    if _without(actual, SCORE_FIELDS | RUNTIME_FIELDS) == _without(expected, SCORE_FIELDS | RUNTIME_FIELDS):
        return "SCORE_AND_RUNTIME_ONLY_DIFFERENCE"
    return "NON_SCORE_BEHAVIOR_OR_METADATA_DIFFERENCE"


def _status(actual, expected):
    if actual is MISSING or expected is MISSING:
        return "UNAVAILABLE"
    if actual is NA and expected is NA:
        return "NOT_APPLICABLE"
    if actual is NA or expected is NA:
        return "MISMATCH"
    return "MATCH" if actual == expected and type(actual) is type(expected) else "MISMATCH"


def _display(value):
    if value is MISSING or value is NA:
        return None
    return str(value) if isinstance(value, Decimal) else value


def compare_dataset(actual, expected, qa_ids):
    indexes = []
    for bundle in (actual, expected):
        index = {}
        for name in FILES:
            rows = bundle.get(name, [])
            ids = [row.get("qa_id") for row in rows]
            require(len(ids) == len(set(ids)) and set(ids) <= set(qa_ids), "duplicate/unknown layer QA IDs")
            index[name] = {row["qa_id"]: row for row in rows}
        indexes.append(index)
    counters, per_question = {}, []
    for qa_id in qa_ids:
        views = [project({name: index[name].get(qa_id, {}) for name in FILES}) for index in indexes]
        statuses, differences = {}, {}
        for field in views[0]:
            first, second = views[0][field], views[1][field]
            status = _status(first, second)
            statuses[field] = status
            counters.setdefault(field, Counter())[status] += 1
            if status != "MATCH":
                differences[field] = {"status": status, "actual": _display(first), "expected": _display(second)}
        per_question.append({"qa_id": qa_id, "field_statuses": statuses, "nonmatches": differences})
    fields = {field: {"observed": sum(counts.values()), "eligible": counts["MATCH"] + counts["MISMATCH"],
                      "matched": counts["MATCH"], "mismatched": counts["MISMATCH"],
                      "not_applicable": counts["NOT_APPLICABLE"], "unavailable": counts["UNAVAILABLE"]}
              for field, counts in counters.items()}
    artifacts = {name: {"difference_classification": artifact_difference(actual.get(name), expected.get(name)),
                        "actual_qa_id_order_exact": [row.get("qa_id") for row in actual.get(name, [])] == qa_ids,
                        "expected_qa_id_order_exact": [row.get("qa_id") for row in expected.get(name, [])] == qa_ids}
                 for name in FILES}
    return {"qa_count": len(qa_ids), "fields": fields, "per_question": per_question, "artifacts": artifacts,
            "field_mismatch_observations": sum(item["mismatched"] for item in fields.values()),
            "field_mismatch_observations_definition": "Sum across fields and QA; not a count of wrong questions. Includes full operand payload metadata and exact formatting.",
            "primary_behavior_fields": sorted(PRIMARY_BEHAVIOR_FIELDS),
            "primary_behavior_mismatched_qa_count": sum(any(
                row["field_statuses"][field] == "MISMATCH" for field in PRIMARY_BEHAVIOR_FIELDS)
                for row in per_question),
            "primary_behavior_mismatch_definition": "QA with at least one ID/order/route/operation/K/formula/Decimal-value/readiness mismatch; excludes full operand metadata, exact-string formatting and prompt hashes. Not accuracy against Gold.",
            "unavailable_field_observations": sum(item["unavailable"] for item in fields.values()),
            "window_policy": "Each side uses its persisted trace.retrieval_k from frozen source, never a new K",
            "comparison_is_accuracy_against_gold": False}


def report_text(results):
    lines = ["# Parity Hành Vi Baseline Live R5", "", "So fresh inference với saved v1 sau joint lock; không phải accuracy với Gold.", "",
             "| Tập | Field | Eligible | Match | Mismatch | Không áp dụng | Unavailable |", "|---|---|---:|---:|---:|---:|---:|"]
    for dataset, result in results.items():
        for field, value in result["fields"].items():
            lines.append(f"| {dataset} | {field} | {value['eligible']} | {value['matched']} | {value['mismatched']} | {value['not_applicable']} | {value['unavailable']} |")
    lines += ["", "## Diễn Giải", "", "Missing ở một hoặc hai phía luôn là UNAVAILABLE, không được tính match. "
              "Calculation fields null explicit ở evidence mode là NOT_APPLICABLE. Decimal numeric equality và exact string/value type được báo riêng. "
              "Prefix dùng K persisted của từng bên; không đổi TopK. Ready flags được suy từ exact plan answer_mode/status, không phải quan sát một flag historical không tồn tại.", "",
              "Score-only/runtime-only chỉ khi bỏ đúng các field quan sát đó thì toàn bộ object còn lại bằng nhau. "
              "field_mismatch_observations là tổng field observations, không phải số QA sai; full operand payload có thể lệch score/rank metadata mà operand IDs vẫn giống nhau. "
              "primary_behavior_mismatched_qa_count chỉ đếm QA lệch ID/order/route/operation/K/formula/Decimal value/readiness theo danh sách công khai trong JSON; không dùng full operand metadata để kết luận chọn sai operand. "
              "ID/selection/formula/prompt khác không bị bỏ qua bằng tolerance. Parity không chứng minh khả năng generalization hay semantic accuracy. "
              "Không chỉnh source, Gold, expected hashes hoặc predictions từ kết quả audit. Không inference/API/evaluation; FPT không mở.", ""]
    return "\n".join(lines)


def audit(project, baseline, output):
    project, baseline, output = Path(project).resolve(), Path(baseline).resolve(), Path(output).resolve()
    require(output.parent == OWN / "runs" and output.name.startswith("live_baseline_r5_behavior_audit_")
            and output != baseline and not output.exists(), "new append-only audit output required")
    barrier = verify_gate(project, baseline)
    reader = barrier["reader"]
    results = {}
    for dataset, context in barrier["contexts"].items():
        bundles = [{}, {}]
        for name, paths in context["paths"].items():
            bundles[0][name] = load_verified_jsonl(reader, paths["fresh"], paths["fresh_sha256"])
            bundles[1][name] = load_verified_jsonl(reader, paths["expected"], paths["expected_sha256"])
        result = compare_dataset(*bundles, context["qa_ids"])
        for name, paths in context["paths"].items():
            result["artifacts"][name].update(paths, byte_exact=paths["fresh_sha256"] == paths["expected_sha256"])
        results[dataset] = result
    output.mkdir()
    write_json(output / "preregistration.json", {"classification": "POST_LOCK_READ_ONLY_BEHAVIOR_AUDIT_NOT_INFERENCE",
        "created_at_utc": datetime.now(timezone.utc).isoformat(), "baseline": str(baseline),
        "prediction_lock_sha256": barrier["prediction_lock_sha256"], "script_sha256": reader.hash(Path(__file__)),
        "expected_artifact_paths_and_hashes": {dataset: value["paths"] for dataset, value in barrier["contexts"].items()},
        "all_integrity_gates_passed_before_body_reads": True, "gold_reads": 0, "fpt_reads": 0, "network_calls": 0})
    for dataset, result in results.items():
        write_json(output / (dataset + ".json"), result)
    summary = {"status": "POST_LOCK_BEHAVIOR_AUDIT_COMPLETE_NOT_ACCURACY", "results": results,
               "gold_reads": 0, "fpt_reads": 0, "network_calls": 0, "predictions_modified": False,
               "semantic_accuracy": None, "automatic_release_authorized": False}
    write_json(output / "summary.json", summary)
    write_json(output / "access_log.json", {"events": reader.events, "gold_reads": 0, "fpt_reads": 0,
                                            "network_calls": 0, "audit_boundary": "Closed explicit-reader flow; not an OS sandbox"})
    with (output / "report.md").open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(report_text(results))
    paths = sorted(path for path in output.iterdir() if path.is_file())
    write_json(output / "manifest.json", {"classification": "SEPARATE_ADDENDUM_NO_BASELINE_ARTIFACT_MUTATION",
        "artifacts": {path.name: {"sha256": reader.hash(path), "size_bytes": path.stat().st_size} for path in paths},
        "manifest_self_hash": False, "baseline_prediction_lock_sha256": barrier["prediction_lock_sha256"]})
    return {"status": summary["status"], "datasets": len(results), "qa_count": 100, "output": str(output)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, default=OWN.parent)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(audit(args.project_root, args.baseline, args.output), ensure_ascii=False, indent=2))
