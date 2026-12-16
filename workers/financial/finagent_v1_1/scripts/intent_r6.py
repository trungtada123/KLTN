"""Question-only R6 proposal validation with independently checked span ownership."""

import copy
from enum import Enum
import hashlib
import json
import re

from finagent_v11.engine import validate_roles
from finagent_v11.intent_provider import _reject_constant, _reject_duplicate_keys, _validate
from finagent_v11.intent_r4 import INTENT_R4_PROMPT, INTENT_R4_SCHEMA
from finagent_v11.intent_r5 import (
    _COMPARISON, _DEFAULTS, _HARD_REASONS, _constraints, _folded_offsets,
    _hash_json, _same, _span, _validate_semantics,
)
from finagent_v11.models import QuerySpec, fold
from finagent_v11.structured_cloud_r4 import linker_wire_schema
from finagent_v11.query import (
    _SUBTRACTION, _UNSAFE, _conjunctions, _periods, explicit_metadata, parse_question,
)


PARSER_VERSION = "structured_intent_r6"
INTENT_R6_SCHEMA = copy.deepcopy(INTENT_R4_SCHEMA)
INTENT_R6_SCHEMA["properties"]["parser"]["enum"] = [PARSER_VERSION]
INTENT_R6_SCHEMA["required"].append("constraint_bindings")
INTENT_R6_SCHEMA["properties"]["constraint_bindings"] = {
    "type": "array", "maxItems": 64, "items": {
        "type": "object", "additionalProperties": False,
        "required": ["field", "quote", "occurrence", "roles"],
        "properties": {
            "field": {"type": "string", "enum": list(_DEFAULTS)},
            "quote": {"type": "string", "minLength": 1, "maxLength": 4000},
            "occurrence": {"type": "integer", "minimum": 0, "maximum": 4000},
            "roles": {"type": "array", "maxItems": 8, "items": copy.deepcopy(
                INTENT_R4_SCHEMA["properties"]["operands"]["items"]["properties"]["role"])},
        },
    },
}
INTENT_R6_PROMPT = INTENT_R4_PROMPT + (
    " R6 supersedes the parser name: use structured_intent_r6. Return constraint_bindings "
    "as an array of {field,quote,occurrence,roles} for explicit unit/scope/basis/sign_convention "
    "tokens, with exact original quote, its zero-based occurrence among exact matches in "
    "the original question, and exactly the operand roles the token modifies. The backend "
    "resolves character offsets; do not count or emit offsets. Do not put metadata values in "
    "bindings: the backend derives values from question tokens. Quote only the metadata token, "
    "such as Trieu VND, rieng, hop nhat, sau khi tru, nguyen gia, or gia tri duong, preserving "
    "its actual original accents and spacing. Never quote an entire clause as a token. Bind "
    "single-operand or syntactically explicit local constraints to their owner; explicit "
    "separate all-operands directives such as ca hai ky, ca hai so du, or moi thoi diem can "
    "bind all roles. Do not infer ownership from equal proposed metadata. Missing or ambiguous "
    "ownership requires clarification. Do not spread local unit/scope/basis/sign to other "
    "operands. Negated metadata is not authoritative. Cua rieng Quy 3 limits time and does "
    "not assert separate financial-report scope; BCTC rieng does assert scope. Which period "
    "is higher/lower requires comparison and a backend relation; cao hon/thap hon ... bao "
    "nhieu asks for a difference amount and requires calculation/difference, unless an "
    "explicit allowlisted formula specifies the operation. A relative increase/decrease "
    "asked as bao nhieu phan tram requires the existing growth_rate operation, not an "
    "absolute difference. Diem phan tram is percentage points, not relative growth; this "
    "unit requires clarification under the current contract. Cao hon hay thap hon followed "
    "by asking each period's value remains comparison. Preserve requested operand order, "
    "metric qualifiers, periods and verbatim table context. No source, Gold, answer value, "
    "or earlier prediction is available."
)


class ReasonCode(str, Enum):
    INVALID_QUESTION = "INVALID_QUESTION"
    UNSAFE_QUESTION = "UNSAFE_QUESTION"
    INVALID_PAYLOAD = "INVALID_PAYLOAD"
    INVALID_JSON = "INVALID_JSON"
    INVALID_SCHEMA = "INVALID_SCHEMA"
    QUESTION_CHANGED = "QUESTION_CHANGED"
    INVALID_QUERY_SPEC = "INVALID_QUERY_SPEC"
    HARD_CONSTRAINT_OMITTED = "HARD_CONSTRAINT_OMITTED"
    COMPARISON_REQUIRED = "COMPARISON_REQUIRED"
    DIFFERENCE_REQUIRED = "DIFFERENCE_REQUIRED"
    GROWTH_RATE_REQUIRED = "GROWTH_RATE_REQUIRED"
    PERCENTAGE_POINTS_REQUIRE_CLARIFICATION = "PERCENTAGE_POINTS_REQUIRE_CLARIFICATION"
    INVALID_ROLES = "INVALID_ROLES"
    NARRATIVE_NUMERIC_PLAN = "NARRATIVE_NUMERIC_PLAN"
    BINDING_SPAN_INVALID = "BINDING_SPAN_INVALID"
    BINDING_ROLE_UNJUSTIFIED = "BINDING_ROLE_UNJUSTIFIED"
    BINDING_DUPLICATE = "BINDING_DUPLICATE"
    UNIT_OWNERSHIP_MISMATCH = "UNIT_OWNERSHIP_MISMATCH"
    SCOPE_OWNERSHIP_MISMATCH = "SCOPE_OWNERSHIP_MISMATCH"
    BASIS_OWNERSHIP_MISMATCH = "BASIS_OWNERSHIP_MISMATCH"
    SIGN_OWNERSHIP_MISMATCH = "SIGN_OWNERSHIP_MISMATCH"
    OUTPUT_UNIT_NOT_EXPLICIT = "OUTPUT_UNIT_NOT_EXPLICIT"
    ROUNDING_NOT_PRESERVED = "ROUNDING_NOT_PRESERVED"
    MIXED_DURATION_UNRESOLVED = "MIXED_DURATION_UNRESOLVED"
    FORMULA_OPERATION_CHANGED = "FORMULA_OPERATION_CHANGED"
    METRIC_NOT_PRESERVED = "METRIC_NOT_PRESERVED"
    TABLE_HINT_NOT_EXPLICIT = "TABLE_HINT_NOT_EXPLICIT"
    PERIOD_NOT_EXPLICIT = "PERIOD_NOT_EXPLICIT"
    DURATION_START_NOT_EXPLICIT = "DURATION_START_NOT_EXPLICIT"
    INSTANT_HAS_DURATION_START = "INSTANT_HAS_DURATION_START"
    NATIVE_UNIT_NOT_EXPLICIT = "NATIVE_UNIT_NOT_EXPLICIT"
    SCOPE_NOT_EXPLICIT = "SCOPE_NOT_EXPLICIT"
    BASIS_NOT_EXPLICIT = "BASIS_NOT_EXPLICIT"
    SIGN_NOT_EXPLICIT = "SIGN_NOT_EXPLICIT"
    PERIOD_UNRESOLVED = "PERIOD_UNRESOLVED"
    PERIOD_KIND_OMITTED = "PERIOD_KIND_OMITTED"
    INSTANT_KIND_CHANGED = "INSTANT_KIND_CHANGED"
    DURATION_LENGTH_CHANGED = "DURATION_LENGTH_CHANGED"
    SEMANTIC_VALIDATION_FAILED = "SEMANTIC_VALIDATION_FAILED"


class ValidationStage(str, Enum):
    REQUEST = "request"
    PAYLOAD = "payload"
    SCHEMA = "schema"
    IDENTITY = "identity"
    CONTRACT = "contract"
    BINDINGS = "bindings"
    SEMANTICS = "semantics"


class IntentValidationFailure(ValueError):
    """Only fixed enum values cross the validation telemetry boundary."""

    def __init__(self, reason_code, validation_stage):
        if not isinstance(reason_code, ReasonCode) or not isinstance(validation_stage, ValidationStage):
            raise ValueError("validation failure requires safe enums")
        self.reason_code = reason_code
        self.validation_stage = validation_stage
        super().__init__(f"{validation_stage.value}:{reason_code.value}")


_SHARED = re.compile(
    r"\b(?:(?:cho\s+)?(?:ca hai|tat ca|hai)\s+(?:cac\s+)?"
    r"(?:chi tieu|khoan muc|gia tri|dai luong|so lieu|ky|so du|thoi diem)|"
    r"moi\s+(?:chi tieu|khoan muc|gia tri|dai luong|so lieu|ky|so du|thoi diem))\b")
_CLAUSE_BREAK = re.compile(r"[!?;\n]|\.(?!\d)")
_LOCAL_BRIDGE = re.compile(
    r"\s*(?:(?:rieng|hop nhat|bang|theo|don vi|la|bctc|bao cao|"
    r"sau khi tru|sau|truoc khi tru|truoc|du phong|rui ro|"
    r"gia tri thuan|gia tri con lai|nguyen gia)\s*)*")
_AMOUNT_DIFFERENCE = re.compile(
    r"\b(?:cao hon|thap hon|lon hon|nho hon)\b[^.!?;]*\bbao nhieu\b")
_SEMANTIC_CODES = {
    "invented output unit": "OUTPUT_UNIT_NOT_EXPLICIT",
    "explicit rounding not preserved": "ROUNDING_NOT_PRESERVED",
    "mixed calendar durations require clarification": "MIXED_DURATION_UNRESOLVED",
    "explicit allowlisted formula operation changed": "FORMULA_OPERATION_CHANGED",
    "metric not verbatim or qualifier dropped": "METRIC_NOT_PRESERVED",
    "invented source context hint": "TABLE_HINT_NOT_EXPLICIT",
    "invented operand period": "PERIOD_NOT_EXPLICIT",
    "invented duration start": "DURATION_START_NOT_EXPLICIT",
    "instant has duration start": "INSTANT_HAS_DURATION_START",
    "invented native unit": "NATIVE_UNIT_NOT_EXPLICIT",
    "invented scope": "SCOPE_NOT_EXPLICIT",
    "invented basis": "BASIS_NOT_EXPLICIT",
    "invented sign convention": "SIGN_NOT_EXPLICIT",
    "unresolved operand period": "PERIOD_UNRESOLVED",
    "explicit period kind omitted": "PERIOD_KIND_OMITTED",
    "explicit instant changed": "INSTANT_KIND_CHANGED",
    "duration length mismatch": "DURATION_LENGTH_CHANGED",
}
_OWNERSHIP_CODES = {"unit": "UNIT_OWNERSHIP_MISMATCH", "scope": "SCOPE_OWNERSHIP_MISMATCH",
                    "basis": "BASIS_OWNERSHIP_MISMATCH", "sign_convention": "SIGN_OWNERSHIP_MISMATCH"}


def contract_sha256():
    return _hash_json({"parser": PARSER_VERSION, "prompt": INTENT_R6_PROMPT,
                       "application_schema": INTENT_R6_SCHEMA,
                       "wire_schema": linker_wire_schema(INTENT_R6_SCHEMA)})


def _fail(code, stage):
    raise IntentValidationFailure(ReasonCode[code], ValidationStage(stage)) from None


def _check_question(question):
    if not isinstance(question, str) or not question.strip() or len(question) > 4000:
        _fail("INVALID_QUESTION", "request")
    if _UNSAFE.search(fold(question)):
        _fail("UNSAFE_QUESTION", "request")


def intent_request_r6(question):
    _check_question(question)
    return {"stage": "intent", "system_prompt": INTENT_R6_PROMPT,
            "user_prompt": question, "response_schema": linker_wire_schema(INTENT_R6_SCHEMA)}


def _phrase_matches(phrase, text):
    return list(re.finditer(r"(?<!\w)" + re.escape(fold(phrase)) + r"(?!\w)", text)) if phrase else []


def _containing_range(start, end, boundaries, size):
    left = max((finish for _, finish in boundaries if finish <= start), default=0)
    right = min((begin for begin, _ in boundaries if begin >= end), default=size)
    return left, right


def _owned_roles(question, constraint, operands):
    if constraint.get("ownership_reason") or not operands:
        return []
    if len(operands) == 1:
        return [operands[0].role]
    start, end = constraint["start"], constraint["end"]
    breaks = [m.span() for m in _CLAUSE_BREAK.finditer(question)]
    left, right = _containing_range(start, end, breaks, len(question))
    clause = fold(question[left:right])
    if _SHARED.search(clause) and not any(
        _phrase_matches(o.metric, clause) or _phrase_matches(o.table_hint, clause) for o in operands
    ):
        return sorted(o.role for o in operands)

    normalized, offsets = _folded_offsets(question)
    connectors = list(_conjunctions(normalized)) + list(re.finditer(_SUBTRACTION, normalized))
    breaks += [(offsets[m.start()][0], offsets[m.end() - 1][1]) for m in connectors]
    left, right = _containing_range(start, end, breaks, len(question))
    segment = fold(question[left:right])
    prefix = fold(question[left:start])
    candidates = [o for o in operands if _phrase_matches(o.metric, segment)]
    if not candidates:
        return []
    hinted = [o for o in candidates if _phrase_matches(o.table_hint, prefix)]
    if hinted:
        candidates = hinted
    dates = set(_periods(segment, []))
    if dates:
        candidates = [o for o in candidates if o.period_end in dates]
    if len(candidates) != 1:
        return []
    owner = candidates[0]
    anchors = _phrase_matches(owner.metric, prefix) + _phrase_matches(owner.table_hint, prefix)
    if not anchors or not _LOCAL_BRIDGE.fullmatch(prefix[max(m.end() for m in anchors):]):
        return []
    return [owner.role]


def _question_constraints(question, operands):
    result = []
    for constraint in _constraints(question, operands):
        before = fold(question[:constraint["start"]])
        after = fold(question[constraint["end"]:])
        if (constraint["field"] == "scope" and constraint["value"] == "separate"
                and re.match(r"\s*(?:quy|q\s*[1-4]|thang)\b", after)
                and not re.search(r"\b(?:bctc|bao cao(?: tai chinh)?)\s*$", before)):
            continue
        breaks = [m.span() for m in _CLAUSE_BREAK.finditer(question)]
        left, _ = _containing_range(constraint["start"], constraint["end"], breaks, len(question))
        prefix = fold(question[left:constraint["start"]].rsplit(",", 1)[-1])
        for operand in operands:
            for match in reversed(_phrase_matches(operand.metric, prefix)):
                prefix = prefix[:match.start()] + " " * (match.end() - match.start()) + prefix[match.end():]
        if re.search(r"\b(?:khong|chua)\b", prefix):
            constraint["ownership_reason"] = "NEGATED_OR_AMBIGUOUS_CONTEXT"
        elif not (constraint["field"] == "scope" and constraint["value"] == "separate"
                  and re.search(r"\bcua\s*$", prefix)):
            constraint.pop("ownership_reason", None)
        constraint["roles"] = []
        constraint["ownership"] = "unresolved"
        result.append(constraint)
    return result


def _apply_bindings(value, question, initial, constraints):
    by_span = {(c["field"], c["start"], c["end"]): c for c in constraints}
    seen = set()
    for binding in value.pop("constraint_bindings"):
        start, search_from = -1, 0
        for _ in range(binding["occurrence"] + 1):
            start = question.find(binding["quote"], search_from)
            if start < 0:
                _fail("BINDING_SPAN_INVALID", "bindings")
            search_from = start + len(binding["quote"])
        identity = (binding["field"], start, search_from)
        constraint = by_span.get(identity)
        if not constraint or constraint["quote"] != binding["quote"]:
            _fail("BINDING_SPAN_INVALID", "bindings")
        if identity in seen:
            _fail("BINDING_DUPLICATE", "bindings")
        seen.add(identity)
        expected = _owned_roles(question, constraint, initial.operands)
        if not expected or sorted(binding["roles"]) != expected:
            _fail("BINDING_ROLE_UNJUSTIFIED", "bindings")
        constraint["roles"] = expected
        constraint["ownership"] = "shared" if len(expected) == len(initial.operands) else "local"

    supported, conflicts = {}, set()
    for constraint in constraints:
        for role in constraint["roles"]:
            supported.setdefault((role, constraint["field"]), []).append(constraint["value"])
    for (role, field), values in supported.items():
        if any(not _same(field, values[0], candidate) for candidate in values[1:]):
            conflicts.add((role, field))
    applied = []
    for operand in value["operands"]:
        for field, defaults in _DEFAULTS.items():
            identity = (operand["role"], field)
            expected = supported.get(identity, [])
            proposed = operand[field]
            if proposed not in defaults and (not expected or not all(
                _same(field, proposed, item) for item in expected
            )):
                _fail(_OWNERSHIP_CODES[field], "bindings")
            if not expected or identity in conflicts:
                continue
            if not _same(field, proposed, expected[0]):
                operand[field] = expected[0]
                applied.append(f"{operand['role']}.{field}")
    reasons = list(value["clarification_reasons"])
    if conflicts:
        reasons.append("CONFLICTING_EXPLICIT_METADATA")
    if any(c["ownership"] == "unresolved" for c in constraints):
        reasons.append("EXPLICIT_METADATA_OWNERSHIP_UNRESOLVED")
    value["clarification_reasons"] = list(dict.fromkeys(reasons))
    return sorted(applied), sorted({field for _, field in conflicts})


def _requirements(question, local):
    normalized, offsets = _folded_offsets(question)
    relation_choice = bool(re.search(r"\b(?:cao hon|thap hon|lon hon|nho hon)\s+hay\s+(?:cao hon|thap hon|lon hon|nho hon)\b", normalized))
    amount = [m for m in _AMOUNT_DIFFERENCE.finditer(normalized) if "," not in m.group()] if not relation_choice else []
    formula = bool("=" in question and local.operation)
    percent = bool(explicit_metadata(question)["output_percent"])
    points = bool(amount and re.search(r"\bdiem phan tram\b", normalized) and not formula)
    comparison = list(_COMPARISON.finditer(normalized)) if not amount and not formula else []
    return ({"required": bool(comparison), "backend_relation_required": bool(comparison),
             "spans": [_span(question, offsets, match) for match in comparison]},
            {"required": bool(amount) and not formula and not percent,
             "spans": [_span(question, offsets, match) for match in amount]},
            {"required": bool(amount) and not formula and percent and not points,
             "percentage_points_require_clarification": points})


def parse_intent_r6_with_provenance(payload, question):
    _check_question(question)
    if not isinstance(payload, str) or len(payload) > 30000:
        _fail("INVALID_PAYLOAD", "payload")
    invalid = False
    try:
        value = json.loads(payload, parse_constant=_reject_constant, object_pairs_hook=_reject_duplicate_keys)
    except (ValueError, RecursionError):
        invalid = True
    if invalid:
        _fail("INVALID_JSON", "payload")
    try:
        _validate(value, INTENT_R6_SCHEMA)
    except (ValueError, RecursionError):
        invalid = True
    if invalid:
        _fail("INVALID_SCHEMA", "schema")
    if value["question"] != question:
        _fail("QUESTION_CHANGED", "identity")
    plan = {key: item for key, item in value.items() if key != "constraint_bindings"}
    try:
        initial = QuerySpec.from_dict(plan)
    except ValueError:
        invalid = True
    if invalid:
        _fail("INVALID_QUERY_SPEC", "contract")
    local = parse_question(question)
    if _HARD_REASONS.intersection(local.clarification_reasons) and not initial.clarification_reasons:
        _fail("HARD_CONSTRAINT_OMITTED", "semantics")
    comparison, difference, growth = _requirements(question, local)
    if comparison["required"] and initial.task != "comparison" and not initial.clarification_reasons:
        _fail("COMPARISON_REQUIRED", "semantics")
    if (difference["required"] and (initial.task != "calculation" or initial.operation != "difference")
            and not initial.clarification_reasons):
        _fail("DIFFERENCE_REQUIRED", "semantics")
    if growth["percentage_points_require_clarification"] and not initial.clarification_reasons:
        _fail("PERCENTAGE_POINTS_REQUIRE_CLARIFICATION", "semantics")
    if (growth["required"] and (initial.task != "calculation" or initial.operation != "growth_rate")
            and not initial.clarification_reasons):
        _fail("GROWTH_RATE_REQUIRED", "semantics")
    constraints = _question_constraints(question, initial.operands)
    if initial.task == "narrative":
        if (initial.operands or initial.operation or initial.output_unit
                or initial.round_decimal_places is not None or value["constraint_bindings"]):
            _fail("NARRATIVE_NUMERIC_PLAN", "semantics")
        value.pop("constraint_bindings")
        applied, conflicts = [], []
    else:
        if not initial.clarification_reasons and not validate_roles(initial):
            _fail("INVALID_ROLES", "semantics")
        applied, conflicts = _apply_bindings(value, question, initial, constraints)
    semantic_code = None
    try:
        spec = QuerySpec.from_dict(value)
        if spec.task != "narrative":
            _validate_semantics(spec, question, local, constraints)
    except ValueError as exc:
        semantic_code = _SEMANTIC_CODES.get(str(exc), "SEMANTIC_VALIDATION_FAILED")
    if semantic_code:
        _fail(semantic_code, "semantics")
    return spec, {
        "parser_version": PARSER_VERSION,
        "request_contract_sha256": contract_sha256(),
        "application_schema_sha256": _hash_json(INTENT_R6_SCHEMA),
        "provider_wire_schema_sha256": _hash_json(linker_wire_schema(INTENT_R6_SCHEMA)),
        "question_sha256": hashlib.sha256(question.encode("utf-8")).hexdigest(),
        "constraints": constraints,
        "unresolved_constraints": [c for c in constraints if c["ownership"] == "unresolved"],
        "conflicting_fields": conflicts,
        "backend_applied_fields": applied,
        "comparison_requirement": comparison,
        "difference_requirement": difference,
        "growth_requirement": growth,
        "periods_backend_filled": False,
        "metrics_backend_filled": False,
        "source_or_gold_reads": 0,
        "semantic_intent_verified": False,
    }
