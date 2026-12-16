"""Source-witnessed v1.1 binding, without retrieval or arithmetic changes.

The caller supplies inference-only inputs and the exact frozen operand spec.
This module selects identities, never numbers, formulas, or operation classes.
"""

from copy import deepcopy
from datetime import date
from html.parser import HTMLParser
import re
import unicodedata


RULE_VERSION = "source_metric_binding_v1"
CLASSIFICATION = "V1_1_SOURCE_WITNESSED_BINDING_NOT_FROZEN_V1"
_DATE = re.compile(r"(?<!\d)(\d{1,2})[./-](\d{1,2})[./-](20\d{2})(?!\d)")
_YEAR = re.compile(r"\b20\d{2}\b")
_STATEMENTS = {
    "balance_sheet": r"bang can doi ke toan",
    "cash_flow": r"(?:bao cao )?luu chuyen tien te",
    "income_statement": r"(?:bao cao )?ket qua (?:hoat dong )?kinh doanh",
}


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag in {"br", "p", "div"}:
            self.parts.append(" ")


def visible(value):
    parser = _Text()
    parser.feed(str(value or ""))
    parser.close()
    return " ".join("".join(parser.parts).replace("**", "").split())


def fold(value):
    value = visible(value).lower().replace("\u0111", "d")
    value = unicodedata.normalize("NFD", value)
    return " ".join("".join(c for c in value if unicodedata.category(c) != "Mn").split())


def metric_identity(value):
    value = fold(value)
    # Remove only visibly delimited enumeration, never a financial word.
    value = re.sub(r"^(?:[ivxlcdm]+|[a-z]|\d+)\s*[.)]\s*", "", value)
    value = re.sub(r"^[\-+*]\s*", "", value)
    return value.strip(" :;,.")


def period_features(value):
    text = fold(value)
    dates = []
    for day, month, year in _DATE.findall(text):
        try:
            item = date(int(year), int(month), int(day)).isoformat()
        except ValueError:
            continue
        if item not in dates:
            dates.append(item)
    for day, month, year in re.findall(r"ngay\s+(\d{1,2})\s+thang\s+(\d{1,2})\s+nam\s+(20\d{2})", text):
        try:
            item = date(int(year), int(month), int(day)).isoformat()
        except ValueError:
            continue
        if item not in dates:
            dates.append(item)
    relative = [word for word in ("dau ky", "cuoi ky", "dau nam", "cuoi nam", "nam nay", "nam truoc", "ky nay", "ky truoc")
                if word in text]
    return {"dates": dates, "years": sorted(set(_YEAR.findall(text))),
            "quarters": sorted(set(re.findall(r"\bquy\s*([1-4])\b", text))), "relative": relative,
            "cumulative": bool(re.search(r"\b(?:luy ke|sau thang|6 thang|chin thang|9 thang)\b", text))}


def _period_ok(required, fact):
    actual = fact["period"]
    if required["dates"]:
        return bool(set(required["dates"]) & set(actual["dates"]))
    if required["years"] and not set(required["years"]) & set(actual["years"]):
        return False
    if required["quarters"] and not set(required["quarters"]) & set(actual["quarters"]):
        return False
    if required["relative"] and not set(required["relative"]) & set(actual["relative"]):
        return False
    return True


def _scope(value):
    text = fold(value)
    result = []
    if re.search(r"\bhop nhat\b", text):
        result.append("consolidated")
    if re.search(r"\brieng\b", text):
        result.append("separate")
    return result[0] if len(result) == 1 else None


def _unit(value):
    text = fold(value).replace("vndong", "vnd")
    text = re.sub(r"\bvn\s*d\b", "vnd", text)
    if "trieu" in text and re.search(r"\b(?:vnd|dong)\b", text):
        return "million_vnd"
    if re.search(r"\b(?:ty vnd|ty dong)\b", text):
        return "billion_vnd"
    if re.search(r"\b(?:vnd|dong viet nam)\b", text):
        return "vnd"
    if "co phieu" in text:
        return "shares"
    if "usd" in text and not re.search(r"\b(?:eur|jpy|aud|cad)\b", text):
        return "usd"
    if "%" in text or "phan tram" in text:
        return "percent"
    return None


def _statement(value):
    matches = [name for name, pattern in _STATEMENTS.items() if re.search(pattern, fold(value))]
    return matches[0] if len(matches) == 1 else None


def _heading(value):
    text = fold(value)
    text = re.sub(r"^(?:\d+[.)]?|[ivxlcdm]+[.)])\s+", "", text)
    return bool(re.match(r"(?:bao cao|bang can doi|thuyet minh|rui ro|quan ly rui ro|phan tich|bo phan)\b", text))


def _cover_report_title(value):
    return any(re.match(r"bao cao tai chinh (?:rieng|hop nhat)\b", fold(line))
               for line in str(value or "").splitlines())


def _basis(value):
    text = fold(value)
    gross = bool(re.search(r"\b(?:nguyen gia|truoc khi tru du phong|gross)\b", text))
    net = bool(re.search(r"\b(?:gia tri con lai|sau khi tru du phong|net)\b", text))
    return "gross" if gross and not net else ("net" if net and not gross else None)


def _range_start(item):
    value = (item.get("grounding") or {}).get("range") or {}
    return value.get("start") if type(value.get("start")) is int else None


def _index_unique(rows, key, description):
    index = {}
    for row in rows:
        identity = row.get(key)
        if not isinstance(identity, str) or not identity or identity in index:
            raise ValueError("Invalid or duplicate " + description)
        index[identity] = row
    return index


def _witness(item, kind, quote=None):
    return {"kind": kind, "source_unit_id": item.get("source_unit_id", item.get("id")),
            "page": item.get("page", (item.get("grounding") or {}).get("page")),
            "exact_quote": item.get("text", item.get("markdown", "")) if quote is None else quote,
            "source_origin": deepcopy(item.get("source_origin")), "grounding": deepcopy(item.get("grounding"))}


def _canonical_tables(tables):
    rows = tables.get("tables", []) if isinstance(tables, dict) else tables
    if not isinstance(rows, list):
        raise ValueError("Canonical tables must be a list")
    table_index = _index_unique(rows, "table_id", "table ID")
    cell_index = {}
    for table_id, table in table_index.items():
        coordinates = set()
        for cell in table.get("cells", []):
            cell_id = cell.get("id", cell.get("cell_id"))
            row, col = cell.get("row"), cell.get("col")
            if (not isinstance(cell_id, str) or cell_id in cell_index or type(row) is not int
                    or type(col) is not int or row < 0 or col < 0 or (row, col) in coordinates):
                raise ValueError("Canonical cell ID/coordinates are invalid")
            coordinates.add((row, col))
            cell_index[cell_id] = (table_id, cell)
    return table_index, cell_index


def build_source_catalog(candidates, *, tables, source_registry, document_manifest,
                         table_cells=None, chunks=None, blocks=None):
    """Verify source identities and keep metadata outside ranking representations.

    Local preceding registry headings/units are associated by canonical offsets.
    Document scope may use the explicit cover title, never an arbitrary mention
    of another report in body text. Unknown metadata stays unknown.
    """
    doc_id = document_manifest.get("source_document_id")
    if not isinstance(doc_id, str) or not doc_id:
        raise ValueError("Canonical source_document_id required")
    registry = _index_unique(source_registry, "source_unit_id", "source registry ID")
    if any(row.get("source_document_id") != doc_id for row in registry.values()):
        raise ValueError("Registry document identity mismatch")
    table_index, cell_index = _canonical_tables(tables)
    supplied = _index_unique(table_cells or [], "cell_id", "table cell ID") if table_cells else {}
    text_rows = [row for row in registry.values() if row.get("source_type") == "text"]
    covers = [row for row in text_rows if row.get("page") == 1 and _cover_report_title(row.get("text"))]
    cover_scopes = {_scope(row.get("text")) for row in covers} - {None}
    cover_scope = next(iter(cover_scopes)) if len(cover_scopes) == 1 else None
    facts, seen = {}, {}
    for candidate in candidates:
        identity = candidate.get("candidate_id")
        if identity in seen and candidate != seen[identity]:
            raise ValueError("Conflicting candidate identity")
        if identity in seen:
            continue
        seen[identity] = candidate
        fact = {"candidate_id": identity, "valid": False, "reason": None,
                "source_document_id": doc_id, "source_witnesses": []}
        facts[identity] = fact
        if candidate.get("candidate_type") != "table_cell" or candidate.get("candidate_role") != "data_cell":
            fact["reason"] = "NON_NUMERIC_TABLE_CANDIDATE_OUTSIDE_BINDING"
            continue
        source = registry.get(identity)
        actual = cell_index.get(identity)
        if not source or not actual:
            fact["reason"] = "UNRESOLVED_SOURCE_CELL"
            continue
        table_id, cell = actual
        table = table_index[table_id]
        loc = source.get("table") or {}
        required = {"table_id": table_id, "row": cell["row"], "col": cell["col"]}
        if (source.get("cell_id") != identity or any(candidate.get(k) != v or loc.get(k) != v for k, v in required.items())
                or source.get("page") != table.get("page") or candidate.get("page") != table.get("page")
                or candidate.get("source_document_id", doc_id) != doc_id
                or visible(source.get("text")) != visible(cell.get("markdown"))
                or visible(candidate.get("value")) != visible(cell.get("markdown"))):
            fact["reason"] = "SOURCE_CELL_COORDINATES_OR_VALUE_DISAGREEMENT"
            continue
        native_value = visible(cell.get("markdown"))
        if not re.fullmatch(r"[+\-\u2212(]?\s*\d[\d.,\s]*(?:\)|%)?", native_value):
            fact["reason"] = "SOURCE_VALUE_IS_NOT_AN_UNAMBIGUOUS_NUMERIC_CELL"
            continue
        if identity in supplied:
            item = supplied[identity]
            if (item.get("source_document_id") != doc_id or item.get("page") != source.get("page")
                    or any((item.get("table") or {}).get(k, item.get(k)) != v for k, v in required.items())):
                fact["reason"] = "SEPARATE_CELL_REGISTRY_DISAGREEMENT"
                continue
        labels = [c for c in table.get("cells", []) if c.get("row") == cell["row"] and c.get("col", 0) < cell["col"]
                  and visible(c.get("markdown")) == visible(candidate.get("row_label"))
                  and any(ch.isalpha() for ch in visible(c.get("markdown")))]
        if len(labels) != 1:
            fact["reason"] = "MISSING_OR_NON_UNIQUE_EXACT_ROW_DESCRIPTION"
            continue
        description = labels[0]
        matrix = table.get("matrix_anchor")
        if matrix is not None and (description["row"] >= len(matrix) or description["col"] >= len(matrix[description["row"]])
                                   or visible(matrix[description["row"]][description["col"]]) != visible(description["markdown"])):
            fact["reason"] = "DESCRIPTION_MATRIX_DISAGREEMENT"
            continue
        headers = [c for c in table.get("cells", []) if c["row"] < cell["row"]
                   and c["col"] <= cell["col"] < c["col"] + c.get("colspan", 1)
                   and (any(ch.isalpha() for ch in visible(c.get("markdown")))
                        or bool(_DATE.search(visible(c.get("markdown"))))
                        or bool(_YEAR.fullmatch(visible(c.get("markdown")))))]
        path = candidate.get("column_path") or []
        if not isinstance(path, list):
            fact["reason"] = "INVALID_COLUMN_PATH"
            continue
        path_valid = all(any(fold(part) == fold(header.get("markdown")) or fold(part) in fold(header.get("markdown"))
                                  for header in headers) for part in path)
        if not path_valid:
            fact["reason"] = "COLUMN_PATH_NOT_EXACT_SOURCE_WITNESSED"
            continue
        start = _range_start(table)
        preceding = [row for row in text_rows if row.get("page") == table.get("page") and start is not None
                     and _range_start(row) is not None and _range_start(row) < start]
        preceding.sort(key=_range_start)
        local_titles = [row for row in preceding if _heading(row.get("text"))]
        statement_rows = [row for row in local_titles if _statement(row.get("text"))]
        title = statement_rows[-1] if statement_rows else (local_titles[-1] if local_titles else None)
        unit_rows = [row for row in preceding if re.search(r"\bdon vi(?: tinh)?\s*:", fold(row.get("text")))]
        prior_ends = [(other.get("grounding") or {}).get("range", {}).get("end")
                      for other in table_index.values() if other.get("page") == table.get("page")
                      and _range_start(other) is not None and start is not None and _range_start(other) < start]
        prior_ends = [end for end in prior_ends if type(end) is int]
        if prior_ends:
            unit_rows = [row for row in unit_rows if _range_start(row) > max(prior_ends)]
        scoped_rows = [row for row in local_titles if re.search(r"\b(?:bao cao|bang can doi|thuyet minh)\b", fold(row.get("text")))
                       and _scope(row.get("text"))]
        source_scope = _scope(scoped_rows[-1].get("text")) if scoped_rows else cover_scope
        scope_origin = "PAGE_LOCAL_REPORT_TITLE" if scoped_rows else ("DOCUMENT_COVER_REPORT_TITLE" if cover_scope else "UNKNOWN")
        column_text = " > ".join(str(p) for p in path)
        header_units = {_unit(h.get("markdown")) for h in headers} - {None}
        source_unit = _unit(column_text)
        unit_origin = "CANONICAL_COLUMN_HEADER" if source_unit else "UNKNOWN"
        if not source_unit and len(header_units) == 1:
            source_unit, unit_origin = next(iter(header_units)), "CANONICAL_COVERING_HEADER"
        if not source_unit and unit_rows:
            source_unit, unit_origin = _unit(unit_rows[-1].get("text")), "PAGE_PRECEDING_UNIT_DECLARATION"
        context = " ".join(row.get("text", "") for row in local_titles)
        restricted = []
        if re.search(r"\b(?:rui ro tien te|ngoai te)\b", fold(context)):
            restricted.append("currency_exposure")
        if "loai tru" in fold(column_text):
            restricted.append("elimination_column")
        hierarchy = [{"cell_id": c.get("id"), "row": c["row"], "exact_quote": c.get("markdown", ""),
                      "classification": "PRECEDING_SOURCE_ROW_CONTEXT_NOT_INFERRED_ANCESTOR"}
                     for c in table.get("cells", []) if c["row"] < cell["row"] and c["col"] == description["col"]
                     and any(ch.isalpha() for ch in visible(c.get("markdown")))]
        witnesses = [_witness(source, "VALUE_CELL"), _witness(description, "EXACT_ROW_DESCRIPTION")]
        witnesses += [_witness(h, "CANONICAL_COLUMN_HEADER") for h in headers]
        witnesses += [_witness(t, "PAGE_LOCAL_SOURCE_CONTEXT") for t in local_titles]
        witnesses += [_witness(t, "PAGE_LOCAL_UNIT_DECLARATION") for t in unit_rows[-1:]]
        witnesses += [_witness(t, "DOCUMENT_COVER_SCOPE") for t in covers] if scope_origin.startswith("DOCUMENT") else []
        fact.update(valid=True, reason="SOURCE_IDENTITY_VERIFIED", table_id=table_id, page=table.get("page"),
                    row=cell["row"], col=cell["col"], metric_label=visible(description["markdown"]),
                    metric_identity=metric_identity(description["markdown"]), column_path=deepcopy(path),
                    period=period_features(column_text), scope=source_scope, scope_origin=scope_origin,
                    unit=source_unit, unit_origin=unit_origin,
                    basis=_basis(visible(description["markdown"]) + " " + column_text),
                    native_value_exact=cell.get("markdown"),
                    sign="negative" if native_value.startswith(("-", "\u2212", "(")) else "nonnegative",
                    table_title=title.get("text") if title else None,
                    statement_kind=_statement(title.get("text")) if title else None,
                    restricted_scope=restricted, hierarchy=hierarchy, source_witnesses=witnesses)
    return {"rule_version": RULE_VERSION, "classification": CLASSIFICATION,
            "source_document_id": doc_id, "facts": facts}


def _metric_mentions(text, facts):
    text = fold(text)
    matches = []
    identities = {fact["metric_identity"] for fact in facts.values() if fact.get("valid")}
    for identity in identities:
        if len(identity.split()) < 2:
            continue
        for match in re.finditer(r"(?<!\w)" + re.escape(identity) + r"(?!\w)", text):
            matches.append((match.start(), match.end(), identity))
    maximal = [item for item in matches if not any(other[0] <= item[0] and other[1] >= item[1]
               and other[:2] != item[:2] for other in matches)]
    return sorted(set(maximal))


def _explicit_conflicts(question, fact):
    text = fold(question)
    issues = []
    requested_scope = _scope(question)
    if requested_scope and fact.get("scope") != requested_scope:
        issues.append("REQUESTED_REPORT_SCOPE_NOT_SOURCE_WITNESSED")
    requested_statement = _statement(question)
    if requested_statement and fact.get("statement_kind") != requested_statement:
        issues.append("REQUESTED_STATEMENT_NOT_SOURCE_WITNESSED")
    requested_basis = _basis(question)
    if requested_basis and fact.get("basis") != requested_basis:
        issues.append("REQUESTED_GROSS_NET_BASIS_NOT_SOURCE_WITNESSED")
    for restriction in fact.get("restricted_scope", []):
        if restriction == "currency_exposure" and not re.search(r"\b(?:ngoai te|rui ro tien te|usd|eur|jpy|aud|cad|vang)\b", text):
            issues.append("CURRENCY_EXPOSURE_SUBTABLE_NOT_REQUESTED")
        if restriction == "elimination_column" and "loai tru" not in text:
            issues.append("ELIMINATION_COLUMN_NOT_REQUESTED")
    if re.search(r"\bkhac\b", fact.get("metric_identity", "")) and not re.search(r"\bkhac\b", text):
        issues.append("OTHER_METRIC_QUALIFIER_NOT_REQUESTED")
    return issues


def bind_source_metric(question, *, candidates, ranked_candidates, hint, original_plan, catalog,
                       operation=None, operand_spec=None):
    """Bind each exact frozen role within its unchanged prefix, with no tie guess.

    Unsupported language is not silently relabelled as verified. Clearly
    contradictory numeric plans are blocked. Ambiguous source identity, scope,
    period, or a budget miss cannot be repaired by taking a lower-ranked cell.
    """
    candidate_index = _index_unique(candidates, "candidate_id", "candidate ID")
    ranking = ranked_candidates.get("ranked_candidates", []) if isinstance(ranked_candidates, dict) else ranked_candidates
    ranked_ids = [row.get("candidate_id") for row in ranking]
    if len(set(ranked_ids)) != len(ranked_ids) or set(ranked_ids) - set(candidate_index):
        raise ValueError("Ranking identity does not resolve uniquely")
    facts = catalog["facts"]
    if set(candidate_index) - set(facts):
        raise ValueError("Candidate catalog incomplete")
    operation = original_plan.get("operation") if operation is None else operation
    window = 20 if operation else 5
    prefix = ranked_ids[:window]
    selected = list(original_plan.get("selected_evidence_ids") or [])
    audit = {"rule_version": RULE_VERSION, "classification": CLASSIFICATION, "candidate_window": window,
             "fixed_prefix_ids": prefix, "original_selected_evidence_ids": selected,
             "operation": operation, "role_binding": [], "rejections": {}, "metric_spans": [],
             "numeric_or_source_fields_inferred_from_question": False}

    def result(decision, reason, ids=None, operands=None):
        return {"decision": decision, "reason": reason, "selected_evidence_ids": selected if ids is None else ids,
                "operands": [] if operands is None else operands, "audit": {**audit, "reason": reason,
                "source_facts": {identity: deepcopy(facts[identity]) for identity in dict.fromkeys(prefix + selected) if identity in facts}}}

    if any(identity not in candidate_index for identity in selected):
        return result("NO_VALID_BINDING", "ORIGINAL_SOURCE_ID_UNRESOLVED", [])
    numeric_selected = [identity for identity in selected if candidate_index[identity].get("candidate_type") == "table_cell"
                        and candidate_index[identity].get("candidate_role") == "data_cell"]
    invalid_selected = [identity for identity in numeric_selected if not facts[identity].get("valid")]
    if invalid_selected:
        audit["invalid_original_source_ids"] = invalid_selected
    original_conflicts = {identity: _explicit_conflicts(question, facts[identity]) for identity in numeric_selected
                          if facts[identity].get("valid")}
    original_conflicts = {identity: issues for identity, issues in original_conflicts.items() if issues}
    query_mentions = _metric_mentions(question, facts)
    audit["metric_spans"] = [{"start": s, "end": e, "metric_identity": label} for s, e, label in query_mentions]
    audit["original_conflicts"] = original_conflicts
    if not query_mentions:
        if invalid_selected:
            return result("NO_VALID_BINDING", "ORIGINAL_NUMERIC_SOURCE_NOT_VERIFIED_WITHOUT_RECOVERY", [])
        if original_conflicts:
            return result("NO_VALID_BINDING", "EXPLICIT_SOURCE_CONTRADICTION_WITHOUT_RECOVERY", [])
        return result("KEEP_ORIGINAL", "NO_EXACT_SOURCE_METRIC_LANGUAGE_UNVERIFIED")
    query_identities = sorted({m[2] for m in query_mentions})
    if operation:
        if not isinstance(operand_spec, dict) or not operand_spec.get("roles"):
            return result("NO_VALID_BINDING", "EXACT_FROZEN_OPERAND_SPEC_REQUIRED", [])
        roles = deepcopy(operand_spec["roles"])
        relation = operand_spec.get("relation")
    else:
        if any(candidate_index[identity].get("candidate_type") != "table_cell" for identity in selected):
            return result("KEEP_ORIGINAL", "MIXED_NARRATIVE_SELECTION_OUTSIDE_NUMERIC_BINDING")
        target = hint.get("target_cardinality")
        if len(query_identities) != 1 or target not in (1, 2):
            return result("NO_VALID_BINDING" if original_conflicts else "KEEP_ORIGINAL",
                          "COMPLEX_CARDINALITY_OUTSIDE_EXACT_SINGLE_METRIC_BINDING", [] if original_conflicts else None)
        query_period = period_features(question)
        if target == 2 and hint.get("intent_mode") == "same_row_period" and len(query_period["dates"]) == 2:
            roles = [{"role": "evidence_1", "focus": question,
                      "required_period": {**query_period, "dates": [query_period["dates"][0]]}},
                     {"role": "evidence_2", "focus": question,
                      "required_period": {**query_period, "dates": [query_period["dates"][1]]}}]
            relation = "same_metric_different_period"
        elif target == 1:
            roles = [{"role": "evidence", "focus": question}]
            relation = "single"
        else:
            return result("NO_VALID_BINDING" if original_conflicts else "KEEP_ORIGINAL",
                          "UNRESOLVED_NONCALC_CARDINALITY", [] if original_conflicts else None)
    audit["relation"] = relation
    query_period = period_features(question)
    options = []
    for role in roles:
        mentions = _metric_mentions(role.get("focus", ""), facts)
        identities = sorted({item[2] for item in mentions})
        if not identities and relation == "same_metric_different_period" and len(query_identities) == 1:
            identities = query_identities
        if not identities and len(roles) == 1 and len(query_identities) == 1:
            identities = query_identities
        if len(identities) != 1:
            return result("NO_VALID_BINDING", "ROLE_METRIC_NOT_UNIQUELY_SOURCE_WITNESSED", [])
        metric = identities[0]
        period = role.get("required_period", period_features(role.get("focus", "")))
        if not any(period[k] for k in ("dates", "years", "quarters", "relative")):
            if len(query_period["dates"]) <= 1 and len(query_period["years"]) <= 1:
                period = query_period
        matching = [identity for identity, fact in facts.items() if fact.get("valid") and fact["metric_identity"] == metric]
        valid, unknown_unit_ids = [], []
        for identity in matching:
            fact = facts[identity]
            issues = _explicit_conflicts(question, fact)
            if not _period_ok(period, fact):
                issues.append("REQUESTED_PERIOD_NOT_SOURCE_WITNESSED")
            requested_unit = _unit(question)
            if requested_unit and not (operation and requested_unit == "percent") and fact.get("unit") != requested_unit:
                issues.append("REQUESTED_UNIT_NOT_SOURCE_WITNESSED")
            if operation and fact.get("unit") is None:
                if not issues and identity in prefix:
                    unknown_unit_ids.append(identity)
                issues.append("UNKNOWN_SOURCE_OPERAND_UNIT")
            if issues:
                audit["rejections"][identity] = issues
            elif identity in prefix:
                valid.append(identity)
        audit["role_binding"].append({"role": role["role"], "focus": role.get("focus"),
            "metric_identity": metric, "required_period": period, "matching_source_ids": matching,
            "valid_prefix_ids": valid, "source_unit_unknown_prefix_ids": unknown_unit_ids,
            "matching_ids_outside_budget": [i for i in matching if i not in prefix]})
        if not valid:
            reason = ("UNKNOWN_SOURCE_OPERAND_UNIT" if unknown_unit_ids else
                      ("REQUESTED_METRIC_OUTSIDE_FIXED_PREFIX" if matching and not set(matching) & set(prefix)
                       else "NO_SOURCE_COMPATIBLE_OPERAND_WITHIN_FIXED_PREFIX"))
            return result("NO_VALID_BINDING", reason, [])
        options.append(valid)
    assignments = []

    def choose(index, chosen):
        if index == len(roles):
            if len(set(chosen)) != len(chosen):
                return
            chosen_facts = [facts[identity] for identity in chosen]
            if relation == "same_metric_different_period" and len({(f["table_id"], f["row"]) for f in chosen_facts}) != 1:
                return
            if relation == "different_metric_same_period" and len(chosen_facts) > 1:
                for first in chosen_facts[1:]:
                    if first["period"]["dates"] and chosen_facts[0]["period"]["dates"] and not set(first["period"]["dates"]) & set(chosen_facts[0]["period"]["dates"]):
                        return
            if len({f["scope"] for f in chosen_facts} - {None}) > 1:
                return
            if operation in {"difference", "growth_rate", "sum", "average", "share_percentage", "margin", "ratio", "ratio_percentage"}:
                if len({f["unit"] for f in chosen_facts} - {None}) > 1:
                    return
            assignments.append(list(chosen))
            return
        for identity in options[index]:
            choose(index + 1, chosen + [identity])

    choose(0, [])
    audit["compatible_assignment_count"] = len(assignments)
    if len(assignments) != 1:
        return result("NO_VALID_BINDING", "MULTIPLE_SOURCE_IDENTITIES_NO_TIE_GUESS" if assignments else "SOURCE_RELATION_CONSTRAINT_FAILED", [])
    bound = assignments[0]
    operands = [{"role": role["role"], "focus": role.get("focus"), "evidence_id": identity}
                for role, identity in zip(roles, bound)]
    return result("BOUND", "EXACT_SOURCE_METRIC_PERIOD_AND_CONTEXT_BINDING", bound, operands)
