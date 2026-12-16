"""Audit-only R3 blockers; labels must never become R4 inference inputs."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys

OWN = Path(__file__).resolve().parents[1]
DATASETS = ("sawaco_dev", "acb_dev2")
ARMS = {"frozen_v1_recorded", "r1_control", "query_only", "metadata_only",
        "combined_lexical", "combined_hybrid"}


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def read_jsonl(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()
            if line.strip()]


def require(value, message):
    if not value:
        raise ValueError(message)


def candidate_identity(prediction, by_fact, registry_index):
    fact_ids, source_ids = set(), set()
    for retrieval in prediction.get("retrieval", {}).values():
        for candidate in retrieval.get("candidates", []):
            if candidate.get("fact_id"):
                identifier = candidate["fact_id"]
                require(identifier in by_fact, "candidate fact absent from locked catalog")
                fact_ids.add(identifier)
                source_ids.add(by_fact[identifier].source_unit_id)
            else:
                identifier = candidate.get("source_unit_id")
                require(identifier in registry_index, "narrative candidate absent from canonical registry")
                source_ids.add(identifier)
    return fact_ids, source_ids


def first_blocker(prediction, target, strict, canonical, source_records, operand_rows,
                  *, valid_roles):
    """Ordered observable blockers, not a claim that only one cause exists."""
    spec = prediction["query_spec"]
    if strict["numeric_answer_correct"] or strict["source_backed_exact_literal_pass"]:
        return "DETERMINISTIC_CONTRACT_PASS", "GOLD_BACKED_EVALUATION"
    if spec.get("clarification_reasons"):
        return "QUERYSPEC_CLARIFICATION", "SOURCE_ONLY_EXECUTION_WITH_GOLD_CONTEXT"
    calculation = target.get("calculation") or {}
    if calculation and (spec.get("task") != "calculation"
                        or spec.get("operation") != calculation.get("operation")):
        return "QUERYSPEC_OPERATION_MISMATCH", "GOLD_BACKED_OPERATION_ANNOTATION"
    if target.get("category") == "narrative" and spec.get("task") != "narrative":
        return "QUERYSPEC_NARRATIVE_ROUTE_MISMATCH", "GOLD_BACKED_CATEGORY_ANNOTATION"
    if spec.get("task") == "narrative":
        return "NARRATIVE_EXCERPT_NOT_VERIFIED_ANSWER", "SOURCE_ONLY_CAPABILITY_CONTRACT"
    if not valid_roles:
        return "QUERYSPEC_INVALID_ROLES", "SOURCE_ONLY_EXECUTION"
    table_records = [row for row in source_records if row["source_type"] == "table_cell"]
    if any(not row["catalog_fact_ids"] for row in table_records):
        return "REPRESENTATION_CANONICAL_CELL_ABSENT", "GOLD_BACKED_CANONICAL_ID"
    if any(row["metadata_unready_for_all_operands"] for row in table_records):
        return "REPRESENTATION_METADATA_OR_GROUNDING_BLOCKED", "GOLD_BACKED_CANONICAL_ID_AND_SOURCE_ONLY_GUARD"
    if any(not row["metadata_compatible_roles"] for row in table_records):
        return "QUERY_SOURCE_METADATA_INCOMPATIBLE", "GOLD_BACKED_CANONICAL_ID_NOT_SEMANTIC_CAUSE_PROOF"
    if not canonical["complete"]:
        return "CANDIDATE_CANONICAL_EVIDENCE_ABSENT", "GOLD_BACKED_CANONICAL_ID"
    if any(not row["metric_and_hint_matching_roles"] for row in table_records):
        return "BINDING_METRIC_OR_TABLE_HINT_REJECTS_CANONICAL", "GOLD_BACKED_CANONICAL_ID_NOT_QUERY_ERROR_PROOF"
    if any(row["verified_matching_count"] > 1 for row in operand_rows):
        return "BINDING_GLOBAL_AMBIGUITY", "SOURCE_ONLY_GLOBAL_BINDING_GUARD"
    if any(row["source_guard_blockers"] for row in table_records):
        return "BINDING_CANONICAL_GUARD_BLOCKED", "GOLD_BACKED_CANONICAL_ID_AND_SOURCE_ONLY_GUARD"
    if prediction.get("reasons"):
        return "RELATIONSHIP_OR_EXECUTION_GUARD", "SOURCE_ONLY_EXECUTION"
    return "OUTPUT_OR_EVALUATOR_CONTRACT_REQUIRES_REVIEW", "GOLD_BACKED_EVALUATION_NOT_FULL_SEMANTIC_JUDGE"


def classify_question(prediction, target, facts, registry, api):
    spec = api["QuerySpec"].from_dict(prediction["query_spec"])
    expected_ids = api["canonical_ids"](target, registry)
    strict = api["evaluate_answers"]([prediction], [target], registry)["per_question"][0]
    by_fact = {fact.fact_id: fact for fact in facts}
    by_source = defaultdict(list)
    for fact in facts:
        by_source[fact.source_unit_id].append(fact)
    registry_index = {row["source_unit_id"]: row for row in registry}
    candidate_ids, candidate_source_ids = candidate_identity(prediction, by_fact, registry_index)
    canonical = {"expected_source_ids": expected_ids,
                 "present_source_ids": sorted(set(expected_ids) & candidate_source_ids),
                 "missing_source_ids": sorted(set(expected_ids) - candidate_source_ids),
                 "complete": set(expected_ids).issubset(candidate_source_ids)}
    operands = []
    for operand in spec.operands:
        exact = [fact for fact in facts if api["metric_matches"](fact, operand)]
        compatible = [fact for fact in exact if api["compatible_metadata"](fact, operand)]
        ready = [fact for fact in compatible if not api["binding_blockers"](fact, operand)]
        operands.append({"role": operand.role, "query_metric": operand.metric,
                         "query_table_hint": operand.table_hint,
                         "metric_and_hint_match_count": len(exact),
                         "metadata_compatible_count": len(compatible),
                         "verified_matching_count": len(ready),
                         "verified_matching_fact_ids": [fact.fact_id for fact in ready],
                         "verified_in_candidate_count": sum(fact.fact_id in candidate_ids for fact in ready),
                         "source_only_unresolved_metric_or_hint": not exact})
    source_records = []
    for identifier in expected_ids:
        source = registry_index[identifier]
        matches = by_source[identifier]
        compatible_roles = [operand.role for operand in spec.operands
                            if any(api["compatible_metadata"](fact, operand) for fact in matches)]
        matching_roles = [operand.role for operand in spec.operands
                          if any(api["metric_matches"](fact, operand)
                                 and api["compatible_metadata"](fact, operand) for fact in matches)]
        # An operand with no metadata restrictions exposes intrinsic source blockers.
        neutral = api["OperandSpec"]("audit_only", "audit_only", None)
        intrinsic = {reason for fact in matches for reason in api["binding_blockers"](fact, neutral)
                     if reason != "metadata_mismatch"}
        ready_for_any = any(not api["binding_blockers"](fact, neutral) for fact in matches)
        source_records.append({"source_unit_id": identifier, "source_type": source["source_type"],
                               "page": source.get("page"), "catalog_fact_ids": [f.fact_id for f in matches],
                               "catalog_metrics": [f.metric for f in matches],
                               "catalog_metric_paths": [list(f.metric_path) for f in matches],
                               "catalog_column_paths": [list(f.column_path) for f in matches],
                               "catalog_periods": [{"start": f.period_start, "end": f.period_end,
                                                    "kind": f.period_kind} for f in matches],
                               "metadata_compatible_roles": compatible_roles,
                               "metric_and_hint_matching_roles": matching_roles,
                               "source_guard_blockers": sorted(intrinsic),
                               "metadata_unready_for_all_operands": bool(matches) and not ready_for_any,
                               "in_candidate_union": identifier in candidate_source_ids})
    first, basis = first_blocker(prediction, target, strict, canonical, source_records, operands,
                                 valid_roles=api["validate_roles"](spec))
    return {"qa_id": prediction["qa_id"], "question": prediction.get("question", spec.question),
            "category_evaluation_only": target.get("category"), "prediction_status": prediction["status"],
            "first_observed_blocker": first, "evidence_basis": basis,
            "causal_claim": "OBSERVED_BLOCKER_NOT_UNIQUE_COUNTERFACTUAL_CAUSE",
            "query_spec": prediction["query_spec"], "execution_reasons": prediction.get("reasons", []),
            "candidate_canonical_evidence": canonical, "canonical_source_witnesses": source_records,
            "source_only_operand_diagnostic": operands,
            "strict_v2": {key: strict[key] for key in ("numeric_answer_correct", "numeric_components_verified",
                "source_backed_exact_literal_pass", "answer_semantic_status", "calculation_checks")}}


def verify_global_lock(attempt):
    lock = read_json(attempt / "prediction_lock.json")
    require(lock.get("PREDICTIONS_LOCKED") is True and lock.get("gold_reads_before_lock") == 0,
            "R3 prediction lock incomplete or contaminated")
    require(not (attempt / "failure.json").exists(), "R3 failed attempt is not admissible")
    require(digest(attempt / "preregistration.json") == lock["preregistration_sha256"], "R3 preregistration drift")
    require(digest(attempt / "access_log.json") == lock["access_log_sha256"], "R3 access log drift")
    expected = {(dataset, arm) for dataset in DATASETS for arm in ARMS}
    observed = [(item["dataset"], item["arm"]) for item in lock["predictions"]]
    require(len(observed) == len(expected) and set(observed) == expected, "R3 incomplete prediction matrix")
    for item in lock["predictions"]:
        path = Path(item["path"]).resolve()
        require(path.parent == attempt / item["dataset"] and digest(path) == item["sha256"], "R3 prediction drift")
        require(item["qa_count"] == 50 and len(read_jsonl(path)) == 50, "R3 prediction count drift")
    for name, item in lock["attempt_artifacts"].items():
        path = (attempt / name).resolve()
        require(path.is_relative_to(attempt) and path.is_file(), "R3 sidecar path drift")
        require(path.stat().st_size == item["size_bytes"] and digest(path) == item["sha256"], "R3 sidecar drift")
    return lock, read_json(attempt / "preregistration.json")


def snapshot_api(attempt, prereg):
    snapshot = attempt / "checkpoint/source_snapshot"
    for name, expected in prereg["implementation_pins"].items():
        original = Path(name)
        relative = original.relative_to(OWN)
        require(digest(snapshot / relative) == expected, "R3 source snapshot drift")
    require(not any(name == "finagent_v11" or name.startswith("finagent_v11.") for name in sys.modules),
            "audit must start in a fresh process before any live algorithm imports")
    sys.path.insert(0, str(snapshot / "src"))
    from finagent_v11.engine import metric_matches, binding_blockers, validate_roles
    from finagent_v11.evaluation_v2 import canonical_ids, evaluate_answers
    from finagent_v11.experiments import load_catalog
    from finagent_v11.models import OperandSpec, QuerySpec
    from finagent_v11.retrieval import compatible_metadata
    return locals()


def render_report(result):
    lines = ["# Audit R4: Khoảng Trống Candidate → Binding", "",
             "Classification: `EVALUATION_ONLY_POST_LOCK_DIAGNOSTIC`. Đây không phải prediction mới, "
             "không phải full semantic answer accuracy và không phải bằng chứng nhân quả counterfactual.", "",
             "Đã verify toàn bộ 12 bộ predictions và sidecars R3 trước khi mở Gold. "
             "Các predicate được tải từ source snapshot R3, không từ thuật toán đang phát triển.", "",
             "## Kết Quả", ""]
    for item in result["datasets"]:
        lines += ["### " + item["dataset"], "",
                  f"Canonical evidence đầy đủ trong candidate union: {item['canonical_candidate_complete_qa']}/50. "
                  f"Numeric đúng theo strict V2: {item['strict_numeric_correct_qa']}/50.", "",
                  "| First observed blocker | Số QA |", "|---|---:|"]
        lines += [f"| {key} | {value} |" for key, value in item["first_observed_blocker_counts"].items()]
        lines += ["", f"Source-only operands không có exact metric/table-hint match: "
                  f"{item['source_only_unresolved_operand_count']}. Đây là số operands, không phải số QA.", ""]
    lines += ["## Diễn Giải Và Giới Hạn", "",
              "- Gold chỉ xác nhận canonical source IDs/category/operation sau khi predictions đã khóa. "
              "Các nhãn này tuyệt đối không được feed vào R4 inference, retrieval hay linking.",
              "- `BINDING_METRIC_OR_TABLE_HINT_REJECTS_CANONICAL` chứng minh predicate hiện tại từ chối "
              "cell Gold dù evidence đã có mặt; không tự chứng minh tên QuerySpec sai hay leaf label sai. "
              "Cần đối chiếu hierarchy/column/table bằng nguồn, không suy luận từ count.",
              "- `QUERY_SOURCE_METADATA_INCOMPATIBLE` chưa xác định bên nào sai. Metadata Gold không được "
              "chèn vào QuerySpec để tính là prediction mới.",
              "- Candidate union đầy đủ không chứng minh đúng role/window của từng operand. "
              "Per-QA vẫn giữ source IDs, các role tương thích và witnesses để review.",
              "- Narrative excerpt chưa phải câu trả lời đã xác minh. Strict numeric không phải semantic accuracy.",
              "- First blocker theo thứ tự đã công bố; nhiều lỗi có thể cùng tồn tại. "
              "Không có oracle rerun hoặc sửa rules trong audit này.", "",
              "## Isolation", "",
              "Không gọi cloud/model, không đọc FPT, không rerun predictions, không sửa v1/Gold/R3. "
              "Đây là audit theo closed program flow, không phải OS sandbox chống mã độc.", ""]
    return "\n".join(lines)


def audit(project, attempt, output):
    project, attempt, output = map(lambda path: Path(path).resolve(), (project, attempt, output))
    require(attempt == OWN / "runs/capability_r3", "only accepted R3 is registered")
    require(output == OWN / "runs/capability_r4_audit" and not output.exists(), "append-only audit output boundary")
    lock, prereg = verify_global_lock(attempt)
    api = snapshot_api(attempt, prereg)
    configs_path = OWN / "configs/datasets.json"
    require(digest(configs_path) == prereg["dependency_pins"][str(configs_path)], "dataset config drift")
    configs = read_json(configs_path)["datasets"]
    pending = []
    for dataset in DATASETS:
        item = next(row for row in lock["predictions"] if row["dataset"] == dataset and row["arm"] == "combined_hybrid")
        facts_path = Path(item["facts_path"])
        require(digest(facts_path) == prereg["dependency_pins"][str(facts_path)], "catalog pre-Gold drift")
        facts, receipt = api["load_catalog"](facts_path)
        registry_path = Path(receipt["sources"]["registry"]["path"])
        registry = read_jsonl(registry_path)
        questions_path = project / configs[dataset]["questions_path"]
        require(digest(questions_path) == configs[dataset]["questions_sha256"], "question hash drift")
        questions, predictions = read_jsonl(questions_path), read_jsonl(item["path"])
        require([row["qa_id"] for row in predictions] == [row["qa_id"] for row in questions], "prediction order drift")
        require(all(row["question"] == question["question"] for row, question in zip(predictions, questions)), "question text drift")
        pending.append((dataset, item, facts, receipt, registry, predictions))
    # No Gold content is opened before the complete R3 lock and both datasets are verified.
    gold_reads = []
    datasets, all_rows = [], []
    for dataset, item, facts, receipt, registry, predictions in pending:
        gold_path = project / configs[dataset]["gold_path"]
        require(digest(gold_path) == configs[dataset]["gold_sha256"], "frozen Gold drift")
        gold = read_jsonl(gold_path)
        gold_reads.append({"path": str(gold_path), "sha256": configs[dataset]["gold_sha256"],
                           "classification": "POST_LOCK_EVALUATION_ONLY"})
        require([row.get("id", row.get("qa_id")) for row in gold] == [row["qa_id"] for row in predictions], "Gold identity/order drift")
        rows = [{"dataset": dataset, **classify_question(prediction, target, facts, registry, api)}
                for prediction, target in zip(predictions, gold)]
        all_rows.extend(rows)
        datasets.append({"dataset": dataset, "qa_count": len(rows), "prediction_sha256": item["sha256"],
                         "facts_sha256": receipt["fact_sha256"], "gold_sha256": configs[dataset]["gold_sha256"],
                         "canonical_candidate_complete_qa": sum(row["candidate_canonical_evidence"]["complete"] for row in rows),
                         "strict_numeric_correct_qa": sum(row["strict_v2"]["numeric_answer_correct"] for row in rows),
                         "source_only_unresolved_operand_count": sum(operand["source_only_unresolved_metric_or_hint"]
                            for row in rows for operand in row["source_only_operand_diagnostic"]),
                         "first_observed_blocker_counts": dict(Counter(row["first_observed_blocker"] for row in rows))})
    result = {"classification": "EVALUATION_ONLY_POST_LOCK_DIAGNOSTIC", "status": "R4_CAUSAL_AUDIT_READY_FOR_REVIEW",
              "timestamp": datetime.now(timezone.utc).isoformat(), "datasets": datasets,
              "r3_prediction_lock_sha256": digest(attempt / "prediction_lock.json"),
              "r3_algorithm_source": "checkpoint/source_snapshot/src/finagent_v11",
              "gold_reads_before_lock": 0, "gold_content_reads_post_lock": gold_reads,
              "new_model_calls": 0, "network_calls": 0, "fpt_content_reads": 0,
              "predictions_rerun": False, "gold_modified": False, "v1_modified": False,
              "r3_modified": False, "audit_labels_permitted_for_inference": False,
              "causal_limitation": "Ordered observed blockers, not intervention-confirmed unique causal effects"}
    output.mkdir()
    for name, value in (("summary.json", result), ("per_question.jsonl", all_rows)):
        with (output / name).open("x", encoding="utf-8", newline="\n") as stream:
            if name.endswith("jsonl"):
                for row in value:
                    stream.write(json.dumps(row, ensure_ascii=False) + "\n")
            else:
                stream.write(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    with (output / "report.md").open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(render_report(result))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, default=OWN.parent)
    parser.add_argument("--attempt", type=Path, default=OWN / "runs/capability_r3")
    parser.add_argument("--output", type=Path, default=OWN / "runs/capability_r4_audit")
    args = parser.parse_args()
    print(json.dumps(audit(args.project_root, args.attempt, args.output), ensure_ascii=False, indent=2))
