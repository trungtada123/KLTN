"""Source-only metric language resolution before operand selection.

Only verified canonical row descriptions supply metric language.  This module
does not inspect values, rankings, candidate budgets, or answer artifacts.  A
caller may supply the exact frozen operand builder to repeat its focus split
after conjunctions *inside* a canonical metric phrase have been protected.
"""

from copy import deepcopy
import re
import unicodedata

try:
    from source_metric_binding_v1 import fold, metric_identity, _canonical_tables
except ModuleNotFoundError:
    from scripts.source_metric_binding_v1 import fold, metric_identity, _canonical_tables


RULE_VERSION = "source_metric_spans_v1"
CLASSIFICATION = "V1_1_SOURCE_ONLY_METRIC_SPANS_NOT_FROZEN_V1"
_AND = re.compile(r"\bva\b")
_MODIFIER = r"(?:ngan han|dai han)"
_MARKER = "sourcemetriccompoundlink"


def _normalised_question(question):
    """Accent fold with offsets into the unchanged original question."""
    characters, offsets = [], []
    for index, character in enumerate(question):
        plain = unicodedata.normalize("NFD", character.lower().replace("đ", "d"))
        for part in plain:
            if unicodedata.category(part) == "Mn":
                continue
            if part.isspace():
                if characters and characters[-1] != " ":
                    characters.append(" ")
                    offsets.append(index)
            else:
                characters.append(part)
                offsets.append(index)
    if characters and characters[-1] == " ":
        characters.pop()
        offsets.pop()
    return "".join(characters), offsets


def _canonical_metrics(catalog):
    """Keep row identity witnesses; never copy the numeric fact payload."""
    result = {}
    for fact in catalog.get("facts", {}).values():
        if not fact.get("valid"):
            continue
        label, identity = fact.get("metric_label"), fact.get("metric_identity")
        if (not isinstance(label, str) or not isinstance(identity, str)
                or not identity or identity in {"ngan han", "dai han"} or metric_identity(label) != identity):
            continue
        witnesses = []
        for source in fact.get("source_witnesses", []):
            quote, source_id = source.get("exact_quote"), source.get("source_unit_id")
            if (source.get("kind") != "EXACT_ROW_DESCRIPTION" or not isinstance(source_id, str)
                    or not source_id or not isinstance(quote, str) or not quote
                    or metric_identity(quote) != identity):
                continue
            witnesses.append({"kind": "EXACT_ROW_DESCRIPTION", "source_unit_id": source_id,
                              "exact_quote": quote, "table_id": fact.get("table_id"),
                              "page": source.get("page", fact.get("page"))})
        if not witnesses:
            continue
        entry = result.setdefault(identity, {"metric_identity": identity,
            "canonical_metric_label": label, "source_witnesses": []})
        for witness in witnesses:
            if witness not in entry["source_witnesses"]:
                entry["source_witnesses"].append(witness)
    return result


def _qualified_outline_metrics(metrics, catalog, tables, source_registry):
    """A numbered child can inherit an explicit short/long-term section qualifier.

    This is a new, bounded source-structure rule, not an exact row-label alias.
    It never assigns a label to a blank row or infers a total from numbers.
    """
    table_index, _ = _canonical_tables(tables)
    registry = {row["source_unit_id"]: row for row in source_registry}
    for fact in catalog.get("facts", {}).values():
        if not fact.get("valid") or fact.get("table_id") not in table_index:
            continue
        label = fact.get("metric_label", "")
        identity = fact.get("metric_identity", "")
        if not re.match(r"^\d+[.)]", fold(label)) or re.search(_MODIFIER, identity):
            continue
        row_witnesses = [w for w in fact.get("source_witnesses", []) if w.get("kind") == "EXACT_ROW_DESCRIPTION"]
        if len(row_witnesses) != 1 or identity not in metrics:
            continue
        child_source = registry.get(row_witnesses[0].get("source_unit_id"), {})
        location = child_source.get("table", {})
        if location.get("table_id") != fact["table_id"] or location.get("row") != fact["row"]:
            continue
        boundaries = [cell for cell in table_index[fact["table_id"]].get("cells", [])
            if cell.get("row", -1) < fact["row"] and cell.get("col") == location.get("col")
            and re.match(r"^(?:[ivxlcdm]+|[a-z])[.)]", fold(cell.get("markdown")))]
        if not boundaries:
            continue
        parent = max(boundaries, key=lambda cell: cell["row"])
        parent_text = fold(parent.get("markdown"))
        if not re.match(r"^[ivxlcdm]+[.)]", parent_text):
            continue
        modifiers = set(re.findall(_MODIFIER, parent_text))
        if len(modifiers) != 1:
            continue
        parent_id = parent.get("id", parent.get("cell_id"))
        source = registry.get(parent_id, {})
        source_location = source.get("table", {})
        if (source.get("source_type") != "table_cell" or source.get("page") != child_source.get("page")
                or source.get("text") != parent.get("markdown")
                or source.get("source_document_id") != child_source.get("source_document_id")
                or any(source_location.get(key) != value for key, value in
                       (("table_id", fact["table_id"]), ("row", parent["row"]), ("col", parent["col"])))):
            continue
        modifier = next(iter(modifiers))
        qualified = identity + " " + modifier
        if qualified in metrics:
            continue
        parent_witness = {"kind": "NUMBERED_PARENT_QUALIFIER", "source_unit_id": parent_id,
            "exact_quote": source["text"], "table_id": fact["table_id"], "page": source.get("page"),
            "derivation_rule": "ARABIC_CHILD_UNDER_NEAREST_ROMAN_SECTION_SAME_DESCRIPTION_COLUMN"}
        metrics[qualified] = {"metric_identity": qualified,
            "canonical_metric_label": label + " " + modifier,
            "source_witnesses": deepcopy(metrics[identity]["source_witnesses"]) + [parent_witness],
            "classification": "SOURCE_OUTLINE_QUALIFIED_PHRASE_NOT_EXACT_ROW_LABEL"}
    return metrics


def _exact_matches(text, metrics):
    found = []
    for identity in metrics:
        for match in re.finditer(r"(?<!\w)" + re.escape(identity) + r"(?!\w)", text):
            found.append({"start": match.start(), "end": match.end(),
                          "metric_identity": identity, "match_kind": (
                              "SOURCE_OUTLINE_QUALIFIED_PHRASE" if metrics[identity].get("classification")
                              == "SOURCE_OUTLINE_QUALIFIED_PHRASE_NOT_EXACT_ROW_LABEL" else "EXACT_SOURCE_PHRASE")})
    maximal = [item for item in found if not any(
        other["start"] <= item["start"] and other["end"] >= item["end"]
        and (other["start"], other["end"]) != (item["start"], item["end"])
        for other in found)]
    return sorted(maximal, key=lambda item: (item["start"], item["end"], item["metric_identity"]))


def _ellipsis_matches(text, exact, metrics):
    """Complete only adjacent explicit short/long-term modifiers of an exact base."""
    completions = []
    for previous in exact:
        tail = re.search(r" (?P<modifier>" + _MODIFIER + r")$", previous["metric_identity"])
        if tail is None:
            continue
        base = previous["metric_identity"][:tail.start()]
        suffix = re.match(r"(?:\s+va\s+|\s*,\s*(?:va\s+)?)(?P<modifier>" + _MODIFIER + r")(?!\w)",
                          text[previous["end"]:])
        if suffix is None:
            continue
        modifier = suffix.group("modifier")
        completed = base + " " + modifier
        if modifier == tail.group("modifier") or completed not in metrics:
            continue
        start = previous["end"] + suffix.start("modifier")
        end = previous["end"] + suffix.end("modifier")
        if any(item["start"] < end and item["end"] > start for item in exact):
            continue
        completions.append({"start": start, "end": end, "metric_identity": completed,
            "match_kind": "SOURCE_WITNESSED_MODIFIER_ELLIPSIS", "explicit_modifier": modifier,
            "canonical_phrase_base": base, "base_question_span": [previous["start"], previous["end"]]})
    groups = {}
    for item in completions:
        groups.setdefault((item["start"], item["end"]), []).append(item)
    return [items[0] for items in groups.values()
            if len({item["metric_identity"] for item in items}) == 1]


def _identities_in_focus(focus, metrics):
    return {item["metric_identity"] for item in _exact_matches(fold(focus), metrics)}


def resolve_metric_spans(question, *, catalog, operation, operand_spec, build_operand_spec=None,
                         tables=None, source_registry=None):
    """Return a metadata-only proposal with the frozen operation and role shape.

    ``build_operand_spec`` accepts keyword arguments ``question``, ``operation``
    and ``target_cardinality``.  It must be the caller's exact frozen builder (or
    a closure forwarding to it).  Only its returned role focuses are consumed;
    all other original operand-spec fields are retained.  No selector is called.
    """
    original = deepcopy(operand_spec)
    proposed = deepcopy(operand_spec)
    output = {"rule_version": RULE_VERSION, "classification": CLASSIFICATION,
        "status": "UNRESOLVED", "operation": operation,
        "original_operand_spec": original, "proposed_operand_spec": proposed,
        "metric_spans": [], "reason": None, "witnesses": [],
        "masked_internal_conjunctions": [], "normalized_external_connectors": [],
        "contradiction_scope": None}

    def finish(status, reason):
        output.update(status=status, reason=reason)
        if status == "CONTRADICTED":
            output["contradiction_scope"] = "EXPLICIT_OPERAND_SPEC_CONTRACT_DISAGREEMENT_NOT_MISSING_SOURCE"
        if status != "VERIFIED":
            output["proposed_operand_spec"] = deepcopy(original)
        return output

    if not isinstance(question, str) or not isinstance(catalog, dict):
        return finish("UNRESOLVED", "QUESTION_AND_SOURCE_CATALOG_REQUIRED")
    if not isinstance(operand_spec, dict) or not isinstance(operand_spec.get("roles"), list):
        return finish("UNRESOLVED", "EXACT_FROZEN_OPERAND_SPEC_REQUIRED")
    roles = operand_spec["roles"]
    if not roles or any(not isinstance(role, dict) or not isinstance(role.get("role"), str)
                        or not role["role"] for role in roles):
        return finish("UNRESOLVED", "EXACT_FROZEN_ROLE_NAMES_REQUIRED")
    if "operation" in operand_spec and operand_spec["operation"] != operation:
        return finish("CONTRADICTED", "FROZEN_OPERATION_DISAGREEMENT")
    if _MARKER in fold(question):
        return finish("UNRESOLVED", "PROTECTION_MARKER_OCCURS_IN_ORIGINAL_QUESTION")

    metrics = _canonical_metrics(catalog)
    if tables is not None and source_registry is not None:
        metrics = _qualified_outline_metrics(metrics, catalog, tables, source_registry)
    text, offsets = _normalised_question(question)
    exact = _exact_matches(text, metrics)
    spans = exact + _ellipsis_matches(text, exact, metrics)
    spans.sort(key=lambda item: (item["start"], item["end"]))
    if any(left["end"] > right["start"] for left, right in zip(spans, spans[1:])):
        return finish("UNRESOLVED", "OVERLAPPING_CANONICAL_METRIC_PHRASES")
    for item in spans:
        entry = metrics[item["metric_identity"]]
        start, end = offsets[item["start"]], offsets[item["end"] - 1] + 1
        record = {**deepcopy(item), "question_folded_span": [item["start"], item["end"]],
                  "start": start, "end": end, "question_quote": question[start:end],
                  "canonical_metric_label": entry["canonical_metric_label"],
                  "source_phrase_classification": entry.get("classification", "EXACT_CANONICAL_ROW_PHRASE"),
                  "source_witnesses": deepcopy(entry["source_witnesses"])}
        output["metric_spans"].append(record)
        for witness in entry["source_witnesses"]:
            if witness not in output["witnesses"]:
                output["witnesses"].append(deepcopy(witness))
    if not spans:
        return finish("UNRESOLVED", "NO_EXACT_CANONICAL_METRIC_PHRASE")

    # A known base does not license an unavailable qualified metric.
    for item in spans:
        suffix = re.match(r"\s+(?:ngan han|dai han|khac)(?!\w)", text[item["end"]:])
        if suffix:
            return finish("UNRESOLVED", "EXPLICIT_METRIC_QUALIFIER_NOT_SOURCE_WITNESSED")
    # Every explicit short/long modifier must belong to a witnessed phrase or
    # to the bounded adjacent completion above.
    for modifier in re.finditer(r"(?<!\w)" + _MODIFIER + r"(?!\w)", text):
        if not any(item["start"] <= modifier.start() and item["end"] >= modifier.end()
                   for item in spans):
            return finish("UNRESOLVED", "ELLIPTICAL_MODIFIER_HAS_NO_UNIQUE_CANONICAL_BASE")

    protected = []
    for conjunction in _AND.finditer(text):
        if any(item["match_kind"] in {"EXACT_SOURCE_PHRASE", "SOURCE_OUTLINE_QUALIFIED_PHRASE"}
               and item["start"] <= conjunction.start() and item["end"] >= conjunction.end()
               for item in spans):
            start, end = offsets[conjunction.start()], offsets[conjunction.end() - 1] + 1
            protected.append((start, end))
            output["masked_internal_conjunctions"].append({"start": start, "end": end,
                                                          "question_quote": question[start:end]})

    connector_edits = []
    if operation in {"sum", "average"} and len(spans) == len(roles) and len(spans) > 1:
        for first, second in zip(output["metric_spans"], output["metric_spans"][1:]):
            start, end = first["end"], second["start"]
            if fold(question[start:end]) == "voi":
                connector_edits.append((start, end))
                output["normalized_external_connectors"].append({"start": start, "end": end,
                    "question_quote": question[start:end], "proposed_connector": " va ",
                    "rule": "SUM_ONLY_BETWEEN_TWO_COMPLETE_SOURCE_METRIC_SPANS"})
    focus_roles = deepcopy(roles)
    if (protected or connector_edits) and build_operand_spec is not None:
        masked = question
        edits = [(start, end, _MARKER) for start, end in protected]
        edits += [(start, end, " va ") for start, end in connector_edits]
        for start, end, replacement in sorted(edits, reverse=True):
            masked = masked[:start] + replacement + masked[end:]
        output["masked_question"] = masked
        try:
            rebuilt = build_operand_spec(question=masked, operation=operation,
                                         target_cardinality=len(roles))
        except Exception as error:
            output["callback_error_type"] = type(error).__name__
            return finish("UNRESOLVED", "EXACT_FROZEN_FOCUS_RECOMPUTATION_FAILED")
        rebuilt_roles = rebuilt.get("roles") if isinstance(rebuilt, dict) else None
        if (not isinstance(rebuilt_roles, list) or len(rebuilt_roles) != len(roles)
                or any(not isinstance(role, dict) for role in rebuilt_roles)
                or [role.get("role") for role in rebuilt_roles] != [role["role"] for role in roles]
                or rebuilt.get("relation") != operand_spec.get("relation")
                or ("operation" in rebuilt and rebuilt["operation"] != operation)):
            return finish("CONTRADICTED", "MASKED_FROZEN_SPEC_CHANGES_OPERATION_OR_ROLE_SHAPE")
        for focus_role, rebuilt_role in zip(focus_roles, rebuilt_roles):
            focus = rebuilt_role.get("focus")
            if not isinstance(focus, str):
                return finish("UNRESOLVED", "EXACT_FROZEN_ROLE_FOCUS_REQUIRED")
            focus_role["focus"] = focus.replace(_MARKER, "va")

    query_identities = {item["metric_identity"] for item in spans}
    same_metric_periods = operand_spec.get("relation") == "same_metric_different_period"
    if same_metric_periods and len(query_identities) != 1:
        return finish("UNRESOLVED", "SOURCE_PHRASES_DO_NOT_ESTABLISH_ONE_TARGET_METRIC")
    if not same_metric_periods and len(roles) > 1 and len(query_identities) < len(roles):
        return finish("UNRESOLVED", "SOURCE_METRIC_COVERAGE_INSUFFICIENT_FOR_FROZEN_ROLES")

    bound = []
    for role in focus_roles:
        focus = role.get("focus", "")
        identities = _identities_in_focus(focus, metrics) & query_identities
        if not identities and same_metric_periods:
            identities = query_identities
        if not identities and len(roles) == 1 and len(query_identities) == 1:
            identities = query_identities
        if not identities:
            elliptical = {item["metric_identity"] for item in spans
                if item["match_kind"] == "SOURCE_WITNESSED_MODIFIER_ELLIPSIS"
                and re.search(r"(?<!\w)" + re.escape(item["explicit_modifier"]) + r"(?!\w)", fold(focus))}
            identities = elliptical
        if len(identities) != 1:
            return finish("UNRESOLVED", "ROLE_METRIC_NOT_UNIQUELY_SOURCE_WITNESSED")
        bound.append(next(iter(identities)))
    if not same_metric_periods and len(bound) > 1 and len(set(bound)) != len(bound):
        return finish("UNRESOLVED", "DISTINCT_FROZEN_ROLES_NOT_UNIQUELY_RESOLVED")
    if set(bound) != query_identities:
        return finish("UNRESOLVED", "CANONICAL_METRIC_PHRASE_NOT_COVERED_BY_FROZEN_ROLES")

    for role, focus_role, identity in zip(proposed["roles"], focus_roles, bound):
        focus = focus_role.get("focus", "")
        if identity not in _identities_in_focus(focus, metrics):
            focus = metrics[identity]["canonical_metric_label"] + " " + focus
        role["focus"] = focus.strip()
        role["source_metric_identity"] = identity
        role["source_metric_witnesses"] = deepcopy(metrics[identity]["source_witnesses"])
    return finish("VERIFIED", "CANONICAL_SOURCE_METRIC_SPANS_PRESERVE_FROZEN_ROLES")
