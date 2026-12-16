"""Source-generic subtotal permission and witnessed context rendering for M2/B.

V1 remains immutable. Operation registry, source-number parser, signs, Decimal
precision/rounding and source-ID response schema are reused. The only operand
extension is a strictly proved anonymous subtotal in a simple rectangular table:
all numeric columns must equal the sum of contiguous labelled component rows.
No question, QA identifier, Gold value or company name participates in that rule.
"""
from copy import deepcopy
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from html import unescape
from html.parser import HTMLParser
import json
import re

try:
    from scripts import source_decimal_contract_v1 as v1
except ImportError:
    import source_decimal_contract_v1 as v1

CONTRACT_VERSION = "source_decimal_contract_v2"
CLASSIFICATION = "SOURCE_ID_DECIMAL_WITH_WITNESSED_ANONYMOUS_SUBTOTAL_AND_CONTEXT"
OPERATIONS = v1.OPERATIONS
ROLE_PAIRS = v1.ROLE_PAIRS
PERCENT_OPERATIONS = v1.PERCENT_OPERATIONS
RESPONSE_SCHEMA = deepcopy(v1.RESPONSE_SCHEMA)
SYSTEM_PROMPT = v1.SYSTEM_PROMPT
load_verified_decimal_backend = v1.load_verified_decimal_backend
build_decimal_request = v1.build_decimal_request


def _require(condition, code):
    v1._require(condition, code)


def _plain(text):
    return " ".join(unescape(re.sub(r"<[^>]*>", " ", text)).split())


def _unit_only_header(text):
    """A presentation unit, by itself, is not an axis heading."""
    folded = v1._fold(_plain(text)).strip(" :")
    for prefix in ("don vi tinh", "don vi", "unit of measure", "unit"):
        if folded.startswith(prefix):
            folded = folded[len(prefix):].strip(" :")
            break
    units = {v1._fold(v).strip(" :") for v in v1._UNIT_DISPLAY.values()}
    units.update({"vnd", "vnd.", "dong", "usd", "eur", "%", "co phieu", "shares"})
    return folded in units


class _SimpleTable(HTMLParser):
    """Reject spans/nesting rather than guess canonical coordinate ownership."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows, self.row, self.cell = [], None, None
        self.tables = 0
        self.depth = 0
        self.invalid = False

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == "table":
            self.tables += 1
            self.depth += 1
            self.invalid |= self.depth != 1
        elif tag == "tr":
            self.invalid |= self.depth != 1 or self.row is not None or self.cell is not None
            self.row = []
        elif tag in {"td", "th"}:
            self.invalid |= self.row is None or self.cell is not None
            self.invalid |= any(k.lower() in {"colspan", "rowspan"} and str(val) != "1" for k, val in attrs)
            self.cell = []
        elif tag == "br" and self.cell is not None:
            self.cell.append(" ")

    def handle_data(self, text):
        if self.cell is not None:
            self.cell.append(text)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in {"td", "th"}:
            if self.cell is None or self.row is None:
                self.invalid = True
            else:
                self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr":
            if self.row is None or self.cell is not None:
                self.invalid = True
            else:
                self.rows.append(self.row)
            self.row = None
        elif tag == "table":
            self.depth -= 1
            self.invalid |= self.depth != 0


def _index_proof(identity, source, prepared):
    if "evidence_payload" not in prepared:
        return
    visible = [x for x in prepared["evidence_payload"].get("citation_index", []) if x.get("source_id") == identity]
    _require(len(visible) == 1 and all(visible[0].get(k) == source.get(k)
        for k in ("source_type", "page", "table_id", "row", "col")), "OPERAND_INPUT_INDEX_LOCATOR_DRIFT")
    if "text" in visible[0]:
        _require(visible[0]["text"] == source["text"], "OPERAND_INPUT_INDEX_TEXT_DRIFT")


def _anonymous_subtotal(identity, prepared, parse_decimal):
    """Return immutable source + structural/sum proof, never a synthetic label."""
    cat = prepared["source_catalog"]
    source = cat[identity]  # All v1 checks before missing-row-label already passed.
    table_id, row, col = source["table_id"], source["row"], source["col"]
    _require(row >= 3 and col > 0, "ANONYMOUS_SUBTOTAL_NOT_BODY_VALUE")
    blocks = [s for s in cat.values() if s.get("source_type") == "table"
              and s.get("table_id") == table_id and s.get("page") == source["page"]]
    _require(bool(blocks), "ANONYMOUS_SUBTOTAL_TABLE_STRUCTURE_MISSING")
    blocks.sort(key=lambda s: (s.get("source_id") != table_id, s.get("source_id", "")))
    structure = blocks[0]
    parser = _SimpleTable()
    parser.feed(structure["text"])
    parser.close()
    rows = parser.rows
    _require(not parser.invalid and parser.tables == 1 and parser.depth == 0 and parser.row is None
             and parser.cell is None and 4 <= len(rows) <= 5000,
             "ANONYMOUS_SUBTOTAL_COMPLEX_OR_INVALID_TABLE")
    width = len(rows[0])
    _require(2 <= width <= 21 and all(len(r) == width for r in rows)
             and row < len(rows) and col < width, "ANONYMOUS_SUBTOTAL_NONRECTANGULAR_TABLE")
    cells = {(s["row"], s["col"]): s for s in cat.values()
             if s.get("table_id") == table_id and s.get("locator_precision") == "CELL"}
    # Every nonempty HTML cell must resolve to exactly the actual canonical cell;
    # empty cells are normally omitted from the visible source-ID catalog.
    for r, line in enumerate(rows):
        for c, text in enumerate(line):
            cell = cells.get((r, c))
            _require(not text or cell is not None and _plain(cell["text"]) == text,
                     "ANONYMOUS_SUBTOTAL_STRUCTURE_CELL_DRIFT")
            _require(text or cell is None or not _plain(cell["text"]),
                     "ANONYMOUS_SUBTOTAL_STRUCTURE_CELL_DRIFT")
    _require(rows[row][0] == "" and all(rows[row][c] for c in range(1, width)),
             "ANONYMOUS_SUBTOTAL_ROW_NOT_ANONYMOUS_NUMERIC")
    components = []
    forbidden_labels = {"ma", "ma so", "code", "stt", "so thu tu", "row code", "item code",
                        "chi tieu", "noi dung", "khoan muc", "metric", "item", "description", "nam", "year"}
    # An adjacent anonymous row, separator, unit row or header terminates the run.
    for previous in range(row - 1, -1, -1):
        label = rows[previous][0]
        if not label or not re.search(r"[^\W\d_]", label, re.UNICODE):
            break
        _require(v1._fold(label).strip(" :") not in forbidden_labels
                 and not re.match(r"^(?:ma so|mau so|stt|year|nam)\b", v1._fold(label)),
                 "ANONYMOUS_SUBTOTAL_COMPONENT_IS_IDENTIFIER_OR_HEADER")
        # Stop at header/unit rows, but never reinterpret an ambiguous body cell.
        if not all(v1._NUMERIC_CELL.fullmatch(rows[previous][c].strip()) for c in range(1, width)):
            break
        components.append(previous)
        _require(len(components) <= 20, "ANONYMOUS_SUBTOTAL_COMPONENT_BUDGET")
    components.reverse()
    _require(len(components) >= 2 and components[0] >= 1,
             "ANONYMOUS_SUBTOTAL_COMPONENT_WITNESSES_MISSING")
    unit_ids, header_ids, component_ids, subtotal_ids = [], [], [], []
    units = set()
    for c in range(1, width):
        subtotal = cells[(row, c)]
        unit = v1._source_state(subtotal["source_id"], "unit", prepared)
        _require(unit["status"] == "VERIFIED" and unit.get("value") in v1._UNIT_DISPLAY,
                 "ANONYMOUS_SUBTOTAL_SOURCE_UNIT_UNVERIFIED")
        units.add(unit["value"])
        unit_ids.extend(w["source_unit_id"] for w in unit["witnesses"])
        # A real axis header must be visible above the component run; unit alone
        # does not prove that a column is a data axis rather than an identifier.
        candidates = [cells[(r, c)] for r in range(components[0]) if (r, c) in cells
                      and rows[r][c] and not _unit_only_header(rows[r][c])]
        _require(bool(candidates), "ANONYMOUS_SUBTOTAL_AXIS_HEADER_MISSING")
        header_ids.extend(s["source_id"] for s in candidates)
        values = []
        for r in components:
            item = cells[(r, c)]
            item_unit = v1._source_state(item["source_id"], "unit", prepared)
            _require(item_unit["status"] == "VERIFIED" and item_unit["value"] == unit["value"],
                     "ANONYMOUS_SUBTOTAL_COMPONENT_UNIT_UNVERIFIED_OR_MISMATCHED")
            values.append(v1._number(item, item_unit, parse_decimal))
            component_ids.append(item["source_id"])
        expected = v1._number(subtotal, unit, parse_decimal)
        # Keep enough precision to prove the source sum exactly, independently
        # of the separately unchanged arithmetic executor precision of fifty.
        with localcontext() as ctx:
            ctx.prec = max(50, sum(len(x.as_tuple().digits) for x in values) + len(components) + 5)
            _require(sum(values, Decimal(0)) == expected, "ANONYMOUS_SUBTOTAL_SOURCE_SUM_NOT_PROVED")
        subtotal_ids.append(subtotal["source_id"])
    _require(len(units) == 1, "ANONYMOUS_SUBTOTAL_CROSS_COLUMN_UNIT_CONFLICT")
    _index_proof(identity, source, prepared)
    return source, {"rule": "RECTANGULAR_ANONYMOUS_ROW_SUMS_CONTIGUOUS_LABELLED_ROWS_IN_ALL_NUMERIC_COLUMNS",
        "table_source_id": structure["source_id"], "table_id": table_id, "row": row,
        "component_rows": components, "verified_columns": list(range(1, width)),
        "subtotal_source_ids": subtotal_ids, "component_source_ids": component_ids,
        "axis_header_source_ids": list(dict.fromkeys(header_ids)),
        "unit_witness_source_ids": list(dict.fromkeys(unit_ids)),
        "canonical_coordinates_and_text_match_source_table": True,
        "semantic_metric_identity_verified": False}


def _source_cell_with_proof(identity, prepared, parse_decimal):
    try:
        return v1._source_cell(identity, prepared), None
    except ValueError as error:
        if str(error) != "OPERAND_DATA_ROW_NOT_SOURCE_WITNESSED":
            raise
        return _anonymous_subtotal(identity, prepared, parse_decimal)


def execute_proposal(calculation, prepared, *, executor, rounded_result, formula_registry, parse_decimal):
    """V1 arithmetic boundary; only the source-row proof callback is extended."""
    trace = {"classification": CLASSIFICATION, "operation": None, "operands": [], "formula": None,
        "result": None, "unrounded_result": None, "result_unit": None, "result_unit_display": None, "rounding": None,
        "arithmetic_status": "NOT_EXECUTED", "executor_status": None, "errors": [],
        "semantic_verified": False, "human_review_required": True, "automatic_release_authorized": False,
        "anonymous_subtotal_source_proofs": {}}
    try:
        v1.validate_prepared_input(prepared)
        v1._bounded_json(calculation, max_chars=200000)
        v1._proposal_error(calculation)
        operation = calculation["operation"]
        trace["operation"] = operation
        _require(operation in formula_registry, "FROZEN_FORMULA_REGISTRY_MISSING_OPERATION")
        trace["formula"] = formula_registry[operation]
        values = []
        with localcontext() as ctx:
            ctx.prec, ctx.rounding = 50, ROUND_HALF_UP
            for operand in calculation["operands"]:
                identity = operand["source_id"]
                source, proof = _source_cell_with_proof(identity, prepared, parse_decimal)
                if proof is not None:
                    trace["anonymous_subtotal_source_proofs"][identity] = proof
                states = {dimension: v1._source_state(identity, dimension, prepared)
                          for dimension in ("unit", "period", "scope")}
                item = {"role": operand["role"], "source_id": identity, "raw_text": source["text"],
                    "decimal_value": None, "locator": {key: deepcopy(source.get(key)) for key in
                        ("source_document_id", "page", "table_id", "row", "col", "cell_id", "grounding")}, **states}
                trace["operands"].append(item)
                _require(not any(s["status"] == "CONTRADICTED" for s in states.values()), "SOURCE_CONTEXT_CONTRADICTED")
                number = v1._number(source, states["unit"], parse_decimal)
                item["decimal_value"] = format(number, "f")
                values.append({"role": operand["role"], "value": number, "evidence_id": identity})
            units = {r["unit"]["value"] for r in trace["operands"] if r["unit"]["status"] == "VERIFIED"}
            _require(len(units) <= 1, "INCOMPATIBLE_SOURCE_UNITS_NO_IMPLICIT_CONVERSION")
            if operation in PERCENT_OPERATIONS:
                trace["result_unit"] = "%"
            elif operation == "ratio":
                trace["result_unit"] = "lần"
            elif all(r["unit"]["status"] == "VERIFIED" for r in trace["operands"]):
                trace["result_unit"] = next(iter(units), None)
            trace["result_unit_display"] = v1._UNIT_DISPLAY.get(trace["result_unit"])
            result, status = executor(operation=operation, operands=values)
            trace["executor_status"] = status
            _require(status == "success" and type(result) is Decimal and result.is_finite(), "EXECUTOR_DID_NOT_RETURN_FINITE_SUCCESS")
            trace["unrounded_result"] = format(result, "f")
            places = calculation["round_decimal_places"]
            trace["rounding"] = {"decimal_places": places, "policy": "FROZEN_OPERATION_DEFAULT" if places is None
                else "MODEL_PROPOSED_BOUNDED_OVERRIDE", "mode": "ROUND_HALF_UP", "precision": 50}
            result = rounded_result(operation, result) if places is None else result.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
            _require(type(result) is Decimal and result.is_finite(), "ROUNDED_RESULT_NOT_FINITE")
            trace["result"] = format(result, "f")
            trace["arithmetic_status"] = "ARITHMETIC_VERIFIED_CONTEXT_UNRESOLVED" if any(
                r[d]["status"] != "VERIFIED" for r in trace["operands"] for d in ("unit", "period", "scope")) else "ARITHMETIC_VERIFIED_SEMANTICS_UNVERIFIED"
    except (ValueError, TypeError, KeyError, InvalidOperation, ArithmeticError) as error:
        trace["errors"].append({"code": str(error) if isinstance(error, ValueError) else "DECIMAL_BOUNDARY_" + type(error).__name__})
        trace["result"] = None
        trace["arithmetic_status"] = "NOT_EXECUTED"
    return trace


def _context_value(state, *, unit=False):
    if state["status"] != "VERIFIED":
        return "UNRESOLVED[" + state.get("reason", "SOURCE_CONTEXT_UNRESOLVED") + "]"
    value = state["value"]
    if unit:
        return v1._UNIT_DISPLAY.get(value, str(value))
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def render_trace(trace):
    """All added context is read from source states, never copied from query."""
    unit = " " + trace["result_unit_display"] if trace["result_unit_display"] else " [đơn vị kết quả UNRESOLVED]"
    detail = "; ".join(r["role"] + "=" + r["decimal_value"] + " [" + r["source_id"] + "]" for r in trace["operands"])
    pieces = ["Kết quả: " + trace["result"] + unit + ".", "Công thức: " + trace["formula"] + ".", "Đầu vào: " + detail + "."]
    for dimension, label in (("unit", "Đơn vị nguồn"), ("period", "Kỳ nguồn"), ("scope", "Phạm vi nguồn")):
        pieces.append(label + ": " + "; ".join(r["role"] + "=" + _context_value(r[dimension], unit=dimension == "unit") for r in trace["operands"]) + ".")
    pieces.append("Bản nháp cần human review; phép tính đúng chưa xác minh đúng chỉ tiêu/ngữ nghĩa.")
    return " ".join(pieces)


def citation_source_ids(trace):
    """Cite the actual witnesses for context added by the backend renderer.

    Existing operand-cell citations retain their original order. Context with
    VERIFIED values must carry its exact source witnesses as well; unresolved
    values are explicitly labelled and do not acquire invented source IDs.
    """
    source_ids = [r["source_id"] for r in trace["operands"]]
    for operand in trace["operands"]:
        for dimension in ("unit", "period", "scope"):
            state = operand[dimension]
            if state["status"] == "VERIFIED":
                source_ids.extend(w["source_unit_id"] for w in state["witnesses"])
    return list(dict.fromkeys(source_ids))


def _invalid(raw, code, trace=None):
    result = v1._invalid(raw, code, trace)
    result.update(contract_version=CONTRACT_VERSION, classification=CLASSIFICATION)
    return result


def parse_decimal_answer(raw, prepared):
    """Same strict proposal schema; no automatic question/category routing."""
    try:
        v1.validate_prepared_input(prepared)
        if type(raw) is str:
            _require(len(raw) <= 200000, "RESPONSE_CHARACTER_LIMIT")
            parsed = json.loads(raw, object_pairs_hook=v1._pairs, parse_constant=v1._reject_constant)
        else:
            v1._bounded_json(raw, max_chars=200000)
            parsed = deepcopy(raw)
        v1._bounded_json(parsed, max_chars=200000)
        _require(type(parsed) is dict and set(parsed) == {"status", "claims", "calculation"}, "INVALID_RESPONSE_FIELDS")
        status = parsed["status"]
        _require(type(status) is str and status in {"ANSWER", "ABSTAIN", "CALCULATION"}, "INVALID_STATUS")
        if status in {"ANSWER", "ABSTAIN"}:
            result = v1.parse_decimal_answer(raw, prepared)
            result.update(contract_version=CONTRACT_VERSION, classification=CLASSIFICATION)
            return result
        _require(parsed["claims"] == [], "CALCULATION_CLAIMS_MUST_BE_EMPTY")
        v1._proposal_error(parsed["calculation"])
    except (ValueError, TypeError, KeyError, RecursionError) as error:
        return _invalid(raw, str(error) if isinstance(error, ValueError) else "INVALID_RESPONSE_JSON_OR_SCHEMA")
    try:
        backend = load_verified_decimal_backend()
        trace = execute_proposal(parsed["calculation"], prepared, executor=backend["execute_formula"],
            rounded_result=backend["rounded_result"], formula_registry=backend["formula_registry"], parse_decimal=backend["parse_decimal"])
        trace["backend_provenance"] = deepcopy(backend["provenance"])
    except (ValueError, ImportError, OSError) as error:
        result = _invalid(raw, "FROZEN_BACKEND_UNAVAILABLE:" + type(error).__name__)
        result["status"] = "NEEDS_REVIEW"
        return result
    if trace["result"] is None:
        result = _invalid(raw, "CALCULATION_NOT_EXECUTABLE", trace)
        result["status"] = "NEEDS_REVIEW"
        return result
    source_ids = citation_source_ids(trace)
    # Keep the existing source-ID contract budget. Do not silently drop context
    # witnesses, truncate citation proof, or claim a more permissive contract.
    if len(source_ids) > 20:
        result = _invalid(raw, "CONTEXT_CITATION_BUDGET_EXCEEDED", trace)
        result["status"] = "NEEDS_REVIEW"
        return result
    text = render_trace(trace)
    result = v1.parse_id_answer({"status": "ANSWER", "claims": [{"text": text,
        "source_ids": source_ids}]}, prepared)
    result.update(contract_version=CONTRACT_VERSION, classification=CLASSIFICATION,
        raw_model_output=deepcopy(raw), calculation_trace=trace)
    return result
