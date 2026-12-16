"""Source-ID proposals and verified Decimal arithmetic, always a human draft.

Only the explicit loader performs I/O, restricted to pinned frozen package code.
The proposal helper accepts that executor as a dependency and never runs E1.
"""
from copy import deepcopy
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from functools import lru_cache
import importlib
import json
from pathlib import Path
import re
import unicodedata

try:
    from scripts.source_id_contract_v1 import (
        COMMON_SYSTEM_PROMPT, RESPONSE_SCHEMA as ID_RESPONSE_SCHEMA, _bounded_json,
        _pairs, _reject_constant, build_id_request, parse_id_answer, validate_prepared_input,
    )
except ImportError:
    from source_id_contract_v1 import (
        COMMON_SYSTEM_PROMPT, RESPONSE_SCHEMA as ID_RESPONSE_SCHEMA, _bounded_json,
        _pairs, _reject_constant, build_id_request, parse_id_answer, validate_prepared_input,
    )
from finagent_v11.facts import _numeric


CONTRACT_VERSION = "source_decimal_contract_v1"
CLASSIFICATION = "NEW_SOURCE_ID_DECIMAL_ADAPTER"
OPERATIONS = ("growth_rate", "difference", "ratio_percentage", "margin",
              "share_percentage", "ratio", "sum", "average")
ROLE_PAIRS = {"growth_rate": ("current", "previous"), "difference": ("current", "previous"),
    "ratio_percentage": ("numerator", "denominator"), "ratio": ("numerator", "denominator"),
    "margin": ("profit", "revenue"), "share_percentage": ("part", "total")}
PERCENT_OPERATIONS = {"growth_rate", "ratio_percentage", "margin", "share_percentage"}
MAX_NUMERIC_CHARS = 256
_UNIT_DISPLAY = {"vnd": "VND", "shares": "cổ phiếu", "percent": "%", "%": "%", "lần": "lần"}
_UNIT_DISPLAY.update({currency: currency.upper() for currency in
                      ("usd", "eur", "jpy", "aud", "cad", "gbp")})
_UNIT_DISPLAY.update({scale + "_" + currency: label + " " + currency.upper()
    for scale, label in (("thousand", "Nghìn"), ("million", "Triệu"), ("billion", "Tỷ"))
    for currency in ("vnd", "usd", "eur", "jpy", "aud", "cad", "gbp")})
_NUMERIC_CELL = re.compile(r"(?:[+\-−–]?\d[\d.,]*(?:[ \u00a0]\d{3})*|\(\d[\d.,]*(?:[ \u00a0]\d{3})*\))\s*%?")

SYSTEM_PROMPT = COMMON_SYSTEM_PROMPT + "\n\n" + """Chỉ trả JSON với chính xác status, claims, calculation.
ANSWER: claims gồm các đối tượng text/source_ids theo citation index; calculation=null.
ABSTAIN: claims=[], calculation=null khi không đủ nguồn.
CALCULATION: claims=[]; calculation chỉ có operation, operands, round_decimal_places.
Nếu câu hỏi cần thực hiện phép tính mới, phải chọn CALCULATION; không tự tính rồi đặt số kết quả trong ANSWER claims.
ANSWER dành cho tra cứu/so sánh trực tiếp/narrative, không thay backend arithmetic.
Chọn operation trong growth_rate, difference, ratio_percentage, margin,
share_percentage, ratio, sum, average. Mỗi operand chỉ có role và source_id của
ô dữ liệu số canonical table_cell có thật trong input. Không cung cấp scalar,
value, result, formula, quote, đơn vị hoặc kỳ tự khai. Backend lấy số từ đúng ô,
giữ dấu và tính Decimal; backend tự render kết quả và citation. Không đổi chi phí
âm thành số dương, không dùng abs hoặc coi ô trống/dấu gạch/dấu chấm là 0.
growth_rate=(current-previous)/previous*100; difference=current-previous;
ratio_percentage=numerator/denominator*100; ratio=numerator/denominator;
margin=profit/revenue*100; share_percentage=part/total*100.
Binary operands phải có đúng hai role theo thứ tự công thức trên. sum/average cần
2..20 ô khác nhau và role khác nhau. Không dùng mã số, năm tiêu đề, prose làm số.
round_decimal_places=null dùng mặc định backend (ratio và phép phần trăm 2 chữ
số; sum/difference/average giữ kết quả), hoặc số nguyên 0..8 theo yêu cầu câu hỏi.
Đúng số học chưa chứng minh đúng chỉ tiêu/kỳ/phạm vi/đơn vị hoặc yêu cầu câu hỏi.
Không tự tuyên bố human acceptance. Không markdown hoặc field ngoài schema.
""".strip()

RESPONSE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["status", "claims", "calculation"],
    "properties": {
        "status": {"type": "string", "enum": ["ANSWER", "CALCULATION", "ABSTAIN"]},
        "claims": deepcopy(ID_RESPONSE_SCHEMA["properties"]["claims"]),
        "calculation": {"anyOf": [{"type": "null"}, {
            "type": "object", "additionalProperties": False,
            "required": ["operation", "operands", "round_decimal_places"],
            "properties": {
                "operation": {"type": "string", "enum": list(OPERATIONS)},
                "operands": {"type": "array", "minItems": 2, "maxItems": 20,
                    "items": {"type": "object", "additionalProperties": False,
                        "required": ["role", "source_id"], "properties": {
                            "role": {"type": "string", "minLength": 1, "maxLength": 80},
                            "source_id": {"type": "string", "minLength": 1, "maxLength": 500}}}},
                "round_decimal_places": {"anyOf": [{"type": "null"},
                    {"type": "integer", "minimum": 0, "maximum": 8}]},
            }}]},
    },
}


def build_decimal_request(prepared):
    """Preserve Stage A evidence bytes; change only proposal instruction/schema."""
    body = build_id_request(prepared)
    body["systemInstruction"] = {"parts": [{"text": SYSTEM_PROMPT}]}
    body["generationConfig"]["responseFormat"]["text"]["schema"] = deepcopy(RESPONSE_SCHEMA)
    return body


@lru_cache(maxsize=1)
def load_verified_decimal_backend():
    """Verify package once per process and load only exact formula/parser closures."""
    from finagent_v11.frozen_reference_r5 import _frozen_imports, verify_frozen_package
    project = Path(__file__).resolve().parents[2]
    root, pins = verify_frozen_package(project)
    with _frozen_imports(root, pins):
        module = importlib.import_module("finagent.calculation.constraints")
        context = module.constraint_context({}, {}, {}, {})
        if set(context["formula_registry"]) != set(OPERATIONS):
            raise ValueError("FROZEN_OPERATION_REGISTRY_DRIFT")
        result = {key: context[key] for key in
                  ("parse_decimal", "execute_formula", "rounded_result", "formula_registry")}
        result["provenance"] = {"classification": CLASSIFICATION,
            "frozen_package_root": str(root), "frozen_package_pins": dict(pins),
            "source_provenance": deepcopy(module.SOURCE_PROVENANCE), "planner_executed": False,
            "arithmetic_context_override": {"precision": 50, "rounding": "ROUND_HALF_UP"}}
    return result


def _require(condition, code):
    if not condition:
        raise ValueError(code)


def _fold(value):
    value = unicodedata.normalize("NFD", str(value).lower().replace("đ", "d"))
    return " ".join("".join(char for char in value if unicodedata.category(char) != "Mn").split())


def _unknown(reason):
    return {"status": "UNRESOLVED", "value": None, "reason": reason, "witnesses": []}


def _source_state(identity, dimension, prepared):
    context = prepared.get("source_context_states", {})
    _require(type(context) is dict, "INVALID_SOURCE_CONTEXT_MAPPING")
    item = context.get(identity, {})
    _require(type(item) is dict, "INVALID_SOURCE_CONTEXT_STATE")
    if dimension not in item:
        return _unknown("MISSING_SOURCE_" + dimension.upper() + "_WITNESS")
    state = item[dimension]
    _require(type(state) is dict and state.get("status") in {"VERIFIED", "UNRESOLVED", "CONTRADICTED"},
             "INVALID_SOURCE_CONTEXT_STATE")
    _bounded_json(state, max_chars=1000000, max_nodes=20000)
    witnesses = state.get("witnesses", [])
    _require(type(witnesses) is list, "INVALID_SOURCE_CONTEXT_WITNESSES")
    for witness in witnesses:
        _require(type(witness) is dict, "INVALID_SOURCE_CONTEXT_WITNESS")
        source = prepared["source_catalog"].get(witness.get("source_unit_id"))
        _require(source is not None and witness.get("exact_quote") == source["text"]
            and witness.get("page") == source["page"], "SOURCE_CONTEXT_WITNESS_OUTSIDE_INPUT_OR_DRIFT")
        if "source_document_id" in witness:
            _require(witness["source_document_id"] == prepared["source_document_id"], "SOURCE_CONTEXT_DOCUMENT_DRIFT")
    _require(state["status"] != "VERIFIED" or bool(witnesses) and state.get("value") is not None,
             "VERIFIED_CONTEXT_WITHOUT_SOURCE_WITNESS")
    result = deepcopy(state)
    result.setdefault("value", None)
    result.setdefault("reason", "SOURCE_CONTEXT_STATE")
    result.setdefault("witnesses", [])
    return result


def _proposal_error(calculation):
    _require(type(calculation) is dict and set(calculation) == {"operation", "operands", "round_decimal_places"},
             "INVALID_CALCULATION_FIELDS")
    operation, rows, places = (calculation[key] for key in ("operation", "operands", "round_decimal_places"))
    _require(type(operation) is str and operation in OPERATIONS, "UNSUPPORTED_OPERATION")
    _require(places is None or type(places) is int and 0 <= places <= 8, "INVALID_ROUNDING")
    _require(type(rows) is list and 2 <= len(rows) <= 20, "INVALID_OPERAND_COUNT")
    for row in rows:
        _require(type(row) is dict and set(row) == {"role", "source_id"}, "INVALID_OPERAND_FIELDS")
        _require(type(row["role"]) is str and bool(row["role"].strip()) and len(row["role"]) <= 80,
                 "INVALID_OPERAND_ROLE")
        _require(type(row["source_id"]) is str and 1 <= len(row["source_id"]) <= 500, "INVALID_OPERAND_SOURCE_ID")
    _require(len({row["role"] for row in rows}) == len(rows), "DUPLICATE_OPERAND_ROLE")
    _require(len({row["source_id"] for row in rows}) == len(rows), "DUPLICATE_OPERAND_SOURCE_ID")
    if operation in ROLE_PAIRS:
        _require(tuple(row["role"] for row in rows) == ROLE_PAIRS[operation], "INVALID_ORDERED_BINARY_ROLES")


def _source_cell(identity, prepared):
    source = prepared["source_catalog"].get(identity)
    _require(type(source) is dict, "OPERAND_SOURCE_ID_NOT_IN_INPUT")
    _require(source.get("source_type") == "table_cell" and source.get("locator_precision") == "CELL"
        and source.get("cell_id") == identity and source.get("source_id") == identity,
        "OPERAND_NOT_CANONICAL_NUMERIC_CELL")
    table = source.get("table_id")
    _require(type(table) is str and bool(table) and type(source.get("row")) is int and source["row"] >= 0
             and type(source.get("col")) is int and source["col"] >= 0, "OPERAND_LOCATOR_INVALID")
    cells = [row for row in prepared["source_catalog"].values()
             if row.get("table_id") == table and row.get("locator_precision") == "CELL"]
    coordinates = [(row["row"], row["col"]) for row in cells]
    _require(len(coordinates) == len(set(coordinates)), "DUPLICATE_CANONICAL_CELL_COORDINATES")
    _require(all(row["page"] == source["page"] for row in cells), "TABLE_PAGE_LOCATOR_CONFLICT")
    # Ownership comes from actual canonical row/column records, never question text.
    code_headers = {"ma", "ma so", "code", "stt", "so thu tu", "row code", "item code"}
    above = [row for row in cells if row["row"] < source["row"] and row["col"] == source["col"]]
    _require(not any(_fold(row["text"]).strip(" :") in code_headers for row in above), "OPERAND_IS_IDENTIFIER_COLUMN")
    row_cells = [row for row in cells if row["row"] == source["row"]]
    header_labels = code_headers | {"chi tieu", "noi dung", "khoan muc", "metric", "item", "description"}
    _require(not any(_fold(row["text"]).strip(" :") in header_labels for row in row_cells), "OPERAND_IS_HEADER_ROW")
    left = [row for row in row_cells if row["col"] < source["col"] and re.search(r"[^\W\d_]", row["text"], re.UNICODE)]
    _require(bool(left), "OPERAND_DATA_ROW_NOT_SOURCE_WITNESSED")
    _require(not any(re.search(r"\b(?:don vi tinh|unit of measure)\b", _fold(row["text"])) for row in left),
             "OPERAND_IS_UNIT_DECLARATION_ROW")
    if "evidence_payload" in prepared:
        index = prepared["evidence_payload"].get("citation_index", [])
        visible = [row for row in index if row.get("source_id") == identity]
        _require(len(visible) == 1 and all(visible[0].get(key) == source.get(key)
            for key in ("source_type", "page", "table_id", "row", "col")), "OPERAND_INPUT_INDEX_LOCATOR_DRIFT")
        if "text" in visible[0]:
            _require(visible[0]["text"] == source["text"], "OPERAND_INPUT_INDEX_TEXT_DRIFT")
    return source


def _number(source, unit, parse_decimal):
    raw = source["text"]
    _require(len(raw) <= MAX_NUMERIC_CHARS and bool(_NUMERIC_CELL.fullmatch(raw.strip())), "SOURCE_CELL_NOT_WHOLE_NUMERIC")
    text = raw.strip().replace("−", "-").replace("–", "-")
    if " " in text.rstrip(" %") or "\u00a0" in text:
        compact = text.strip("()%+- ").replace("\u00a0", " ")
        _require(bool(re.fullmatch(r"\d{1,3}(?: \d{3})+(?:[.,]\d+)?", compact)), "INVALID_NUMERIC_SPACE_GROUPING")
    native_unit = unit["value"] if unit["status"] == "VERIFIED" else None
    if raw.strip().endswith("%"):
        _require(native_unit in (None, "percent", "%"), "CELL_PERCENT_CONTRADICTS_PRESENTATION_UNIT")
        numeric_unit = "%"
    else:
        numeric_unit = "%" if native_unit == "percent" else native_unit
    # Both legacy parsers apply unary minus for parentheses; that operation uses
    # Decimal context. Parse with enough precision to preserve every source digit
    # before entering the separately declared arithmetic precision of 50.
    with localcontext() as parsing:
        parsing.prec = max(50, len(text) + 10)
        strict = _numeric(text, numeric_unit)
        _require(strict is not None, "SOURCE_NUMERIC_AMBIGUOUS_OR_INVALID")
        number = Decimal(strict)
        frozen = parse_decimal(text)
    _require(type(frozen) is Decimal and frozen.is_finite() and number.is_finite() and number == frozen,
             "SOURCE_NUMERIC_PARSERS_DISAGREE")
    return number


def execute_proposal(calculation, prepared, *, executor, rounded_result, formula_registry, parse_decimal):
    """Pure arithmetic proposal boundary; result never means semantic acceptance."""
    trace = {"classification": CLASSIFICATION, "operation": None, "operands": [], "formula": None,
        "result": None, "unrounded_result": None, "result_unit": None, "result_unit_display": None, "rounding": None,
        "arithmetic_status": "NOT_EXECUTED", "executor_status": None, "errors": [],
        "semantic_verified": False, "human_review_required": True, "automatic_release_authorized": False}
    try:
        validate_prepared_input(prepared)
        _bounded_json(calculation, max_chars=200000)
        _proposal_error(calculation)
        operation = calculation["operation"]
        trace["operation"] = operation
        _require(operation in formula_registry, "FROZEN_FORMULA_REGISTRY_MISSING_OPERATION")
        trace["formula"] = formula_registry[operation]
        values = []
        with localcontext() as ctx:
            ctx.prec, ctx.rounding = 50, ROUND_HALF_UP
            for operand in calculation["operands"]:
                identity = operand["source_id"]
                source = _source_cell(identity, prepared)
                states = {dimension: _source_state(identity, dimension, prepared)
                          for dimension in ("unit", "period", "scope")}
                row = {"role": operand["role"], "source_id": identity, "raw_text": source["text"],
                       "decimal_value": None, "locator": {key: deepcopy(source.get(key)) for key in
                           ("source_document_id", "page", "table_id", "row", "col", "cell_id", "grounding")}, **states}
                trace["operands"].append(row)
                _require(not any(state["status"] == "CONTRADICTED" for state in states.values()), "SOURCE_CONTEXT_CONTRADICTED")
                number = _number(source, states["unit"], parse_decimal)
                row["decimal_value"] = format(number, "f")
                values.append({"role": operand["role"], "value": number, "evidence_id": identity})
            units = {row["unit"]["value"] for row in trace["operands"] if row["unit"]["status"] == "VERIFIED"}
            _require(len(units) <= 1, "INCOMPATIBLE_SOURCE_UNITS_NO_IMPLICIT_CONVERSION")
            if operation in PERCENT_OPERATIONS:
                trace["result_unit"] = "%"
            elif operation == "ratio":
                trace["result_unit"] = "lần"
            elif all(row["unit"]["status"] == "VERIFIED" for row in trace["operands"]):
                trace["result_unit"] = next(iter(units), None)
            trace["result_unit_display"] = _UNIT_DISPLAY.get(trace["result_unit"])
            result, status = executor(operation=operation, operands=values)
            trace["executor_status"] = status
            _require(status == "success" and type(result) is Decimal and result.is_finite(),
                     "EXECUTOR_DID_NOT_RETURN_FINITE_SUCCESS")
            trace["unrounded_result"] = format(result, "f")
            places = calculation["round_decimal_places"]
            trace["rounding"] = {"decimal_places": places, "policy": "FROZEN_OPERATION_DEFAULT" if places is None
                else "MODEL_PROPOSED_BOUNDED_OVERRIDE", "mode": "ROUND_HALF_UP", "precision": 50}
            result = rounded_result(operation, result) if places is None else result.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
            _require(type(result) is Decimal and result.is_finite(), "ROUNDED_RESULT_NOT_FINITE")
            trace["result"] = format(result, "f")
            trace["arithmetic_status"] = "ARITHMETIC_VERIFIED_CONTEXT_UNRESOLVED" if any(
                row[dimension]["status"] != "VERIFIED" for row in trace["operands"]
                for dimension in ("unit", "period", "scope")) else "ARITHMETIC_VERIFIED_SEMANTICS_UNVERIFIED"
    except (ValueError, TypeError, KeyError, InvalidOperation, ArithmeticError) as exc:
        trace["errors"].append({"code": str(exc) if isinstance(exc, ValueError) else "DECIMAL_BOUNDARY_" + type(exc).__name__})
        trace["result"] = None
        trace["arithmetic_status"] = "NOT_EXECUTED"
    return trace


def _raw_snapshot(raw):
    if type(raw) is str:
        return raw
    try:
        _bounded_json(raw, max_chars=200000)
    except (ValueError, TypeError, RecursionError, OverflowError):
        # Preserve rejected deep/oversized input without recursively copying it.
        # The boundary never mutates this diagnostic reference.
        return raw
    return deepcopy(raw)


def _invalid(raw, code, trace=None):
    return {"contract_version": CONTRACT_VERSION, "classification": CLASSIFICATION,
        "status": "CITATION_INVALID_DRAFT", "answer_text": "", "claims": [], "citations": [],
        "citation_validation": {"valid": False, "status": "CITATION_INVALID_DRAFT", "errors": [{"code": code}],
            "resolved_citations": [], "semantic_answer_verified": False},
        "raw_model_output": _raw_snapshot(raw), "calculation_trace": trace,
        "semantic_answer_verified": False, "human_review_required": True, "automatic_release_authorized": False}


def parse_decimal_answer(raw, prepared):
    """Parse exact typed proposals and materialize only backend arithmetic text."""
    try:
        validate_prepared_input(prepared)
        if type(raw) is str:
            _require(len(raw) <= 200000, "RESPONSE_CHARACTER_LIMIT")
            parsed = json.loads(raw, object_pairs_hook=_pairs, parse_constant=_reject_constant)
        else:
            _bounded_json(raw, max_chars=200000)
            parsed = deepcopy(raw)
        _bounded_json(parsed, max_chars=200000)
        _require(type(parsed) is dict and set(parsed) == {"status", "claims", "calculation"}, "INVALID_RESPONSE_FIELDS")
        status = parsed["status"]
        _require(type(status) is str and status in {"ANSWER", "ABSTAIN", "CALCULATION"}, "INVALID_STATUS")
        if status in {"ANSWER", "ABSTAIN"}:
            _require(parsed["calculation"] is None, "NONCALCULATION_WITH_PROPOSAL")
            _require(status != "ABSTAIN" or parsed["claims"] == [], "ABSTENTION_CLAIMS_MUST_BE_EMPTY")
            result = parse_id_answer({"status": status, "claims": parsed["claims"]}, prepared)
            result.update(contract_version=CONTRACT_VERSION, classification=CLASSIFICATION,
                          raw_model_output=deepcopy(raw), calculation_trace=None)
            return result
        _require(parsed["claims"] == [], "CALCULATION_CLAIMS_MUST_BE_EMPTY")
        _proposal_error(parsed["calculation"])
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        return _invalid(raw, str(exc) if isinstance(exc, ValueError) else "INVALID_RESPONSE_JSON_OR_SCHEMA")
    try:
        backend = load_verified_decimal_backend()
        trace = execute_proposal(parsed["calculation"], prepared, executor=backend["execute_formula"],
            rounded_result=backend["rounded_result"], formula_registry=backend["formula_registry"],
            parse_decimal=backend["parse_decimal"])
        trace["backend_provenance"] = deepcopy(backend["provenance"])
    except (ValueError, ImportError, OSError) as exc:
        result = _invalid(raw, "FROZEN_BACKEND_UNAVAILABLE:" + type(exc).__name__)
        result["status"] = "NEEDS_REVIEW"
        return result
    if trace["result"] is None:
        result = _invalid(raw, "CALCULATION_NOT_EXECUTABLE", trace)
        result["status"] = "NEEDS_REVIEW"
        return result
    unit = " " + trace["result_unit_display"] if trace["result_unit_display"] else ""
    detail = "; ".join(row["role"] + "=" + row["decimal_value"] + " [" + row["source_id"] + "]" for row in trace["operands"])
    text = "Kết quả: " + trace["result"] + unit + ". Công thức: " + trace["formula"] + ". Đầu vào: " + detail + "."
    result = parse_id_answer({"status": "ANSWER", "claims": [{"text": text,
        "source_ids": [row["source_id"] for row in trace["operands"]]}]}, prepared)
    result.update(contract_version=CONTRACT_VERSION, classification=CLASSIFICATION,
                  raw_model_output=deepcopy(raw), calculation_trace=trace)
    return result
