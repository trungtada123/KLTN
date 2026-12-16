"""Question-only interpretation independent of the R3 local parser's guesses."""

import copy
import json

from .engine import validate_roles
from .intent_provider import (INTENT_JSON_SCHEMA, SYSTEM_PROMPT, _reject_constant,
                              _reject_duplicate_keys, _validate, _preserves_metric_qualifiers)
from .models import QuerySpec, fold
from .query import (_UNSAFE, _duration_start, _periods, explicit_metadata,
                    explicit_rounding, parse_question, unit_key)


INTENT_R4_SCHEMA = copy.deepcopy(INTENT_JSON_SCHEMA)
INTENT_R4_SCHEMA["properties"]["parser"]["enum"] = ["structured_intent_r4"]
INTENT_R4_PROMPT = SYSTEM_PROMPT + (
    " This is an independent R4 question-only proposal, not a repair of a local parser. "
    "Use parser structured_intent_r4. For narrative questions, task narrative, operands [], "
    "operation null and no numeric metadata are required. Do not invent clarification merely "
    "because narrative lacks dates or units. For table lookups asking several periods/columns, "
    "use multi_lookup or comparison and keep every requested value. A question can identify a "
    "subtable or column in table_hint. Keep these words verbatim. Identify stock quantities at "
    "an endpoint as instant even if the question names a reporting interval. No source, value, "
    "Gold, earlier prediction or local parser output is provided. Ask clarification when "
    "an actual operand period or relation is not specified, not when a source metric label is unknown."
)


def intent_request(question):
    if not isinstance(question, str) or not question.strip() or len(question) > 4000:
        raise ValueError("invalid question")
    if _UNSAFE.search(fold(question)):
        raise ValueError("untrusted control text")
    return {"stage": "intent", "system_prompt": INTENT_R4_PROMPT,
            "user_prompt": question, "response_schema": copy.deepcopy(INTENT_R4_SCHEMA)}


def parse_intent_r4(payload, question):
    if not isinstance(payload, str) or len(payload) > 30000:
        raise ValueError("invalid bounded intent response")
    value = json.loads(payload, parse_constant=_reject_constant, object_pairs_hook=_reject_duplicate_keys)
    _validate(value, INTENT_R4_SCHEMA)
    if value["question"] != question or _UNSAFE.search(fold(question)):
        raise ValueError("question changed or unsafe")
    spec = QuerySpec.from_dict(value)
    local = parse_question(question)
    hard = {"INVALID_EXPLICIT_DATE", "INVALID_CALENDAR_PERIOD", "FORMULA_NOT_ALLOWLISTED",
            "ROUNDING_PRECISION_REQUIRES_CLARIFICATION"}
    if hard.intersection(local.clarification_reasons) and not spec.clarification_reasons:
        raise ValueError("unresolved explicit unsafe/formula/calendar constraint")
    if spec.task == "narrative":
        if spec.operands or spec.operation or spec.output_unit or spec.round_decimal_places is not None:
            raise ValueError("narrative cannot carry numeric plan")
        # Route is a model proposal, not proof that a numeric request was respected.
        return spec
    if not spec.clarification_reasons and not validate_roles(spec):
        raise ValueError("invalid operand role contract")
    metadata = explicit_metadata(question)
    dates = set(_periods(fold(question), []))
    starts = {_duration_start(end, metadata["duration_months"]) for end in dates} if metadata["duration_months"] else set()
    starts.update(p["start"] for p in metadata["calendar_periods"])
    starts.discard(None)
    units = {metadata["unit"]} if metadata["unit"] else set()
    if metadata["output_percent"]:
        units.add("%")
    outputs = ({metadata["ratio_unit"]} if metadata["ratio_unit"] else set()) if spec.operation == "ratio" else units | ({"%"} if spec.operation in {"growth_rate", "ratio_percentage", "share_percentage", "margin"} else set())
    if spec.output_unit is not None and unit_key(spec.output_unit) not in {unit_key(u) for u in outputs}:
        raise ValueError("invented output unit")
    precision = explicit_rounding(question)
    if spec.round_decimal_places != precision and not spec.clarification_reasons:
        raise ValueError("explicit rounding not preserved")
    if len(metadata["scopes"]) > 1 or len(metadata["bases"]) > 1:
        if not spec.clarification_reasons:
            raise ValueError("multiple scope/basis constraints need clarification")
    if len(metadata["duration_counts"]) > 1 and not spec.clarification_reasons:
        raise ValueError("mixed calendar durations require clarification")
    explicit_formula = "=" in question
    if (explicit_formula and local.operation and not local.clarification_reasons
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
            if metadata["unit"] and unit_key(operand.unit or "") != unit_key(metadata["unit"]):
                raise ValueError("explicit native unit omitted")
            if len(metadata["scopes"]) == 1 and operand.scope not in metadata["scopes"]:
                raise ValueError("explicit scope omitted")
            if len(metadata["bases"]) == 1 and operand.basis not in metadata["bases"]:
                raise ValueError("explicit basis omitted")
            if metadata["positive_expense"] and operand.sign_convention != "positive_expense":
                raise ValueError("explicit sign omitted")
            if metadata["period_kind"] != "unknown" and operand.period_kind == "unknown":
                raise ValueError("explicit period kind omitted")
            if metadata["period_kind"] == "instant" and operand.period_kind != "instant":
                raise ValueError("explicit instant changed")
            if operand.period_kind == "duration" and metadata["duration_months"] and operand.period_start != _duration_start(operand.period_end, metadata["duration_months"]):
                raise ValueError("duration length mismatch")
    return spec
