"""Reusable reconstructed Phase9.5 glue; not recovered historical source.

The lexical-context modules preserve verified executable rules. The integration
topology below is the accepted 9.9B adapter, not an invented historical writer.
"""

from decimal import localcontext
import json

from finagent.atomic.ranking import rank_all
from finagent.calculation import constraint_context, detect_operation
from finagent.selection import infer_question_cardinality, select_c2, select_p3
from .grounding import grounding_predicate


CLASSIFICATION = "RECONSTRUCTED_GLUE_NOT_HISTORICAL_SOURCE"
HISTORICAL_SOURCE_STATUS = "SOURCE_NOT_RECOVERED"
SUPPORT_FIELDS = (
    "candidate_role", "table_id", "row", "col", "row_label",
    "column_path", "period_aliases", "value", "page",
)
CALCULATION_FIELDS = (
    "operation", "formula_id", "formula", "constraint_level", "relation",
    "operands", "result", "rounded_result", "planner_ready",
)
FORBIDDEN_KEYS = {
    "gold", "gold_answer", "gold_category", "category", "gold_evidence_ids",
    "gold_calculation_trace", "gold_routing_label", "calculation_trace",
    "routing_label", "gold_route", "expected_trace", "expected_answer",
}
SOURCE_PROVENANCE = {
    "artifact": "phase9_9_reconstruction_audit/blocker_resolution/reconstructed_phase9_5_orchestrator.py",
    "artifact_sha256": "e331658f65eafe84b2f201b346778b66c6e754c29dc5b784ad08e55c86d8c67e",
    "classification": CLASSIFICATION,
    "historical_source_status": HISTORICAL_SOURCE_STATUS,
    "transformation": "Pure integration split into lexical-context modules; same accepted topology and outputs",
    "rules_cells": [6, 8, 9, 10, 14, 17, 18],
    "atomic_raw_window": 5,
    "non_calculation_atomic_window": 5,
    "calculation_atomic_window": 20,
}


def reject_gold_annotations(value, location="input"):
    if isinstance(value, dict):
        for key, item in value.items():
            folded = str(key).lower()
            if folded in FORBIDDEN_KEYS or folded.startswith("gold_"):
                raise ValueError(f"Forbidden Gold annotation: {location}.{key}")
            reject_gold_annotations(item, f"{location}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            reject_gold_annotations(item, f"{location}[{index}]")


def unique_index(rows, label):
    index = {}
    for row in rows:
        qa_id = row.get("qa_id")
        if not isinstance(qa_id, str) or not qa_id or qa_id in index:
            raise ValueError(f"Invalid or duplicate qa_id: {label}")
        index[qa_id] = row
    return index


def validate_inputs(questions, structure_rows, ranking_rows):
    for label, rows in (("questions", questions), ("structure", structure_rows), ("ranking", ranking_rows)):
        reject_gold_annotations(rows, label)
    queries = unique_index(questions, "questions")
    structure = unique_index(structure_rows, "structure")
    ranking = unique_index(ranking_rows, "ranking")
    for row in questions:
        if set(row) != {"qa_id", "question"} or not isinstance(row["question"], str):
            raise ValueError("Question input must contain only qa_id and question")
    if set(queries) != set(structure) or set(queries) != set(ranking):
        raise ValueError("Question, candidate and ranking IDs do not match")
    metadata = {}
    for qa_id, query in queries.items():
        if any(query["question"] != rows[qa_id].get("question") for rows in (structure, ranking)):
            raise ValueError(f"Question text drift: {qa_id}")
        candidates = structure[qa_id]["candidates"]
        meta = {candidate["candidate_id"]: candidate for candidate in candidates}
        if len(meta) != len(candidates):
            raise ValueError(f"Duplicate candidate IDs: {qa_id}")
        ids = [candidate["candidate_id"] for candidate in ranking[qa_id]["ranked_candidates"]]
        if len(ids) != len(set(ids)) or set(ids) - set(meta):
            raise ValueError(f"Ranking candidate IDs do not resolve: {qa_id}")
        metadata[qa_id] = meta
    return queries, structure, ranking, metadata


def reconstruct(questions, structure_rows, ranking_rows, plan_builder=None):
    """Compose verified rules using only questions and live inference artifacts."""
    queries, structure, ranking, metadata = validate_inputs(questions, structure_rows, ranking_rows)
    instances, bm25_scores, dense_scores = {}, {}, {}
    for qa_id in queries:
        instances[qa_id] = [
            {**candidate, "instance_id": f"{qa_id}::{candidate['candidate_id']}"}
            for candidate in structure[qa_id]["candidates"]
        ]
        for candidate in ranking[qa_id]["ranked_candidates"]:
            instance_id = f"{qa_id}::{candidate['candidate_id']}"
            bm25_scores[instance_id] = candidate["bm25_score"]
            dense_scores[instance_id] = candidate["dense_score"]
    ranking_inputs = [{**query, "question_index": index} for index, query in enumerate(queries.values())]
    replayed = rank_all(ranking_inputs, instances, bm25_scores, dense_scores)["S2_HYBRID_RRF"]
    for replay in replayed:
        qa_id = replay["qa_id"]
        if json.dumps(replay["ranked_candidates"], sort_keys=True, allow_nan=False) != json.dumps(ranking[qa_id]["ranked_candidates"], sort_keys=True, allow_nan=False):
            raise ValueError(f"Exact RRF replay mismatch: {qa_id}")
    ranking = unique_index(replayed, "replayed ranking")
    p3_details = select_p3(ranking, return_details=True)
    baselines = {qa_id: {"qa_id": qa_id, "selected_evidence_ids": [candidate["candidate_id"] for candidate in rows]}
                 for qa_id, rows in p3_details.items()}
    hints = {qa_id: infer_question_cardinality(query["question"]) for qa_id, query in queries.items()}
    c2_ids = select_c2(ranking, structure, baselines, metadata, hints)
    auto = {}
    for qa_id, query in queries.items():
        operation, reason = detect_operation(query["question"])
        auto[qa_id] = {**query, "operation": operation, "detection_reason": reason}
    ctx = constraint_context(ranking, metadata, {qa_id: {"qa_id": qa_id, **hint} for qa_id, hint in hints.items()}, auto)
    has_grounding = grounding_predicate(metadata)
    traces, e1_plans, auxiliary, constraints, assignments = [], [], [], [], []
    with localcontext() as decimal_context:
        decimal_context.prec = 50
        for qa_id, query in queries.items():
            plan, constraint_rows, assignment_rows = ctx["build_constraint_plan"](qa_id)
            plan = ctx["json_safe"](plan)
            e1_plans.append(plan)
            constraints.extend(ctx["json_safe"](constraint_rows))
            assignments.extend(ctx["json_safe"](assignment_rows))
            is_calculation = auto[qa_id]["operation"] is not None
            route = "calculation" if is_calculation else "evidence"
            window = 20 if is_calculation else 5
            selected = list(plan.get("selected_evidence_ids") or []) if is_calculation else c2_ids[qa_id]
            payload = ({"type": "calculation", **{field: plan.get(field) for field in CALCULATION_FIELDS}}
                       if is_calculation else {"type": "evidence", "selected_evidence_ids": selected})
            support = []
            for evidence_id in selected:
                meta = metadata[qa_id].get(evidence_id)
                support.append({
                    "evidence_id": evidence_id, "candidate_resolvable": meta is not None,
                    "grounding_resolvable": has_grounding(qa_id, evidence_id),
                    **{field: (meta or {}).get(field) for field in SUPPORT_FIELDS},
                })
            traces.append({
                **query, "route": route, "predicted_calculation": is_calculation,
                "predicted_operation": auto[qa_id]["operation"], "retrieval_k": window,
                "retrieved_evidence_ids": [candidate["candidate_id"] for candidate in ranking[qa_id]["ranked_candidates"][:window]],
                "selected_evidence_ids": selected, "support_items": support,
                "selected_all_candidate_resolvable": bool(selected) and all(item["candidate_resolvable"] for item in support),
                "selected_all_grounding_resolvable": bool(selected) and all(item["grounding_resolvable"] for item in support),
                "structured_payload": payload,
            })
            auxiliary.append({
                "qa_id": qa_id, "raw_retrieval_k": structure[qa_id]["retrieval_top_k"],
                "raw_retrieved_chunk_ids": structure[qa_id]["retrieved_chunk_ids"],
                "atomic_k": window, "ranked_prefix_count": len(traces[-1]["retrieved_evidence_ids"]),
                "cardinality_hint": hints[qa_id], "operation_detection_reason": auto[qa_id]["detection_reason"],
                "p3_baseline_ids": baselines[qa_id]["selected_evidence_ids"],
                "c2_selected_ids": c2_ids[qa_id],
                "s2_rrf_cached_base_score_replay_exact": True,
            })
    if plan_builder is None:
        from finagent.verbalization.plans import build_structured_plans
        plan_builder = build_structured_plans
    structured_plans = plan_builder(traces, structure_rows, e1_plans)
    for aux, plan in zip(auxiliary, structured_plans):
        aux.update(answer_mode=plan["answer_mode"], plan_status=plan["status"],
                   evidence_ready=(plan["status"] == "ready") if plan["answer_mode"] == "evidence" else None,
                   calculation_ready=(plan["status"] == "ready") if plan["answer_mode"] == "calculation" else None)
    return {
        "trace": traces, "structured_plans": structured_plans, "s2_rankings": replayed,
        "e1_plans": e1_plans, "auxiliary": auxiliary, "constraint_audit": constraints,
        "assignment_audit": assignments, "cardinality_hints": [{"qa_id": qa_id, **hint} for qa_id, hint in hints.items()],
        "operation_predictions": list(auto.values()),
        "p3_predictions": _p3_prediction_rows(queries, p3_details),
        "c2_predictions": [{**queries[qa_id], "strategy": "C2_TARGET", "intent_mode": hints[qa_id]["intent_mode"],
                            "target_cardinality": hints[qa_id]["target_cardinality"], "prediction_count": len(ids),
                            "selected_evidence_ids": ids} for qa_id, ids in c2_ids.items()],
        "classification": CLASSIFICATION,
        "static_dependency_checks": [],
        "source_provenance": _component_provenance(),
    }


def _p3_prediction_rows(queries, selections):
    return [{
        **queries[qa_id], "ranker": "S2_HYBRID_RRF", "selector": "P3_STRUCTURE",
        "selector_config_id": "P3_RG_1.00_CG_0.35",
        "selector_params": {"row_gap_threshold": 1.0, "cell_gap_threshold": 0.35},
        "selected_count": len(selected), "selected_evidence_ids": [candidate["candidate_id"] for candidate in selected],
        "selected_evidence": [{
            "candidate_id": candidate["candidate_id"], "candidate_type": candidate["candidate_type"],
            "candidate_role": candidate["candidate_role"], "rank": candidate["rank"],
            "raw_score": candidate["score"], "relative_score": candidate["relative_score"],
            "page": candidate["page"], "table_id": candidate["table_id"],
            "row": candidate["row"], "col": candidate["col"],
        } for candidate in selected],
    } for qa_id, selected in selections.items()]


def _component_provenance():
    from finagent.atomic import ranking
    from finagent.selection import p3, c2, cardinality
    from finagent.calculation import operation, constraints
    from . import grounding

    return {
        "integration": SOURCE_PROVENANCE,
        "s2_rrf": ranking.SOURCE_PROVENANCE,
        "p3_baseline": p3.SOURCE_PROVENANCE,
        "c2_target": c2.SOURCE_PROVENANCE,
        "question_cardinality": cardinality.SOURCE_PROVENANCE,
        "question_operation": operation.SOURCE_PROVENANCE,
        "constraint_matcher_executor": constraints.SOURCE_PROVENANCE,
        "grounding_predicate": grounding.SOURCE_PROVENANCE,
    }
