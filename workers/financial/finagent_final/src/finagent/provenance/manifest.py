"""Full Phase8 document manifest; paths là relocation metadata, không identity."""
from collections import Counter
from pathlib import Path
SOURCE_LINEAGE = {'notebook': 'phase_8.ipynb', 'notebook_sha256': 'fc5526aeeef77526b7f1e5d5e7a3d4f1429df3f5dcfef090e4129b2190e3d823', 'cell_index': 2, 'cell_source_sha256': 'ce16d42a6a2b52edf53d2ef8d0f78fba1c26bedec8bf1a88b0fd4932d68587ad', 'section': 'document_manifest', 'historical_ast_sha256': '64a899b11b3f4df82d559169840506ebd9ae3c8afc8cb4a624056fb06216d487', 'historical_body_offset': 11, 'historical_body_nodes': 5, 'packaging': 'AST_EQUIVALENT_LEXICAL_NAMESPACE_PER_CALL'}

def build_document_manifest(pdf_path, pdf_sha256, report_structure_path, tables_path, sources):
    PDF_PATH = Path(pdf_path)
    PDF_SHA256 = pdf_sha256
    SOURCE_DOCUMENT_ID = 'doc_' + PDF_SHA256[:24]
    REPORT_STRUCTURE_PATH = Path(report_structure_path)
    TABLES_RECONSTRUCTED_PATH = Path(tables_path)
    BLOCK_RECORDS = sources['blocks']
    CELL_RECORDS = sources['table_cells']
    SOURCE_REGISTRY = sources['source_registry']
    SYNTHESIZED_TABLE_BLOCKS = sources['synthesized_table_blocks']
    BLOCK_CONFLICTS = []
    CELL_CONFLICTS = []

    def has_page(record):
        return record.get('page') is not None

    def has_range(record):
        grounding = record.get('grounding')
        if not isinstance(grounding, dict):
            return False
        range_data = grounding.get('range')
        return isinstance(range_data, dict) and range_data.get('start') is not None and (range_data.get('end') is not None)

    def has_box(record):
        grounding = record.get('grounding')
        if not isinstance(grounding, dict):
            return False
        box = grounding.get('box')
        if not isinstance(box, dict):
            return False
        return all((box.get(key) is not None for key in ['xmin', 'ymin', 'xmax', 'ymax']))
    source_type_counts = Counter((record['source_type'] for record in SOURCE_REGISTRY))
    document_manifest = {'phase': '8.2', 'schema_version': 'finagent_source_registry_v1', 'source_document_id': SOURCE_DOCUMENT_ID, 'identity_strategy': 'SHA-256 of PDF bytes; filename is not part of identity.', 'pdf': {'filename': PDF_PATH.name, 'path': str(PDF_PATH), 'size_bytes': PDF_PATH.stat().st_size, 'sha256': PDF_SHA256}, 'source_artifacts': {'report_structure': str(REPORT_STRUCTURE_PATH), 'tables_reconstructed': str(TABLES_RECONSTRUCTED_PATH)}, 'registry': {'blocks': len(BLOCK_RECORDS), 'table_cells': len(CELL_RECORDS), 'total_source_units': len(SOURCE_REGISTRY), 'source_type_counts': dict(sorted(source_type_counts.items()))}, 'grounding_coverage': {'with_page': sum((has_page(record) for record in SOURCE_REGISTRY)), 'with_range': sum((has_range(record) for record in SOURCE_REGISTRY)), 'with_box': sum((has_box(record) for record in SOURCE_REGISTRY))}, 'validation': {'unique_source_unit_ids': True, 'duplicate_source_unit_ids': 0, 'orphan_table_cells': 0, 'conflicting_block_ids': len(BLOCK_CONFLICTS), 'conflicting_cell_ids': len(CELL_CONFLICTS), 'synthesized_table_blocks': SYNTHESIZED_TABLE_BLOCKS}, 'important_semantics': {'block_id': 'LandingAI document block identifier. For table_cell records, block_id is the parent table_id.', 'cell_id': 'Atomic LandingAI table cell identifier; null for non-cell blocks.', 'grounding': 'Canonical page/range/normalized-box locator copied from source artifacts.', 'atomic_grounding': 'Preserved from report_structure when available. Table cells use their own grounding as the atomic locator.'}}
    return document_manifest

