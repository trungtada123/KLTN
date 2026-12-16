"""Bounded v1.1 cardinality revision using canonical source row witnesses.

No model, frozen module, question collection, or Gold artifact is imported here.
The caller supplies the exact frozen infer function and inference-only sources.
"""

from copy import deepcopy
from datetime import date
from html.parser import HTMLParser
import re
import unicodedata


RULE_VERSION = "cardinality_source_catalog_v1"
CLASSIFICATION = "V1_1_SOURCE_WITNESSED_CARDINALITY_REVISION_NOT_FROZEN_V1"
_CONJUNCTION_REASONS = {"question_contains_and", "multi_evidence_language"}
_AND = re.compile(r"\bva\b")
_INDEPENDENT_MULTI = re.compile(r"\b(?:lan luot|dong thoi|ca)\b")
_DATE = re.compile(r"\b\d{1,2}[./-]\d{1,2}[./-](?:20)?\d{2}\b")
_CONTEXT_DATE = r"(?P<day>\d{1,2})[./-](?P<month>\d{1,2})[./-](?P<year>20\d{2})"
_DATE_PREFIX = re.compile(r"(?:tai(?: ngay)?|ngay|vao ngay) " + _CONTEXT_DATE)
_REPORT_PREFIX = re.compile(
    r"(?:tren|theo|trong) (?:bang can doi ke toan|bao cao luu chuyen tien te|"
    r"bao cao ket qua (?:kinh doanh|hoat dong kinh doanh)|thuyet minh bao cao tai chinh)"
    r"(?: (?:rieng|hop nhat))?(?: tai(?: ngay)? " + _CONTEXT_DATE + r")?")


class _VisibleText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag == "br":
            self.parts.append(" ")


def _text(value):
    parser = _VisibleText()
    parser.feed(str(value or ""))
    parser.close()
    return " ".join("".join(parser.parts).split())


def _fold(value):
    text = str(value or "").lower().replace("\u0111", "d")
    text = unicodedata.normalize("NFD", text)
    return " ".join("".join(c for c in text if unicodedata.category(c) != "Mn").split())


def _id(cell):
    return cell.get("id", cell.get("cell_id"))


def _tables(tables):
    rows = tables.get("tables", []) if isinstance(tables, dict) else tables
    if not isinstance(rows, list):
        raise ValueError("canonical tables must be a list")
    result, ids = {}, set()
    for table in rows:
        table_id = table.get("table_id")
        if not isinstance(table_id, str) or not table_id or table_id in result:
            raise ValueError("canonical table identity is missing or duplicated")
        cells = {}
        for cell in table.get("cells", []):
            source_id, row, col = _id(cell), cell.get("row"), cell.get("col")
            if (not isinstance(source_id, str) or not source_id or source_id in ids
                    or type(row) is not int or type(col) is not int or row < 0 or col < 0
                    or (row, col) in cells):
                raise ValueError("canonical cell identity or coordinates are invalid")
            ids.add(source_id)
            cells[row, col] = cell
        result[table_id] = (table, cells)
    return result


def build_source_catalog(candidates, tables):
    """Return exact row-label witnesses, not aliases or question-to-answer links.

    Each label must literally resolve to one canonical description cell left of
    the candidate's own source cell. Non-compound labels are retained so a second
    requested metric cannot disappear just because it is separated by a comma.
    Period-specific candidates may share a description; all witnesses are kept.
    """
    sources = _tables(tables)
    verified, unverified = {}, []
    for candidate in candidates:
        label = candidate.get("row_label")
        if not isinstance(label, str) or not any(char.isalpha() for char in label):
            continue
        if candidate.get("candidate_type") != "table_cell" or candidate.get("candidate_role") != "data_cell":
            continue
        table_id, row, col = (candidate.get(key) for key in ("table_id", "row", "col"))
        issue = {"candidate_id": candidate.get("candidate_id"), "row_label": label,
                 "label_folded": _fold(label)}
        if table_id not in sources or type(row) is not int or type(col) is not int:
            unverified.append(dict(issue, reason="missing_source_coordinates"))
            continue
        table, cells = sources[table_id]
        value_cell = cells.get((row, col))
        if value_cell is None or _id(value_cell) != candidate.get("candidate_id"):
            unverified.append(dict(issue, reason="candidate_source_identity_mismatch"))
            continue
        descriptions = [cell for (r, c), cell in cells.items()
                        if r == row and c < col and _text(cell.get("markdown")) == _text(label)]
        if len(descriptions) != 1:
            unverified.append(dict(issue, reason="description_not_unique_in_source_row"))
            continue
        description = descriptions[0]
        matrix = table.get("matrix_anchor")
        if matrix is not None:
            r, c = description["row"], description["col"]
            if (not isinstance(matrix, list) or r >= len(matrix) or not isinstance(matrix[r], list)
                    or c >= len(matrix[r]) or _text(matrix[r][c]) != _text(label)):
                unverified.append(dict(issue, reason="description_matrix_disagreement"))
                continue
        folded = _fold(label)
        entry = verified.setdefault(folded, {"description": _text(label), "label_folded": folded,
                                            "witnesses": []})
        witness = {"candidate_id": candidate["candidate_id"], "source_document_id": candidate.get("source_document_id"),
                   "table_id": table_id, "row": row, "value_col": col,
                   "description_cell_id": _id(description), "description_col": description["col"],
                   "description_exact_quote": description["markdown"]}
        if witness not in entry["witnesses"]:
            entry["witnesses"].append(witness)
    return {"rule_version": RULE_VERSION, "classification": CLASSIFICATION,
            "entries": [verified[key] for key in sorted(verified)], "unverified": unverified}


def _occurrences(question, label):
    return [(match.start(), match.end()) for match in re.finditer(r"(?<!\w)" + re.escape(label) + r"(?!\w)", question)]


def _period_ambiguity(q, period):
    if len(period.get("years", [])) > 1 or len(period.get("quarters", [])) > 1:
        return True
    if len(period.get("month_periods", [])) > 1 or len(period.get("quarter_year_pairs", [])) > 1:
        return True
    dates = {re.sub(r"[./-]", "/", date) for date in _DATE.findall(q)}
    if len(dates) > 1:
        return True
    return any(left in q and right in q for left, right in (
        ("dau ky", "cuoi ky"), ("dau nam", "cuoi nam"),
        ("ky nay", "ky truoc"), ("nam nay", "nam truoc")))


def _context_delimiter(q, start, end):
    """Permit one closed structural/date context prefix, not an arbitrary list.

    The metric remains source-witnessed. This grammar only classifies its comma
    delimiter; it does not infer a report title, metric alias, scope, or answer.
    """
    before, after = q[:start], q[end:]
    if ";" in before or ";" in after or "," in after:
        return False, None
    if "," not in before:
        return True, None
    if before.count(",") != 1 or not before.rstrip().endswith(","):
        return False, None
    prefix = before.rstrip()[:-1].strip()
    match = _DATE_PREFIX.fullmatch(prefix)
    kind = "validated_date_context"
    if match is None:
        match = _REPORT_PREFIX.fullmatch(prefix)
        kind = "closed_financial_report_context"
    if match is None:
        return False, None
    if match.groupdict().get("year"):
        try:
            date(int(match["year"]), int(match["month"]), int(match["day"]))
        except ValueError:
            return False, None
    return True, {"question_folded_prefix": prefix, "delimiter": ",", "kind": kind,
                  "classification": "STRUCTURAL_CONTEXT_DELIMITER_NOT_METRIC_ALIAS"}


def revise_cardinality_hint(question, original_hint, catalog, *, infer_frozen, calculation_route=False):
    """Suppress only a source-proven internal noun conjunction.

    Other frozen reasons, explicit multiplicity, periods, competing source spans,
    unknown input shapes, and calculation routing are left unchanged. A second
    call to the same frozen infer function determines the counterfactual result;
    this module does not reimplement its target/mode priority rules.
    """
    hint = deepcopy(original_hint)
    audit = {"rule_version": RULE_VERSION, "classification": CLASSIFICATION,
             "status": "UNCHANGED", "reason": None, "original_hint": deepcopy(original_hint),
             "catalog_entry_count": len(catalog.get("entries", [])), "witness": None}

    def unchanged(reason):
        audit["reason"] = reason
        audit["revised_hint"] = deepcopy(hint)
        return hint, audit

    if calculation_route:
        return unchanged("calculation_route_preserved")
    q = _fold(question)
    if (not isinstance(original_hint, dict) or original_hint.get("question") != question
            or original_hint.get("question_folded") != q
            or not isinstance(original_hint.get("reasons"), list)
            or not isinstance(original_hint.get("period_features"), dict)):
        return unchanged("unknown_frozen_hint_shape")
    reasons = original_hint["reasons"]
    if (original_hint.get("target_cardinality") != 2
            or original_hint.get("intent_mode") != "different_row_pair"
            or not reasons or any(reason not in _CONJUNCTION_REASONS for reason in reasons)):
        return unchanged("other_frozen_requirement_preserved")
    if _INDEPENDENT_MULTI.search(q) or _period_ambiguity(q, original_hint["period_features"]):
        return unchanged("independent_multiplicity_or_period_ambiguity")
    for entry in catalog.get("unverified", []):
        if _occurrences(q, entry["label_folded"]):
            return unchanged("matching_label_has_unverified_source")
    matches = []
    for entry in catalog.get("entries", []):
        for start, end in _occurrences(q, entry["label_folded"]):
            matches.append((start, end, entry))
    # A longer exact source description may refine a shorter contained label.
    maximal = [(start, end, entry) for start, end, entry in matches
               if not any(s <= start and e >= end and (s, e) != (start, end) for s, e, _ in matches)]
    if len(maximal) != 1:
        return unchanged("missing_or_competing_source_description_spans")
    start, end, entry = maximal[0]
    punctuation_safe, context_prefix = _context_delimiter(q, start, end)
    if not _AND.search(entry["label_folded"]) or not punctuation_safe:
        return unchanged("unresolved_requirement_outside_source_description")
    conjunctions = list(_AND.finditer(q))
    if not conjunctions or any(not (start <= item.start() and item.end() <= end) for item in conjunctions):
        return unchanged("conjunction_outside_source_description")
    masked = _AND.sub(lambda item: "compoundlink" if start <= item.start() and item.end() <= end else item.group(), q)
    counterfactual = infer_frozen(masked)
    if (counterfactual.get("target_cardinality") != 1
            or counterfactual.get("intent_mode") != "single"
            or counterfactual.get("reasons") != ["default_single"]
            or counterfactual.get("period_features") != original_hint["period_features"]):
        return unchanged("masked_frozen_rule_retains_requirement")
    hint.update(target_cardinality=1, intent_mode="single", reasons=["default_single"])
    audit.update(status="APPLIED", reason="single_source_description_internal_conjunction",
                 suppressed_frozen_reasons=list(reasons), masked_question_folded=masked,
                 masked_frozen_hint=counterfactual,
                 context_prefix=context_prefix,
                 witness={"description": entry["description"], "label_folded": entry["label_folded"],
                          "question_folded_span": [start, end], "source_witnesses": deepcopy(entry["witnesses"])},
                 revised_hint=deepcopy(hint))
    return hint, audit


def infer_source_witnessed_cardinality(question, *, infer_frozen, candidates, tables, calculation_route=False):
    """Compose an exact original inference call with this bounded revision."""
    original = infer_frozen(question)
    if calculation_route:
        catalog = {"entries": [], "unverified": []}
    else:
        catalog = build_source_catalog(candidates, tables)
    return revise_cardinality_hint(question, original, catalog, infer_frozen=infer_frozen,
                                   calculation_route=calculation_route)
