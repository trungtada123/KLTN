"""Render source-ID bindings after validation, without an LLM numeric answer."""

from decimal import Decimal

from .engine import binding_blockers, citation, execute, relationship_blockers, validate_roles


def empty_prediction(spec):
    return {"version": "1.1.0.dev4", "status": "NEEDS_REVIEW", "answer_text": "",
            "query_spec": spec.to_dict(), "citations": [], "bindings": {},
            "retrieval": {}, "reasons": [], "gemini_calls": 0,
            "semantic_answer_verified": False, "human_review_required": True,
            "automatic_release_authorized": False, "production_release_approved": False}


def render_linked(spec, proposal, retrieval, *, by_id):
    result = empty_prediction(spec)
    result["retrieval"] = retrieval
    result["binding_authority"] = "MODEL_PROPOSED_SOURCE_IDS_BACKEND_METADATA_VALIDATED"
    result["link_decisions"] = proposal.get("decisions", [])
    if spec.clarification_reasons or not validate_roles(spec):
        result.update(status="NEEDS_CLARIFICATION", reasons=list(spec.clarification_reasons) or ["invalid_roles"])
        return result
    if proposal.get("status") != "MODEL_PROPOSED_BINDINGS":
        result["reasons"] = proposal.get("reasons") or ["no_grounded_link_proposal"]
        return result
    bindings = proposal["bindings"]
    operands = {operand.role: operand for operand in spec.operands}
    if set(bindings) != set(operands):
        raise ValueError("linked roles mismatch")
    for role, fact in bindings.items():
        allowed = {row["fact_id"] for row in retrieval[role]["candidates"]}
        if fact.fact_id not in allowed:
            raise ValueError("linked fact outside candidate pool")
        if fact.fact_id not in by_id or fact.to_dict() != by_id[fact.fact_id].to_dict():
            raise ValueError("linked value or metadata is not the trusted source catalog fact")
        result["reasons"].extend(f"{role}:{reason}" for reason in binding_blockers(fact, operands[role]))
    result["reasons"].extend(relationship_blockers(spec, bindings))
    if spec.task == "calculation" and len({fact.fact_id for fact in bindings.values()}) != len(bindings):
        result["reasons"].append("same_fact_bound_to_multiple_operands")
    if result["reasons"]:
        return result
    result["bindings"] = {role: {"fact_id": fact.fact_id, "value": fact.value,
                                "metric": fact.metric, "period_end": fact.period_end,
                                "period_start": fact.period_start, "period_kind": fact.period_kind,
                                "source_unit_id": fact.source_unit_id, "unit": fact.unit,
                                "scope": fact.scope, "basis": fact.basis,
                                "sign_convention": fact.sign_convention}
                          for role, fact in bindings.items()}
    result["citations"] = [citation(fact) for fact in bindings.values()]
    result["answer_components"] = [{"role": role, "value": fact.value, "unit": fact.unit,
                                     "period_end": fact.period_end, "period_start": fact.period_start,
                                     "metric": fact.metric, "source_unit_id": fact.source_unit_id}
                                    for role, fact in bindings.items()]
    if spec.task == "calculation":
        try:
            calculation = execute(spec, bindings)
        except (ValueError, ArithmeticError) as error:
            result["reasons"] = [str(error)]
            return result
        result["calculation"] = calculation
        result["answer_text"] = f"{calculation['result']} {calculation['unit']}"
    else:
        result["answer_text"] = "; ".join(f"{fact.metric}: {fact.value} {fact.unit} ({fact.period_end})"
                                            for fact in bindings.values())
        if spec.task == "comparison":
            left_role, right_role = ("current", "previous") if "current" in bindings else ("a", "b")
            left, right = bindings[left_role], bindings[right_role]
            relation = "greater_than" if Decimal(left.value) > Decimal(right.value) else "less_than" if Decimal(left.value) < Decimal(right.value) else "equal"
            result["comparison"] = {"left_role": left_role, "right_role": right_role, "relation": relation,
                                    "larger_source_unit_id": left.source_unit_id if relation == "greater_than" else right.source_unit_id if relation == "less_than" else None,
                                    "equal": relation == "equal"}
            phrase = {"greater_than": "cao hơn", "less_than": "thấp hơn", "equal": "bằng"}[relation]
            result["answer_text"] += f"; So sánh: {left.metric} ({left.period_end}) {phrase} {right.metric} ({right.period_end})."
    result["status"] = "MODEL_GROUNDED_DRAFT_REQUIRES_REVIEW"
    result["answer_kind"] = "backend_numeric_from_model_proposed_source_ids"
    return result
