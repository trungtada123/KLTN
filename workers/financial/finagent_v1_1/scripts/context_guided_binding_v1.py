"""Calculation-only source binding; ranking, operations and arithmetic stay frozen.

Only canonical source records establish identities, periods and native units.
The adapter publishes no evidence on an unresolved calculation proposal.  Its
catalog is JSON data; the exact caller-owned focus builder stays on the adapter.
"""

from copy import deepcopy
import re

try:
    from scripts import source_metric_binding_v1 as original
    from scripts import source_context_resolver_v1 as context
    from scripts import source_metric_spans_v1 as spans
except ModuleNotFoundError:
    import source_metric_binding_v1 as original
    import source_context_resolver_v1 as context
    import source_metric_spans_v1 as spans


RULE_VERSION = "context_guided_binding_v1"
CLASSIFICATION = "V1_1_CALCULATION_ONLY_SOURCE_CONTEXT_BINDING_NOT_FROZEN_V1"
_PERIOD_KEYS = ("dates", "years", "quarters", "relative")


def _period_features(text):
    result = original.period_features(text)
    # This names an interval boundary, not a separate opening-balance period.
    folded = original.fold(text)
    if re.search(r"\b(?:luy ke|tu dau nam\s+den)\b", folded):
        result["relative"] = [item for item in result["relative"] if item != "dau nam"]
        result["cumulative"] = True
    return result


def _single_period(features):
    return (all(len(features.get(key, [])) <= 1 for key in _PERIOD_KEYS)
            and any(features.get(key) for key in _PERIOD_KEYS))


def _required_period(role, question):
    required = _period_features(role.get("focus", ""))
    explicit = role.get("required_period")
    if isinstance(explicit, dict):
        required.update(deepcopy(explicit))
        # Frozen builders can retain this literal from the original focus.
        if _period_features(role.get("focus", "")).get("cumulative"):
            required["relative"] = [r for r in required.get("relative", []) if r != "dau nam"]
            required["cumulative"] = True
    for key in _PERIOD_KEYS:
        required.setdefault(key, [])
    if not any(required.get(key) for key in _PERIOD_KEYS):
        query = _period_features(question)
        if _single_period(query):
            required = query
    return required


def _period_matches(required, fact):
    actual = fact["period"]
    if not original._period_ok(required, fact):
        return False
    # The old date intersection check alone does not distinguish intervals.
    for key in ("years", "quarters", "relative"):
        if required.get(key) and not set(required[key]) & set(actual.get(key, [])):
            return False
    dates = required.get("dates", [])
    if len(dates) > 1 and (actual.get("period_kind") != "duration"
                           or [actual.get("period_start"), actual.get("period_end")] != dates):
        return False
    if required.get("period_kind") and required["period_kind"] != actual.get("period_kind"):
        return False
    for key in ("period_start", "period_end"):
        if required.get(key) and required[key] != actual.get(key):
            return False
    if required.get("cumulative") and not actual.get("cumulative"):
        return False
    if required.get("quarters") and not required.get("cumulative") and actual.get("cumulative"):
        return False
    return True


def _period_signature(fact):
    period = fact["period"]
    return tuple(period.get(key) for key in ("period_kind", "period_start", "period_end"))


def _metric_proof(fact, identity):
    """Require this fact's exact child, never a generic maturity row elsewhere."""
    if not fact.get("valid"):
        return None
    row_ids = {w.get("source_unit_id") for w in fact.get("source_witnesses", [])
               if w.get("kind") == "EXACT_ROW_DESCRIPTION"}
    for alias in fact.get("source_metric_aliases", []):
        if alias.get("metric_identity") != identity:
            continue
        witnesses = alias.get("source_witnesses", [])
        children = [w for w in witnesses if w.get("kind") == "EXACT_ROW_DESCRIPTION"]
        if len(children) != 1 or children[0].get("source_unit_id") not in row_ids:
            continue
        if any(w.get("table_id") != fact.get("table_id") for w in witnesses):
            continue
        if alias.get("classification") == "SOURCE_OUTLINE_QUALIFIED_PHRASE_NOT_EXACT_ROW_LABEL":
            parents = [w for w in witnesses if w.get("kind") == "NUMBERED_PARENT_QUALIFIER"]
            if len(parents) != 1:
                continue
        elif identity != fact.get("metric_identity"):
            continue
        return alias
    return None


def _source_constraints(question, role, fact):
    """Keep original basis/restriction checks, distinguishing unknown metadata."""
    issues = original._explicit_conflicts(question, fact)
    unresolved = []
    for key, requested, code in (
        ("scope", original._scope(question), "REQUESTED_REPORT_SCOPE_NOT_SOURCE_WITNESSED"),
        ("statement_kind", original._statement(question), "REQUESTED_STATEMENT_NOT_SOURCE_WITNESSED"),
        ("basis", original._basis(question), "REQUESTED_GROSS_NET_BASIS_NOT_SOURCE_WITNESSED"),
    ):
        if requested and fact.get(key) is None and code in issues:
            unresolved.append(code)
    requested_statement = role.get("required_source_statement")
    if requested_statement:
        requested_statement = original._statement(requested_statement) or requested_statement
        if fact.get("statement_kind") != requested_statement:
            code = "REQUIRED_SOURCE_STATEMENT_NOT_SOURCE_WITNESSED"
            issues.append(code)
            if fact.get("statement_kind") is None:
                unresolved.append(code)
    return issues, unresolved


class ContextBindingAdapter:
    """Own source snapshots and the optional exact frozen focus-split callback."""

    def __init__(self, build_operand_spec=None):
        self.build_operand_spec = build_operand_spec
        self._sources = {}

    def build_source_catalog(self, candidates, *, tables, source_registry,
                             document_manifest, chunks=None):
        catalog = original.build_source_catalog(
            candidates, tables=tables, source_registry=source_registry,
            document_manifest=document_manifest, chunks=chunks)
        index = context.build_context_index(tables, source_registry, document_manifest)
        # The snapshot is private and never adds metadata to candidate ranking.
        self._sources[catalog["source_document_id"]] = {
            "tables": deepcopy(tables), "source_registry": deepcopy(source_registry)}
        table_index, _ = original._canonical_tables(tables)
        aliases_by_row = {}
        for candidate in candidates:
            fact = catalog["facts"][candidate["candidate_id"]]
            if "source_context" in fact:
                continue
            resolved = context.resolve_source_context(candidate, index)
            fact["source_context"] = resolved
            fact["original_period"] = deepcopy(fact.get("period"))
            fact["original_unit"] = fact.get("unit")
            fact["original_unit_origin"] = fact.get("unit_origin")
            fact["period"] = deepcopy(resolved["period"]["value"]) if resolved["period"]["status"] == "VERIFIED" else None
            fact["unit"] = resolved["unit"]["value"] if resolved["unit"]["status"] == "VERIFIED" else None
            fact["unit_origin"] = "CONTEXT_RESOLVER_" + resolved["unit"]["status"]
            fact["source_metric_aliases"] = []
            if not fact.get("valid"):
                continue
            row_witnesses = [w for w in fact.get("source_witnesses", [])
                             if w.get("kind") == "EXACT_ROW_DESCRIPTION"]
            # The old canonical verifier verifies the value cell and a table
            # description.  Binding additionally requires the description's
            # own registry identity, coordinates and exact source quote.
            if len(row_witnesses) != 1:
                continue
            witness = row_witnesses[0]
            row_source = index["registry"].get(witness.get("source_unit_id"), {})
            actual_row = index["cells"].get(witness.get("source_unit_id"))
            if (not actual_row or actual_row[0] != fact["table_id"]
                    or actual_row[1]["row"] != fact["row"]
                    or row_source.get("text") != witness.get("exact_quote")
                    or not context._canonical_cell(index, actual_row[1], table_index[fact["table_id"]])):
                continue
            key = (fact["table_id"], fact["row"])
            if key not in aliases_by_row:
                # One row per helper call prevents its global base-label witness
                # aggregation from qualifying a different child of that base.
                row_catalog = {"facts": {candidate["candidate_id"]: fact}}
                aliases = spans._canonical_metrics(row_catalog)
                aliases = spans._qualified_outline_metrics(
                    aliases, row_catalog, {"tables": [table_index[fact["table_id"]]]}, source_registry)
                aliases_by_row[key] = list(aliases.values())
            fact["source_metric_aliases"] = deepcopy(aliases_by_row[key])
        catalog["source_catalog_rule_version"] = catalog["rule_version"]
        catalog.update(rule_version=RULE_VERSION, classification=CLASSIFICATION)
        return catalog

    def bind_source_metric(self, question, *, candidates, ranked_candidates, hint,
                           original_plan, catalog, operation=None, operand_spec=None):
        candidate_index = original._index_unique(candidates, "candidate_id", "candidate ID")
        ranking = ranked_candidates.get("ranked_candidates", []) if isinstance(ranked_candidates, dict) else ranked_candidates
        ranked_ids = [row.get("candidate_id") for row in ranking]
        if len(set(ranked_ids)) != len(ranked_ids) or set(ranked_ids) - set(candidate_index):
            raise ValueError("Ranking identity does not resolve uniquely")
        facts = catalog["facts"]
        if set(candidate_index) - set(facts):
            raise ValueError("Candidate catalog incomplete")
        selected = list(original_plan.get("selected_evidence_ids") or [])
        prefix = ranked_ids[:20] if operation else ranked_ids[:5]
        audit = {"rule_version": RULE_VERSION, "classification": CLASSIFICATION,
                 "candidate_window": 20 if operation else 5, "fixed_prefix_ids": prefix,
                 "original_selected_evidence_ids": selected, "operation": operation,
                 "original_operand_spec": deepcopy(operand_spec), "role_binding": [],
                 "rejections": {}, "numeric_or_source_fields_inferred_from_question": False,
                 "arithmetic_performed": False, "ranking_changed": False}

        def result(decision, reason, ids=None, operands=None, status="UNRESOLVED"):
            return {"decision": decision, "reason": reason,
                    "selected_evidence_ids": selected if ids is None else ids,
                    "operands": [] if operands is None else operands,
                    "audit": {**audit, "reason": reason, "verification_status": status,
                              "source_facts": {i: deepcopy(facts[i]) for i in dict.fromkeys(prefix + selected) if i in facts}}}

        # None is intentional: this isolated revision never verifies non-calc.
        if operation is None:
            return result("KEEP_ORIGINAL", "NON_CALCULATION_COMPONENT_UNCHANGED_NOT_VERIFIED")
        if not isinstance(operation, str) or not operation:
            return result("NO_VALID_BINDING", "EXACT_FROZEN_OPERATION_REQUIRED", [])
        if original_plan.get("operation") not in (None, operation):
            return result("NO_VALID_BINDING", "FROZEN_OPERATION_DISAGREEMENT", [], status="CONTRADICTED")
        snapshot = self._sources.get(catalog.get("source_document_id"))
        if snapshot is None:
            return result("NO_VALID_BINDING", "SOURCE_SNAPSHOT_NOT_REGISTERED", [])
        resolution = spans.resolve_metric_spans(
            question, catalog=catalog, operation=operation, operand_spec=operand_spec,
            build_operand_spec=self.build_operand_spec, **snapshot)
        audit["metric_span_resolution"] = deepcopy(resolution)
        audit["metric_spans"] = deepcopy(resolution["metric_spans"])
        audit["proposed_operand_spec"] = deepcopy(resolution["proposed_operand_spec"])
        if resolution["status"] != "VERIFIED":
            return result("NO_VALID_BINDING", "SOURCE_METRIC_SPANS_" + resolution["status"], [],
                          status=resolution["status"])
        proposed = resolution["proposed_operand_spec"]
        roles = proposed["roles"]
        if (len(roles) != len(operand_spec["roles"])
                or [r["role"] for r in roles] != [r["role"] for r in operand_spec["roles"]]
                or proposed.get("operation", operation) != operation
                or proposed.get("relation") != operand_spec.get("relation")):
            return result("NO_VALID_BINDING", "FROZEN_ROLE_SHAPE_DISAGREEMENT", [], status="CONTRADICTED")
        relation = proposed.get("relation")
        audit["relation"] = relation
        options = []
        for role in roles:
            metric = role.get("source_metric_identity")
            required = _required_period(role, question)
            matching = [i for i, fact in facts.items() if _metric_proof(fact, metric)]
            valid, role_rejections, unknown, contradicted = [], {}, [], []
            for identity in matching:
                fact = facts[identity]
                issues, unresolved = _source_constraints(question, role, fact)
                resolved = fact.get("source_context", {})
                if identity in prefix and any(resolved.get(key, {}).get("status") == "CONTRADICTED"
                        for key in ("period", "unit")):
                    contradicted.append(identity)
                for key, code in (("period", "SOURCE_OPERAND_PERIOD"), ("unit", "SOURCE_OPERAND_UNIT")):
                    state = resolved.get(key, {})
                    if state.get("status") != "VERIFIED" or state.get("value") is None:
                        issue = ("CONTRADICTED_" if state.get("status") == "CONTRADICTED" else "UNKNOWN_") + code
                        issues.append(issue)
                        if state.get("status") != "CONTRADICTED":
                            unresolved.append(issue)
                    elif key == "period" and not _period_matches(required, fact):
                        issues.append("REQUESTED_PERIOD_NOT_SOURCE_WITNESSED")
                requested_unit = original._unit(question)
                if (requested_unit and requested_unit != "percent" and fact.get("unit")
                        and fact["unit"] != requested_unit):
                    issues.append("REQUESTED_UNIT_NOT_SOURCE_WITNESSED")
                if issues:
                    role_rejections[identity] = {"issues": list(dict.fromkeys(issues)),
                                                 "unresolved_issues": list(dict.fromkeys(unresolved))}
                    audit["rejections"].setdefault(identity, []).extend(
                        issue for issue in issues if issue not in audit["rejections"].get(identity, []))
                    if identity in prefix and unresolved:
                        unknown.append(identity)
                elif identity in prefix:
                    valid.append(identity)
            audit["role_binding"].append({"role": role["role"], "focus": role.get("focus"),
                "metric_identity": metric, "required_period": required,
                "matching_source_ids": matching, "valid_prefix_ids": valid,
                "matching_ids_outside_budget": [i for i in matching if i not in prefix],
                "source_metadata_unknown_prefix_ids": unknown, "rejections": role_rejections})
            audit["role_binding"][-1]["source_metadata_contradicted_prefix_ids"] = contradicted
            if not valid:
                if contradicted:
                    return result("NO_VALID_BINDING", "EXPLICIT_SOURCE_CONTEXT_CONTRADICTION", [],
                                  status="CONTRADICTED")
                if matching and not set(matching) & set(prefix):
                    reason = "REQUESTED_METRIC_OUTSIDE_FIXED_PREFIX"
                elif unknown:
                    reasons = {issue for i in unknown for issue in role_rejections[i]["unresolved_issues"]}
                    reason = ("UNKNOWN_SOURCE_OPERAND_UNIT" if "UNKNOWN_SOURCE_OPERAND_UNIT" in reasons
                              else "UNKNOWN_SOURCE_OPERAND_PERIOD" if "UNKNOWN_SOURCE_OPERAND_PERIOD" in reasons
                              else "REQUESTED_SOURCE_METADATA_UNRESOLVED")
                else:
                    reason = "NO_SOURCE_COMPATIBLE_OPERAND_WITHIN_FIXED_PREFIX"
                return result("NO_VALID_BINDING", reason, [])
            options.append(valid)
        assignments = []

        def choose(position, chosen):
            # Two assignments suffice to prove ambiguity; no rank or value tie.
            if len(assignments) > 1:
                return
            if position == len(roles):
                chosen_facts = [facts[i] for i in chosen]
                if len(set(chosen)) != len(chosen):
                    return
                if len({f["unit"] for f in chosen_facts}) != 1:
                    return
                if len({f.get("scope") for f in chosen_facts} - {None}) > 1:
                    return
                if relation == "same_metric_different_period":
                    same_row = len({(f["table_id"], f["row"]) for f in chosen_facts}) == 1
                    same_qualified = (len({r["source_metric_identity"] for r in roles}) == 1
                        and all(_metric_proof(f, r["source_metric_identity"]).get("classification")
                                == "SOURCE_OUTLINE_QUALIFIED_PHRASE_NOT_EXACT_ROW_LABEL"
                                for f, r in zip(chosen_facts, roles)))
                    if not (same_row or same_qualified):
                        return
                    if len({_period_signature(f) for f in chosen_facts}) != len(chosen_facts):
                        return
                if relation in {"different_metric_same_period", "different_metrics_same_period"}:
                    if len({_period_signature(f) for f in chosen_facts}) != 1:
                        return
                assignments.append(list(chosen))
                return
            for identity in options[position]:
                if identity not in chosen:
                    choose(position + 1, chosen + [identity])

        choose(0, [])
        audit["compatible_assignment_count"] = len(assignments)
        audit["compatible_assignment_count_capped_at_two"] = True
        if len(assignments) != 1:
            return result("NO_VALID_BINDING", "MULTIPLE_SOURCE_IDENTITIES_NO_TIE_GUESS" if assignments
                          else "SOURCE_RELATION_CONSTRAINT_FAILED", [])
        bound = assignments[0]
        operands = [{"role": role["role"], "focus": role.get("focus"), "evidence_id": identity}
                    for role, identity in zip(roles, bound)]
        return result("BOUND", "SOURCE_METRIC_PERIOD_AND_CONTEXT_BINDING", bound, operands, "VERIFIED")
