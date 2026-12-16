"""Một thay đổi corpus text: prefix trích nguyên văn nguồn cùng trang.

Hàm thuần, không I/O/model/query. Giữ membership/ID/order/metadata C1.
Nguồn cùng trang là context quan sát được, chưa phải quyền sở hữu metadata
của từng bảng. Không suy unit/scope/period và không dùng tên doanh nghiệp.
"""
from copy import deepcopy
import hashlib


CLASSIFICATION = "V1_1_CONTEXTUAL_INDEX_TEXT_NOT_FROZEN_V1"
RULE_VERSION = "same_page_source_quotes_prefix_v1"
LINEAGE = "scripts/raw_context_challenger_v1.py::build_inputs"
PREFIX = ("NGỮ CẢNH NGUỒN CÙNG TRANG — TRÍCH NGUYÊN VĂN; "
          "CHƯA KHẲNG ĐỊNH METADATA NÀY THUỘC TỪNG BẢNG")
CONTENT_MARKER = "NỘI DUNG C1 NGUYÊN BẢN"


def require(condition, message):
    if not condition:
        raise ValueError("RETRIEVAL_CONTEXT_REPRESENTATION: " + message)


def _reject_annotations(value):
    if isinstance(value, dict):
        for key, item in value.items():
            key = str(key).casefold()
            require(not any(x in key for x in ("gold", "adjudicat", "expected_answer", "expected_trace"))
                    and key not in {"category", "question", "qa_id", "answer_text", "answer_components",
                        "calculation_trace", "routing_label", "information_required", "trap_note", "top5_support_label"},
                    "question/Gold/evaluation annotation in source inputs")
            _reject_annotations(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _reject_annotations(item)


def _unique(rows, key, label):
    require(isinstance(rows, list) and bool(rows), label + " missing")
    identities = [r.get(key) if isinstance(r, dict) else None for r in rows]
    require(all(isinstance(x, str) and x for x in identities) and len(set(identities)) == len(identities),
            label + " duplicate/missing ID")
    return dict(zip(identities, rows))


def _sha(value):
    return hashlib.sha256(value.encode("utf8")).hexdigest()


def _render(original, items):
    if not items:
        return original
    records = [f"[source_unit_id={r['source_unit_id']}; page={r['page']}]\n{r['quote']}" for r in items]
    return PREFIX + "\n" + "\n\n".join(records) + "\n\n" + CONTENT_MARKER + "\n" + original


def build_contextual_corpus(chunks, registry, document_manifest=None):
    """Return rows(content indexed), source proofs, and corpus-only summary.

    `rows` giữ nguyên tất cả field trừ content dùng riêng để index. Vì vậy
    token_count vẫn là metadata C1 gốc, không phải token length text index.
    Caller phải persist corpus gốc riêng và trả canonical content cho downstream.

    Quy tắc lấy quotes giữ nguyên predicate/order từ build_inputs của raw
    challenger: mọi record non-table có text không rỗng cùng page, không thêm
    table/cell, không chọn theo question, không tìm sang trang khác.
    """
    _reject_annotations((chunks, registry, document_manifest))
    _unique(chunks, "chunk_id", "canonical chunks")
    _unique(registry, "source_unit_id", "source registry")
    documents = {r.get("source_document_id") for r in registry}
    require(len(documents) == 1 and all(isinstance(x, str) and x for x in documents), "registry document mismatch")
    document_id = next(iter(documents))
    if document_manifest is not None:
        require(isinstance(document_manifest, dict) and document_manifest.get("source_document_id") == document_id,
                "manifest document identity mismatch")
    by_block, by_page = {}, {}
    for row in registry:
        by_block.setdefault(row.get("block_id"), []).append(row)
        # Predicate và iteration order giống exact source của challenger trước.
        if row.get("source_type") not in {"table", "table_cell"} and not row.get("table"):
            if isinstance(row.get("text"), str) and row["text"]:
                by_page.setdefault(row.get("page"), []).append(row)
    rows, proofs = [], []
    for chunk in chunks:
        page = chunk.get("page")
        require(type(page) is int and page >= 1, "canonical chunk page invalid")
        require(chunk.get("source_document_id", document_id) == document_id, "chunk document identity mismatch")
        require(isinstance(chunk.get("content"), str) and bool(chunk["content"]), "canonical content missing")
        block_ids = chunk.get("source_block_ids") or [chunk.get("block_id")]
        require(isinstance(block_ids, list) and block_ids and all(b and b in by_block for b in block_ids),
                "canonical source block missing")
        require(all(r.get("page") == page for b in block_ids for r in by_block[b]), "canonical block page drift")
        if chunk.get("source_type") == "table":
            require(chunk.get("block_id") and any((r.get("table") or {}).get("table_id") == chunk["block_id"]
                    for r in by_block[chunk["block_id"]]), "canonical table ID drift")
        items = [{"source_unit_id": r["source_unit_id"], "source_document_id": r["source_document_id"],
                  "page": r["page"], "block_id": r["block_id"], "quote": r["text"]}
                 for r in by_page.get(page, [])]
        indexed = _render(chunk["content"], items)
        copied = deepcopy(chunk)
        copied["content"] = indexed
        rows.append(copied)
        proofs.append({"chunk_id": chunk["chunk_id"], "source_document_id": document_id, "page": page,
            "classification": CLASSIFICATION, "rule_version": RULE_VERSION, "lineage": LINEAGE,
            "context_source_relation": "SAME_PAGE_NOT_TABLE_OWNERSHIP", "canonical_block_ids": list(block_ids),
            "original_content_sha256": _sha(chunk["content"]), "indexed_content_sha256": _sha(indexed),
            "original_content_char_count": len(chunk["content"]), "indexed_content_char_count": len(indexed),
            "prefix_char_count": len(indexed) - len(chunk["content"]), "items": deepcopy(items),
            "metadata_states": {key: {"status": "UNRESOLVED", "value": None,
                "reason": "EXACT_QUOTES_AVAILABLE_NOT_ASSIGNED_AS_TABLE_METADATA"}
                for key in ("document_title", "section", "table_title", "scope", "period", "unit")}})
    return {"rows": rows, "proofs": proofs, "summary": {
        "classification": CLASSIFICATION, "rule_version": RULE_VERSION, "source_document_id": document_id,
        "chunk_count": len(rows), "contextualized_chunks": sum(bool(p["items"]) for p in proofs),
        "context_quote_instances": sum(len(p["items"]) for p in proofs),
        "original_content_chars": sum(p["original_content_char_count"] for p in proofs),
        "indexed_content_chars": sum(p["indexed_content_char_count"] for p in proofs),
        "max_prefix_chars": max((p["prefix_char_count"] for p in proofs), default=0),
        "max_indexed_content_chars": max((p["indexed_content_char_count"] for p in proofs), default=0),
        "question_input": False, "metadata_imputation": False, "cross_page_inheritance": False,
        "corpus_membership_order_ids_changed": False, "token_count_field_basis": "ORIGINAL_C1_ONLY",
        "truncation_added": False}}
