"""Question-only R5 adapter with bounded, span-backed metadata ownership."""

import copy
import hashlib
import json
import re
import unicodedata

from .engine import validate_roles
from .intent_provider import (_preserves_metric_qualifiers, _reject_constant,
                              _reject_duplicate_keys, _validate)
from .intent_r4 import INTENT_R4_PROMPT, INTENT_R4_SCHEMA
from .models import QuerySpec, fold
from .query import (_UNIT_PATTERNS, _UNSAFE, _duration_start, _periods,
                    explicit_metadata, explicit_rounding, parse_question, unit_key)


PARSER_VERSION = "structured_intent_r5"
INTENT_R5_SCHEMA = copy.deepcopy(INTENT_R4_SCHEMA)
INTENT_R5_SCHEMA["properties"]["parser"]["enum"] = [PARSER_VERSION]
INTENT_R5_PROMPT = INTENT_R4_PROMPT + (
    " R5 supersedes the parser name: use structured_intent_r5. A question asking which value "
    "is larger/smaller or asking for a comparison requires task comparison and valid a/b or "
    "current/previous roles; multi_lookup alone is not a comparison answer. Preserve every "
    "explicit operand-local constraint, never spread one operand's unit/scope/gross-net/sign "
    "to another. The backend owns only single-operand constraints or a separate explicit "
    "all-operands metadata directive. Missing ownership requires clarification, not guessing. "
    "No values, sources or earlier predictions are available."
)

_PATTERNS = (
    ("scope", r"\bhop nhat\b", "consolidated"),
    ("scope", r"\brieng\b", "separate"),
    ("basis", r"\bsau khi tru\b|\bsau du phong\b|\bgia tri thuan\b|\bgia tri con lai\b", "net"),
    ("basis", r"\btruoc (?:khi tru |)du phong\b|\bnguyen gia\b", "gross"),
    ("sign_convention", r"\bgia tri duong\b|\bquy uoc duong\b|\bso chi phi duong\b", "positive_expense"),
)
_SHARED = re.compile(
    r"\b(?:(?:chung\s+)?cho\s+(?:ca hai|tat ca)\s+(?:cac\s+)?"
    r"(?:chi tieu|khoan muc|gia tri|dai luong|so lieu)|"
    r"moi\s+(?:chi tieu|khoan muc|gia tri|dai luong|so lieu))\b")
_COMPARISON = re.compile(
    r"\b(?:so sanh|doi chieu|cao hon hay thap hon|lon hon|cao hon|thap hon|"
    r"tang hay giam|bang nhau)\b")
_DEFAULTS = {"unit": {None}, "scope": {"unknown"},
             "basis": {"unknown", "as_reported"}, "sign_convention": {"as_reported"}}
_HARD_REASONS = {"INVALID_EXPLICIT_DATE", "INVALID_CALENDAR_PERIOD", "FORMULA_NOT_ALLOWLISTED",
                 "ROUNDING_PRECISION_REQUIRES_CLARIFICATION"}


def _hash_json(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def contract_sha256():
    """A stable request contract identity; the run must pin this module separately."""
    return _hash_json({"parser": PARSER_VERSION, "prompt": INTENT_R5_PROMPT,
                       "schema": INTENT_R5_SCHEMA})


def _check_question(question):
    if not isinstance(question, str) or not question.strip() or len(question) > 4000:
        raise ValueError("invalid question")
    if _UNSAFE.search(fold(question)):
        raise ValueError("untrusted control text")


def intent_request_r5(question):
    _check_question(question)
    return {"stage": "intent", "system_prompt": INTENT_R5_PROMPT,
            "user_prompt": question, "response_schema": copy.deepcopy(INTENT_R5_SCHEMA)}


def _folded_offsets(question):
    # Offset maps retain the entire original Unicode cluster and whitespace span.
    chars, offsets = [], []
    for index, char in enumerate(question):
        normalized = unicodedata.normalize("NFD", char.lower().replace("đ", "d"))
        rendered = "".join(c for c in normalized if unicodedata.category(c) != "Mn")
        if not rendered:
            if offsets:
                offsets[-1][1] = index + 1
            continue
        for letter in rendered:
            if letter.isspace():
                if chars and chars[-1] == " ":
                    offsets[-1][1] = index + 1
                    continue
                letter = " "
            chars.append(letter)
            offsets.append([index, index + 1])
    return "".join(chars), offsets


def _span(question, offsets, match):
    start, end = offsets[match.start()][0], offsets[match.end() - 1][1]
    return {"start": start, "end": end, "quote": question[start:end]}


def _constraints(question, operands):
    normalized, offsets = _folded_offsets(question)
    found, occupied = [], []
    # Prefer scaled native-unit matches over the embedded VND token.
    for pattern, value in _UNIT_PATTERNS:
        for match in re.finditer(pattern, normalized):
            if any(match.start() < end and match.end() > start for start, end in occupied):
                continue
            occupied.append(match.span())
            found.append({"field": "unit", "value": value, "normalized_span": match.span(),
                          **_span(question, offsets, match)})
    for field, pattern, value in _PATTERNS:
        if field == "sign_convention" and "chi phi" not in normalized:
            continue
        for match in re.finditer(pattern, normalized):
            found.append({"field": field, "value": value, "normalized_span": match.span(),
                          **_span(question, offsets, match)})
    for item in found:
        begin, end = item["normalized_span"]
        prefix = normalized[:begin]
        ambiguous_context = bool(re.search(r"\b(?:khong|chua)(?:\s+\w+){0,5}\s*$", prefix))
        if item["field"] == "scope" and item["value"] == "separate":
            ambiguous_context |= bool(re.search(r"\bcua\s*$", prefix))
        shared = len(operands) == 1
        if not shared:
            previous = list(re.finditer(r"[.!?;\n]", normalized[:begin]))
            clause_start = previous[-1].end() if previous else 0
            following = re.search(r"[.!?;\n]", normalized[end:])
            clause_end = end + following.start() if following else len(normalized)
            clause = normalized[clause_start:clause_end]
            # A separate metadata directive cannot ambiguously qualify a named operand.
            shared = bool(_SHARED.search(clause)) and not any(
                re.search(r"(?<!\w)" + re.escape(fold(o.metric)) + r"(?!\w)", clause)
                for o in operands)
        if ambiguous_context:
            shared = False
            item["ownership_reason"] = "NEGATED_OR_AMBIGUOUS_CONTEXT"
        item["ownership"] = "shared" if shared else "unresolved"
        item.pop("normalized_span")
    return sorted(found, key=lambda item: (item["start"], item["end"], item["field"]))


def _comparison_requirement(question):
    normalized, offsets = _folded_offsets(question)
    matches = list(_COMPARISON.finditer(normalized))
    return {"required": bool(matches), "backend_relation_required": bool(matches),
            "spans": [_span(question, offsets, match) for match in matches]}


def _same(field, left, right):
    return unit_key(left) == unit_key(right) if field == "unit" else left == right


def _apply_shared(value, constraints):
    applied, conflict_fields = [], []
    for field in _DEFAULTS:
        field_constraints = [c for c in constraints if c["field"] == field]
        shared = [c for c in field_constraints if c["ownership"] == "shared"]
        values = {unit_key(c["value"]) if field == "unit" else c["value"] for c in field_constraints}
        if len(values) > 1:
            conflict_fields.append(field)
            continue
        if not shared:
            continue
        expected = shared[0]["value"]
        for operand in value["operands"]:
            proposed = operand[field]
            if _same(field, proposed, expected):
                continue
            if proposed not in _DEFAULTS[field]:
                raise ValueError(f"explicit model metadata conflict: {operand['role']}.{field}")
            operand[field] = expected
            applied.append(f"{operand['role']}.{field}")
    return sorted(applied), sorted(conflict_fields)


def _validate_semantics(spec, question, local, constraints):
    metadata = explicit_metadata(question)
    dates = set(_periods(fold(question), []))
    starts = {_duration_start(end, metadata["duration_months"]) for end in dates} if metadata["duration_months"] else set()
    starts.update(p["start"] for p in metadata["calendar_periods"])
    starts.discard(None)
    units = {c["value"] for c in constraints if c["field"] == "unit"}
    if metadata["output_percent"]:
        units.add("%")
    outputs = ({metadata["ratio_unit"]} if metadata["ratio_unit"] else set()) if spec.operation == "ratio" else units | ({"%"} if spec.operation in {"growth_rate", "ratio_percentage", "share_percentage", "margin"} else set())
    if spec.output_unit is not None and unit_key(spec.output_unit) not in {unit_key(u) for u in outputs}:
        raise ValueError("invented output unit")
    if spec.round_decimal_places != explicit_rounding(question) and not spec.clarification_reasons:
        raise ValueError("explicit rounding not preserved")
    if len(metadata["duration_counts"]) > 1 and not spec.clarification_reasons:
        raise ValueError("mixed calendar durations require clarification")
    if ("=" in question and local.operation and not local.clarification_reasons
            and not spec.clarification_reasons and spec.operation != local.operation):
        raise ValueError("explicit allowlisted formula operation changed")
    for operand in spec.operands:
        if fold(operand.metric) not in fold(question) or not _preserves_metric_qualifiers(operand.metric, question):
            raise ValueError("metric not verbatim or qualifier dropped")
        if operand.table_hint and fold(operand.table_hint) not in fold(question):
            raise ValueError("invented source context hint")
        if operand.period_end is not None and operand.period_end not in dates:
            raise ValueError("invented operand period")
        if operand.period_start is not None and operand.period_start not in dates | starts:
            raise ValueError("invented duration start")
        if operand.period_kind == "instant" and operand.period_start is not None:
            raise ValueError("instant has duration start")
        if operand.unit is not None and unit_key(operand.unit) not in {unit_key(u) for u in units}:
            raise ValueError("invented native unit")
        if operand.scope != "unknown" and operand.scope not in metadata["scopes"]:
            raise ValueError("invented scope")
        if operand.basis not in {"as_reported", "unknown"} and operand.basis not in metadata["bases"]:
            raise ValueError("invented basis")
        if operand.sign_convention != "as_reported" and not metadata["positive_expense"]:
            raise ValueError("invented sign convention")
        if not spec.clarification_reasons:
            if operand.period_end is None:
                raise ValueError("unresolved operand period")
            if metadata["period_kind"] != "unknown" and operand.period_kind == "unknown":
                raise ValueError("explicit period kind omitted")
            if metadata["period_kind"] == "instant" and operand.period_kind != "instant":
                raise ValueError("explicit instant changed")
            if operand.period_kind == "duration" and metadata["duration_months"] and operand.period_start != _duration_start(operand.period_end, metadata["duration_months"]):
                raise ValueError("duration length mismatch")


def parse_intent_r5_with_provenance(payload, question):
    """Validate a model proposal; only explicit, shared metadata defaults are completed."""
    _check_question(question)
    if not isinstance(payload, str) or len(payload) > 30000:
        raise ValueError("invalid bounded intent response")
    value = json.loads(payload, parse_constant=_reject_constant, object_pairs_hook=_reject_duplicate_keys)
    _validate(value, INTENT_R5_SCHEMA)
    if value["question"] != question:
        raise ValueError("question changed")
    initial = QuerySpec.from_dict(value)
    local = parse_question(question)
    if _HARD_REASONS.intersection(local.clarification_reasons) and not initial.clarification_reasons:
        raise ValueError("unresolved explicit unsafe/formula/calendar constraint")
    comparison = _comparison_requirement(question)
    if comparison["required"] and initial.task != "comparison" and not initial.clarification_reasons:
        raise ValueError("explicit comparison requirement omitted")
    constraints = _constraints(question, initial.operands)
    applied, conflicts = [], []
    if initial.task == "narrative":
        if initial.operands or initial.operation or initial.output_unit or initial.round_decimal_places is not None:
            raise ValueError("narrative cannot carry numeric plan")
    else:
        if not initial.clarification_reasons and not validate_roles(initial):
            raise ValueError("invalid operand role contract")
        applied, conflicts = _apply_shared(value, constraints)
        reasons = list(value["clarification_reasons"])
        if conflicts:
            reasons.append("CONFLICTING_EXPLICIT_METADATA")
        if any(c["ownership"] == "unresolved" for c in constraints):
            reasons.append("EXPLICIT_METADATA_OWNERSHIP_UNRESOLVED")
        value["clarification_reasons"] = list(dict.fromkeys(reasons))
    spec = QuerySpec.from_dict(value)
    if spec.task != "narrative":
        _validate_semantics(spec, question, local, constraints)
    return spec, {
        "parser_version": PARSER_VERSION,
        "request_contract_sha256": contract_sha256(),
        "question_sha256": hashlib.sha256(question.encode("utf-8")).hexdigest(),
        "constraints": constraints,
        "unresolved_constraints": [c for c in constraints if c["ownership"] == "unresolved"],
        "conflicting_fields": conflicts,
        "backend_applied_fields": applied,
        "comparison_requirement": comparison,
        "periods_backend_filled": False,
        "metrics_backend_filled": False,
        "source_or_gold_reads": 0,
        "semantic_intent_verified": False,
    }


def parse_intent_r5(payload, question):
    return parse_intent_r5_with_provenance(payload, question)[0]
