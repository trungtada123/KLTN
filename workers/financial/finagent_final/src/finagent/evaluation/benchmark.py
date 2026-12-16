"""Layered post-prediction evaluation. No ranking, selection, or model calls."""

from collections import Counter
import copy
import math

from .answer import is_abstention, numeric_gold_match, token_f1
from .atomic import evaluate_record
from .calculation import (gold_operation, gold_role_map, gold_evidence_ids_from_trace,
                          expected_result_from_trace, numeric_close, parse_decimal)
from .gold_targets import make_gold_targets
from .layered import evaluate_layered
from .raw import evaluate_question, normalize_text


def _unique(rows, name):
    result = {row.get("qa_id") or row.get("id"): row for row in rows}
    if None in result or len(result) != len(rows):
        raise ValueError("Invalid/duplicate IDs: " + name)
    return result


def _mean(rows, field):
    values = [float(row[field]) for row in rows if row.get(field) is not None
              and not (isinstance(row[field], float) and math.isnan(row[field]))]
    return sum(values) / len(values) if values else None


def canonical_gold_ids(gold_rows, source_registry):
    """Resolve authoritative Gold locators from source, never from model success."""
    records = {r.get("source_unit_id") or r.get("cell_id") or r.get("block_id"): r
               for r in source_registry}
    result = {}
    for qa in gold_rows:
        ids = []
        for evidence in qa.get("evidence") or []:
            identifier = (evidence.get("cell_id") or evidence.get("source_unit_id")
                          or evidence.get("evidence_id") or evidence.get("candidate_id"))
            if not identifier and evidence.get("source_type") == "text":
                identifier = evidence.get("block_id")
                if not identifier:
                    quote = normalize_text(evidence.get("quote"))
                    matches = [key for key, row in records.items() if row.get("page") == evidence.get("page")
                               and quote and quote in normalize_text(row.get("markdown") or row.get("text"))]
                    if len(matches) != 1:
                        raise ValueError("Narrative Gold source locator unresolved/ambiguous: " + qa["id"])
                    identifier = matches[0]
            if not identifier or identifier not in records:
                raise ValueError("Gold source ID absent from registry: " + str(identifier))
            source = {**records[identifier], **(records[identifier].get("table") or {})}
            for field in ("page", "table_id", "row", "col", "source_document_id"):
                if evidence.get(field) is not None and source.get(field) != evidence[field]:
                    raise ValueError("Gold/source locator mismatch: " + str(identifier) + ":" + field)
            if identifier not in ids:
                ids.append(identifier)
        if not ids:
            raise ValueError("Gold has no canonical evidence IDs: " + qa["id"])
        result[qa["id"]] = ids
    return result


def _gold_calculation_specs(gold_by_qa):
    specs = {}
    for qa_id, qa in gold_by_qa.items():
        trace = qa.get("calculation")
        if trace is None:
            continue
        operation = gold_operation(qa_id, trace, gold_by_qa)
        evidence_ids = gold_evidence_ids_from_trace(trace)
        result = expected_result_from_trace(qa_id, trace, gold_by_qa)
        if not operation or not evidence_ids or result is None:
            raise ValueError("Gold calculation trace unresolved: " + qa_id)
        specs[qa_id] = {"gold_operation": operation, "gold_evidence_ids": evidence_ids,
                        "gold_role_map": gold_role_map(trace, operation), "expected_result": result}
    return specs


def evaluate_calculation(qa_id, plan, gold, ranked_ids):
    """Exact Phase9.4e evaluation predicates, with explicit immutable Gold spec."""
    gold_op = gold.get("gold_operation")
    gold_ids = set(gold.get("gold_evidence_ids") or [])
    predicted_ids = {operand["evidence_id"] for operand in plan.get("operands") or []}
    operation_accuracy = plan.get("operation") == gold_op
    formula_accuracy = plan.get("formula_id") == gold_op
    operand_exact = predicted_ids == gold_ids
    roles = gold.get("gold_role_map") or {}
    predicted_roles = {operand["role"]: operand["evidence_id"] for operand in plan.get("operands") or []}
    role_accuracy = all(predicted_roles.get(role) == identifier for role, identifier in roles.items()) if roles else None
    arithmetic = numeric_close(parse_decimal(plan.get("rounded_result")), parse_decimal(gold.get("expected_result")))
    return {"qa_id": qa_id, "strategy": "E1_CONSTRAINT_AWARE_K20", "gold_operation": gold_op,
            "predicted_operation": plan.get("operation"), "Top20GoldAvailable": bool(gold_ids and gold_ids.issubset(ranked_ids[:20])),
            "constraint_level": plan.get("constraint_level"), "relation": plan.get("relation"),
            "PlannerReady": bool(plan.get("planner_ready")), "OperationAccuracy": operation_accuracy,
            "FormulaTemplateAccuracy": formula_accuracy, "gold_evidence_ids": sorted(gold_ids),
            "predicted_evidence_ids": sorted(predicted_ids), "OperandEvidenceExactMatch": operand_exact,
            "gold_role_map": roles, "predicted_role_map": predicted_roles, "OperandRoleAccuracy": role_accuracy,
            "expected_result": gold.get("expected_result"), "predicted_result": plan.get("rounded_result"),
            "ArithmeticAccuracy": arithmetic, "PlanExactMatch": bool(operation_accuracy and formula_accuracy and operand_exact),
            "CalculationAccuracy": bool(arithmetic is True)}


def evaluate_layers(gold_rows, raw_records, atomic_records, traces, candidate_sets,
                    e1_plans, tables, chunks, source_registry, final_answers=None,
                    gold_evidence_by_qa=None, calculation_gold_specs=None):
    gold = _unique(gold_rows, "Gold")
    raw = _unique(raw_records, "raw")
    atomic = _unique(atomic_records, "atomic")
    trace_by_qa = _unique(traces, "trace")
    candidates = _unique(candidate_sets, "candidate_sets")
    e1 = _unique(e1_plans, "e1")
    for name, lookup in (("raw", raw), ("atomic", atomic), ("trace", trace_by_qa), ("candidates", candidates)):
        if set(lookup) != set(gold):
            raise ValueError("Question-set mismatch at layer: " + name)
    gold_ids = gold_evidence_by_qa if gold_evidence_by_qa is not None else canonical_gold_ids(gold_rows, source_registry)
    if set(gold_ids) != set(gold) or any(not ids for ids in gold_ids.values()):
        raise ValueError("Incomplete Gold evidence mapping")
    targets = {row["qa_id"]: row for row in make_gold_targets(gold_rows, tables)}
    chunk_map = {row["chunk_id"]: row for row in chunks}
    raw_rows = []
    for qa_id in sorted(gold):
        enriched = []
        for item in raw[qa_id].get("results") or []:
            chunk = chunk_map[item["chunk_id"]]
            enriched.append({**chunk, "table_id": chunk.get("table_id") or (chunk.get("block_id") if chunk.get("source_type") == "table" else None), **item})
        raw_rows.append(evaluate_question("R2_HYBRID", targets[qa_id], {**raw[qa_id], "results": enriched}))
    meta = {qa_id: {item["candidate_id"]: item for item in row.get("candidates") or []}
            for qa_id, row in candidates.items()}
    cells = {cell["id"]: {**cell, "table_id": table["table_id"]}
             for table in tables for cell in table.get("cells") or [] if cell.get("id")}
    ceiling = {qa_id: {"gold_atomic_ids": ids, "category": gold[qa_id].get("category"),
                       "question_candidate_coverage": set(ids).issubset(meta[qa_id])}
               for qa_id, ids in gold_ids.items()}
    structure_ceiling = {qa_id: {"complete": set(ids).issubset(meta[qa_id])} for qa_id, ids in gold_ids.items()}
    atomic_rows = [evaluate_record(atomic[qa_id], ceiling, structure_ceiling, cells) for qa_id in sorted(gold)]
    specs = calculation_gold_specs if calculation_gold_specs is not None else _gold_calculation_specs(gold)
    calc_rows = [evaluate_calculation(qa_id, e1.get(qa_id, {}), specs[qa_id],
                                    [item["candidate_id"] for item in atomic[qa_id].get("ranked_candidates") or []])
                 for qa_id in sorted(specs)]
    layered = evaluate_layered(trace_by_qa, gold, gold_ids, set(specs), {r["qa_id"]: r for r in calc_rows}, meta)
    predicted = {qa_id for qa_id, row in trace_by_qa.items() if bool(row.get("predicted_calculation"))}
    gold_calc = set(specs)
    tp, fp, fn = len(predicted & gold_calc), len(predicted - gold_calc), len(gold_calc - predicted)
    tn = len(gold) - tp - fp - fn
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    routing = {"TP": tp, "FP": fp, "FN": fn, "TN": tn, "Precision": precision, "Recall": recall,
               "F1": 2 * precision * recall / (precision + recall) if precision + recall else 0.0,
               "Accuracy": (tp + tn) / len(gold)}
    final_rows = []
    if final_answers is not None:
        answers = _unique(final_answers, "final_answers")
        if set(answers) != set(gold):
            raise ValueError("Incomplete final answer evaluation")
        for qa_id in sorted(gold):
            qa, answer = gold[qa_id], answers[qa_id]
            answer_type = qa.get("answer_type")
            numeric = numeric_gold_match(answer.get("answer_text"), qa.get("gold_answer")) if answer_type in {"numeric", "calculation"} else None
            final_rows.append({"qa_id": qa_id, "category": qa.get("category"), "answer_type": answer_type,
                               "NumericExactAccuracy": numeric, "TextTokenF1": token_f1(answer.get("answer_text"), qa.get("gold_answer")),
                               "Abstention": is_abstention(answer.get("answer_text")), "api_ok": answer.get("api_ok"),
                               "TextSemanticJudgeAccuracy": None})
    calc_fields = ("Top20GoldAvailable", "PlannerReady", "OperationAccuracy", "FormulaTemplateAccuracy",
                   "OperandEvidenceExactMatch", "OperandRoleAccuracy", "ArithmeticAccuracy", "PlanExactMatch", "CalculationAccuracy")
    conditional = [row for row in calc_rows if row["Top20GoldAvailable"]]
    category_metrics = []
    for category in sorted({qa.get("category") for qa in gold_rows}):
        group = [row for row in layered if row["category"] == category]
        category_metrics.append({"category": category, "questions": len(group),
                                 **{name: _mean(group, field) for name, field in (
                                     ("CandidateComplete", "CandidateGenerationComplete"), ("RetrievalComplete", "RetrievalComplete"),
                                     ("EvidenceExact", "EvidenceExactSetMatch"), ("EvidenceComplete", "EvidenceCompleteSelection"),
                                     ("EvidenceF1", "EvidenceF1"), ("RouteAccuracy", "route_correct"),
                                     ("GroundingResolvable", "SelectedGroundingResolvable"),
                                     ("GroundedPlanComplete", "GroundedPlanComplete"), ("GroundedPlanExact", "GroundedPlanExact"))}})
    return {
        "qa_count": len(gold), "gold_calculation_questions": len(specs), "category_counts": dict(Counter(qa.get("category") for qa in gold_rows)),
        "raw_retrieval": {"per_question": raw_rows, "overall": {key: _mean(raw_rows, key) for key in ("P@1", "Hit@3", "Hit@5", "MRR", "EvidenceRecall@3", "EvidenceRecall@5", "CompleteCoverage@3", "CompleteCoverage@5", "CorrectPage@1", "CorrectTable@5")}},
        "atomic_ranking": {"per_question": atomic_rows, "overall": {key: _mean(atomic_rows, key) for key in ("MRR", "EvidenceRecall@1", "EvidenceRecall@3", "EvidenceRecall@5", "CompleteCoverage@1", "CompleteCoverage@3", "CompleteCoverage@5", "GoldRowRecall@5", "GoldRowCompleteCoverage@5")}},
        "layered": {"per_question": layered, "overall": {key: _mean(layered, key) for key in ("CandidateGenerationComplete", "CandidateEvidenceRecall", "RetrievalComplete", "RetrievalEvidenceRecall", "EvidenceExactSetMatch", "EvidenceCompleteSelection", "EvidencePrecision", "EvidenceRecall", "EvidenceF1", "SelectedCandidateResolvable", "SelectedGroundingResolvable", "GroundedPlanComplete", "GroundedPlanExact")}, "failure_counts": dict(Counter(r["primary_failure_stage"] for r in layered))},
        "routing": routing,
        "calculation": {"per_question": calc_rows, "overall": {key: _mean(calc_rows, key) for key in calc_fields},
                        "denominators": {key: sum(r.get(key) is not None for r in calc_rows) for key in calc_fields},
                        "Top20Available": len(conditional), "Top20ConditionalOperandExact": _mean(conditional, "OperandEvidenceExactMatch"),
                        "Top20ConditionalCalculationAccuracy": _mean(conditional, "CalculationAccuracy"),
                        "by_operation": [{"operation": operation, "questions": len(group),
                                          "Top20Available": sum(row["Top20GoldAvailable"] for row in group),
                                          "OperandEvidenceExactMatch": _mean(group, "OperandEvidenceExactMatch"),
                                          "CalculationAccuracy": _mean(group, "CalculationAccuracy"),
                                          "Top20ConditionalOperandExact": _mean([r for r in group if r["Top20GoldAvailable"]], "OperandEvidenceExactMatch"),
                                          "Top20ConditionalCalculationAccuracy": _mean([r for r in group if r["Top20GoldAvailable"]], "CalculationAccuracy")}
                                         for operation in sorted({r["gold_operation"] for r in calc_rows})
                                         for group in [[r for r in calc_rows if r["gold_operation"] == operation]]]},
        "final_answer": {"status": "NOT_GENERATED" if final_answers is None else "DETERMINISTIC_DIAGNOSTICS_COMPLETE", "per_question": final_rows,
                         "numeric_questions": sum(row["answer_type"] in {"numeric", "calculation"} for row in final_rows),
                         "text_questions": sum(row["answer_type"] == "text" for row in final_rows),
                         "NumericExactAccuracy": _mean(final_rows, "NumericExactAccuracy"), "TextTokenF1": _mean(final_rows, "TextTokenF1"),
                         "semantic_judge_status": "NOT_RUN_NO_FABRICATED_LABELS"},
        "metrics_by_category": category_metrics,
        "semantic_support": {"status": "MANUAL_EVALUATION_NOT_RUN", "automatic_proxy_used": False},
        "oracle_route_ablation": {"status": "NOT_RUN_NO_GOLD_ROUTED_INFERENCE"},
        "evaluation_only": True, "pipeline_tuning": False,
    }


def evaluate_heldout(io, prediction_dir, gold_path, expected_gold_sha256, tables, chunks,
                     source_registry, final_answers=None,
                     candidate_filename="structure_candidate_sets.jsonl", e1_filename="e1_plans.jsonl"):
    """The only file-based Gold entrypoint; root IO verifies lock before reading."""
    from pathlib import Path
    from finagent.io.artifacts import verify_prediction_lock, IntegrityFailure
    manifest = verify_prediction_lock(prediction_dir)
    pinned = {item["path"] for item in manifest["artifacts"]}
    if not {candidate_filename, e1_filename}.issubset(pinned):
        raise IntegrityFailure("Evaluation dependencies are not prediction-locked")
    root = Path(prediction_dir)
    # Verify complete prediction materialization without accessing any Gold field.
    raw = io.read_jsonl(root / "raw_top5.jsonl")
    atomic = io.read_jsonl(root / "atomic_rankings.jsonl")
    traces = io.read_jsonl(root / "inference_trace.jsonl")
    plans = io.read_jsonl(root / "structured_answer_plans.jsonl")
    candidates = io.read_jsonl(root / candidate_filename)
    e1 = io.read_jsonl(root / e1_filename)
    expected_ids = set(_unique(traces, "trace"))
    if manifest.get("qa_count") != 50 or len(expected_ids) != 50:
        raise IntegrityFailure("Cannot evaluate incomplete held-out predictions")
    for name, rows in (("raw", raw), ("atomic", atomic), ("plans", plans), ("candidates", candidates)):
        if set(_unique(rows, name)) != expected_ids:
            raise IntegrityFailure("Incomplete/misaligned prediction layer before Gold: " + name)
    if not set(_unique(e1, "e1")).issubset(expected_ids):
        raise IntegrityFailure("Unknown calculation prediction IDs")
    io.allow_heldout_evaluation(prediction_dir, gold_path, expected_gold_sha256)
    gold_rows = io.read_jsonl(gold_path)
    return evaluate_layers(gold_rows, raw, atomic, traces, candidates, e1,
                           tables, chunks, source_registry, final_answers)


def apply_semantic_judge(report, gold_rows, final_answers, judge, strategy="PRODUCTION_FINAGENT"):
    """Optional exact cell20 numeric/text hybrid protocol, never a pipeline gate."""
    from finagent.io.artifacts import verify_prediction_lock
    from finagent.verbalization.ablation import INTER_CALL_SLEEP
    verify_prediction_lock(judge.prediction_dir)
    gold = _unique(gold_rows, "Gold")
    answers = _unique(final_answers, "final_answers")
    if set(answers) != set(gold) or len(gold) != report["qa_count"]:
        raise ValueError("Incomplete final answer semantic evaluation")
    evaluated = copy.deepcopy(report)
    rows = []
    for qa_id in sorted(gold):
        qa, generation = gold[qa_id], answers[qa_id]
        answer = str(generation.get("answer_text") or "")
        reference = str(qa.get("gold_answer") or "")
        answer_type = str(qa.get("answer_type") or "")
        numeric = answer_type in {"numeric", "calculation"}
        numeric_correct = numeric_gold_match(answer, reference) if numeric else None
        semantic_correct = semantic_reason = None
        if not numeric:
            result = judge.semantic_judge(qa_id, strategy, qa.get("question"), reference, answer)
            semantic_correct = result.get("correct")
            semantic_reason = result.get("reason")
            judge.verbalizer.clock.sleep(INTER_CALL_SLEEP)
        rows.append({"qa_id": qa_id, "strategy": strategy, "category": qa.get("category"), "answer_type": answer_type,
                     "NumericExactAccuracy": numeric_correct, "TextSemanticJudgeAccuracy": semantic_correct,
                     "SemanticJudgeReason": semantic_reason, "HybridDiagnosticCorrect": numeric_correct if numeric else semantic_correct,
                     "TextTokenF1": token_f1(answer, reference), "Abstention": is_abstention(answer), "api_ok": generation.get("api_ok")})
    evaluated["final_answer"] = {"status": "HYBRID_DIAGNOSTIC_EVALUATION_COMPLETE" if all(row["HybridDiagnosticCorrect"] is not None for row in rows) else "SEMANTIC_JUDGE_INCOMPLETE",
                                 "per_question": rows, "numeric_questions": sum(row["answer_type"] in {"numeric", "calculation"} for row in rows),
                                 "text_questions": sum(row["answer_type"] not in {"numeric", "calculation"} for row in rows),
                                 "NumericExactAccuracy": _mean(rows, "NumericExactAccuracy"),
                                 "TextSemanticJudgeAccuracy": _mean(rows, "TextSemanticJudgeAccuracy"),
                                 "HybridDiagnosticAccuracy": _mean(rows, "HybridDiagnosticCorrect"),
                                 "TextTokenF1": _mean(rows, "TextTokenF1"),
                                 "semantic_judge_status": "SAME_MODEL_CELL20_DIAGNOSTIC_NOT_UNBIASED_STRICT_ACCURACY"}
    return evaluated
