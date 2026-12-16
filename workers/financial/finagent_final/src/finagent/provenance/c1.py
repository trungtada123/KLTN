"""Exact verified upstream section; namespace cục bộ không chia sẻ runtime state."""
from collections import defaultdict
import hashlib
import json
SOURCE_LINEAGE = {'notebook': 'phase_8.ipynb', 'notebook_sha256': 'fc5526aeeef77526b7f1e5d5e7a3d4f1429df3f5dcfef090e4129b2190e3d823', 'cell_index': 3, 'cell_source_sha256': '2fa52da23217a8110a60eacb5aabfaf19a904d0860303618c82b8a8658290f44', 'sha256': '7354e1fa307285b50018c81d34dd53718b4413a7755e3c363f7beba7f4b0694a', 'source_bundle': 'phase9_9_reconstruction_audit/colab_runtime_regression/upstream_source_bundle.json', 'section': 'provenance', 'historical_ast_sha256': '25eb9fab28cfb0d1b1773f9ff01aabbda6d104eaf40292d8729c098b30d67ee8', 'historical_body_offset': 3, 'historical_body_nodes': 11, 'packaging': 'AST_EQUIVALENT_LEXICAL_NAMESPACE_PER_CALL'}

def build_c1_provenance(c1_chunks, source_registry, source_document_id):
    C1_CHUNKS = c1_chunks
    SOURCE_REGISTRY = source_registry
    SOURCE_DOCUMENT_ID = source_document_id
    SOURCE_BY_ID = {}
    CELLS_BY_TABLE = defaultdict(list)
    BLOCKS_BY_PAGE = defaultdict(list)
    for source in SOURCE_REGISTRY:
        source_unit_id = source['source_unit_id']
        assert source_unit_id not in SOURCE_BY_ID, f'❌ Duplicate source unit: {source_unit_id}'
        SOURCE_BY_ID[source_unit_id] = source
        source_type = source.get('source_type')
        page = source.get('page')
        if page is not None and source_type != 'table_cell':
            BLOCKS_BY_PAGE[page].append(source)
        if source_type == 'table_cell':
            table = source.get('table') or {}
            table_id = table.get('table_id')
            if table_id:
                CELLS_BY_TABLE[table_id].append(source)

    def safe_int(value, default=10 ** 9):
        try:
            if value is None:
                return default
            return int(value)
        except Exception:
            return default
    for table_id in list(CELLS_BY_TABLE.keys()):
        CELLS_BY_TABLE[table_id].sort(key=lambda source: (safe_int((source.get('table') or {}).get('row')), safe_int((source.get('table') or {}).get('col')), source['source_unit_id']))

    def sha256_text(text):
        return hashlib.sha256(str(text or '').encode('utf-8')).hexdigest()

    def grounding_signature(grounding):
        if not isinstance(grounding, dict):
            return None
        return json.dumps(grounding, sort_keys=True, ensure_ascii=False)

    def fallback_text_refs(chunk):
        page = chunk.get('page')
        chunk_groundings = chunk.get('source_groundings') or []
        if not chunk_groundings:
            return []
        target_signatures = {grounding_signature(grounding) for grounding in chunk_groundings if grounding_signature(grounding) is not None}
        matches = []
        for source in BLOCKS_BY_PAGE.get(page, []):
            signature = grounding_signature(source.get('grounding'))
            if signature in target_signatures:
                matches.append(source['source_unit_id'])
        return matches
    PROVENANCE_RECORDS = []
    for chunk in C1_CHUNKS:
        chunk_id = chunk['chunk_id']
        source_type = chunk.get('source_type')
        page = chunk.get('page')
        content = chunk.get('content')
        block_refs = []
        atomic_refs = []
        unresolved_refs = []
        resolution_mode = None
        if source_type == 'table':
            table_id = chunk.get('block_id') or chunk.get('table_id')
            resolution_mode = 'table_block_plus_all_cells'
            if table_id and table_id in SOURCE_BY_ID:
                block_refs.append(table_id)
            elif table_id:
                unresolved_refs.append(table_id)
            table_cells = CELLS_BY_TABLE.get(table_id, [])
            atomic_refs.extend((source['source_unit_id'] for source in table_cells))
        elif source_type == 'text':
            source_block_ids = chunk.get('source_block_ids') or []
            if source_block_ids:
                resolution_mode = 'explicit_source_block_ids'
            else:
                source_block_ids = fallback_text_refs(chunk)
                resolution_mode = 'grounding_fallback'
            for block_id in source_block_ids:
                if block_id in SOURCE_BY_ID:
                    block_refs.append(block_id)
                    atomic_refs.append(block_id)
                else:
                    unresolved_refs.append(block_id)
        else:
            resolution_mode = 'unsupported_c1_source_type'
        block_refs = list(dict.fromkeys(block_refs))
        atomic_refs = list(dict.fromkeys(atomic_refs))
        source_refs = list(dict.fromkeys(block_refs + atomic_refs))
        unresolved_refs = list(dict.fromkeys(unresolved_refs))
        resolved_sources = [SOURCE_BY_ID[source_ref] for source_ref in source_refs if source_ref in SOURCE_BY_ID]
        refs_with_page = sum((source.get('page') is not None for source in resolved_sources))
        refs_with_range = sum((isinstance((source.get('grounding') or {}).get('range'), dict) for source in resolved_sources))
        refs_with_box = sum((isinstance((source.get('grounding') or {}).get('box'), dict) for source in resolved_sources))
        if source_type == 'table':
            provenance_complete = len(block_refs) >= 1 and len(atomic_refs) >= 1 and (len(unresolved_refs) == 0)
        elif source_type == 'text':
            provenance_complete = len(atomic_refs) >= 1 and len(unresolved_refs) == 0
        else:
            provenance_complete = False
        PROVENANCE_RECORDS.append({'chunk_id': chunk_id, 'strategy': chunk.get('strategy'), 'chunk_source_type': source_type, 'source_document_id': SOURCE_DOCUMENT_ID, 'page': page, 'content_sha256': sha256_text(content), 'resolution_mode': resolution_mode, 'block_source_refs': block_refs, 'atomic_source_refs': atomic_refs, 'source_refs': source_refs, 'unresolved_source_refs': unresolved_refs, 'source_unit_count': len(source_refs), 'block_source_count': len(block_refs), 'atomic_source_count': len(atomic_refs), 'grounding_summary': {'with_page': refs_with_page, 'with_range': refs_with_range, 'with_box': refs_with_box, 'total_refs': len(resolved_sources)}, 'provenance_complete': provenance_complete})
    return PROVENANCE_RECORDS

