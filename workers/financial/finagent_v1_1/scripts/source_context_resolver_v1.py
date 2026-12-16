"""Resolve source periods and units without consulting a question or selecting cells.

The index is built only from canonical source artifacts.  Missing ownership is
unresolved; conflicting explicit source declarations are contradicted.  Every
successful derivation retains the exact canonical records that support it.
"""

from copy import deepcopy
from datetime import date
import re

from finagent_v11.facts import (
    _dates, _declared_unit_state, _quarter_context, _quarter_interval,
    _relative_period, _scope_state, _unit_state, _duration_state,
    _DATE as _SOURCE_DATE, _WORD_DATE as _SOURCE_WORD_DATE,
)

try:
    from scripts.source_metric_binding_v1 import (
        _canonical_tables, _heading, _index_unique, _range_start, _statement, _witness,
        fold, visible,
    )
except ModuleNotFoundError:
    from source_metric_binding_v1 import (
        _canonical_tables, _heading, _index_unique, _range_start, _statement, _witness,
        fold, visible,
    )


RULE_VERSION = "source_context_resolver_v1"
_TEXT_TYPES = {"text", "heading", "title", "marginalia"}
_UNIT_DECLARATION = re.compile(r"^(?:don vi tinh|don vi|unit(?: of measure)?|currency)\s*[:(]")
_TEMPORAL = re.compile(r"\b(?:quy|nam nay|nam truoc|luy ke|dau nam|cuoi nam|dau ky|cuoi ky)\b")
_DATE_TOKEN = re.compile(r"(?<!\d)(\d{1,2})\s*[./-]\s*(\d{1,2})\s*[./-]\s*((?:19|20)\d{2})(?!\d)")
_UNIT_TOKEN = re.compile(
    r"(?:(trieu|million|nghin|ngan|thousand|ty|billion)\s+)?"
    r"\b(vnd|vn\s*d|dong viet nam|dong|usd|eur|jpy|aud|cad|gbp)\b"
    r"|\b(co phieu|shares|phan tram)\b|%"
)


def _state(status, value, reason, witnesses=()):
    return {"status": status, "value": deepcopy(value), "reason": reason,
            "witnesses": deepcopy(list(witnesses))}


def _evidence(index, identity, kind, rule):
    source = index["registry"].get(identity)
    if source is None or not isinstance(source.get("text"), str) or not source["text"].strip():
        return None
    result = _witness(source, kind)
    result["derivation_rule"] = rule
    return result


def _witnesses(index, identities, kind, rule):
    return [value for identity in dict.fromkeys(identities)
            if (value := _evidence(index, identity, kind, rule)) is not None]


def _canonical_cell(index, cell, table):
    source = index["registry"].get(cell.get("id", cell.get("cell_id")))
    if source is None:
        return False
    loc = source.get("table") or {}
    return (source.get("source_type") == "table_cell"
            and source.get("cell_id") == cell.get("id", cell.get("cell_id"))
            and type(source.get("page")) is int
            and source.get("page") == table.get("page")
            and all(type(loc.get(key)) is type(value) and loc.get(key) == value for key, value in
                    (("table_id", table["table_id"]), ("row", cell["row"]), ("col", cell["col"])))
            and source.get("text") == cell.get("markdown"))


def _numeric(value, *, allow_year=False):
    text = visible(value)
    return (not _dates(text) and (allow_year or not re.fullmatch(r"(?:19|20)\d{2}", text))
            and bool(re.fullmatch(r"[+\-\u2212(]?\s*\d[\d.,\s]*(?:\)|%)?", text)))


def _header_cells(index, table, col=None):
    """Only the header band, never arbitrary preceding body rows."""
    cells = table.get("cells", [])
    numeric_rows = [cell["row"] for cell in cells if cell["col"] >= 2 and _numeric(cell.get("markdown"))]
    boundary = min(numeric_rows) if numeric_rows else 1
    return [cell for cell in cells if cell["row"] < boundary
            and (col is None or cell["col"] <= col < cell["col"] + cell.get("colspan", 1))
            and _canonical_cell(index, cell, table)]


def _title_key(value):
    lines = [fold(line).strip(" *#_") for line in str(value).splitlines()]
    lines = [re.sub(r"\s*\(?\s*(?:tiep theo|continued)\s*\)?", "", line).strip()
             for line in lines if _heading(line) and _statement(line)]
    return tuple(lines)


def _quarters(rows):
    values = set()
    for row in rows:
        for line in row.get("text", "").splitlines():
            title = re.sub(r"\s*\((?:tiep theo|continued)\)\s*$", "", fold(line))
            quarter = _quarter_context(title)
            if quarter is not None:
                values.add(quarter)
    return values


def _local_context(index, table):
    start = _range_start(table)
    if start is None:
        return {"rows": [], "titles": [], "period_rows": [], "units": [],
                "quarters": set(), "scope": None, "scope_conflict": False,
                "title_key": (), "period_signature": (), "continuation": False}
    earlier = [other for other in index["tables"].values()
               if other.get("page") == table.get("page") and _range_start(other) is not None
               and _range_start(other) < start]
    ends = [(other.get("grounding") or {}).get("range", {}).get("end") for other in earlier]
    lower = max((value for value in ends if type(value) is int), default=-1)
    rows = [row for row in index["registry"].values()
            if row.get("source_type") in _TEXT_TYPES and row.get("page") == table.get("page")
            and _range_start(row) is not None and lower < _range_start(row) < start]
    rows.sort(key=_range_start)
    titles = [row for row in rows if _title_key(row.get("text", ""))]
    # Quarter titles may be a separate canonical block immediately below a
    # statement title, as in the source parser's SAW layout.
    title_start = min((_range_start(row) for row in titles), default=start)
    period_rows = [row for row in rows if _range_start(row) >= title_start
                   and (_quarters([row]) or row in titles)]
    scope_values, scope_conflict = set(), False
    for row in titles:
        scope, conflict = _scope_state(row.get("text", ""))
        scope_conflict |= conflict
        if scope != "unknown":
            scope_values.add(scope)
    scope_conflict |= len(scope_values) > 1
    units = [row for row in rows if any(_UNIT_DECLARATION.match(fold(line))
             for line in row.get("text", "").splitlines())]
    header_signature = []
    for cell in _header_cells(index, table):
        text = fold(cell.get("markdown"))
        if _dates(text) or _TEMPORAL.search(text) or re.fullmatch(r"(?:19|20)\d{2}", text):
            # A unit line is presentation metadata; it is not a period label.
            text = re.sub(r"(?:don vi tinh|don vi)\s*:[^<\n]*?(?=luy ke|quy|nam nay|nam truoc|$)", "", text).strip()
            header_signature.append((cell["col"], cell.get("colspan", 1), text))
    quarter_values = _quarters(period_rows)
    caption_dates = sorted(set(d for row in titles for d in _dates(row.get("text", ""))))
    return {"rows": rows, "titles": titles, "period_rows": period_rows, "units": units,
            "quarters": quarter_values,
            "scope": next(iter(scope_values)) if len(scope_values) == 1 else None,
            "scope_conflict": scope_conflict,
            "title_key": tuple(sorted(set(key for row in titles for key in _title_key(row.get("text", ""))))),
            "period_signature": (tuple(sorted(quarter_values)), tuple(caption_dates), tuple(sorted(header_signature))),
            "continuation": any(re.search(r"\b(?:tiep theo|continued)\b", fold(row.get("text", ""))) for row in titles)}


def build_context_index(tables, source_registry, manifest):
    """Build a source-only, independent snapshot.  No file I/O or model calls."""
    doc_id = manifest.get("source_document_id")
    if not isinstance(doc_id, str) or not doc_id:
        raise ValueError("Canonical source_document_id required")
    registry = _index_unique(deepcopy(source_registry), "source_unit_id", "source registry ID")
    if any(row.get("source_document_id") != doc_id for row in registry.values()):
        raise ValueError("Registry document identity mismatch")
    table_index, cell_index = _canonical_tables(deepcopy(tables))
    result = {"rule_version": RULE_VERSION, "source_document_id": doc_id,
              "registry": registry, "tables": table_index, "cells": cell_index}
    result["contexts"] = {identity: _local_context(result, table) for identity, table in table_index.items()}
    return result


def _identity(candidate, index):
    identity = candidate.get("candidate_id")
    actual = index["cells"].get(identity)
    source = index["registry"].get(identity)
    if not actual or not source:
        return None, "UNRESOLVED", "MISSING_CANONICAL_SOURCE_CELL"
    table_id, cell = actual
    table = index["tables"][table_id]
    required = {"table_id": table_id, "row": cell["row"], "col": cell["col"], "page": table.get("page")}
    if (type(table.get("page")) is not int
            or any(source.get(key) is None for key in ("source_type", "cell_id", "page", "text"))
            or any((source.get("table") or {}).get(key) is None for key in ("table_id", "row", "col"))):
        return None, "UNRESOLVED", "MISSING_CANONICAL_SOURCE_CELL_METADATA"
    if not _canonical_cell(index, cell, table):
        return None, "CONTRADICTED", "CANONICAL_SOURCE_CELL_DISAGREEMENT"
    if not _numeric(cell.get("markdown"), allow_year=True):
        return None, "UNRESOLVED", "SOURCE_VALUE_NOT_NUMERIC"
    if any(key not in candidate for key in required) or "value" not in candidate:
        return None, "UNRESOLVED", "MISSING_CANDIDATE_SOURCE_COORDINATES_OR_VALUE"
    if (any(type(candidate.get(key)) is not type(value) or candidate.get(key) != value for key, value in required.items())
            or candidate.get("source_document_id", index["source_document_id"]) != index["source_document_id"]
            or visible(candidate["value"]) != visible(cell.get("markdown"))):
        return None, "CONTRADICTED", "CANDIDATE_SOURCE_COORDINATES_OR_VALUE_DISAGREEMENT"
    return (table, cell), None, None


def _period_value(start, end, *, kind="duration", relative=(), cumulative=False, quarter=None):
    return {"period_start": start, "period_end": end, "period_kind": kind,
            "dates": [end] if start is None else [start, end],
            "years": [str(date.fromisoformat(end).year)],
            "quarters": [str(quarter)] if quarter else [],
            "relative": list(relative), "cumulative": cumulative}


def _ordered_source_dates(text):
    normalized = fold(text)
    matches = sorted([*_SOURCE_DATE.finditer(normalized), *_SOURCE_WORD_DATE.finditer(normalized)],
                     key=lambda match: match.start())
    values = []
    for match in matches:
        for value in _dates(match.group(0)):
            if value not in values:
                values.append(value)
    return values


def _period(candidate, table, cell, index):
    context = index["contexts"][table["table_id"]]
    headers = _header_cells(index, table, cell["col"])
    ids = [header.get("id", header.get("cell_id")) for header in headers]
    witnesses = _witnesses(index, ids, "CANONICAL_COLUMN_HEADER", "CANONICAL_SPAN_COVERS_VALUE_COLUMN")
    title_ids = [row["source_unit_id"] for row in context["period_rows"]]
    title_witnesses = _witnesses(index, title_ids, "LOCAL_REPORT_TITLE", "PAGE_LOCAL_PRECEDING_REPORT_TITLE")
    if context["scope_conflict"]:
        return _state("CONTRADICTED", None, "EXPLICIT_LOCAL_REPORT_SCOPE_CONFLICT", title_witnesses)
    text = " > ".join(visible(header.get("markdown")) for header in headers)
    folded = fold(text)
    # Invalid source date tokens do not become a different valid date.
    for day, month, year in _DATE_TOKEN.findall(text):
        try:
            date(int(year), int(month), int(day))
        except ValueError:
            return _state("UNRESOLVED", None, "INVALID_SOURCE_DATE", witnesses)
    current, previous = "nam nay" in folded, "nam truoc" in folded
    if current and previous:
        return _state("CONTRADICTED", None, "EXPLICIT_COLUMN_RELATIVE_PERIOD_CONFLICT", witnesses)
    cumulative = "luy ke tu dau nam" in folded
    quarterly = "quy nay" in folded and not cumulative
    dates = _ordered_source_dates(text)
    if cumulative and any(fold(header.get("markdown")).strip(" :") == "quy nay" for header in headers):
        return _state("CONTRADICTED", None, "EXPLICIT_COLUMN_INTERVAL_KIND_CONFLICT", witnesses)
    if (current or previous) and (not dates or quarterly or cumulative):
        witnesses += title_witnesses
        if len(context["quarters"]) > 1:
            return _state("CONTRADICTED", None, "EXPLICIT_LOCAL_QUARTER_TITLE_CONFLICT", witnesses)
        if not context["quarters"]:
            return _state("UNRESOLVED", None, "MISSING_UNIQUE_LOCAL_QUARTER_TITLE", witnesses)
        if not quarterly and not cumulative:
            return _state("UNRESOLVED", None, "MISSING_COLUMN_INTERVAL_KIND", witnesses)
        quarter = next(iter(context["quarters"]))
        interval = _relative_period(text, quarter)
        if interval:
            if dates and dates != ([interval[1]] if len(dates) == 1 else list(interval)):
                return _state("CONTRADICTED", None,
                    "EXPLICIT_DATE_DISAGREES_WITH_SOURCE_RELATIVE_INTERVAL", witnesses)
            for witness in witnesses:
                witness["derivation_rule"] = "RELATIVE_COLUMN_YEAR_PLUS_LOCAL_QUARTER_TITLE"
            return _state("VERIFIED", _period_value(*interval, cumulative=cumulative, quarter=quarter[0],
                          relative=["nam truoc" if previous else "nam nay"]),
                          "SOURCE_RELATIVE_PERIOD_RESOLVED", witnesses)
    if len(dates) == 1:
        # A duration statement's end date alone does not establish its start.
        duration, duration_conflict = _duration_state(text)
        if (duration is not None or duration_conflict or cumulative
                or any(_statement(row.get("text")) in {"income_statement", "cash_flow"} for row in context["titles"])):
            return _state("UNRESOLVED", None, "DURATION_START_NOT_SOURCE_WITNESSED", witnesses)
        return _state("VERIFIED", _period_value(None, dates[0], kind="instant"), "EXPLICIT_SOURCE_INSTANT", witnesses)
    if len(dates) == 2 and re.search(r"\b(?:tu|from)\b", folded) and re.search(r"\b(?:den|to)\b", folded):
        if dates[0] > dates[1]:
            return _state("CONTRADICTED", None, "EXPLICIT_SOURCE_INTERVAL_REVERSED", witnesses)
        return _state("VERIFIED", _period_value(*dates, cumulative=cumulative), "EXPLICIT_SOURCE_INTERVAL", witnesses)
    if len(dates) > 1:
        return _state("CONTRADICTED", None, "EXPLICIT_COVERING_HEADER_DATE_CONFLICT", witnesses)
    header_quarters = set()
    for header in headers:
        header_quarters |= _quarters([{"text": visible(header.get("markdown"))}])
    if len(header_quarters) == 1:
        quarter = next(iter(header_quarters))
        return _state("VERIFIED", _period_value(*_quarter_interval(quarter, cumulative),
                      cumulative=cumulative, quarter=quarter[0]), "EXPLICIT_SOURCE_QUARTER", witnesses)
    if len(header_quarters) > 1:
        return _state("CONTRADICTED", None, "EXPLICIT_COVERING_HEADER_QUARTER_CONFLICT", witnesses)
    return _state("UNRESOLVED", None, "MISSING_SOURCE_PERIOD", witnesses)


def _units(value, declared=False):
    """Reuse ingestion's unit detection, normalize aliases before conflicts."""
    raw, conflict = (_declared_unit_state(value) if declared else _unit_state(value))
    units = set()
    for line in re.sub(r"<br\s*/?>", "\n", str(value), flags=re.I).splitlines():
        if declared and not (_UNIT_DECLARATION.match(fold(line)) or visible(line) == raw):
            continue
        for match in _UNIT_TOKEN.finditer(fold(line)):
            scale, currency, other = match.groups()
            if currency:
                # Vietnamese "dong" also occurs in "hop dong" and "co dong".
                # A bare currency word needs unit syntax, not an arbitrary noun.
                declared_value = _UNIT_DECLARATION.sub("", fold(line)).strip(" :()")
                if currency == "dong" and scale is None and not (
                        fold(line).strip(" :()") == "dong" or declared_value == "dong"
                        or re.search(r"\(\s*dong\s*\)", fold(line))):
                    continue
                currency = re.sub(r"\s+", "", currency)
                currency = "vnd" if currency in {"vnd", "dong", "dongvietnam"} else currency
                scale = {"trieu": "million", "nghin": "thousand", "ngan": "thousand", "ty": "billion"}.get(scale, scale)
                units.add(f"{scale}_{currency}" if scale else currency)
            else:
                units.add("shares" if other in {"co phieu", "shares"} else "percent")
    # Aliases such as VNĐ/VND are one unit even when ingestion's raw spelling
    # detector reports two; genuinely different normalized units remain a conflict.
    return units, len(units) > 1 or (conflict and not units)


def _continuation(index, table):
    context = index["contexts"][table["table_id"]]
    if not context["continuation"] or not context["title_key"] or not context["scope"]:
        return None, []
    compatible = []
    for prior in index["tables"].values():
        if prior.get("page") != table.get("page", -1) - 1:
            continue
        other = index["contexts"][prior["table_id"]]
        if (not other["scope_conflict"] and other["title_key"] == context["title_key"]
                and other["scope"] == context["scope"]
                and other["period_signature"] == context["period_signature"]
                and context["period_signature"][2]):
            compatible.append(prior)
    if len(compatible) != 1:
        return None, []
    prior = compatible[0]
    ids = [row["source_unit_id"] for item in (context, index["contexts"][prior["table_id"]])
           for row in item["period_rows"]]
    ids += [header.get("id", header.get("cell_id")) for item in (table, prior)
            for header in _header_cells(index, item)
            if _dates(header.get("markdown")) or _TEMPORAL.search(fold(header.get("markdown")))]
    return prior, _witnesses(index, ids, "STATEMENT_CONTINUATION",
                            "ADJACENT_PAGE_EXPLICIT_CONTINUATION_SAME_TITLE_SCOPE_PERIOD_HEADERS")


def _unit(table, cell, index, seen=()):
    context = index["contexts"][table["table_id"]]
    if context["scope_conflict"]:
        witnesses = _witnesses(index, [r["source_unit_id"] for r in context["titles"]],
                               "LOCAL_REPORT_TITLE", "EXPLICIT_LOCAL_REPORT_SCOPE")
        return _state("CONTRADICTED", None, "EXPLICIT_LOCAL_REPORT_SCOPE_CONFLICT", witnesses)
    values, witnesses, conflict = set(), [], False
    for row in context["units"]:
        units, has_conflict = _units(row.get("text"), declared=True)
        values |= units
        conflict |= has_conflict
        witnesses += _witnesses(index, [row["source_unit_id"]], "TABLE_UNIT_DECLARATION", "PAGE_LOCAL_PRECEDING_TABLE_UNIT_DECLARATION")
    all_headers = _header_cells(index, table)
    width = max((c["col"] + c.get("colspan", 1) for c in table.get("cells", [])), default=0)
    for header in all_headers:
        text = header.get("markdown", "")
        # Reuse the existing facts.py declaration rule.  Source parsers can
        # merge a standalone presentation-unit line into a narrower period
        # group cell; declaration semantics are independent of that colspan.
        if not _UNIT_DECLARATION.match(fold(text)):
            continue
        raw, raw_conflict = _declared_unit_state(text)
        if raw is None and not raw_conflict:
            continue
        units, has_conflict = _units(text, declared=True)
        values |= units
        conflict |= has_conflict
        evidence = _witnesses(index, [header.get("id", header.get("cell_id"))],
                              "TABLE_UNIT_DECLARATION", "EXISTING_TABLE_WIDE_DECLARATION_RULE")
        for witness in evidence:
            witness["classification"] = "EXISTING_TABLE_WIDE_DECLARATION_RULE"
        witnesses += evidence
    if conflict or len(values) > 1:
        return _state("CONTRADICTED", None, "EXPLICIT_SOURCE_UNIT_DECLARATIONS_CONFLICT", witnesses)
    declaration_values = set(values)
    for header in all_headers:
        text = header.get("markdown", "")
        covers = header["col"] <= cell["col"] < header["col"] + header.get("colspan", 1)
        # Bare column currency/unit tokens remain owned by canonical spans.
        whole_table = header["col"] == 0 and header.get("colspan", 1) >= width
        if not covers and not whole_table:
            continue
        units, has_conflict = _units(text)
        if units or has_conflict:
            values |= units
            conflict |= has_conflict
            witnesses += _witnesses(index, [header.get("id", header.get("cell_id"))],
                                   "TABLE_UNIT_DECLARATION" if whole_table else "COLUMN_UNIT",
                                   "FULL_WIDTH_TABLE_UNIT_DECLARATION" if whole_table else "CANONICAL_UNIT_HEADER_SPAN_COVERS_VALUE_COLUMN")
    if conflict or len(values) > 1:
        # A currency category (USD) can describe an amount presented in VND.
        # Different tokens alone do not prove incompatible source declarations.
        return _state("UNRESOLVED", None,
            "COLUMN_CURRENCY_ATTRIBUTE_AND_PRESENTATION_UNIT_NEED_REVIEW" if declaration_values
            else "MULTIPLE_HEADER_UNIT_ATTRIBUTES_NEED_REVIEW", witnesses)
    if values:
        return _state("VERIFIED", next(iter(values)), "SOURCE_UNIT_DECLARATION_RESOLVED", witnesses)
    if table["table_id"] not in seen:
        prior, proof = _continuation(index, table)
        if prior is not None:
            inherited = _unit(prior, cell, index, seen + (table["table_id"],))
            if inherited["status"] != "UNRESOLVED":
                inherited["witnesses"] += proof
                inherited["reason"] = "PROVEN_STATEMENT_CONTINUATION_UNIT" if inherited["status"] == "VERIFIED" else inherited["reason"]
                return inherited
    return _state("UNRESOLVED", None, "MISSING_SOURCE_UNIT_OWNERSHIP", witnesses)


def resolve_source_context(candidate, index):
    """Return independent three-state period/unit evidence for one source cell."""
    actual, status, reason = _identity(candidate, index)
    if actual is None:
        witnesses = _witnesses(index, [candidate.get("candidate_id")], "VALUE_CELL", "CANONICAL_SOURCE_IDENTITY_CHECK")
        return {"period": _state(status, None, reason, witnesses),
                "unit": _state(status, None, reason, witnesses)}
    table, cell = actual
    result = {"period": _period(candidate, table, cell, index), "unit": _unit(table, cell, index)}
    value_witness = _witnesses(index, [candidate["candidate_id"]], "VALUE_CELL", "CANONICAL_SOURCE_ID_COORDINATES_AND_VALUE_VERIFIED")
    for state in result.values():
        state["witnesses"] = value_witness + state["witnesses"]
    return result
