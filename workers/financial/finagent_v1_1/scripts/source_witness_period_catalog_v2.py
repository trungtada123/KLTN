"""Catalog kỳ nguồn v2: giữ mọi cột số, loại cột mã bằng header có chứng cứ.

Chỉ thay metadata kỳ và danh sách cell số; không đổi metric/headings/scope/unit,
điểm hay thứ tự xếp hạng. Không đọc file, câu hỏi, Gold hoặc outputs.
"""
from copy import deepcopy
import re
from types import FunctionType

try:
    from scripts import source_witness_pool_reranker_v1 as base
except (ModuleNotFoundError, ImportError):
    import source_witness_pool_reranker_v1 as base

context, binding = base.context, base.binding
REVISION = "source_witness_period_catalog_v2"
RULE_VERSION, POLICY = base.RULE_VERSION, deepcopy(base.POLICY)
_NON_DATA = re.compile(r"^(?:ma so|ma chi tieu|thuyet minh|ghi chu|stt|so thu tu|notes?|code)(?:\s*\([^)]*\))?$")
_HEADER_LABEL = re.compile(r"^(?:chi tieu|noi dung|dien giai|khoan muc|ten chi tieu|description|items?)$")


def _identity(cell):
    return cell.get("id", cell.get("cell_id"))


def _covers(cell, col):
    return cell["col"] <= col < cell["col"] + cell.get("colspan", 1)


def _canonical(index, table):
    return [cell for cell in table.get("cells", []) if context._canonical_cell(index, cell, table)]


def _body_rows(cells):
    """Dòng đầu có nhãn chữ + số ở bên phải; không ưu tiên vị trí cột."""
    by_row = {}
    for cell in cells:
        by_row.setdefault(cell["row"], []).append(cell)
    body = {}
    for row, items in sorted(by_row.items()):
        labels = [c for c in cells if c["row"] <= row < c["row"] + c.get("rowspan", 1)
                  and any(x.isalpha() for x in binding.visible(c.get("markdown")))
                  and not _HEADER_LABEL.fullmatch(base._phrase(c.get("markdown")))
                  and not _NON_DATA.fullmatch(base._phrase(c.get("markdown")))
                  and not context._numeric(c.get("markdown"))
                  and not binding.period_features(c.get("markdown"))["dates"]]
        values = [c for c in items if context._numeric(c.get("markdown"))
                  and any(label["col"] + label.get("colspan", 1) <= c["col"] for label in labels)]
        if values:
            body[row] = {"labels": labels, "values": values}
    return body


def _column_headers(cells, boundary, col=None):
    return [cell for cell in cells if cell["row"] < boundary
            and (col is None or _covers(cell, col))]


def _period_with_headers(candidate, table, cell, index, header_cells):
    # Tạo function riêng với globals riêng; không monkeypatch module frozen/helper.
    environment = dict(context._period.__globals__)
    environment["_header_cells"] = lambda unused_index, unused_table, col=None: [
        h for h in header_cells if col is None or any(_covers(h, covered_col)
            for covered_col in range(cell["col"], cell["col"] + cell.get("colspan", 1)))]
    resolve = FunctionType(context._period.__code__, environment, context._period.__name__,
                           context._period.__defaults__, context._period.__closure__)
    state = resolve(candidate, table, cell, index)
    state["witnesses"] = context._witnesses(index, [candidate["candidate_id"]],
        "VALUE_CELL", "CANONICAL_SOURCE_ID_COORDINATES_AND_VALUE_VERIFIED") + state["witnesses"]
    return state


def table_column_period_metadata(table, index):
    """Trả kỳ/cell số và catalog cột có exact source witnesses, không có query."""
    cells = _canonical(index, table)
    body = _body_rows(cells)
    if not body:
        return {"period": {"status": "UNRESOLVED", "states": []}, "numeric_source_ids": [],
                "period_revision_proof": {"revision": REVISION, "status": "UNRESOLVED",
                    "reason": "NO_CANONICAL_LABELLED_NUMERIC_BODY_ROW", "columns": []}}
    boundary = min(body)
    headers = _column_headers(cells, boundary)
    columns = sorted({cell["col"] for row in body.values() for cell in row["values"]})
    proof_columns, numeric_ids, states = [], [], []
    for col in columns:
        covering = [header for header in headers if _covers(header, col)]
        exclusions = [header for header in covering
                      if _NON_DATA.fullmatch(base._phrase(header.get("markdown")))]
        proofs = [base._proof(index["registry"][_identity(header)], "CANONICAL_COLUMN_ROLE_HEADER")
                  for header in covering]
        values = [cell for row in body.values() for cell in row["values"] if cell["col"] == col]
        item = {"col": col, "status": "EXCLUDED_NON_DATA" if exclusions else "NUMERIC_DATA_CANDIDATE",
                "header_witnesses": proofs, "value_source_ids": [_identity(cell) for cell in values],
                "exclusion_header_ids": [_identity(header) for header in exclusions]}
        proof_columns.append(item)
        if exclusions:
            continue
        for cell in values:
            identity = _identity(cell)
            numeric_ids.append(identity)
            candidate = {"candidate_id": identity, "source_document_id": index["source_document_id"],
                         "table_id": table["table_id"], "page": table["page"], "row": cell["row"],
                         "col": col, "value": cell.get("markdown")}
            states.append(_period_with_headers(candidate, table, cell, index, headers))
    period_states, seen = [], set()
    for state in states:
        signature = base._hash({k: state[k] for k in ("status", "value", "reason")})
        if signature not in seen:
            seen.add(signature)
            period_states.append(state)
    status = "VERIFIED" if states and all(state["status"] == "VERIFIED" for state in states) else "UNRESOLVED"
    return {"period": {"status": status, "states": period_states},
            "numeric_source_ids": list(dict.fromkeys(numeric_ids)),
            "period_revision_proof": {"revision": REVISION, "status": status,
                "reason": "ALL_CANONICAL_RIGHT_OF_LABEL_NUMERIC_COLUMNS_WITH_EXPLICIT_NONDATA_EXCLUSIONS",
                "header_band_end_row_exclusive": boundary,
                "body_boundary_label_ids": [_identity(c) for c in body[boundary]["labels"]],
                "body_boundary_label_witnesses": [base._proof(index["registry"][_identity(c)],
                    "CANONICAL_BODY_ROW_LABEL") for c in body[boundary]["labels"]],
                "columns": proof_columns}}


def build_period_metadata(chunks, *, tables, source_registry, document_manifest):
    """Catalog v1-compatible; chỉ sửa kỳ/cell số bằng cấu trúc nguồn độc lập query."""
    result = base.build_pool_metadata(chunks, tables=tables, source_registry=source_registry,
                                      document_manifest=document_manifest)
    index = context.build_context_index(tables, source_registry, document_manifest)
    cached = {}
    for item in result["candidates"].values():
        table_id = item.get("table_id")
        if item["source_type"] == "table" and item["status"] == "VERIFIED" and table_id in index["tables"]:
            if table_id not in cached:
                cached[table_id] = table_column_period_metadata(index["tables"][table_id], index)
            item.update(deepcopy(cached[table_id]))
            item.pop("source_proof_sha256", None)
            item["source_proof_sha256"] = base._hash(item)
    result["period_catalog_revision"] = REVISION
    result.pop("catalog_sha256", None)
    result["catalog_sha256"] = base._hash(result)
    return result
