"""Post-lock DEV answer evaluation, not an inference or semantic judge."""

import ast
from collections import Counter
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
import re
import unicodedata

from .models import fold
from .query import unit_key


PROTOCOL_ID = "FINAGENT_V11_DEV_NUMERIC_ANSWER_V2"
_NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)"


def decimal_scalar(value, *, terminal_percent=False):
    """Only a whole finite scalar; never mine a number from prose."""
    if isinstance(value, bool) or value is None:
        return None
    text = str(value).strip()
    suffix = "%?" if terminal_percent else ""
    if len(text) > 1000 or not re.fullmatch(_NUMBER + suffix, text):
        return None
    try:
        answer = Decimal(text.removesuffix("%"))
    except InvalidOperation:
        return None
    return answer if answer.is_finite() else None


def native_unit_key(value):
    key = unit_key(value or "")
    return {"times": "lan", "%": "phan tram"}.get(key, key)


def _quote_key(value):
    text = unicodedata.normalize("NFKC", str(value))
    for old, new in (("–", "-"), ("—", "-"), ("“", '"'), ("”", '"')):
        text = text.replace(old, new)
    return fold(text)


def _literal_key(value):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(value))).strip()


def _source_id(record):
    return record.get("source_unit_id") or record.get("cell_id") or record.get("block_id")


def _metadata_matches(record, source):
    if not source:
        return False
    table = source.get("table") or {}
    for field in ("source_document_id", "page", "block_id", "cell_id", "table_id", "row", "col"):
        if record.get(field) is None:
            continue
        canonical = source.get(field, table.get(field))
        if field == "cell_id" and canonical is None and source.get("source_type") == "table_cell":
            canonical = _source_id(source)
        if record[field] != canonical:
            return False
    return True


def canonical_ids(target, registry):
    by_id = {r["source_unit_id"]: r for r in registry}
    if len(by_id) != len(registry):
        raise ValueError("duplicate canonical source IDs")
    answer = []
    for item in target.get("evidence", []):
        identifier = _source_id(item)
        if not identifier:
            quote = _quote_key(item.get("quote", ""))
            matches = [r["source_unit_id"] for r in registry if r.get("source_type") == "text"
                       and r.get("page") == item.get("page") and quote
                       and quote in _quote_key(r.get("text", ""))]
            if len(matches) != 1:
                raise ValueError("Gold quote ambiguous/unresolved")
            identifier = matches[0]
        if identifier not in by_id:
            raise ValueError("Gold source ID absent from registry")
        if item.get("page") is not None and by_id[identifier].get("page") != item["page"]:
            raise ValueError("Gold source page mismatch")
        if item.get("source_document_id") and by_id[identifier].get("source_document_id") != item["source_document_id"]:
            raise ValueError("Gold source document mismatch")
        answer.append(identifier)
    if not answer:
        raise ValueError("Gold has no canonical evidence")
    return list(dict.fromkeys(answer))


def _cell_decimal(text):
    # This grammar is only for a whole canonical cell, not an answer paragraph.
    value = str(text).strip()
    negative = value.startswith("(") and value.endswith(")")
    if negative:
        value = value[1:-1].strip()
    if re.fullmatch(r"[+-]?[0-9]{1,3}(?:\.[0-9]{3})+(?:,[0-9]+)?%?", value):
        value = value.replace(".", "")
    if re.fullmatch(r"[+-]?[0-9]+,[0-9]+%?", value):
        value = value.replace(",", ".")
    result = decimal_scalar(value, terminal_percent=True)
    return -result if negative and result is not None else result


def _period(record):
    if record.get("period"):
        return record["period"]
    start, end = record.get("period_start"), record.get("period_end")
    return f"{start}/{end}" if start and end else end


def _component_checks(expected, actual):
    value = decimal_scalar(actual.get("value"))
    target = decimal_scalar(expected.get("value"))
    expected_period = expected.get("period")
    unit = expected.get("native_unit")
    return {"value_match": value is not None and target is not None and value == target,
            "unit_match": native_unit_key(actual.get("unit")) == native_unit_key(unit) if unit else bool(actual.get("unit")),
            "unit_verification": "EXPLICIT_GOLD_NATIVE_UNIT" if unit else "CANONICAL_SOURCE_ID_ONLY_LEGACY_GOLD_MISSING_UNIT",
            "period_match": _period(actual) == expected_period if expected_period else True,
            "period_verification": "EXPLICIT_GOLD_PERIOD" if expected_period else "CANONICAL_SOURCE_ID_ONLY",
            "source_match": _source_id(actual) == _source_id(expected)}


def _predicted_components(prediction):
    """Values come only from the prediction; citations supply provenance metadata."""
    citations = prediction.get("citations") or []
    if not isinstance(citations, list) or any(not isinstance(c, dict) for c in citations):
        return [], False
    by_fact = {c.get("fact_id"): c for c in citations if c.get("fact_id")}
    components = []
    bindings = prediction.get("bindings") or {}
    if not isinstance(bindings, dict):
        return [], False
    consistent = True
    for role, binding in bindings.items():
        if not isinstance(binding, dict):
            return [], False
        citation = by_fact.get(binding.get("fact_id"), {})
        item = {**citation, **binding, "role": role}
        item["value"] = binding.get("value")
        for name in ("source_unit_id", "source_document_id", "unit", "period_start", "period_end"):
            if name in citation and name in binding and citation[name] != binding[name]:
                consistent = False
        if not _source_id(item):
            consistent = False
            continue
        # A baseline citation may hold duration start absent from its binding.
        components.append(item)
    supplied = prediction.get("answer_components")
    if supplied is not None:
        if not isinstance(supplied, list):
            return [], False
        if not components:
            components = [dict(item) for item in supplied if isinstance(item, dict)]
        if len(components) != len(supplied):
            return components, False
        indexed = {item.get("role"): item for item in supplied if isinstance(item, dict)}
        if len(indexed) != len(supplied) or None in indexed:
            return components, False
        for component in components:
            other = indexed.get(component["role"], {})
            if (decimal_scalar(component.get("value")) != decimal_scalar(other.get("value"))
                    or _source_id(component) != _source_id(other)
                    or native_unit_key(component.get("unit")) != native_unit_key(other.get("unit"))
                    or _period(component) != _period(other)):
                return components, False
    return components, consistent


def _canonical_binding_checks(components, citations, registry):
    by_id = {row["source_unit_id"]: row for row in registry}
    metadata_match = True
    for citation in citations:
        source = by_id.get(_source_id(citation))
        if source is None:
            metadata_match = False
            continue
        metadata_match &= _metadata_matches(citation, source)
        if citation.get("raw_quote") is not None and _literal_key(citation["raw_quote"]) != _literal_key(source.get("text", "")):
            metadata_match = False
    rows = []
    for item in components:
        source = by_id.get(_source_id(item), {})
        number = decimal_scalar(item.get("value"))
        raw = _cell_decimal(source.get("text", ""))
        source_match = _metadata_matches(item, source)
        rows.append({"source_unit_id": _source_id(item), "canonical_value_match": number is not None and raw is not None and number == raw,
                     "canonical_metadata_match": source_match})
    return bool(rows) and all(row["canonical_value_match"] for row in rows), metadata_match and all(
        row["canonical_metadata_match"] for row in rows), rows


def _render_integrity(prediction, components):
    text = prediction.get("answer_text")
    if not isinstance(text, str):
        return False
    calculation = prediction.get("calculation") or {}
    if calculation:
        value = calculation.get("result")
        return decimal_scalar(value) is not None and text == f"{value} {calculation.get('unit')}"
    expected = "; ".join(f"{c.get('metric')}: {c.get('value')} {c.get('unit')} ({c.get('period_end')})"
                         for c in components)
    relation = prediction.get("comparison")
    if relation:
        by_role = {c["role"]: c for c in components}
        left, right = by_role.get(relation.get("left_role")), by_role.get(relation.get("right_role"))
        if not left or not right:
            return False
        a, b = decimal_scalar(left.get("value")), decimal_scalar(right.get("value"))
        if a is None or b is None:
            return False
        actual_relation = "greater_than" if a > b else "less_than" if a < b else "equal"
        larger_id = _source_id(left) if a > b else _source_id(right) if a < b else None
        if (relation.get("relation") != actual_relation or relation.get("larger_source_unit_id") != larger_id
                or ("equal" in relation and relation["equal"] is not (a == b))):
            return False
        phrase = {"greater_than": "cao hơn", "less_than": "thấp hơn", "equal": "bằng"}[actual_relation]
        expected += f"; So sánh: {left.get('metric')} ({left.get('period_end')}) {phrase} {right.get('metric')} ({right.get('period_end')})."
    return bool(components) and text == expected


def _expected_components(target, expected_ids):
    components = target.get("answer_components") or []
    numeric = [dict(c) for c in components if c.get("kind") == "numeric"]
    if numeric:
        if any(decimal_scalar(c.get("value")) is None or _source_id(c) not in expected_ids for c in numeric):
            raise ValueError("invalid Gold numeric component")
        return numeric
    scalar = decimal_scalar(target.get("gold_answer"), terminal_percent=True)
    if scalar is not None and len(expected_ids) == 1 and target.get("category") != "narrative":
        return [{"source_unit_id": expected_ids[0], "value": str(scalar),
                 "native_unit": target.get("unit"), "period": target.get("period")}]
    return []


def _match_components(expected, actual):
    by_id = {_source_id(c): c for c in actual}
    rows = [_component_checks(c, by_id.get(_source_id(c), {})) for c in expected]
    return bool(expected) and len(expected) == len(actual) and len(by_id) == len(actual) and all(all(
        row[name] for name in ("value_match", "unit_match", "period_match", "source_match")) for row in rows), rows


def _formula_roles(calculation):
    formula, operation = calculation.get("formula"), calculation.get("operation")
    inputs = calculation.get("inputs")
    if not isinstance(formula, str) or len(formula) > 500 or not isinstance(inputs, dict):
        return None
    try:
        tree = ast.parse(formula, mode="eval").body
    except SyntaxError:
        return None
    def name(node):
        return node.id if isinstance(node, ast.Name) and node.id in inputs else None
    def pair(node, op):
        return [name(node.left), name(node.right)] if isinstance(node, ast.BinOp) and isinstance(node.op, op) else None
    if operation in {"sum", "average"}:
        def terms(node):
            if name(node):
                return [name(node)]
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
                a, b = terms(node.left), terms(node.right)
                return a + b if a and b else None
            return None
        if operation == "average":
            if not (isinstance(tree, ast.BinOp) and isinstance(tree.op, ast.Div)
                    and isinstance(tree.right, ast.Constant) and type(tree.right.value) is int):
                return None
            roles = terms(tree.left)
            if not roles or tree.right.value != len(roles):
                return None
        else:
            roles = terms(tree)
    elif operation == "difference":
        roles = pair(tree, ast.Sub)
    elif operation == "ratio":
        roles = pair(tree, ast.Div)
    elif operation in {"growth_rate", "ratio_percentage", "share_percentage", "margin"}:
        if not (isinstance(tree, ast.BinOp) and isinstance(tree.op, ast.Mult)
                and isinstance(tree.right, ast.Constant) and type(tree.right.value) is int and tree.right.value == 100
                and isinstance(tree.left, ast.BinOp) and isinstance(tree.left.op, ast.Div)):
            return None
        quotient = tree.left
        if operation == "growth_rate":
            roles = pair(quotient.left, ast.Sub)
            if not roles or roles[1] != name(quotient.right):
                return None
        else:
            roles = pair(quotient, ast.Div)
    else:
        return None
    return roles if roles and all(roles) and len(set(roles)) == len(roles) and set(roles) == set(inputs) else None


def _operand_roles(operation, bindings):
    pairs = {"growth_rate": ("current", "previous"), "ratio": ("numerator", "denominator"),
             "ratio_percentage": ("numerator", "denominator"), "share_percentage": ("part", "total"),
             "margin": ("profit", "revenue")}
    if operation == "difference":
        return ("current", "previous") if {"current", "previous"} == set(bindings) else ("a", "b")
    if operation in {"sum", "average"}:
        return tuple(f"term_{i}" for i in range(1, len(bindings) + 1))
    return pairs.get(operation, ())


def _rounded_equal(value, expected, places):
    if value is None or expected is None:
        return False
    try:
        with localcontext() as ctx:
            ctx.prec = max(100, len(value.as_tuple().digits) + places + 10,
                           len(expected.as_tuple().digits) + places + 10)
            quantum = Decimal(1).scaleb(-places)
            return value.quantize(quantum, rounding=ROUND_HALF_UP) == expected.quantize(quantum, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return False


def _prediction_arithmetic(calculation, actual):
    operation = calculation.get("operation")
    by_role = {item.get("role"): item for item in actual}
    roles = _operand_roles(operation, by_role)
    if not roles or set(roles) != set(by_role):
        return None
    values = [decimal_scalar(by_role[role].get("value")) for role in roles]
    if any(value is None for value in values):
        return None
    try:
        with localcontext() as ctx:
            ctx.prec = max(100, sum(len(value.as_tuple().digits) for value in values) + 60)
            if operation == "sum":
                return sum(values, Decimal(0))
            if operation == "average":
                return sum(values, Decimal(0)) / len(values)
            a, b = values
            if operation == "difference":
                return a - b
            if not b:
                return None
            if operation == "growth_rate":
                return (a - b) / b * 100
            return a / b if operation == "ratio" else a / b * 100
    except (ArithmeticError, ValueError):
        return None


def _gold_operands(calculation, target, registry):
    roles = _formula_roles(calculation)
    if roles is None:
        return None, "FORMULA_OUTSIDE_ALLOWLIST"
    by_id = {row["source_unit_id"]: row for row in registry}
    evidence = target.get("evidence") or []
    evidence_ids = {_source_id(item) for item in evidence}
    numeric_components = [item for item in target.get("answer_components") or [] if item.get("kind") == "numeric"]
    inputs = []
    for role in roles:
        value = decimal_scalar(calculation["inputs"][role])
        if value is None:
            raise ValueError("Gold calculation has nonnumeric input")
        supplied = (calculation.get("input_evidence") or {}).get(role)
        if supplied:
            component = dict(supplied)
            if decimal_scalar(component.get("value")) != value:
                raise ValueError("Gold calculation input/evidence value mismatch")
        else:
            matching = [item for item in numeric_components if decimal_scalar(item.get("value")) == value
                        and _source_id(item) in evidence_ids]
            if len(matching) == 1:
                component = dict(matching[0])
            else:
                matching = [item for item in evidence if _source_id(item) in by_id
                            and _cell_decimal(by_id[_source_id(item)].get("text", "")) == value]
                if len(matching) != 1:
                    return None, "AMBIGUOUS_OR_UNRESOLVED_GOLD_OPERAND"
                item = matching[0]
                component = {"source_unit_id": _source_id(item), "value": str(value),
                             "native_unit": item.get("native_unit") or (target.get("unit") if calculation.get("operation") in {"sum", "difference", "average"} else None),
                             "period": item.get("period")}
        if _source_id(component) not in by_id or _source_id(component) not in evidence_ids:
            raise ValueError("Gold calculation operand source absent from canonical evidence")
        inputs.append(component)
    if len({_source_id(item) for item in inputs}) != len(inputs):
        return None, "REPEATED_GOLD_OPERAND_SOURCE"
    return inputs, None


def _calculation_checks(prediction, target, actual, registry):
    calculation = target.get("calculation") or {}
    if not calculation:
        return None
    expected = decimal_scalar(calculation.get("result", target.get("gold_answer")), terminal_percent=True)
    precision_anchor = decimal_scalar(target.get("gold_answer"), terminal_percent=True)
    precision_anchor = precision_anchor if precision_anchor is not None else expected
    places = calculation.get("round_decimal_places", max(0, -precision_anchor.as_tuple().exponent) if precision_anchor is not None else 0)
    if type(places) is not int or not 0 <= places <= 50 or calculation.get("rounding", "ROUND_HALF_UP") != "ROUND_HALF_UP":
        raise ValueError("unsupported Gold rounding policy")
    observed = prediction.get("calculation") or {}
    value = decimal_scalar(observed.get("result"))
    numeric_match = _rounded_equal(value, expected, places)
    unit = calculation.get("result_unit", target.get("unit"))
    operation = calculation.get("operation")
    result = {"result_numeric_match": bool(numeric_match), "result_unit_match": bool(unit) and native_unit_key(observed.get("unit")) == native_unit_key(unit),
              "operation_match": observed.get("operation") == operation,
              "decimal_places": places, "rounding": "ROUND_HALF_UP", "expected_result": str(expected) if expected is not None else None,
              "result_origin": "calculation.result" if "result" in calculation else "gold_answer",
              "operand_value_match": False, "operand_source_match": False,
              "operand_unit_match": False, "operand_period_match": False,
              "operand_contract_supported": False,
              "prediction_calculation_consistent": _rounded_equal(value, _prediction_arithmetic(observed, actual), places)}
    if expected is None:
        result["unsupported_contract_reason"] = "GOLD_RESULT_NOT_PLAIN_NUMERIC_SCALAR"
        return result
    expected_inputs, unsupported_reason = _gold_operands(calculation, target, registry)
    result["unsupported_contract_reason"] = unsupported_reason
    if expected_inputs is None:
        return result
    result["operand_contract_supported"] = True
    by_role = {item.get("role"): item for item in actual}
    actual_roles = _operand_roles(operation, by_role)
    if len(expected_inputs) != len(actual_roles):
        return result
    ordered_actual = [by_role.get(role, {}) for role in actual_roles]
    if operation in {"sum", "average"}:
        ordered_actual = [{_source_id(a): a for a in actual}.get(_source_id(e), {}) for e in expected_inputs]
    checks = [_component_checks(e, a) for e, a in zip(expected_inputs, ordered_actual)]
    for name in ("value", "unit", "period", "source"):
        result[f"operand_{name}_match"] = len(actual) == len(expected_inputs) and all(c[f"{name}_match"] for c in checks)
    if any(not item.get("native_unit") for item in expected_inputs):
        result["operand_unit_match"] &= len({native_unit_key(item.get("unit")) for item in actual}) == 1
        result["legacy_operand_unit_policy"] = "CANONICAL_CELL_AND_PREDICTION_UNIT_AGREEMENT_NOT_EXPLICIT_GOLD_UNIT_CHECK"
    result["operand_checks"] = checks
    return result


def _comparison_match(prediction, target, expected):
    contract = target.get("comparison")
    if not contract:
        return True
    index = contract.get("larger_component")
    if type(index) is not int or not 0 <= index < len(expected):
        raise ValueError("unsupported Gold comparison relation")
    observed = prediction.get("comparison") or {}
    return observed.get("larger_source_unit_id") == _source_id(expected[index])


def _scalar_result_checks(prediction, target, actual, expected_ids, registry):
    expected = decimal_scalar(target.get("gold_answer"), terminal_percent=True)
    by_id = {row["source_unit_id"]: row for row in registry}
    expected_components = [{"source_unit_id": identifier,
                            "value": str(_cell_decimal(by_id[identifier].get("text", ""))),
                            "native_unit": target.get("unit"), "period": None}
                           for identifier in expected_ids]
    contract_supported = expected is not None and bool(target.get("unit")) and all(
        decimal_scalar(item["value"]) is not None for item in expected_components)
    observed = prediction.get("calculation") or {}
    value = decimal_scalar(observed.get("result"))
    operands_match, operand_checks = _match_components(expected_components, actual)
    return {"contract_supported": contract_supported,
            "result_numeric_match": value is not None and value == expected,
            "result_unit_match": bool(target.get("unit")) and native_unit_key(observed.get("unit")) == native_unit_key(target.get("unit")),
            "operand_match": operands_match, "operand_checks": operand_checks,
            "prediction_calculation_consistent": observed.get("operation") in {"sum", "difference"}
                and value is not None and value == _prediction_arithmetic(observed, actual),
            "operation_verification": "NO_GOLD_OPERATION_ANNOTATION_CANONICAL_OPERANDS_AND_RESULT_ONLY"}


def _literal_checks(prediction, target, expected_ids, registry):
    literal = target.get("gold_answer")
    by_id = {row["source_unit_id"]: row for row in registry}
    expected = _literal_key(literal) if isinstance(literal, str) else ""
    extractive = bool(expected) and any(expected in _literal_key(by_id[identifier].get("text", ""))
                                        for identifier in expected_ids)
    text_components = [item for item in target.get("answer_components") or [] if item.get("kind") != "numeric"]
    for item in text_components:
        source = by_id.get(_source_id(item), {})
        component_literal = item.get("answer_literal") or item.get("value")
        extractive &= bool(component_literal) and _literal_key(component_literal) in _literal_key(source.get("text", ""))
    answer = prediction.get("answer_text")
    return {"extractive_contract_supported": bool(extractive),
            "exact_literal_match": isinstance(answer, str) and bool(expected) and _literal_key(answer) == expected,
            "normalization": "NFKC_AND_WHITESPACE_ONLY_NO_ACCENT_OR_CASE_FOLDING"}


def evaluate_answers(predictions, gold_rows, registry, protocol=None):
    """Call only after every prediction variant has been hash-verified and locked."""
    if protocol is not None and protocol.get("protocol_id") != PROTOCOL_ID:
        raise ValueError("unsupported answer evaluation protocol")
    if protocol is not None and protocol.get("qa_count_per_dataset") is not None and len(gold_rows) != protocol["qa_count_per_dataset"]:
        raise ValueError("protocol QA count mismatch")
    ids = [row.get("qa_id") for row in predictions]
    gold_ids = [row.get("id", row.get("qa_id")) for row in gold_rows]
    if (not ids or ids != gold_ids or len(set(ids)) != len(ids)
            or any(not isinstance(value, str) or not value for value in ids)):
        raise ValueError("prediction/Gold count, identity or order mismatch")
    counts = Counter({name: 0 for name in ("qa_count", "answered", "supported_numeric_qa", "answered_supported_numeric_qa",
                      "canonical_evidence_complete_answered", "numeric_components_verified", "numeric_answers_correct",
                      "semantic_pending_answered", "source_backed_exact_literal_answers", "calculation_qa", "strict_calculation_match",
                      "deterministic_evaluable_qa", "deterministic_numeric_evaluable_qa", "unsupported_evaluator_contract_qa")})
    rows, task_statuses = [], Counter()
    for prediction, target in zip(predictions, gold_rows):
        counts["qa_count"] += 1
        status = prediction.get("status", "ERROR")
        counts[status] += 1
        task_statuses[status] += 1
        answered = prediction.get("status") == "VERIFIED_DRAFT"
        counts["answered"] += int(answered)
        expected_ids = canonical_ids(target, registry)
        selected = {_source_id(c) for c in prediction.get("citations", [])}
        complete = answered and set(expected_ids).issubset(selected)
        components, structured_ok = _predicted_components(prediction)
        raw_value_ok, canonical_metadata_ok, binding_checks = _canonical_binding_checks(
            components, prediction.get("citations") or [], registry)
        render_ok = _render_integrity(prediction, components)
        expected = _expected_components(target, expected_ids)
        component_match, component_checks = _match_components(expected, components)
        calculation = _calculation_checks(prediction, target, components, registry)
        scalar = decimal_scalar(target.get("gold_answer"), terminal_percent=True)
        supported = bool(expected) or (scalar is not None and target.get("category") != "narrative") or calculation is not None
        missing_relation_contract = (target.get("category") == "table_comparison" and bool(expected)
                                     and scalar is None and calculation is None and not target.get("comparison"))
        relation_ok = None if missing_relation_contract else _comparison_match(prediction, target, expected)
        scalar_checks = None
        if calculation is not None:
            calc_names = ("result_numeric_match", "result_unit_match", "operation_match", "operand_value_match", "operand_source_match", "operand_unit_match", "operand_period_match")
            numeric_match = all(calculation[name] for name in calc_names) and calculation["prediction_calculation_consistent"]
            deterministic_numeric = calculation["operand_contract_supported"]
        elif expected:
            numeric_match = component_match
            deterministic_numeric = True
        else:
            scalar_checks = _scalar_result_checks(prediction, target, components, expected_ids, registry) if supported else None
            deterministic_numeric = bool(scalar_checks and scalar_checks["contract_supported"])
            numeric_match = bool(scalar_checks and all(scalar_checks[name] for name in (
                "result_numeric_match", "result_unit_match", "operand_match", "prediction_calculation_consistent")))
        verified_numeric = answered and supported and complete and structured_ok and render_ok and numeric_match and raw_value_ok and canonical_metadata_ok
        has_text = target.get("category") == "narrative" or any(c.get("kind") != "numeric" for c in target.get("answer_components") or [])
        full_numeric_correct = verified_numeric and relation_ok is True and not has_text
        literal = _literal_checks(prediction, target, expected_ids, registry) if has_text else None
        literal_supported = bool(literal and literal["extractive_contract_supported"] and not supported)
        literal_correct = answered and complete and canonical_metadata_ok and literal_supported and literal["exact_literal_match"]
        deterministic_full = bool((deterministic_numeric and not has_text and not missing_relation_contract) or literal_supported)
        semantic_pending = answered and complete and canonical_metadata_ok and bool(prediction.get("answer_text")) and not literal_correct and (
            (has_text and (not supported or verified_numeric)) or (not has_text and not deterministic_numeric)
            or (missing_relation_contract and verified_numeric))
        counts["supported_numeric_qa"] += int(supported)
        counts["answered_supported_numeric_qa"] += int(answered and supported)
        counts["canonical_evidence_complete_answered"] += int(complete)
        counts["numeric_components_verified"] += int(verified_numeric)
        counts["numeric_answers_correct"] += int(full_numeric_correct)
        counts["semantic_pending_answered"] += int(semantic_pending)
        counts["source_backed_exact_literal_answers"] += int(literal_correct)
        counts["deterministic_numeric_evaluable_qa"] += int(deterministic_numeric)
        counts["deterministic_evaluable_qa"] += int(deterministic_full)
        counts["unsupported_evaluator_contract_qa"] += int(not deterministic_full)
        if calculation is not None:
            counts["calculation_qa"] += 1
            for name in calc_names:
                counts[f"calculation_{name}"] += int(answered and calculation[name])
            counts["strict_calculation_match"] += int(verified_numeric)
            counts["calculation_prediction_calculation_consistent"] += int(answered and calculation["prediction_calculation_consistent"])
        semantic_status = ("ERROR" if status == "ERROR" else "ABSTAINED" if not answered else
                           "SOURCE_BACKED_EXACT_LITERAL_PASS" if literal_correct else
                           "PENDING_MANUAL_SEMANTIC_REVIEW" if semantic_pending else
                           "DETERMINISTIC_NUMERIC_PASS" if full_numeric_correct else "NOT_VERIFIED")
        evaluation_status = ("NUMERIC_COMPONENTS_ONLY_RELATION_REQUIRES_MANUAL_REVIEW" if missing_relation_contract else
                             "MIXED_NUMERIC_COMPONENTS_ONLY" if has_text and supported else
                             "DETERMINISTIC_NUMERIC_CONTRACT_SUPPORTED" if deterministic_numeric else
                             "EXTRACTIVE_LITERAL_CONTRACT_SUPPORTED" if literal_supported else "UNSUPPORTED_EVALUATOR_CONTRACT")
        rows.append({"qa_id": prediction["qa_id"], "category": target.get("category"),
                     "status": status, "answered": answered, "supported_numeric": supported,
                     "deterministic_evaluable": deterministic_full, "deterministic_evaluation_status": evaluation_status,
                     "strict_canonical_evidence_complete": complete, "structured_components_consistent": structured_ok,
                     "canonical_binding_value_match": raw_value_ok, "canonical_prediction_metadata_match": canonical_metadata_ok,
                     "canonical_binding_checks": binding_checks,
                     "answer_text_integrity": render_ok, "component_checks": component_checks,
                     "numeric_components_verified": verified_numeric, "comparison_relation_match": relation_ok,
                     "numeric_answer_correct": full_numeric_correct, "calculation_checks": calculation,
                     "legacy_scalar_result_checks": scalar_checks, "literal_checks": literal,
                     "source_backed_exact_literal_pass": bool(literal_correct), "answer_semantic_status": semantic_status,
                     "expected_source_ids": expected_ids, "selected_source_ids": sorted(v for v in selected if v),
                     "reasons": prediction.get("reasons", [])})
    total = counts["qa_count"]
    def ratio(numerator, denominator):
        return counts[numerator] / counts[denominator] if counts[denominator] else None
    correct, pending = counts["numeric_answers_correct"] + counts["source_backed_exact_literal_answers"], counts["semantic_pending_answered"]
    return {"protocol_id": PROTOCOL_ID, "classification": "DEVELOPMENT_COMPARISON_NOT_UNSEEN_HELDOUT",
            "qa_count": total, "answer_count": counts["answered"], "coverage": counts["answered"] / total,
            "verified_numeric_accuracy_all_questions": counts["numeric_answers_correct"] / total,
            "verified_numeric_accuracy_supported_subset": ratio("numeric_answers_correct", "supported_numeric_qa"),
            "verified_numeric_selective_accuracy": ratio("numeric_answers_correct", "answered_supported_numeric_qa"),
            "calculation_accuracy_all_calculation_questions": ratio("strict_calculation_match", "calculation_qa"),
            "overall_semantic_accuracy": None,
            "overall_semantic_accuracy_bounds": {"lower": correct / total, "upper": (correct + pending) / total},
            "semantic_review_status": "PENDING" if pending else "NO_ANSWERED_TEXT_REQUIRING_REVIEW",
            "deterministic_evaluable_qa_count": counts["deterministic_evaluable_qa"],
            "unsupported_evaluator_contract_qa_count": counts["unsupported_evaluator_contract_qa"],
            "denominators": {"all_questions": total, "supported_numeric_qa": counts["supported_numeric_qa"],
                             "answered_supported_numeric_qa": counts["answered_supported_numeric_qa"],
                             "all_gold_calculation_traces": counts["calculation_qa"]},
            "task_status_counts": dict(task_statuses),
            "counts": dict(counts), "per_question": rows, "gold_modified": False,
            "semantic_model_judge_used": False, "llm_evaluation_calls": 0,
            "period_legacy_limitation": "Gold without explicit period uses canonical source ID as anchor only.",
            "production_release_approved": False}
