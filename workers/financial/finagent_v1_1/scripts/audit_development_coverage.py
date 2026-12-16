"""Post-lock DEV diagnostics, not prediction, tuning or a release decision."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from finagent_v11.engine import binding_blockers, metric_matches, validate_roles
from finagent_v11.experiments import canonical_gold_ids, load_catalog
from finagent_v11.models import OperandSpec, QuerySpec
from finagent_v11.storage import (
    ROOT, DevelopmentAccessGuard, digest, read_json, read_jsonl, resolve_sources, write_json,
)

NUMERIC_CATEGORIES = {
    "direct_table_lookup", "table_comparison", "derived_calculation", "multi_evidence", "trap",
}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def verify_locked_inputs(project_root, dataset, facts_path, attempt, *, expected_count=50,
                         allow_legacy_lock_only=False):
    """Read only registered sources, questions and locked predictions, never Gold."""
    project_root, attempt = Path(project_root).resolve(), Path(attempt).resolve()
    facts_path = Path(facts_path).resolve()
    _require(attempt.is_relative_to(ROOT) and facts_path.is_relative_to(ROOT),
             "diagnostic inputs must belong to v1.1")
    context = resolve_sources(project_root, dataset)
    _require(context["config"]["role"] in {"DEVELOPMENT", "DEVELOPMENT_SEEN_V1_FAILURES"},
             "only registered development datasets may be diagnosed")
    question_path = project_root / context["config"]["questions_path"]
    gold_path = project_root / context["config"]["gold_path"]
    guard = DevelopmentAccessGuard(project_root, [*context["sources"].values(), question_path], gold_path)
    guard.install()
    lock_path = attempt / "prediction_lock.json"
    lock = read_json(lock_path)
    _require(lock.get("PREDICTIONS_LOCKED") is True, "predictions are not locked")
    _require(lock.get("gold_reads_before_lock") == 0, "prediction lock reports pre-lock Gold reads")
    _require(lock.get("experiment_role") == context["config"]["role"], "dataset role drift")
    snapshot_path = attempt / "input_snapshot.json"
    snapshot = read_json(snapshot_path) if snapshot_path.exists() else None
    if snapshot is None:
        _require(allow_legacy_lock_only, "input snapshot missing; explicit legacy provenance approval required")
        _require(lock.get("dataset") == dataset and lock.get("source_document_id") == context["source_document_id"],
                 "legacy prediction lock requires explicit dataset and document identities")
    else:
        _require(snapshot.get("dataset") == dataset, "input snapshot dataset mismatch")
    if "dataset" in lock:
        _require(lock["dataset"] == dataset, "prediction lock dataset mismatch")
    if "source_document_id" in lock:
        _require(lock["source_document_id"] == context["source_document_id"], "prediction lock document drift")
    questions = read_jsonl(question_path)
    order = [q.get("qa_id") for q in questions]
    _require(len(questions) == expected_count and len(set(order)) == expected_count
             and all(isinstance(i, str) and i for i in order)
             and all(set(q) == {"qa_id", "question"} and isinstance(q["question"], str) and q["question"] for q in questions),
             "question schema/count/unique identity failure")
    question_hash = digest(question_path)
    _require(question_hash == context["config"]["questions_sha256"] == lock.get("questions_sha256"),
             "locked question hash drift")
    if snapshot is not None:
        _require(question_hash == snapshot.get("questions_sha256"), "snapshot question hash drift")
    facts, catalog = load_catalog(facts_path)
    _require(catalog.get("dataset") == dataset and catalog.get("dataset_role") == context["config"]["role"],
             "catalog dataset identity drift")
    _require(catalog["source_document_id"] == context["source_document_id"], "catalog document identity drift")
    _require({k: v["sha256"] for k, v in catalog["sources"].items()} == context["source_hashes"],
             "catalog original source hashes drift")
    _require(catalog["fact_sha256"] == lock.get("facts_sha256"), "locked catalog hash drift")
    _require(isinstance(lock.get("implementation_hashes"), dict) and bool(lock["implementation_hashes"]),
             "prediction implementation pins missing")
    if snapshot is not None:
        _require(catalog["fact_sha256"] == snapshot.get("facts_sha256"), "snapshot catalog hash drift")
        _require(snapshot.get("source_document_id") == context["source_document_id"], "snapshot document identity drift")
        _require(lock["implementation_hashes"] == snapshot.get("implementation_hashes"),
                 "prediction implementation snapshot inconsistent")
    rows_by_budget, prediction_hashes = {}, {}
    for item in lock.get("predictions", []):
        budget = item.get("budget")
        _require(type(budget) is int and 1 <= budget <= 200 and budget not in rows_by_budget,
                 "invalid/duplicate locked candidate budget")
        path = Path(item["path"]).resolve()
        _require(path.is_relative_to(attempt) and path.is_file() and digest(path) == item["sha256"],
                 "locked prediction hash/path drift")
        rows = read_jsonl(path)
        _require(item.get("qa_count") == expected_count and len(rows) == expected_count
                 and [p.get("qa_id") for p in rows] == order, "locked prediction count/order drift")
        for row, question in zip(rows, questions):
            _require(row.get("query_spec", {}).get("question") == question["question"],
                     "prediction question text mismatch")
        rows_by_budget[budget] = rows
        prediction_hashes[str(path)] = item["sha256"]
    _require(rows_by_budget and lock.get("budgets_preregistered_for_this_run") == list(rows_by_budget),
             "locked prediction budget registry mismatch")
    # Gold becomes readable only after every prediction and input identity has passed.
    guard.predictions_locked = True
    return {"context": context, "questions": questions, "facts": facts, "catalog": catalog,
            "predictions": rows_by_budget, "prediction_hashes": prediction_hashes,
            "lock_path": lock_path, "lock_sha256": digest(lock_path), "guard": guard,
            "gold_path": gold_path, "question_sha256": question_hash,
            "locked_implementation_hashes": lock["implementation_hashes"],
            "input_snapshot_status": "VERIFIED" if snapshot is not None else "NOT_PERSISTED_IN_THIS_ATTEMPT",
            "legacy_lock_only_provenance_authorized": snapshot is None and allow_legacy_lock_only}


def _self_operand(fact):
    return OperandSpec("value", fact.metric, fact.period_end, unit=fact.unit, scope=fact.scope,
                       basis=fact.basis, sign_convention=fact.sign_convention,
                       period_start=fact.period_start, period_kind=fact.period_kind)


def _fraction(numerator, denominator):
    return {"numerator": numerator, "denominator": denominator,
            "fraction": numerator / denominator if denominator else None}


def diagnose_predictions(predictions, questions, facts, gold_rows, registry, *, candidate_budget):
    """Inspect persisted results only; do not generate candidates or new predictions."""
    question_ids = [q["qa_id"] for q in questions]
    _require(len(set(question_ids)) == len(question_ids) and question_ids
             and [p.get("qa_id") for p in predictions] == question_ids, "prediction identity mismatch")
    gold_by_id = {g.get("id", g.get("qa_id")): g for g in gold_rows}
    _require(len(gold_by_id) == len(gold_rows) == len(questions) and set(gold_by_id) == set(question_ids),
             "Gold identity mismatch")
    for question in questions:
        _require(gold_by_id[question["qa_id"]].get("question") == question["question"], "Gold/question wording drift")
    registry_by_id = {r.get("source_unit_id"): r for r in registry}
    _require(len(registry_by_id) == len(registry) and all(registry_by_id), "registry source IDs invalid")
    fact_by_id = {f.fact_id: f for f in facts}
    _require(len(fact_by_id) == len(facts), "duplicate fact IDs")
    documents = {f.source_document_id for f in facts}
    _require(len(documents) <= 1, "mixed fact documents")
    by_source = defaultdict(list)
    for fact in facts:
        source = registry_by_id.get(fact.source_unit_id)
        location = (source or {}).get("table") or {}
        _require(source is not None and source.get("source_type") == "table_cell"
                 and source.get("cell_id") == fact.source_unit_id
                 and source.get("source_document_id") == fact.source_document_id
                 and source.get("page") == fact.page and location.get("table_id") == fact.table_id
                 and source.get("block_id") == fact.block_id
                 and location.get("row") == fact.row and location.get("col") == fact.col
                 and source.get("text") == fact.raw_value,
                 "fact/canonical registry coordinates inconsistent")
        by_source[fact.source_unit_id].append(fact)
    rows, counts, category_counts, cell_counts, blocker_counts = [], Counter(), {}, Counter(), Counter()
    for prediction, question in zip(predictions, questions):
        target = gold_by_id[question["qa_id"]]
        expected_ids = canonical_gold_ids(target, registry)
        _require(expected_ids, "Gold has no canonical evidence")
        _require(not documents or all(registry_by_id[i].get("source_document_id") in documents for i in expected_ids),
                 "Gold evidence document mismatch")
        expected_cells = {i for i in expected_ids if registry_by_id[i].get("source_type") == "table_cell"}
        expected_non_cells = expected_ids - expected_cells
        represented = expected_cells.intersection(by_source)
        eligibility, eligible_cells = {}, set()
        for identifier in sorted(expected_cells):
            entries = []
            for fact in by_source.get(identifier, []):
                blockers = binding_blockers(fact, _self_operand(fact))
                entries.append({"fact_id": fact.fact_id, "blockers": blockers})
                if not blockers:
                    eligible_cells.add(identifier)
            eligibility[identifier] = entries
            if not entries:
                blocker_counts["not_represented_in_typed_catalog"] += 1
            elif identifier not in eligible_cells:
                blocker_counts.update({reason for entry in entries for reason in entry["blockers"]})
        spec = QuerySpec.from_dict(prediction["query_spec"])
        _require(spec.question == question["question"], "stored QuerySpec question mismatch")
        retrieval = prediction.get("retrieval")
        _require(isinstance(retrieval, dict), "invalid saved retrieval trace")
        operand_by_role = {o.role: o for o in spec.operands}
        _require(set(retrieval).issubset(operand_by_role), "retrieval role is absent from saved QuerySpec")
        pool_ids, role_details = set(), {}
        for role, trace in retrieval.items():
            candidates = trace.get("candidates")
            _require(isinstance(candidates, list) and len(candidates) <= candidate_budget,
                     "saved candidate count exceeds locked budget")
            candidate_ids = [c.get("fact_id") for c in candidates]
            _require(len(set(candidate_ids)) == len(candidate_ids) and all(i in fact_by_id for i in candidate_ids),
                     "saved candidate contains invalid/duplicate fact ID")
            _require(trace.get("trace", {}).get("budget") == candidate_budget,
                     "saved retrieval budget drift")
            source_ids = {fact_by_id[i].source_unit_id for i in candidate_ids}
            pool_ids.update(source_ids)
            operand = operand_by_role[role]
            compatible_gold = []
            for identifier in sorted(expected_cells):
                for fact in by_source.get(identifier, []):
                    compatible_gold.append({"source_unit_id": identifier, "fact_id": fact.fact_id,
                                            "metric_matches_saved_query": metric_matches(fact, operand),
                                            "binding_blockers_for_saved_query": binding_blockers(fact, operand),
                                            "present_in_saved_candidates": fact.fact_id in candidate_ids})
            role_details[role] = {"candidate_count": len(candidates),
                                  "canonical_gold_source_ids_in_pool": sorted(expected_ids & source_ids),
                                  "canonical_gold_query_compatibility": compatible_gold}
        bindings = prediction.get("bindings", {})
        _require(isinstance(bindings, dict) and set(bindings).issubset(operand_by_role), "invalid saved bindings")
        bound_ids = set()
        for binding in bindings.values():
            fact = fact_by_id.get(binding.get("fact_id"))
            _require(fact is not None and binding.get("value") == fact.value, "saved binding/fact mismatch")
            bound_ids.add(fact.source_unit_id)
        selected_ids = set()
        for citation in prediction.get("citations", []):
            fact = fact_by_id.get(citation.get("fact_id"))
            _require(fact is not None and citation.get("source_unit_id") == fact.source_unit_id
                     and citation.get("source_document_id") == fact.source_document_id, "saved citation/fact mismatch")
            selected_ids.add(fact.source_unit_id)
        reasons = prediction.get("reasons", [])
        _require(isinstance(reasons, list), "saved reasons must be a list")
        plan_ready = (spec.task != "narrative" and not spec.clarification_reasons
                      and validate_roles(spec) and all(o.period_end for o in spec.operands))
        pool_complete = expected_ids.issubset(pool_ids)
        bindings_complete = expected_ids.issubset(bound_ids)
        selection_complete = expected_ids.issubset(selected_ids)
        if spec.task == "narrative" or "narrative_generation_not_enabled_in_shadow_v11" in reasons:
            bucket = "narrative_not_implemented"
        elif not plan_ready:
            bucket = "intent_no_verified_plan"
        elif expected_non_cells:
            bucket = "non_numeric_evidence_not_in_typed_catalog"
        elif represented != expected_cells:
            bucket = "canonical_cell_representation_gap"
        elif eligible_cells != expected_cells:
            bucket = "canonical_source_metadata_gate"
        elif not pool_complete:
            bucket = "saved_candidate_pool_gap"
        elif prediction.get("status") != "VERIFIED_DRAFT":
            bucket = "binding_or_relationship_gate"
        elif not bindings_complete or not selection_complete:
            bucket = "answered_without_complete_canonical_evidence"
        else:
            bucket = "answered_with_complete_canonical_evidence"
        row = {"qa_id": question["qa_id"], "category": target.get("category"),
               "prediction_status": prediction.get("status"), "diagnostic_bucket": bucket,
               "numeric_category": target.get("category") in NUMERIC_CATEGORIES,
               "canonical_cell_source_ids": sorted(expected_cells),
               "canonical_non_cell_source_ids": sorted(expected_non_cells),
               "catalog_cell_representation_complete": bool(expected_cells) and represented == expected_cells,
               "canonical_cells_metadata_eligible_complete": bool(expected_cells) and eligible_cells == expected_cells,
               "canonical_cell_representation": eligibility,
               "saved_query_plan_ready": bool(plan_ready), "role_diagnostics": role_details,
               "candidate_pool_canonical_complete": pool_complete,
               "binding_canonical_complete": bindings_complete, "selection_canonical_complete": selection_complete,
               "expected_canonical_source_ids": sorted(expected_ids),
               "candidate_pool_source_ids": sorted(pool_ids), "bound_source_ids": sorted(bound_ids),
               "selected_source_ids": sorted(selected_ids), "saved_reasons": reasons}
        rows.append(row)
        counts[bucket] += 1
        for key in ("catalog_cell_representation_complete", "canonical_cells_metadata_eligible_complete",
                    "saved_query_plan_ready", "candidate_pool_canonical_complete", "binding_canonical_complete",
                    "selection_canonical_complete"):
            counts[key] += int(row[key])
        counts["questions_with_canonical_cells"] += bool(expected_cells)
        counts["questions_with_non_cell_evidence"] += bool(expected_non_cells)
        counts["numeric_category_questions"] += row["numeric_category"]
        cell_counts.update(expected=len(expected_cells), represented=len(represented), metadata_eligible=len(eligible_cells))
        category = category_counts.setdefault(str(target.get("category")), Counter())
        category["qa_count"] += 1
        category["questions_with_canonical_cells"] += bool(expected_cells)
        category["catalog_cell_representation_complete"] += row["catalog_cell_representation_complete"]
        category["canonical_cells_metadata_eligible_complete"] += row["canonical_cells_metadata_eligible_complete"]
        category["candidate_pool_canonical_complete"] += pool_complete
        category["binding_canonical_complete"] += bindings_complete
        category["selection_canonical_complete"] += selection_complete
        category["verified_draft_count"] += prediction.get("status") == "VERIFIED_DRAFT"
    count = len(rows)
    coverage_keys = ("catalog_cell_representation_complete", "canonical_cells_metadata_eligible_complete",
                     "saved_query_plan_ready", "candidate_pool_canonical_complete",
                     "binding_canonical_complete", "selection_canonical_complete")
    numeric_rows = [row for row in rows if row["numeric_category"]]
    return {"classification": "POST_LOCK_DEVELOPMENT_DIAGNOSTIC_NOT_RELEASE_OR_HELDOUT_PROOF",
            "candidate_budget": candidate_budget, "qa_count": count, "counts": dict(counts),
            "all_question_denominator": count,
            "all_question_fractions": {key: _fraction(counts[key], count) for key in coverage_keys},
            "canonical_cell_question_fractions": {
                key: _fraction(counts[key], counts["questions_with_canonical_cells"])
                for key in coverage_keys[:2]},
            "numeric_category_fractions": {
                key: _fraction(sum(row[key] for row in numeric_rows), len(numeric_rows))
                for key in coverage_keys},
            "canonical_cell_occurrences": dict(cell_counts),
            "canonical_cell_blocker_occurrences": dict(blocker_counts),
            "categories": {k: dict(v) for k, v in category_counts.items()}, "per_question": rows,
            "semantic_correctness_claimed": False, "retriever_executed": False,
            "prediction_rerun": False, "gemini_calls": 0, "gold_modified": False,
            "production_release_approved": False,
            "notes_vi": [
                "Coverage dùng canonical source IDs, không phải semantic correctness hoặc accuracy đáp án.",
                "saved_candidate_pool_gap có thể do QuerySpec/metadata filter hoặc budget; không tự quy là lỗi ranking.",
                "Metadata eligibility dùng binding_blockers tự đối chiếu cùng fact, không đưa Gold vào inference.",
                "Các count cell là số lần xuất hiện qua QA, không phải số cell duy nhất trong toàn tài liệu.",
                "Các điều kiện được tách riêng; diagnostic_bucket chỉ là phân lớp ưu tiên, không chứng minh nhân quả duy nhất.",
            ]}


def run_audit(project_root, dataset, facts_path, attempt, output, *, allow_legacy_lock_only=False):
    output = Path(output).resolve()
    _require(output.is_relative_to(ROOT) and not output.exists(), "output must be a new v1.1 directory")
    bundle = verify_locked_inputs(project_root, dataset, facts_path, attempt,
                                  allow_legacy_lock_only=allow_legacy_lock_only)
    context, guard = bundle["context"], bundle["guard"]
    _require(digest(bundle["gold_path"]) == context["config"]["gold_sha256"], "original Gold hash drift")
    gold = read_jsonl(bundle["gold_path"])
    registry = read_jsonl(context["sources"]["registry"])
    reports = [diagnose_predictions(rows, bundle["questions"], bundle["facts"], gold, registry, candidate_budget=budget)
               for budget, rows in bundle["predictions"].items()]
    _require(digest(bundle["lock_path"]) == bundle["lock_sha256"]
             and all(digest(p) == h for p, h in bundle["prediction_hashes"].items()), "prediction drift during diagnostic")
    source_hashes_after = {name: digest(path) for name, path in context["sources"].items()}
    _require(source_hashes_after == context["source_hashes"]
             and digest(bundle["gold_path"]) == context["config"]["gold_sha256"], "source/Gold drift during diagnostic")
    output.mkdir(parents=True, exist_ok=False)
    summaries = []
    binding_hash = digest(ROOT / "src/finagent_v11/engine.py")
    locked_binding_hash = bundle["locked_implementation_hashes"].get("src/finagent_v11/engine.py")
    for report in reports:
        report.update(dataset=dataset, dataset_role=context["config"]["role"],
                      source_document_id=context["source_document_id"],
                      original_prediction_lock_sha256=bundle["lock_sha256"],
                      diagnostic_binding_source_sha256=binding_hash,
                      locked_binding_source_sha256=locked_binding_hash,
                      same_binding_implementation_as_predictions=binding_hash == locked_binding_hash)
        write_json(output / f"coverage_k{report['candidate_budget']}.json", report)
        summaries.append({k: report[k] for k in ("candidate_budget", "qa_count", "counts", "categories",
                                                "all_question_fractions", "canonical_cell_occurrences",
                                                "canonical_cell_blocker_occurrences", "numeric_category_fractions")})
    summary = {"dataset": dataset, "dataset_role": context["config"]["role"],
               "diagnostic_only": True, "original_attempt": str(Path(attempt).resolve()),
               "source_document_id": context["source_document_id"],
               "questions_sha256": bundle["question_sha256"],
               "input_snapshot_status": bundle["input_snapshot_status"],
               "legacy_lock_only_provenance_authorized": bundle["legacy_lock_only_provenance_authorized"],
               "facts_sha256": bundle["catalog"]["fact_sha256"],
               "original_gold_sha256": context["config"]["gold_sha256"],
               "prediction_lock_sha256": bundle["lock_sha256"], "predictions": bundle["prediction_hashes"],
               "diagnostic_script_sha256": digest(Path(__file__)),
               "diagnostic_binding_source_sha256": binding_hash,
               "locked_binding_source_sha256": locked_binding_hash,
               "same_binding_implementation_as_predictions": binding_hash == locked_binding_hash,
               "pre_guard_source_resolution": "REGISTERED_SOURCE_METADATA_AND_BINARY_HASH_ONLY_NO_GOLD",
               "budgets": summaries, "gemini_calls": 0, "retrieval_executed": False,
               "predictions_modified": False, "gold_modified": False,
               "gold_reads_before_prediction_lock": guard.gold_reads_before_lock,
               "heldout_v11_claimed": False, "production_release_approved": False,
               "timestamp": datetime.now(timezone.utc).isoformat()}
    write_json(output / "summary.json", summary)
    write_json(output / "access_log.json", {"events": guard.events,
                                           "gold_reads_before_prediction_lock": guard.gold_reads_before_lock})
    lines = ["# Chẩn đoán coverage DEV sau prediction lock", "",
             "Đây là phân tích DEV đã xem, không phải chứng minh generalization hay điều kiện phát hành.",
             "Không chạy lại retrieval, selector hoặc LLM. Các predictions và Gold gốc giữ nguyên.", "",
             "| Budget | QA | Cell có trong catalog | Cell đủ metadata | Candidate complete | Binding complete |",
             "| --- | --- | --- | --- | --- | --- |"]
    for report in reports:
        c, n = report["counts"], report["qa_count"]
        lines.append(f"| {report['candidate_budget']} | {n} | {c.get('catalog_cell_representation_complete', 0)}/{n} "
                     f"| {c.get('canonical_cells_metadata_eligible_complete', 0)}/{n} "
                     f"| {c.get('candidate_pool_canonical_complete', 0)}/{n} | {c.get('binding_canonical_complete', 0)}/{n} |")
    lines += ["", "Mọi tỷ lệ trên bảng dùng toàn bộ QA làm mẫu số. JSON lưu thêm mẫu số chỉ QA có canonical cells.",
              "Candidate pool là hợp các fact IDs của mọi operand role đã lưu; không tạo candidate mới.",
              "Các QA narrative/không có numeric cell không được tính là numeric coverage thành công.",
              "Canonical ID completeness không đồng nghĩa đáp án đúng ngữ nghĩa; không thực hiện semantic review.",
              "Một cell tự đạt metadata gate chưa chứng minh QuerySpec đã hiểu đúng câu hỏi.",
              "Manifest ghi hash binding code chẩn đoán và hash code lúc prediction; nếu khác thì không gọi gate hiện tại là historical behavior.",
              "Chi tiết blockers, query compatibility và category denominators nằm trong coverage_k*.json.",
              "FPT không được mở và không được dùng trong chẩn đoán này.", ""]
    if bundle["input_snapshot_status"] != "VERIFIED":
        lines += ["Attempt gốc không persist input_snapshot.json; không tạo/backfill snapshot giả.",
                  "Nhánh legacy được human-authorized: kiểm trực tiếp dataset/document/role, question/fact hashes,",
                  "catalog provenance, nguồn canonical và toàn bộ locked predictions trước khi mở Gold.", ""]
    with (output / "coverage_report.md").open("x", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines))
    return summary


def main():
    parser = argparse.ArgumentParser(description="Chẩn đoán DEV hậu prediction lock, không chạy inference.")
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--dataset", choices=("sawaco_dev", "acb_dev2"), required=True)
    parser.add_argument("--facts", type=Path, required=True)
    parser.add_argument("--attempt", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--allow-legacy-lock-only", action="store_true",
                        help="Human-authorized only: absent snapshot, require explicit locked dataset/document provenance.")
    args = parser.parse_args()
    result = run_audit(args.project_root, args.dataset, args.facts, args.attempt, args.output,
                       allow_legacy_lock_only=args.allow_legacy_lock_only)
    print(f"DEV_DIAGNOSTIC_WRITTEN dataset={result['dataset']} budgets={len(result['budgets'])} gemini_calls=0")


if __name__ == "__main__":
    main()
