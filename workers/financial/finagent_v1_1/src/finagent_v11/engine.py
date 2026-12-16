"""Fail-closed binding and deterministic numeric rendering; no LLM answers."""

from decimal import Decimal, localcontext, ROUND_HALF_UP
import calendar
from datetime import date
import math
import re

from .models import Fact, OperandSpec, QuerySpec, fold
from .query import unit_key
from .retrieval import FactRetriever, compatible_metadata


def metric_key(value):
    value = fold(value)
    value = re.sub(r"^\s*(?:[ivxlcdm]+|\d+(?:\.\d+)*|[a-z])\s*[.)\-:]\s*", "", value)
    return re.sub(r"[^\w]+", " ", value).strip()


def table_family(value):
    value = metric_key(value)
    families = {"balance_sheet": ("bang can doi ke toan", "bao cao tinh hinh tai chinh", "balance sheet", "statement of financial position"),
                "income_statement": ("bao cao ket qua hoat dong", "bao cao ket qua kinh doanh", "income statement"),
                "cash_flow": ("bao cao luu chuyen tien te", "cash flow statement"),
                "notes": ("thuyet minh", "notes to")}
    for name, phrases in families.items():
        if any(phrase in value for phrase in phrases):
            return name
    return None


def _broad_family_hint(value, family):
    value = metric_key(value)
    value = re.sub(r"\s+(?:rieng|hop nhat|separate|consolidated)$", "", value)
    phrases = {
        "balance_sheet": {"bang can doi ke toan", "bao cao tinh hinh tai chinh", "balance sheet", "statement of financial position"},
        "income_statement": {"bao cao ket qua hoat dong", "bao cao ket qua kinh doanh", "income statement"},
        "cash_flow": {"bao cao luu chuyen tien te", "cash flow statement"},
        "notes": {"thuyet minh", "notes to"},
    }
    return value in phrases.get(family, set())


def metric_matches(fact, operand):
    # Substring containment is not enough: 'ca nhan' != 'to chuc, ca nhan'.
    wanted = metric_key(operand.metric)
    actual = metric_key(fact.metric)
    if wanted != actual:
        return False
    if operand.table_hint:
        hint = metric_key(operand.table_hint)
        context = metric_key(" ".join((fact.table_title, *fact.metric_path, *fact.column_path)))
        wanted_family = table_family(hint)
        actual_family = table_family(fact.table_title)
        if hint not in context and not (wanted_family and wanted_family == actual_family
                                       and _broad_family_hint(hint, wanted_family)):
            return False
    return True


def binding_blockers(fact, operand):
    reasons = []
    box = fact.grounding.get("box") if isinstance(fact.grounding, dict) else None
    valid_box = isinstance(box, dict) and set(("xmin", "xmax", "ymin", "ymax")).issubset(box)
    if valid_box:
        valid_box = all(type(box[k]) in (int, float) and math.isfinite(box[k]) and 0 <= box[k] <= 1
                        for k in ("xmin", "xmax", "ymin", "ymax"))
    if valid_box:
        valid_box = box["xmin"] < box["xmax"] and box["ymin"] < box["ymax"]
    if not valid_box or fact.grounding.get("page") != fact.page:
        reasons.append("missing_grounding")
    if not fact.period_end:
        reasons.append("unknown_period")
    if fact.period_kind not in {"instant", "duration"}:
        reasons.append("unknown_period_kind")
    if fact.period_kind == "duration" and not fact.period_start:
        reasons.append("unknown_period_start")
    if not fact.unit:
        reasons.append("unknown_unit")
    if fact.scope == "unknown":
        reasons.append("unknown_scope")
    reasons.extend(f for f in fact.risk_flags if "ambiguous" in f or "conflict" in f)
    if not compatible_metadata(fact, operand):
        reasons.append("metadata_mismatch")
    return sorted(set(reasons))


def validate_roles(spec):
    roles = {o.role for o in spec.operands}
    if spec.task == "lookup":
        return roles == {"value"} and spec.operation is None
    if spec.task == "multi_lookup":
        return spec.operation is None and 2 <= len(roles) <= 8 and roles == {f"value_{i}" for i in range(1, len(roles) + 1)}
    if spec.task == "comparison":
        return roles in ({"current", "previous"}, {"a", "b"}) and spec.operation is None
    if spec.operation in {"sum", "average"}:
        return 2 <= len(roles) <= 8 and roles == {f"term_{i}" for i in range(1, len(roles) + 1)}
    if spec.operation == "difference":
        return roles in ({"current", "previous"}, {"a", "b"})
    required = {"growth_rate": {"current", "previous"}, "ratio": {"numerator", "denominator"},
                "ratio_percentage": {"numerator", "denominator"},
                "share_percentage": {"part", "total"}, "margin": {"profit", "revenue"}}
    return roles == required.get(spec.operation, set()) and bool(roles)


def relationship_blockers(spec, bindings):
    if spec.task == "multi_lookup":
        return []
    reasons = []
    if len({f.scope for f in bindings.values()}) != 1:
        reasons.append("cross_scope_operands")
    if len({f.period_kind for f in bindings.values()}) != 1:
        reasons.append("cross_period_kind_operands")
    if len({unit_key(f.unit or '') for f in bindings.values()}) != 1:
        reasons.append("incompatible_units")
    period_pair = ("current", "previous") if "current" in bindings and "previous" in bindings else ("a", "b") if spec.operation == "difference" and set(bindings) == {"a", "b"} and bindings["a"].period_end != bindings["b"].period_end else None
    if period_pair:
        current, previous = (bindings[role] for role in period_pair)
        if period_pair == ("current", "previous") and current.period_end <= previous.period_end:
            reasons.append("reversed_or_equal_period_roles")
        if metric_key(current.metric) != metric_key(previous.metric):
            reasons.append("different_metrics_for_period_change")
        if current.basis != previous.basis or current.sign_convention != previous.sign_convention:
            reasons.append("different_basis_for_period_change")
        hierarchy = lambda f: tuple(metric_key(label) for label in f.metric_path
                                    if metric_key(label) != metric_key(f.metric))
        if hierarchy(current) != hierarchy(previous):
            reasons.append("different_metric_hierarchy_for_period_change")
        if _table_context_key(current) != _table_context_key(previous):
            reasons.append("different_table_context_for_period_change")
        if current.period_kind == "duration" and _duration_comparison_key(current) != _duration_comparison_key(previous):
            reasons.append("different_duration_lengths_for_period_change")
    elif len(bindings) > 1:
        if len({(f.period_start, f.period_end) for f in bindings.values()}) != 1:
            reasons.append("cross_period_operands")
    return reasons


def _duration_comparison_key(fact):
    start, end = date.fromisoformat(fact.period_start), date.fromisoformat(fact.period_end)
    if start.day == 1 and end.day == calendar.monthrange(end.year, end.month)[1]:
        return ("calendar_months", (end.year - start.year) * 12 + end.month - start.month + 1)
    return ("days", (end - start).days + 1)


def _table_context_key(fact):
    family = table_family(fact.table_title)
    if family and _broad_family_hint(fact.table_title, family):
        return (family, "")
    return (family, metric_key(fact.table_title))


def execute(spec, bindings):
    if spec.task != "calculation" or not validate_roles(spec) or {o.role for o in spec.operands} != set(bindings):
        raise ValueError("invalid calculation role contract")
    values = {r: Decimal(f.value) for r, f in bindings.items()}
    if any(not value.is_finite() for value in values.values()):
        raise ValueError("nonfinite operand")
    units = {unit_key(f.unit or "") for f in bindings.values()}
    if len(units) != 1:
        raise ValueError("incompatible units; conversions not implicit")
    with localcontext() as ctx:
        ctx.prec = 50
        if spec.operation == "sum":
            result, formula = sum(values.values(), Decimal(0)), "sum(inputs)"
        elif spec.operation == "average":
            result, formula = sum(values.values(), Decimal(0)) / len(values), "sum(inputs) / count(inputs)"
        elif spec.operation == "difference":
            a, b = ("current", "previous") if "current" in values else ("a", "b")
            result, formula = values[a] - values[b], f"{a} - {b}"
        else:
            pair = {"growth_rate": ("current", "previous"), "ratio": ("numerator", "denominator"),
                    "ratio_percentage": ("numerator", "denominator"), "share_percentage": ("part", "total"),
                    "margin": ("profit", "revenue")}[spec.operation]
            a, b = pair
            if values[b] == 0:
                raise ValueError("zero denominator")
            if spec.operation == "growth_rate":
                result, formula = (values[a] - values[b]) / values[b] * 100, "(current - previous) / previous * 100"
            else:
                result, formula = values[a] / values[b], f"{a} / {b}"
                if spec.operation != "ratio":
                    result *= 100
                    formula += " * 100"
        if not result.is_finite():
            raise ValueError("nonfinite result")
        places = spec.round_decimal_places if spec.round_decimal_places is not None else 4 if spec.operation == "ratio" else 2
        rounded = result.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
        return {"exact_result": format(result, "f"), "result": format(rounded, "f"),
                "formula": formula, "operation": spec.operation, "round_decimal_places": places,
                "unit": "%" if spec.operation in {"growth_rate", "ratio_percentage", "share_percentage", "margin"}
                else "times" if spec.operation == "ratio" else next(iter(bindings.values())).unit}


def citation(fact):
    return {"fact_id": fact.fact_id, "source_document_id": fact.source_document_id,
            "source_unit_id": fact.source_unit_id, "table_id": fact.table_id,
            "block_id": fact.block_id, "page": fact.page, "row": fact.row, "col": fact.col,
            "raw_quote": fact.source_quote, "metric": fact.metric,
            "metric_path": list(fact.metric_path), "column_path": list(fact.column_path),
            "context_source_ids": list(fact.context_source_ids),
            "period_end": fact.period_end, "period_start": fact.period_start,
            "period_kind": fact.period_kind,
            "unit": fact.unit, "scope": fact.scope, "basis": fact.basis,
            "grounding": fact.grounding}


class Copilot:
    def __init__(self, facts: list[Fact], candidate_budget=40, *, dense_encoder=None,
                 retriever=None, narrative=None):
        if retriever is not None and dense_encoder is not None:
            raise ValueError("provide a retriever or a dense encoder, not both")
        if retriever is not None:
            expected = {fact.fact_id: fact.to_dict() for fact in facts}
            actual = {fact.fact_id: fact.to_dict() for fact in retriever.facts}
            if (len(expected) != len(facts) or len(actual) != len(retriever.facts)
                    or expected != actual
                    or retriever.budget != candidate_budget
                    or {key: fact.to_dict() for key, fact in retriever.by_id.items()} != expected):
                raise ValueError("injected retriever catalog/budget mismatch")
        self.retriever = retriever or FactRetriever(
            facts, candidate_budget=candidate_budget, dense_encoder=dense_encoder)
        self.facts = self.retriever.facts
        if narrative is not None:
            document_ids = {fact.source_document_id for fact in self.facts}
            if document_ids and document_ids != {getattr(narrative, "source_document_id", None)}:
                raise ValueError("narrative/numeric source document mismatch")
        self.narrative = narrative

    @property
    def candidate_budget(self):
        return self.retriever.budget

    def answer(self, question, spec: QuerySpec | None = None):
        from .query import parse_question
        if not isinstance(question, str) or not question.strip() or len(question) > 4000:
            raise ValueError("question must contain 1..4000 characters")
        spec = parse_question(question) if spec is None else spec
        if not isinstance(spec, QuerySpec):
            raise ValueError("unvalidated query spec")
        base = {"version": "1.1.0.dev1", "status": "NEEDS_REVIEW", "answer_text": "",
                "query_spec": spec.to_dict(), "citations": [], "bindings": {},
                "retrieval": {}, "reasons": [], "gemini_calls": 0,
                "production_release_approved": False}
        if spec.clarification_reasons:
            base.update(status="NEEDS_CLARIFICATION", reasons=list(spec.clarification_reasons))
            return base
        if spec.task == "narrative":
            if self.narrative is not None:
                base.update(self.narrative.answer(question))
                return base
            base.update(reasons=["narrative_generation_not_enabled_in_shadow_v11"])
            return base
        if not validate_roles(spec):
            base.update(status="NEEDS_CLARIFICATION", reasons=["invalid_or_incomplete_operand_roles"])
            return base
        bindings = {}
        for operand in spec.operands:
            if not operand.period_end:
                base["reasons"].append(f"{operand.role}:query_metadata_incomplete")
                continue
            candidates = self.retriever.retrieve(operand)
            base["retrieval"][operand.role] = candidates
            matching = [self.retriever.by_id[c["fact_id"]] for c in candidates["candidates"]
                        if metric_matches(self.retriever.by_id[c["fact_id"]], operand)]
            accepted = [fact for fact in matching if not binding_blockers(fact, operand)]
            all_matching = [fact for fact in self.facts if compatible_metadata(fact, operand)
                            and metric_matches(fact, operand) and not binding_blockers(fact, operand)]
            if len(accepted) != 1 or len(all_matching) != 1:
                reason = "ambiguous_binding" if len(all_matching) > 1 else "no_verified_matching_fact"
                base["reasons"].append(f"{operand.role}:{reason}")
                continue
            bindings[operand.role] = accepted[0]
        if base["reasons"]:
            return base
        base["reasons"] = relationship_blockers(spec, bindings)
        if base["reasons"]:
            return base
        if spec.task == "calculation" and len({f.fact_id for f in bindings.values()}) != len(bindings):
            base["reasons"] = ["same_fact_bound_to_multiple_operands"]
            return base
        base["bindings"] = {role: {"fact_id": fact.fact_id, "value": fact.value,
                                    "metric": fact.metric, "period_end": fact.period_end,
                                    "period_start": fact.period_start, "period_kind": fact.period_kind,
                                    "source_unit_id": fact.source_unit_id,
                                    "unit": fact.unit, "scope": fact.scope,
                                    "basis": fact.basis, "sign_convention": fact.sign_convention}
                            for role, fact in bindings.items()}
        base["citations"] = [citation(fact) for fact in bindings.values()]
        if spec.task == "calculation":
            try:
                result = execute(spec, bindings)
            except (ValueError, ArithmeticError) as exc:
                base["reasons"] = [str(exc)]
                return base
            base["calculation"] = result
            base["answer_text"] = f"{result['result']} {result['unit']}"
        else:
            base["answer_text"] = "; ".join(f"{fact.metric}: {fact.value} {fact.unit} ({fact.period_end})"
                                            for fact in bindings.values())
            if spec.task == "comparison":
                left_role, right_role = ("current", "previous") if "current" in bindings else ("a", "b")
                left, right = bindings[left_role], bindings[right_role]
                relation = "greater_than" if Decimal(left.value) > Decimal(right.value) else "less_than" if Decimal(left.value) < Decimal(right.value) else "equal"
                base["comparison"] = {"left_role": left_role, "right_role": right_role, "relation": relation,
                                      "larger_source_unit_id": left.source_unit_id if relation == "greater_than" else right.source_unit_id if relation == "less_than" else None,
                                      "equal": relation == "equal"}
                relation_text = {"greater_than": "cao hơn", "less_than": "thấp hơn", "equal": "bằng"}[relation]
                base["answer_text"] += f"; So sánh: {left.metric} ({left.period_end}) {relation_text} {right.metric} ({right.period_end})."
        base["answer_components"] = [{"role": role, "value": fact.value, "unit": fact.unit,
                                       "period_end": fact.period_end, "period_start": fact.period_start,
                                       "metric": fact.metric, "source_unit_id": fact.source_unit_id}
                                      for role, fact in bindings.items()]
        base["status"] = "VERIFIED_DRAFT"
        return base
