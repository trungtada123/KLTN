"""Liên kết dòng–cột từ nguồn; chỉ sửa eligibility của hai bonus v1.

Không I/O, không model, không thay pool/K/weights hoặc metadata từ câu hỏi.
"""
from copy import deepcopy
import re

try:
    from scripts import source_witness_pool_reranker_v1 as base
except (ModuleNotFoundError, ImportError):
    import source_witness_pool_reranker_v1 as base

context, binding = base.context, base.binding
AXIS_VERSION = "source_witness_axis_reranker_v2"
# Các nhãn trình bày/structural không định danh một chỉ tiêu cột.
_PRESENTATION = {
    "chi tieu", "noi dung", "ma so", "thuyet minh", "gia tri", "so du", "so tien",
    "nam nay", "nam truoc", "ky nay", "ky truoc", "dau ky", "cuoi ky", "tong cong",
    "cong", "ty le", "ty trong", "total", "amount", "balance", "value", "description",
    "note", "code", "item", "current period", "previous period", "ten cong ty",
    "ten doanh nghiep", "company name", "entity name",
}
_IDENTIFIER_HEADERS = {"stt", "so thu tu", "ma so", "ma chi tieu", "thuyet minh", "note", "code", "no", "no."}
_FOOTNOTE = re.compile(r"\s*(\((?:[ivxlcdm]{1,6}|\d{1,3})\))\s*$", re.I)
_PERCENT = re.compile(r"%|\bphan tram\b")


def _cell_id(cell):
    return cell.get("id", cell.get("cell_id"))


def _header_band(table, index):
    """Biên header là dòng đầu có label chữ rồi giá trị số, không theo col>=2."""
    rows = {}
    for cell in table.get("cells", []):
        if context._canonical_cell(index, cell, table):
            rows.setdefault(cell["row"], []).append(cell)
    data_rows = []
    for row, cells in rows.items():
        for value in cells:
            if not context._numeric(value.get("markdown")):
                continue
            if any(label["col"] < value["col"] and base._phrase(label.get("markdown")) not in (_PRESENTATION | _IDENTIFIER_HEADERS)
                   and any(c.isalpha() for c in binding.visible(label.get("markdown")))
                   and not context._numeric(label.get("markdown")) for label in cells):
                data_rows.append(row)
                break
    if not data_rows:
        return [], rows, None
    first = min(data_rows)
    return [cell for row, cells in rows.items() if row < first for cell in cells], rows, first


def _column_features(source):
    result = []
    # Một label/header nhiều dòng được tách tại markup nguồn, không ghép body.
    for line in re.split(r"<br\s*/?>|\r?\n", source["text"], flags=re.I):
        raw = binding.visible(line)
        features = binding.period_features(raw)
        if features["dates"] or features["years"] or features["relative"] or features["quarters"]:
            continue
        # Chỉ bỏ suffix trình bày đơn vị; exact_quote vẫn nguyên cell nguồn.
        label = raw
        suffix = re.search(r"\s*\(([^()]*)\)\s*$", label)
        if suffix and context._UNIT_TOKEN.fullmatch(binding.fold(suffix[1])):
            label = label[:suffix.start()].rstrip()
        label = re.sub(r"\s*%\s*$", "", label)
        phrase = base._phrase(label)
        if phrase in _PRESENTATION or not base._usable_phrase(phrase):
            continue
        unit = context._UNIT_TOKEN.fullmatch(binding.fold(raw))
        if unit or context._UNIT_DECLARATION.match(binding.fold(raw)):
            continue
        if phrase not in binding.fold(source["text"]):
            continue
        result.append({"phrase": phrase, "proof": base._proof(source, "CANONICAL_COLUMN_METRIC", phrase=phrase)})
    return base._unique_features(result)


def _footnote_witnesses(table, source, index):
    text = binding.visible(source["text"])
    match = _FOOTNOTE.search(text)
    if not match:
        return None
    marker = match[1]
    # <sup> có nghĩa chú thích ngay trong cấu trúc cell nguồn.
    structural = re.search(r"<sup\b[^>]*>\s*" + re.escape(marker) + r"\s*</sup>\s*$", source["text"], re.I)
    if structural:
        return marker, [base._proof(source, "STRUCTURAL_SUPERSCRIPT_FOOTNOTE")]
    end = (table.get("grounding") or {}).get("range", {}).get("end")
    if type(end) is not int:
        return None
    next_start = min((binding._range_start(other) for other in index["tables"].values()
                     if other.get("page") == table.get("page") and binding._range_start(other) is not None
                     and binding._range_start(other) >= end), default=None)
    witnesses = []
    for row in index["registry"].values():
        if row.get("source_type") not in base._TEXT_TYPES or row.get("page") != table.get("page"):
            continue
        start = binding._range_start(row)
        if start is None or start < end or (next_start is not None and start >= next_start):
            continue
        for line in row.get("text", "").splitlines():
            if re.match(r"^\s*" + re.escape(marker) + r"(?:\s|$)", binding.visible(line), re.I):
                witnesses.append(base._proof(row, "LOCAL_CANONICAL_FOOTNOTE_DEFINITION"))
                break
    return (marker, witnesses) if witnesses else None


def _row_features(cell, table, index):
    source = index["registry"][_cell_id(cell)]
    phrase = base._phrase(cell.get("markdown"))
    result = []
    if base._usable_phrase(phrase):
        result.append({"phrase": phrase, "proof": base._proof(source, "CANONICAL_AXIS_ROW_LABEL", phrase=phrase)})
    note = _footnote_witnesses(table, source, index)
    if note:
        marker, witnesses = note
        visible = binding.visible(source["text"])
        label = visible[:_FOOTNOTE.search(visible).start()].rstrip()
        clean = base._phrase(label)
        if base._usable_phrase(clean):
            result.append({"phrase": clean, "proof": base._proof(source, "SOURCE_LINKED_FOOTNOTE_ROW_LABEL", phrase=clean),
                           "footnote_marker": marker, "footnote_witnesses": witnesses})
    return base._unique_features(result)


def _axes(table, index):
    headers, rows, first = _header_band(table, index)
    axes, ambiguous = [], []
    if first is None:
        return {"status": "UNRESOLVED", "rows": [], "reason": "NO_SOURCE_DATA_ROW"}
    for row, cells in sorted(rows.items()):
        if row < first:
            continue
        def column_headers(col):
            return [h for h in headers if h["col"] <= col < h["col"] + h.get("colspan", 1)]
        def identifier_column(col):
            return any(base._phrase(h.get("markdown")) in _IDENTIFIER_HEADERS for h in column_headers(col))
        values = [cell for cell in cells if context._numeric(cell.get("markdown")) and not identifier_column(cell["col"])]
        if not values:
            continue
        first_value = min(cell["col"] for cell in values)
        labels = [cell for cell in cells if cell["col"] < first_value
                  and any(c.isalpha() for c in binding.visible(cell.get("markdown")))]
        row_features = base._unique_features([feature for cell in labels for feature in _row_features(cell, table, index)])
        for value in values:
            paths=[]
            for col in range(value["col"],value["col"]+value.get("colspan",1)):
                sources=[index["registry"][_cell_id(h)] for h in column_headers(col)]
                phrases=base._unique_features([feature for source in sources for feature in _column_features(source)])
                units=set()
                for source in sources:
                    for match in context._UNIT_TOKEN.finditer(binding.fold(source["text"])):
                        units.add("%" if _PERCENT.fullmatch(match[0]) else match[0])
                paths.append((sources,phrases,units))
            signatures={(tuple(sorted({f["phrase"] for f in phrases})),tuple(sorted(units))) for _,phrases,units in paths}
            if len(signatures)!=1:
                ambiguous.append({"value_source_id":_cell_id(value),"reason":"MERGED_VALUE_DIFFERENT_COLUMN_AXES_OR_UNITS",
                    "witnesses":[base._proof(index["registry"][_cell_id(value)],"AMBIGUOUS_MERGED_SOURCE_VALUE"),
                                 *[base._proof(source,"MERGED_VALUE_COLUMN_HEADER") for sources,_,_ in paths for source in sources]]})
                continue
            header_sources=list({source["source_unit_id"]:source for sources,_,_ in paths for source in sources}.values())
            features = base._unique_features([feature for source in header_sources for feature in _column_features(source)])
            unit_witnesses = [base._proof(source, "SOURCE_PERCENT_COLUMN_OR_VALUE") for source in [
                *header_sources, index["registry"][_cell_id(value)]] if _PERCENT.search(binding.fold(source["text"]))]
            if row_features and features:
                axes.append({"row": row, "col": value["col"], "value_source_id": _cell_id(value),
                             "row_features": deepcopy(row_features), "column_features": features,
                             "percent_unit_verified": bool(unit_witnesses), "unit_witnesses": unit_witnesses})
    return {"status": "VERIFIED" if axes else "UNRESOLVED", "rows": axes,"unresolved_value_spans":ambiguous,
            "reason": "CANONICAL_ROW_HEADER_VALUE_SAME_COLUMN" if axes else "NO_EXPLICIT_COLUMN_METRIC"}


def build_axis_metadata(chunks, *, tables, source_registry, document_manifest, base_metadata=None):
    """Catalog source-only; có thể compose trên catalog period-only đã sửa."""
    result = deepcopy(base_metadata) if base_metadata is not None else base.build_pool_metadata(
        chunks, tables=tables, source_registry=source_registry, document_manifest=document_manifest)
    if result.get("rule_version") != base.RULE_VERSION or result.get("policy") != base.POLICY:
        raise ValueError("Base catalog version/policy drift")
    index = context.build_context_index(tables, source_registry, document_manifest)
    if result.get("source_document_id") != index["source_document_id"]:
        raise ValueError("Axis/base document identity mismatch")
    for candidate in result["candidates"].values():
        table = index["tables"].get(candidate.get("table_id"))
        candidate["row_column_axes"] = (_axes(table, index) if table is not None and candidate.get("status") == "VERIFIED"
                                        else {"status": "UNRESOLVED", "rows": [], "reason": "NOT_CANONICAL_TABLE"})
        candidate.pop("source_proof_sha256", None)
        candidate["source_proof_sha256"] = base._hash(candidate)
    result["axis_revision"] = {"version": AXIS_VERSION, "weights_unchanged": True,
                               "query_independent": True, "unknown_axis_bonus": 0,
                               "activation": "EXACT_MAXIMAL_CANONICAL_COLUMN_METRIC_PHRASE_IN_QUERY"}
    result.pop("catalog_sha256", None)
    result["catalog_sha256"] = base._hash(result)
    return result


def rerank_axis_pool(question, *, pool, metadata):
    """Không loại candidate; điều kiện bonus dựa đồng thời dòng/cột có nguồn."""
    if metadata.get("axis_revision", {}).get("version") != AXIS_VERSION:
        raise ValueError("Axis catalog version required")
    result = base.rerank_pool(question, pool=pool, metadata=metadata)
    catalog = metadata["candidates"]
    axes = [axis for candidate in catalog.values() for axis in candidate["row_column_axes"]["rows"]]
    column_mentions = base._mentions(question, [feature["phrase"] for axis in axes for feature in axis["column_features"]])
    required = {mention["phrase"] for mention in column_mentions}
    row_mentions = base._mentions(question, [feature["phrase"] for axis in axes for feature in axis["row_features"]])
    rows = {mention["phrase"] for mention in row_mentions}
    percent_required = bool(_PERCENT.search(binding.fold(question)))
    active = bool(required)
    by_id = {entry["chunk_id"]: entry for entry in pool}
    traces = result["trace"]
    for trace in traces:
        candidate = catalog[trace["chunk_id"]]
        hits = []
        for axis in candidate["row_column_axes"]["rows"]:
            row_hits = [feature for feature in axis["row_features"] if feature["phrase"] in rows]
            col_hits = [feature for feature in axis["column_features"] if feature["phrase"] in required]
            if row_hits and col_hits and (not percent_required or axis["percent_unit_verified"]):
                hits.append({**deepcopy(axis), "matched_row_features": deepcopy(row_hits), "matched_column_features": deepcopy(col_hits)})
        trace["axis_matches"] = hits
        trace["axis_constraint_active"] = active
        trace["v1_components_before_axis"] = deepcopy(trace["components"])
        if active and candidate["source_type"] == "table":
            eligible = result["query_features"]["explicit_quantitative"] and bool(hits)
            trace["components"]["metric_exact"] = base.POLICY["metric_exact"] if eligible else 0.0
            trace["components"]["numeric_metric_table"] = base.POLICY["numeric_metric_table"] if eligible else 0.0
        trace["source_score_delta"] = sum(trace["components"].values())
        trace["rerank_score"] = trace["frozen_rrf_score"] + trace["source_score_delta"]
    def key(trace):
        row = by_id[trace["chunk_id"]]
        best = row.get("_best_rank")
        if best is None:
            best = min((row[name] for name in ("dense_rank", "bm25_rank") if type(row.get(name)) is int), default=10**9)
        return (-trace["rerank_score"], -row["rrf_score"], best, row.get("position", trace["original_rank"] - 1), trace["original_rank"] - 1)
    traces.sort(key=key)
    for rank, trace in enumerate(traces, 1):
        trace["reranked_rank"] = rank
    result.update(ranking=[by_id[trace["chunk_id"]] for trace in traces], trace=traces,
                  top5_ids=[trace["chunk_id"] for trace in traces[:base.POLICY["top_k"]]], axis_revision=AXIS_VERSION)
    result["query_features"]["axis"] = {"active": active, "column_mentions": column_mentions,
        "row_mentions": row_mentions, "explicit_percent_unit_required": percent_required}
    return result
