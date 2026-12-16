"""Pure post-lock backend metrics; canonical mismatch is not semantic error."""


QA_COUNT = 50
CLASSIFICATION = "POST_LOCK_BACKEND_CANONICAL_DIAGNOSTIC_NOT_ANSWER_ACCURACY"
CALC_FIELDS = {
    "operation_correct": "OperationAccuracy",
    "formula_correct": "FormulaTemplateAccuracy",
    "operand_exact": "OperandEvidenceExactMatch",
    "numeric_correct": "CalculationAccuracy",
}


def _require(condition, message):
    if not condition:
        raise ValueError("BINDING_MEASUREMENT: " + message)


def _index(rows, label):
    _require(isinstance(rows, list), label + " must be a list")
    result = {}
    for row in rows:
        _require(isinstance(row, dict), label + " record must be an object")
        qa_id = row.get("qa_id")
        _require(isinstance(qa_id, str) and qa_id and qa_id not in result,
                 label + " invalid or duplicate qa_id")
        result[qa_id] = row
    return result


def _boolean(row, field, *, nullable=False):
    _require(field in row, "missing metric " + field)
    value = row[field]
    _require(type(value) is bool or (nullable and value is None),
             "non-boolean metric " + field)
    return value


def _rate(count, denominator):
    return count / denominator if denominator else None


def _plan_ready(plan):
    _require(plan.get("status") in {"ready", "insufficient_support"}, "unknown plan status")
    _require(plan.get("answer_mode") in {"calculation", "evidence"}, "unknown answer mode")
    ready = plan["status"] == "ready"
    if ready:
        ids = plan.get("allowed_evidence_ids")
        _require(isinstance(ids, list) and ids and all(isinstance(i, str) and i for i in ids)
                 and len(ids) == len(set(ids)), "ready plan has no unique evidence IDs")
        if plan["answer_mode"] == "calculation":
            calculation = plan.get("calculation")
            _require(isinstance(calculation, dict) and calculation.get("planner_ready") is True
                     and calculation.get("result") is not None, "incoherent ready calculation")
    return ready


def backend_readiness_metrics(report, plans):
    """Join exact frozen evaluation predicates to actual published readiness."""
    _require(isinstance(report, dict), "report must be an object")
    layered = _index(report.get("layered", {}).get("per_question"), "layered")
    calculations = _index(report.get("calculation", {}).get("per_question"), "calculation")
    plan_by_id = _index(plans, "plans")
    _require(len(layered) == QA_COUNT and set(layered) == set(plan_by_id),
             "exactly 50 aligned QA are required")
    _require("qa_count" not in report or report["qa_count"] == QA_COUNT,
             "report QA denominator mismatch")
    _require(set(calculations).issubset(layered), "foreign calculation qa_id")
    rows = []
    for qa_id, plan in plan_by_id.items():
        layer = layered[qa_id]
        ready = _plan_ready(plan)
        complete = _boolean(layer, "GroundedPlanComplete")
        exact = _boolean(layer, "GroundedPlanExact")
        calc = calculations.get(qa_id)
        flags = {name: _boolean(calc, field) if calc is not None else None
                 for name, field in CALC_FIELDS.items()}
        role_correct = _boolean(calc, "OperandRoleAccuracy", nullable=True) if calc is not None else None
        calc_ready = ready and plan["answer_mode"] == "calculation"
        strict = bool(calc_ready and all(flags.values())) if calc is not None else None
        rows.append({
            "qa_id": qa_id, "status": plan["status"], "answer_mode": plan["answer_mode"],
            "ready": ready, "grounded_complete": complete, "grounded_exact": exact,
            "ready_grounded_complete": ready and complete,
            "ready_grounded_exact": ready and exact,
            "ready_canonical_incomplete_proxy": ready and not complete,
            "ready_canonical_nonexact_proxy": ready and not exact,
            "gold_calculation": calc is not None, "calculation_ready": calc_ready and calc is not None,
            **flags, "operand_role_correct": role_correct,
            "strict_ready_calculation": strict,
            "role_verifiable_calculation": calc is not None and role_correct is not None,
            "role_verified_strict_ready_calculation": (strict and role_correct)
                if calc is not None and role_correct is not None else None,
        })
    overall = {
        "qa_count": QA_COUNT, "classification": CLASSIFICATION,
        "canonical_mismatch_is_semantic_error": False,
        "answer_accuracy": None, "semantic_accuracy": None,
    }
    all_qa_fields = ("ready", "ready_grounded_complete", "ready_grounded_exact",
                     "ready_canonical_incomplete_proxy", "ready_canonical_nonexact_proxy")
    for field in all_qa_fields:
        count = sum(row[field] for row in rows)
        overall[field + "_count"] = count
        overall[field + "_rate"] = count / QA_COUNT
    overall["ready_coverage"] = overall["ready_rate"]
    overall["not_ready_count"] = QA_COUNT - overall["ready_count"]
    calc_count = len(calculations)
    overall["calculation_qa_count"] = calc_count
    for field in ("calculation_ready", *CALC_FIELDS, "strict_ready_calculation"):
        count = sum(row.get(field) is True for row in rows if row["gold_calculation"])
        overall[field + "_count"] = count
        overall[field + "_rate"] = _rate(count, calc_count)
        overall[field + "_all_qa_rate"] = count / QA_COUNT
    role_denominator = sum(row["role_verifiable_calculation"] for row in rows)
    role_count = sum(row["role_verified_strict_ready_calculation"] is True for row in rows)
    overall["role_verifiable_calculation_count"] = role_denominator
    overall["role_verified_strict_ready_calculation_count"] = role_count
    overall["role_verified_strict_ready_calculation_rate"] = _rate(role_count, role_denominator)
    return {"overall": overall, "per_question": rows}


def capability_gate(control_reports_by_dataset, variant_reports_by_dataset):
    """Capability requires count gains, not improved precision via abstention."""
    _require(isinstance(control_reports_by_dataset, dict) and control_reports_by_dataset
             and set(control_reports_by_dataset) == set(variant_reports_by_dataset),
             "dataset matrix mismatch")
    rows, losses, gains = [], [], []
    for dataset in sorted(control_reports_by_dataset):
        before = control_reports_by_dataset[dataset]
        after = variant_reports_by_dataset[dataset]
        old = _index(before.get("per_question"), "control metrics")
        new = _index(after.get("per_question"), "variant metrics")
        _require(len(old) == QA_COUNT and set(old) == set(new), "gate QA matrix mismatch")
        _require({qa_id for qa_id, row in old.items() if row.get("gold_calculation") is True}
                 == {qa_id for qa_id, row in new.items() if row.get("gold_calculation") is True},
                 "gate calculation QA matrix mismatch")
        a, b = before["overall"], after["overall"]
        _require(a.get("qa_count") == b.get("qa_count") == QA_COUNT
                 and a.get("calculation_qa_count") == b.get("calculation_qa_count"),
                 "gate denominator mismatch")
        metrics = {}
        for field in ("strict_ready_calculation_count", "ready_grounded_complete_count"):
            _require(type(a.get(field)) is int and type(b.get(field)) is int,
                     "gate count must be an integer")
            delta = b[field] - a[field]
            metrics[field] = {"control": a[field], "variant": b[field], "delta": delta}
            if delta < 0:
                losses.append({"dataset": dataset, "metric": field, "delta": delta})
            if delta > 0:
                gains.append({"dataset": dataset, "metric": field, "delta": delta})
        safety_delta = b["ready_canonical_incomplete_proxy_count"] - a["ready_canonical_incomplete_proxy_count"]
        rows.append({"dataset": dataset, "qa_count": QA_COUNT, "capability_metrics": metrics,
                     "ready_canonical_incomplete_proxy_delta": safety_delta,
                     "safety_proxy_improved": safety_delta < 0,
                     "ready_count_delta": b["ready_count"] - a["ready_count"]})
    return {
        "passed": bool(gains) and not losses,
        "capability_gains": gains, "capability_losses": losses,
        "no_per_dataset_capability_loss": not losses,
        "any_capability_gain": bool(gains),
        "safety_proxy_improved": any(row["safety_proxy_improved"] for row in rows),
        "safety_only_is_sufficient": False, "datasets": rows,
        "classification": "PREREGISTERED_BACKEND_GATE_NOT_PRODUCTION_APPROVAL",
        "answer_accuracy": None, "semantic_accuracy": None,
        "production_release_approved": False,
    }
