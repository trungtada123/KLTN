"""Post-lock structured-claim comparison; never a final-answer semantic judge."""

from collections import Counter

from .evaluation_v2 import (
    _canonical_binding_checks, _cell_decimal, _calculation_checks,
    _comparison_match, _expected_components, _gold_operands, _operand_roles,
    _period, _scalar_result_checks, _source_id,
    canonical_ids, decimal_scalar, native_unit_key,
)


PROTOCOL_ID = "FINAGENT_V11_COMMON_STRUCTURED_CLAIMS_R2"
POLICY = {
    "protocol_id": PROTOCOL_ID,
    "classification": "ADDITIVE_STRUCTURED_COMPARISON_NOT_FINAL_ANSWER_ACCURACY",
    "structured_numeric_claims": "VALUES_AND_CANONICAL_SOURCES_PLUS_CALCULATION_OPERATION_OPERANDS_RESULT_ARITHMETIC",
    "strict_metadata": "EXPLICIT_GOLD_UNIT_PERIOD_AND_ACTUAL_METADATA_REQUIRED_NO_GOLD_BACKFILL",
    "final_citations": "ONLY_PREDICTION_CITATIONS_NOT_ALL_BACKEND_PLAN_EVIDENCE",
    "answer_semantics": "MANUAL_REVIEW_REQUIRED_FOR_ALL_ANSWERED_TEXT",
    "prose_numeric_mining": False,
    "llm_judge": False,
    "answered_statuses": ["VERIFIED_DRAFT", "BASELINE_ANSWERED"],
    "source_excerpt_status": "SOURCE_EXCERPT_FOR_REVIEW_NOT_AN_ANSWER",
    "existing_strict_v2_modified": False,
}


def _actual_components(prediction):
    citations, bindings = prediction.get("citations") or [], prediction.get("bindings") or {}
    if (not isinstance(citations, list) or any(not isinstance(row, dict) for row in citations)
            or not isinstance(bindings, dict)):
        return [], False
    metadata_fields = ("source_unit_id", "source_document_id", "cell_id", "block_id", "table_id",
                       "row", "col", "page", "unit", "period", "period_start", "period_end", "period_kind")
    by_fact = {row.get("fact_id"): row for row in citations if row.get("fact_id")}
    components, consistent = [], True
    for role, binding in bindings.items():
        if not isinstance(binding, dict):
            return [], False
        citation = by_fact.get(binding.get("fact_id"), {})
        item = {**citation, **binding, "role": role, "value": binding.get("value")}
        for field in metadata_fields:
            a, b = citation.get(field), binding.get(field)
            if a is not None and b is not None and a != b:
                consistent = False
            if b is None and a is not None:
                item[field] = a
        components.append(item)
    supplied = prediction.get("answer_components")
    if supplied is not None:
        if not isinstance(supplied, list) or any(not isinstance(row, dict) for row in supplied):
            return [], False
        if not components:
            components = [dict(row) for row in supplied]
        indexed = {row.get("role"): row for row in supplied}
        if len(indexed) != len(supplied) or len(components) != len(supplied) or None in indexed:
            return components, False
        for component in components:
            other = indexed.get(component.get("role"), {})
            if (decimal_scalar(component.get("value")) != decimal_scalar(other.get("value"))
                    or _source_id(component) != _source_id(other)):
                consistent = False
            for field in metadata_fields:
                a, b = component.get(field), other.get(field)
                if a is not None and b is not None:
                    consistent &= native_unit_key(a) == native_unit_key(b) if field == "unit" else a == b
                elif a is None and b is not None:
                    component[field] = b
    return components, bool(consistent and all(_source_id(row) and row.get("role") for row in components))


def _expected_numeric(target, expected_ids, registry):
    explicit = _expected_components(target, expected_ids)
    if explicit:
        return explicit, "EXPLICIT_GOLD_NUMERIC_COMPONENTS_OR_SCALAR"
    if target.get("category") == "narrative":
        return [], "NO_NUMERIC_CONTRACT"
    by_id = {row["source_unit_id"]: row for row in registry}
    evidence = {_source_id(row): row for row in target.get("evidence") or []}
    anchored = []
    for identifier in expected_ids:
        source = by_id[identifier]
        if source.get("source_type") != "table_cell":
            continue
        value = _cell_decimal(source.get("text", ""))
        if value is None:
            continue
        item = evidence.get(identifier, {})
        anchored.append({"source_unit_id": identifier, "value": str(value),
                         "native_unit": item.get("native_unit") or target.get("unit"),
                         "period": item.get("period") or (target.get("period") if len(expected_ids) == 1 else None)})
    return anchored, "LEGACY_GOLD_CANONICAL_CELL_VALUE_ANCHORS_NOT_FINAL_ANSWER_SEMANTICS"


def _component_rows(expected, actual):
    index = {_source_id(row): row for row in actual}
    rows = []
    for item in expected:
        observed = index.get(_source_id(item), {})
        expected_value, actual_value = decimal_scalar(item.get("value")), decimal_scalar(observed.get("value"))
        expected_unit, expected_period = item.get("native_unit"), item.get("period")
        actual_unit, actual_period = observed.get("unit"), _period(observed)
        interval_expected = isinstance(expected_period, str) and len(expected_period.split("/")) == 2
        actual_period_complete = bool(actual_period) and (not interval_expected or
                                isinstance(actual_period, str) and len(actual_period.split("/")) == 2)
        rows.append({
            "source_unit_id": _source_id(item),
            "expected_value": str(expected_value) if expected_value is not None else None,
            "actual_value": str(actual_value) if actual_value is not None else None,
            "source_match": _source_id(observed) == _source_id(item),
            "value_match": expected_value is not None and actual_value is not None and expected_value == actual_value,
            "expected_unit": expected_unit, "actual_unit": actual_unit,
            "expected_period": expected_period, "actual_period": actual_period,
            "explicit_gold_unit_supported": bool(expected_unit),
            "explicit_gold_period_supported": bool(expected_period),
            "actual_unit_present": bool(actual_unit), "actual_period_present": actual_period_complete,
            "unit_match": (bool(actual_unit) and native_unit_key(actual_unit) == native_unit_key(expected_unit)) if expected_unit else None,
            "period_match": actual_period == expected_period if expected_period else None,
        })
    exact = bool(expected) and len(expected) == len(actual) and len(index) == len(actual)
    return rows, exact and all(row["source_match"] and row["value_match"] for row in rows)


def _ordered_operands(operation, expected, actual):
    if expected is None:
        return []
    if operation in {"sum", "average"}:
        index = {_source_id(row): row for row in actual}
        return [index.get(_source_id(row), {}) for row in expected]
    index = {row.get("role"): row for row in actual}
    return [index.get(role, {}) for role in _operand_roles(operation, index)]


def _metadata_state(component_rows, calculation_checks=None, target=None, prediction=None):
    units_supported = bool(component_rows) and all(row["explicit_gold_unit_supported"] for row in component_rows)
    periods_supported = bool(component_rows) and all(row["explicit_gold_period_supported"] for row in component_rows)
    actual_units = bool(component_rows) and all(row["actual_unit_present"] for row in component_rows)
    actual_periods = bool(component_rows) and all(row["actual_period_present"] for row in component_rows)
    unit_match = all(row["unit_match"] is True for row in component_rows) if units_supported else None
    period_match = all(row["period_match"] is True for row in component_rows) if periods_supported else None
    if calculation_checks is not None:
        calculation = (target or {}).get("calculation") or {}
        result_unit = calculation.get("result_unit", (target or {}).get("unit"))
        actual_result_unit = ((prediction or {}).get("calculation") or {}).get("unit")
        units_supported &= bool(result_unit)
        actual_units &= bool(actual_result_unit)
        unit_match = bool(unit_match and calculation_checks["result_unit_match"]) if units_supported else None
    supported = units_supported and periods_supported
    reasons = []
    for present, reason in ((units_supported, "GOLD_UNIT_NOT_FULLY_EXPLICIT"),
                            (periods_supported, "GOLD_PERIOD_NOT_FULLY_EXPLICIT"),
                            (actual_units, "ACTUAL_UNIT_MISSING"),
                            (actual_periods, "ACTUAL_PERIOD_MISSING")):
        if not present:
            reasons.append(reason)
    if units_supported and actual_units and unit_match is not True:
        reasons.append("EXPLICIT_UNIT_MISMATCH")
    if periods_supported and actual_periods and period_match is not True:
        reasons.append("EXPLICIT_PERIOD_MISMATCH")
    return {"explicit_gold_unit_supported": units_supported,
            "explicit_gold_period_supported": periods_supported,
            "explicit_metadata_contract_supported": supported,
            "actual_unit_complete": actual_units, "actual_period_complete": actual_periods,
            "unit_match": unit_match, "period_match": period_match,
            "strict_explicit_metadata_match": bool(supported and actual_units and actual_periods and unit_match and period_match),
            "limitations": reasons, "actual_metadata_backfilled_from_gold": False}


def evaluate_common(predictions, gold_rows, registry):
    """Root must lock every prediction variant before supplying any real Gold."""
    ids = [row.get("qa_id") for row in predictions]
    target_ids = [row.get("id", row.get("qa_id")) for row in gold_rows]
    if (not ids or ids != target_ids or len(set(ids)) != len(ids)
            or any(not isinstance(value, str) or not value for value in ids)):
        raise ValueError("prediction/Gold count, identity or order mismatch")
    counts, rows, statuses = Counter(), [], Counter()
    for prediction, target in zip(predictions, gold_rows):
        status = prediction.get("status", "ERROR")
        statuses[status] += 1
        answer_text = prediction.get("answer_text")
        answered = status in POLICY["answered_statuses"] and isinstance(answer_text, str) and bool(answer_text.strip())
        source_excerpt = status == "SOURCE_EXCERPT_FOR_REVIEW" and isinstance(answer_text, str) and bool(answer_text.strip())
        expected_ids = canonical_ids(target, registry)
        citations = prediction.get("citations") or []
        components, consistent = _actual_components(prediction)
        canonical_values, canonical_metadata, canonical_rows = _canonical_binding_checks(components, citations, registry)
        cited_ids = {_source_id(item) for item in citations}
        evidence_complete = set(expected_ids).issubset(cited_ids)
        expected, expected_origin = _expected_numeric(target, expected_ids, registry)
        component_checks, values_sources_match = _component_rows(expected, components)
        calculation = _calculation_checks(prediction, target, components, registry)
        scalar_result = None
        calculation_correct = False
        if calculation is not None:
            expected_inputs, unsupported = _gold_operands(target["calculation"], target, registry)
            ordered = _ordered_operands(target["calculation"].get("operation"), expected_inputs, components)
            component_checks, _ = _component_rows(expected_inputs or [], ordered)
            calculation_correct = bool(calculation["operand_contract_supported"] and all(calculation[name] for name in (
                "result_numeric_match", "operation_match", "operand_value_match", "operand_source_match",
                "prediction_calculation_consistent")))
            values_sources_match = calculation_correct
            expected_origin = "GOLD_CALCULATION_OPERANDS_AND_RESULT"
        else:
            unsupported = None
            scalar = decimal_scalar(target.get("gold_answer"), terminal_percent=True)
            if scalar is not None and len(expected_ids) > 1 and target.get("category") != "narrative":
                scalar_result = _scalar_result_checks(prediction, target, components, expected_ids, registry)
                values_sources_match = bool(values_sources_match and scalar_result["result_numeric_match"]
                                           and scalar_result["prediction_calculation_consistent"])
                expected_origin += "_WITH_LEGACY_SCALAR_RESULT_NO_GOLD_OPERATION"
        supported = bool(expected) or calculation is not None or (
            decimal_scalar(target.get("gold_answer"), terminal_percent=True) is not None
            and target.get("category") != "narrative")
        structured_correct = bool(supported and consistent and canonical_values and canonical_metadata and values_sources_match)
        cited_structured_correct = bool(answered and evidence_complete and structured_correct)
        metadata = _metadata_state(component_checks, calculation, target, prediction)
        strict_metadata_correct = bool(structured_correct and metadata["strict_explicit_metadata_match"])
        relation_match = _comparison_match(prediction, target, expected) if target.get("comparison") else None
        per_row = {
            "qa_id": prediction["qa_id"], "category": target.get("category"), "status": status,
            "answered": answered, "supported_numeric": supported,
            "source_excerpt_for_review": source_excerpt,
            "source_excerpt_canonical_evidence_complete_for_review": bool(source_excerpt and evidence_complete and canonical_metadata),
            "structured_numeric_claims_correct": structured_correct,
            "answered_evidence_supported_structured_numeric_claims_correct": cited_structured_correct,
            "canonical_evidence_complete": evidence_complete,
            "canonical_evidence_complete_answered": bool(answered and evidence_complete),
            "structured_components_consistent": consistent,
            "canonical_binding_value_match": canonical_values,
            "canonical_prediction_metadata_match": canonical_metadata,
            "canonical_binding_checks": canonical_rows,
            "numeric_contract_origin": expected_origin,
            "component_checks": component_checks,
            "explicit_metadata_checks": metadata,
            "strict_explicit_metadata_structured_claims_correct": strict_metadata_correct,
            "calculation_checks": calculation,
            "structured_calculation_correct": bool(structured_correct and calculation_correct),
            "unsupported_calculation_contract_reason": unsupported,
            "legacy_scalar_result_checks": scalar_result,
            "explicit_comparison_relation_match": relation_match,
            "expected_source_ids": expected_ids,
            "final_cited_source_ids": sorted(identifier for identifier in cited_ids if identifier),
            "answer_semantic_status": ("PENDING_MANUAL_SEMANTIC_REVIEW" if answered else
                                       "SOURCE_EXCERPT_REQUIRES_MANUAL_REVIEW_NOT_ANSWER" if source_excerpt else "NOT_ANSWERED"),
            "answer_text_semantically_verified": False,
            "backend_claims_prove_final_answer_semantics": False,
        }
        rows.append(per_row)
        counts["qa_count"] += 1
        for name, flag in (
            ("answered", answered), ("supported_numeric_qa", supported),
            ("answered_supported_numeric_qa", answered and supported),
            ("structured_numeric_claims_correct", structured_correct),
            ("answered_evidence_supported_structured_numeric_claims_correct", cited_structured_correct),
            ("canonical_evidence_complete", evidence_complete),
            ("canonical_evidence_complete_answered", answered and evidence_complete),
            ("explicit_metadata_supported_numeric_qa", supported and metadata["explicit_metadata_contract_supported"]),
            ("actual_metadata_incomplete_numeric_qa", supported and not (metadata["actual_unit_complete"] and metadata["actual_period_complete"])),
            ("strict_explicit_metadata_structured_claims_correct", strict_metadata_correct),
            ("all_gold_calculation_traces", calculation is not None),
            ("structured_calculation_correct", structured_correct and calculation_correct),
            ("answered_evidence_supported_structured_calculation_correct", cited_structured_correct and calculation_correct),
            ("semantic_pending_answered", answered),
            ("source_excerpt_draft_count", source_excerpt),
            ("source_excerpt_canonical_evidence_complete_for_review_count", source_excerpt and evidence_complete and canonical_metadata),
        ):
            counts[name] += int(bool(flag))
    total = counts["qa_count"]
    def ratio(numerator, denominator):
        return counts[numerator] / counts[denominator] if counts[denominator] else None
    return {"protocol_id": PROTOCOL_ID, "classification": POLICY["classification"],
            "qa_count": total, "answer_count": counts["answered"], "coverage": ratio("answered", "qa_count"),
            "source_excerpt_draft_count": counts["source_excerpt_draft_count"],
            "source_excerpt_draft_coverage": ratio("source_excerpt_draft_count", "qa_count"),
            "structured_numeric_claims_correct_rate_all_questions": ratio("structured_numeric_claims_correct", "qa_count"),
            "structured_numeric_claims_correct_rate_supported_subset": ratio("structured_numeric_claims_correct", "supported_numeric_qa"),
            "answered_evidence_supported_structured_numeric_claims_rate_all_questions": ratio("answered_evidence_supported_structured_numeric_claims_correct", "qa_count"),
            "answered_evidence_supported_structured_numeric_claims_selective_rate": ratio("answered_evidence_supported_structured_numeric_claims_correct", "answered_supported_numeric_qa"),
            "structured_calculation_accuracy_all_calculation_questions": ratio("structured_calculation_correct", "all_gold_calculation_traces"),
            "answered_evidence_supported_structured_calculation_rate": ratio("answered_evidence_supported_structured_calculation_correct", "all_gold_calculation_traces"),
            "overall_semantic_accuracy": None, "answer_accuracy": None,
            "semantic_review_status": "PENDING" if counts["answered"] else "NO_ANSWERED_TEXT",
            "denominators": {"all_questions": total, "supported_numeric_qa": counts["supported_numeric_qa"],
                             "answered_supported_numeric_qa": counts["answered_supported_numeric_qa"],
                             "all_gold_calculation_traces": counts["all_gold_calculation_traces"],
                             "explicit_metadata_supported_numeric_qa": counts["explicit_metadata_supported_numeric_qa"]},
            "counts": dict(counts), "task_status_counts": dict(statuses), "per_question": rows,
            "gold_modified": False, "numeric_prose_mining_used": False,
            "semantic_model_judge_used": False, "llm_evaluation_calls": 0,
            "existing_strict_v2_modified": False, "production_release_approved": False}
