"""Table reconstruction và chunking frozen, không API hoặc Gold."""

from .c1 import chunk_c1
from .c3 import chunk_c3
from .tables import reconstruct_tables

__all__ = ["reconstruct_tables", "chunk_c1", "chunk_c3", "reconstruct_upstream"]


def reconstruct_upstream(report_structure, pdf_sha256, tokenizer=None):
    """Compose exact Phase2/4/8 producers tại saved parser boundary."""
    from ..provenance import build_c1_provenance, build_source_registry

    if not isinstance(pdf_sha256, str) or len(pdf_sha256) != 64:
        raise ValueError("PDF SHA-256 phải có 64 hexadecimal characters.")
    try:
        int(pdf_sha256, 16)
    except ValueError as error:
        raise ValueError("PDF SHA-256 không hợp lệ.") from error
    structure = report_structure.get("structure", report_structure)
    tables = reconstruct_tables(structure)
    c1_rows = chunk_c1(structure, tokenizer)
    c3_rows = chunk_c3(structure, tables, tokenizer)
    source_document_id = "doc_" + pdf_sha256[:24]
    sources = build_source_registry(structure, tables, source_document_id)
    registry = sources["source_registry"]
    provenance = build_c1_provenance(c1_rows, registry, source_document_id)
    return {
        "tables": tables,
        "c1_rows": c1_rows,
        "c1_chunks": c1_rows,
        "c3_rows": c3_rows,
        "c3_chunks": c3_rows,
        "source_registry": registry,
        "registry": registry,
        "provenance": provenance,
        "blocks": sources["blocks"],
        "table_cells": sources["table_cells"],
        "source_document_id": source_document_id,
        "report_structure": structure,
        "manifest": {"source_document_id": source_document_id,
                     "pdf": {"sha256": pdf_sha256}},
        "synthesized_table_blocks": sources["synthesized_table_blocks"],
    }
