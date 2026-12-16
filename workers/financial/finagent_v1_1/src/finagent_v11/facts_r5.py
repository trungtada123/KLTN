"""Opt-in R5 source context; compose, never replace, the pinned R1/R2 decoder."""

from collections import Counter
from copy import deepcopy
from dataclasses import replace
import re

from . import facts as base
from .models import Fact


RULE_VERSION = "typed_fact_r5_source_hierarchy_v1"
_TEXT_TYPES = {"text", "heading", "title"}
_NUMBERED = re.compile(r"^\s*(\d+(?:\.\d+)*|[A-Z]|[IVXLCDM]+)[.)]?\s+(.+?)\s*$")
_GENERIC_COLUMNS = {"chi tieu", "khoan muc", "gia tri", "don vi", "unit", "amount"}


def _ordered(values):
    return tuple(dict.fromkeys(value for value in values if value))


def _clean_label(value):
    return re.sub(r"\s+", " ", re.sub(r"<br\s*/?>", " ", str(value), flags=re.I)).strip()


def _is_banner(line):
    folded = base._fold(line).strip(" *#_")
    return bool(re.match(
        r"^(?:ngan hang|cong ty|tong cong ty|tap doan|mau\s|thuyet minh bao cao|"
        r"bao cao tai chinh|bang can doi ke toan|bao cao ket qua hoat dong|"
        r"bao cao luu chuyen tien|cho ky|for the|financial statements|notes to|"
        r"balance sheet|income statement|cash flow statement)\b", folded))


def _parent_context(table, registry):
    """Use explicit local headings, not lexical similarity to any question."""
    start = base._range_start(table)
    if start < 0:
        start = next((base._range_start(record) for record in registry
                      if record["source_unit_id"] == table["table_id"]), -1)
    if start < 0:
        return {"labels": [], "witnesses": [], "status": "NO_EXPLICIT_LOCAL_PARENT",
                "reason": "TABLE_SOURCE_ORDER_UNRESOLVED"}
    local = [record for record in registry if record.get("page") == table["page"]
             and record.get("source_type") in _TEXT_TYPES | {"table"}
             and 0 <= base._range_start(record) < start]
    local.sort(key=lambda record: (base._range_start(record), record["source_unit_id"]))
    path, witnesses, pending_subtitle, prior_table = [], [], [], False
    for record in local:
        if record.get("source_type") == "table":
            pending_subtitle = []
            prior_table = True
            continue
        for raw_line in (record.get("text") or "").splitlines():
            line = raw_line.strip(" *#_\t")
            if (not line or len(line) > 220 or _is_banner(line)
                    or base._dates(line) or base._declared_unit(line)):
                continue
            match = _NUMBERED.fullmatch(line)
            if match and base._meaningful(match[2]) and not re.search(r"[.;!?]$", line):
                number, label = match[1], match[2].strip()
                parts = number.split(".")
                depth = len(parts) if number[0].isdigit() else 1
                explicit_heading = record.get("source_type") in {"heading", "title"}
                uppercase_heading = any(char.isalpha() for char in label) and label.isupper()
                child_of_known_note = (number[0].isdigit() and depth > 1 and path
                                       and path[0][0].split(".")[0] == parts[0])
                if not (explicit_heading or uppercase_heading or child_of_known_note):
                    continue
                if number[0].isdigit():
                    # An unrelated note starts a new hierarchy, not a child of an older note.
                    if not path or path[0][0].split(".")[0] != parts[0]:
                        path = []
                    path = [item for item in path if item[1] < depth]
                else:
                    path = []
                path.append((number, depth, label, record["source_unit_id"], raw_line))
                pending_subtitle = []
            elif (record.get("source_type") in {"heading", "title"}
                  or re.match(r"^(?:theo|by)\s+", base._fold(line))):
                if (len(line) <= 160 and base._meaningful(line)
                        and not re.search(r"[.;!?]$", line)):
                    # A new grouping axis after a table is not a child of the old axis.
                    if (prior_table and path and re.match(r"^(?:theo|by)\s+", base._fold(line))
                            and re.match(r"^(?:theo|by)\s+", base._fold(path[-1][2]))):
                        path = path[:-1]
                    pending_subtitle.append((line, record["source_unit_id"], raw_line))
    labels = [item[2] for item in path] + [item[0] for item in pending_subtitle]
    for item in path:
        witnesses.append({"source_unit_id": item[3], "exact_quote": item[4], "label": item[2]})
    witnesses.extend({"source_unit_id": unit_id, "exact_quote": quote, "label": label}
                     for label, unit_id, quote in pending_subtitle)
    return {"labels": list(_ordered(labels)), "witnesses": witnesses,
            "grouping_captions": [item[0] for item in pending_subtitle],
            "status": "EXPLICIT_LOCAL_SOURCE_HEADINGS" if labels else "NO_EXPLICIT_LOCAL_PARENT"}


def _column_label(text):
    value = re.sub(r"<br\s*/?>", " ", str(text), flags=re.I)
    for pattern in base._UNIT_PATTERNS:
        value = re.sub(pattern, " ", value, flags=re.I)
    value = _clean_label(value).strip(" :()")
    if (not base._meaningful(value) or base._fold(value) in _GENERIC_COLUMNS
            or base._duration_descriptor(value) or base._dates(value)):
        return None
    return value


def _supplement_table(table, registry, manifest, parents, existing_ids, doc_metadata, doc_scope):
    by_id = {record["source_unit_id"]: record for record in registry}
    matrix = table.get("matrix_anchor", table.get("matrix", table.get("matrix_expanded")))
    expanded = table.get("matrix_expanded", matrix)
    anchors = {(cell["row"], cell["col"]): cell for cell in table["cells"]}
    title, context, table_ids = base._table_context(table, registry)
    local_scope, scope_conflict = base._scope_state(context)
    scope = "unknown" if scope_conflict else (
        local_scope if local_scope != "unknown" else doc_scope)
    context_unit, context_unit_conflict = base._declared_unit_state(context)
    unit_ids = list(table_ids)
    if context_unit is None and not context_unit_conflict and not doc_metadata["unit_conflict"]:
        context_unit, unit_ids = doc_metadata["unit"], list(doc_metadata["unit_ids"])
    columns, column_ids, sections, section_ids, reference_cols = {}, {}, [], [], set()
    recovered, unresolved, derivations = [], [], []
    data_since_header = False

    def cell_id(row, col):
        anchor = anchors.get((row, col))
        if anchor:
            return anchor.get("id", anchor.get("cell_id"))
        for (r, c), anchor in anchors.items():
            if r == row and c <= col < c + anchor.get("colspan", 1):
                return anchor.get("id", anchor.get("cell_id"))
        return None

    for row_index, row in enumerate(matrix):
        displayed = expanded[row_index] if row_index < len(expanded) else row
        payload = []
        for col, raw in enumerate(row):
            if col == 0 or col in reference_cols or (row_index, col) not in anchors:
                continue
            column_unit, conflict = base._unit_state(" ".join(columns.get(col, [])))
            number = base._numeric(raw, base._unit(raw) or (None if conflict else column_unit or context_unit))
            if number is not None:
                payload.append((col, number))
        nonempty = [(col, str(raw).strip()) for col, raw in enumerate(row) if str(raw or "").strip()]
        axis_col, axis_raw = nonempty[0] if nonempty else (None, "")
        axis_dates = base._dates(axis_raw)
        date_axis = (len(axis_dates) == 1 and bool(payload)
                     and all(col > axis_col for col, _ in payload)
                     and not any(base._meaningful(raw) for col, raw in nonempty if col != axis_col))
        labels = [(col, str(raw).strip()) for col, raw in enumerate(row) if base._meaningful(raw)]
        unlabelled = bool(payload) and not labels and not axis_dates and not str(row[0] or "").strip()
        if date_axis or unlabelled:
            data_since_header = True
            for col, number in payload:
                canonical_id = cell_id(row_index, col)
                if canonical_id in existing_ids:
                    continue
                record = by_id[canonical_id]
                path = _ordered(columns.get(col, []))
                labels_in_column = _ordered(_column_label(value) for value in path)
                column_unit, column_conflict = base._unit_state(" ".join(path))
                inline_unit = base._unit(record["text"])
                unit = inline_unit or (None if column_conflict else column_unit or context_unit)
                context_ids = _ordered([*table_ids, *unit_ids, *section_ids, *column_ids.get(col, []),
                                        *(item["source_unit_id"] for item in parents["witnesses"]),
                                        cell_id(row_index, axis_col) if date_axis else None])
                reason = ("unlabelled_numeric_row" if unlabelled else
                          "date_axis_column_metric_unresolved" if not labels_in_column else None)
                if reason:
                    unresolved.append({
                        "classification": "SOURCE_ONLY_UNRESOLVED_NUMERIC_CELL_NOT_BINDABLE_FACT",
                        "source_document_id": manifest["source_document_id"],
                        "source_unit_id": canonical_id, "table_id": table["table_id"],
                        "block_id": record["block_id"], "page": record["page"],
                        "row": row_index, "col": col, "value": number, "raw_value": record["text"],
                        "source_quote": record["text"], "grounding": deepcopy(record.get("grounding") or {}),
                        "row_label_raw": axis_raw if date_axis else "", "row_role": (
                            "period_axis_data" if date_axis else "unlabelled_numeric_row"),
                        "metric": None, "parent_path": parents["labels"], "section_path": sections[:],
                        "column_path": list(path), "period_end": (axis_dates[0] if date_axis else
                            base._dates(" ".join(path))[0] if len(base._dates(" ".join(path))) == 1 else None),
                        "period_kind": "instant" if date_axis and re.match(
                            r"^(?:tai ngay|tai thoi diem|as at|at date)\b", base._fold(axis_raw)) else "unknown",
                        "unit": unit, "scope": scope, "context_source_ids": list(context_ids),
                        "risk_flags": [reason, "metric_semantics_unresolved"],
                        "rule_version": RULE_VERSION})
                    continue
                metric = labels_in_column[-1]
                point_axis = bool(re.match(r"^(?:tai ngay|tai thoi diem|as at|at date)\b", base._fold(axis_raw)))
                risk = []
                if not point_axis:
                    risk.append("unknown_period_kind")
                if unit is None:
                    risk.append("unknown_unit")
                if column_conflict:
                    risk.append("conflict_column_unit")
                if unit is None and (context_unit_conflict or doc_metadata["unit_conflict"]):
                    risk.append("conflict_declared_unit")
                if inline_unit and column_unit and base._fold(inline_unit) != base._fold(column_unit):
                    risk.append("conflict_inline_column_unit")
                if scope == "unknown":
                    risk.append("unknown_scope")
                if scope_conflict:
                    risk.append("conflict_scope")
                metric_path = _ordered([*parents["labels"], *sections, *labels_in_column])
                recovered.append(Fact(
                    fact_id=manifest["source_document_id"] + ":" + canonical_id,
                    source_document_id=manifest["source_document_id"], source_unit_id=canonical_id,
                    table_id=table["table_id"], block_id=record["block_id"], page=record["page"],
                    row=row_index, col=col, value=number, raw_value=record["text"], metric=metric,
                    metric_path=metric_path, column_path=path, period_end=axis_dates[0],
                    period_kind="instant" if point_axis else "unknown", unit=unit, scope=scope,
                    basis=base._basis(" ".join(metric_path)), sign_convention="as_reported",
                    table_title=title, source_quote=record["text"], grounding=deepcopy(record.get("grounding") or {}),
                    risk_flags=tuple(risk), context_source_ids=context_ids))
                derivations.append({
                    "fact_id": manifest["source_document_id"] + ":" + canonical_id,
                    "source_unit_id": canonical_id, "rule_version": RULE_VERSION,
                    "row_role": "period_axis_data", "row_label_raw": axis_raw,
                    "metric_path": {"value": list(metric_path), "rule": "SOURCE_PARENT_SECTION_COLUMN_AXIS",
                                    "witness_ids": list(context_ids)},
                    "period_end": {"value": axis_dates[0], "rule": "EXPLICIT_ROW_DATE_LOCAL_ONLY",
                                   "witness_ids": [cell_id(row_index, axis_col)]},
                    "period_kind": {"value": "instant" if point_axis else "unknown",
                                    "rule": "EXPLICIT_POINT_ROW_CAPTION" if point_axis else "UNRESOLVED_ROW_DATE_KIND",
                                    "witness_ids": [cell_id(row_index, axis_col)]},
                    "unit": {"value": unit, "rule": "INLINE_OR_COLUMN_OR_DECLARED_SOURCE_UNIT",
                             "witness_ids": list(_ordered([canonical_id, *column_ids.get(col, []), *unit_ids]))},
                    "risk_flags": risk})
            # A dated balance row is a local observation, never a persistent column header.
            continue
        if payload:
            data_since_header = True
            continue
        declarations = [(col, *base._declared_unit_state(raw)) for col, raw in enumerate(row)
                        if re.match(r"^(?:don vi tinh|don vi|unit|currency)\b", base._fold(raw))]
        declarations = [(col, unit, conflict) for col, unit, conflict in declarations
                        if unit is not None or conflict]
        declared_values = {base._fold(unit) for _, unit, _ in declarations if unit is not None}
        if any(conflict for _, _, conflict in declarations) or len(declared_values) > 1:
            context_unit, context_unit_conflict = None, True
            unit_ids = [cell_id(row_index, col) for col, _, _ in declarations]
        elif len(declared_values) == 1:
            context_unit, context_unit_conflict = declarations[0][1], False
            unit_ids = [cell_id(row_index, col) for col, _, _ in declarations]
        dates_in_row = bool(base._dates(" ".join(str(value or "") for value in displayed)))
        is_header = (dates_in_row or len(labels) > 1 or any(base._unit(value) for value in displayed)
                     or (len(labels) == 1 and labels[0][0] > 0))
        if is_header:
            if data_since_header:
                columns, column_ids, sections, section_ids, reference_cols = {}, {}, [], [], set()
                data_since_header = False
            for col, raw in enumerate(displayed):
                text = str(raw or "").strip()
                if not text:
                    continue
                if base._fold(text) in base._REFERENCE:
                    reference_cols.add(col)
                    continue
                if base._dates(text):
                    columns[col] = [value for value in columns.get(col, []) if not base._dates(value)] + [text]
                elif base._meaningful(text) or base._unit(text):
                    columns[col] = columns.get(col, []) + [text]
                unit_id = cell_id(row_index, col)
                if unit_id:
                    column_ids[col] = list(_ordered([*column_ids.get(col, []), unit_id]))
        elif len(labels) == 1:
            col, label = labels[0]
            sections = [base._metric_label(label)]
            section_ids = [cell_id(row_index, col)] if cell_id(row_index, col) else []
    return recovered, unresolved, derivations


def ingest_document(tables, source_registry, document_manifest):
    """Create a new catalog without mutating source objects or R1/R2 behavior."""
    original = base.ingest_document(tables, source_registry, document_manifest)
    table_list = base._tables(tables)
    parents = {table["table_id"]: _parent_context(table, source_registry) for table in table_list}
    facts = []
    derivations = deepcopy(original["metadata_derivations"])
    by_derivation = {item["source_unit_id"]: item for item in derivations}
    for fact in original["facts"]:
        parent = parents[fact.table_id]
        metric_path = _ordered([*parent["labels"], *fact.metric_path])
        context_ids = _ordered([*fact.context_source_ids,
                                *(item["source_unit_id"] for item in parent["witnesses"])])
        facts.append(replace(fact, metric_path=metric_path, context_source_ids=context_ids))
        by_derivation[fact.source_unit_id]["r5_metric_path"] = {
            "value": list(metric_path), "rule": "EXPLICIT_SOURCE_PARENT_PLUS_BASE_PATH",
            "witnesses": deepcopy(parent["witnesses"]), "rule_version": RULE_VERSION}
    existing_ids = {fact.source_unit_id for fact in facts}
    doc_metadata = base._document_metadata(source_registry)
    doc_scope = original["diagnostics"]["document_scope"]
    unresolved = []
    recovered_count = 0
    for table in table_list:
        recovered, missing, trace = _supplement_table(
            table, source_registry, document_manifest, parents[table["table_id"]], existing_ids,
            doc_metadata, doc_scope)
        facts.extend(recovered)
        unresolved.extend(missing)
        derivations.extend(trace)
        recovered_count += len(recovered)
        existing_ids.update(fact.source_unit_id for fact in recovered)
    order = {table["table_id"]: index for index, table in enumerate(table_list)}
    facts.sort(key=lambda fact: (order[fact.table_id], fact.row, fact.col))
    facts_by_id = {fact.source_unit_id: fact for fact in facts}
    if len(facts_by_id) != len(facts):
        raise ValueError("R5 duplicate canonical numeric fact")
    derivations.sort(key=lambda item: (order[facts_by_id[item["source_unit_id"]].table_id],
                                      facts_by_id[item["source_unit_id"]].row,
                                      facts_by_id[item["source_unit_id"]].col))
    diagnostics = deepcopy(original["diagnostics"])
    diagnostics["base_decoder_counts"] = diagnostics.pop("counts")
    risk_counts = Counter(flag for fact in facts for flag in fact.risk_flags)
    diagnostics["counts"] = {"facts": len(facts), "tables": len(table_list),
                              **{"risk:" + flag: count for flag, count in sorted(risk_counts.items())}}
    diagnostics.update({
        "classification": "NEW_V11_R5_SOURCE_HIERARCHY_NOT_HISTORICAL_SOURCE",
        "base_fact_rule_version": original["diagnostics"]["fact_rule_version"],
        "fact_rule_version": RULE_VERSION,
        "base_fact_count": len(original["facts"]), "fact_count": len(facts),
        "recovered_date_axis_cells": recovered_count, "unresolved_numeric_cells": len(unresolved),
        "hierarchy_status_counts": dict(Counter(item["status"] for item in parents.values()))})
    return {"facts": facts, "metadata_derivations": derivations, "diagnostics": diagnostics,
            "source_hierarchy": parents, "unresolved_numeric_cells": unresolved}
