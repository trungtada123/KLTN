"""Exact verified upstream section; namespace cục bộ không chia sẻ runtime state."""
from collections import Counter
import json
SOURCE_LINEAGE = {'notebook': 'phase_8.ipynb', 'notebook_sha256': 'fc5526aeeef77526b7f1e5d5e7a3d4f1429df3f5dcfef090e4129b2190e3d823', 'cell_index': 2, 'cell_source_sha256': 'ce16d42a6a2b52edf53d2ef8d0f78fba1c26bedec8bf1a88b0fd4932d68587ad', 'sha256': '9b6fe20e6061e5e01ec8a8c9322c6a2b4521897324048d67b27833849f12fbb8', 'source_bundle': 'phase9_9_reconstruction_audit/colab_runtime_regression/upstream_source_bundle.json', 'section': 'registry', 'historical_ast_sha256': 'b0f499d9a888c2e0e87f8b2fb0f21e4e78fcc6263fc8e1a9875208c8552f454b', 'historical_body_offset': 3, 'historical_body_nodes': 30, 'packaging': 'AST_EQUIVALENT_LEXICAL_NAMESPACE_PER_CALL'}

def build_source_registry(report_structure, tables, source_document_id):
    REPORT_STRUCTURE = report_structure.get('structure', report_structure)
    TABLES_RECONSTRUCTED = tables
    SOURCE_DOCUMENT_ID = source_document_id

    def walk_json(obj, path='$'):
        if isinstance(obj, dict):
            yield (path, obj)
            for key, value in obj.items():
                yield from walk_json(obj=value, path=f'{path}.{key}')
        elif isinstance(obj, list):
            for index, value in enumerate(obj):
                yield from walk_json(obj=value, path=f'{path}[{index}]')

    def normalize_range(range_data):
        if not isinstance(range_data, dict):
            return None
        return {'start': range_data.get('start'), 'end': range_data.get('end')}

    def normalize_box(box):
        if not isinstance(box, dict):
            return None
        required = ['xmin', 'ymin', 'xmax', 'ymax']
        if not any((key in box for key in required)):
            return None
        return {'xmin': box.get('xmin'), 'ymin': box.get('ymin'), 'xmax': box.get('xmax'), 'ymax': box.get('ymax')}

    def normalize_grounding(grounding):
        if not isinstance(grounding, dict):
            return None
        return {'page': grounding.get('page'), 'range': normalize_range(grounding.get('range')), 'box': normalize_box(grounding.get('box')), 'confidence': grounding.get('confidence')}

    def normalize_atomic_grounding(atomic_grounding):
        if not isinstance(atomic_grounding, list):
            return []
        normalized = []
        for item in atomic_grounding:
            grounding = normalize_grounding(item)
            if grounding is not None:
                normalized.append(grounding)
        return normalized
    BLOCK_BY_ID = {}
    BLOCK_CONFLICTS = []
    for json_path, node in walk_json(REPORT_STRUCTURE):
        if not isinstance(node, dict):
            continue
        node_type = node.get('type')
        node_id = node.get('id')
        if not isinstance(node_type, str) or not isinstance(node_id, str):
            continue
        if node_type == 'table_cell':
            continue
        grounding = normalize_grounding(node.get('grounding'))
        page = grounding.get('page') if grounding is not None else None
        record = {'source_unit_id': node_id, 'source_document_id': SOURCE_DOCUMENT_ID, 'source_type': node_type, 'block_id': node_id, 'cell_id': None, 'page': page, 'table': {'table_id': node_id, 'row': None, 'col': None, 'rowspan': None, 'colspan': None} if node_type == 'table' else None, 'grounding': grounding, 'atomic_grounding': normalize_atomic_grounding(node.get('atomic_grounding')), 'text': node.get('markdown'), 'source_origin': {'artifact': 'report_structure.json', 'json_path': json_path}}
        if node_id not in BLOCK_BY_ID:
            BLOCK_BY_ID[node_id] = record
        else:
            existing = BLOCK_BY_ID[node_id]
            if existing['source_type'] != record['source_type'] or existing['grounding'] != record['grounding'] or existing['text'] != record['text']:
                BLOCK_CONFLICTS.append({'block_id': node_id, 'existing_origin': existing['source_origin'], 'new_origin': record['source_origin']})
    assert not BLOCK_CONFLICTS, '❌ Conflicting duplicate block IDs found:\n' + json.dumps(BLOCK_CONFLICTS[:10], ensure_ascii=False, indent=2)
    if isinstance(TABLES_RECONSTRUCTED, dict):
        reconstructed_tables = TABLES_RECONSTRUCTED.get('tables') or []
    elif isinstance(TABLES_RECONSTRUCTED, list):
        reconstructed_tables = TABLES_RECONSTRUCTED
    else:
        raise TypeError('❌ Unsupported tables_reconstructed.json root type.')
    assert reconstructed_tables, '❌ No reconstructed tables found.'
    SYNTHESIZED_TABLE_BLOCKS = []
    for table_index, table in enumerate(reconstructed_tables):
        table_id = table.get('table_id')
        assert table_id is not None, f'❌ Table #{table_index} has no table_id.'
        if table_id in BLOCK_BY_ID:
            continue
        grounding = normalize_grounding(table.get('grounding'))
        page = grounding.get('page') if grounding is not None else table.get('page')
        block_record = {'source_unit_id': table_id, 'source_document_id': SOURCE_DOCUMENT_ID, 'source_type': 'table', 'block_id': table_id, 'cell_id': None, 'page': page, 'table': {'table_id': table_id, 'row': None, 'col': None, 'rowspan': None, 'colspan': None}, 'grounding': grounding, 'atomic_grounding': [], 'text': table.get('markdown'), 'source_origin': {'artifact': 'tables_reconstructed.json', 'json_path': f'$.tables[{table_index}]', 'synthesized_table_block': True}}
        BLOCK_BY_ID[table_id] = block_record
        SYNTHESIZED_TABLE_BLOCKS.append(table_id)
    CELL_BY_ID = {}
    CELL_CONFLICTS = []
    for table_index, table in enumerate(reconstructed_tables):
        table_id = table['table_id']
        table_page = table.get('page')
        cells = table.get('cells') or []
        for cell_index, cell in enumerate(cells):
            cell_id = cell.get('id')
            assert isinstance(cell_id, str), f'❌ Missing cell ID in {table_id}, cell #{cell_index}'
            grounding = normalize_grounding(cell.get('grounding'))
            grounding_page = grounding.get('page') if grounding is not None else None
            page = grounding_page if grounding_page is not None else table_page
            record = {'source_unit_id': cell_id, 'source_document_id': SOURCE_DOCUMENT_ID, 'source_type': 'table_cell', 'block_id': table_id, 'cell_id': cell_id, 'page': page, 'table': {'table_id': table_id, 'row': cell.get('row'), 'col': cell.get('col'), 'rowspan': cell.get('rowspan'), 'colspan': cell.get('colspan')}, 'grounding': grounding, 'atomic_grounding': [], 'text': cell.get('markdown'), 'source_origin': {'artifact': 'tables_reconstructed.json', 'json_path': f'$.tables[{table_index}].cells[{cell_index}]'}}
            if cell_id not in CELL_BY_ID:
                CELL_BY_ID[cell_id] = record
            else:
                existing = CELL_BY_ID[cell_id]
                if existing != record:
                    CELL_CONFLICTS.append({'cell_id': cell_id, 'existing_table': existing['block_id'], 'new_table': table_id})
    assert not CELL_CONFLICTS, '❌ Conflicting duplicate cell IDs found:\n' + json.dumps(CELL_CONFLICTS[:10], ensure_ascii=False, indent=2)
    BLOCK_RECORDS = list(BLOCK_BY_ID.values())
    CELL_RECORDS = list(CELL_BY_ID.values())

    def source_sort_key(record):
        page = record.get('page')
        if page is None:
            page = 10 ** 9
        source_type = record.get('source_type')
        table = record.get('table')
        row = None
        col = None
        if isinstance(table, dict):
            row = table.get('row')
            col = table.get('col')
        if row is None:
            row = -1
        if col is None:
            col = -1
        return (page, str(record.get('block_id')), row, col, str(record.get('source_unit_id')))
    BLOCK_RECORDS.sort(key=source_sort_key)
    CELL_RECORDS.sort(key=source_sort_key)
    SOURCE_REGISTRY = BLOCK_RECORDS + CELL_RECORDS
    SOURCE_REGISTRY.sort(key=source_sort_key)
    source_unit_ids = [record['source_unit_id'] for record in SOURCE_REGISTRY]
    duplicate_source_ids = [source_id for source_id, count in Counter(source_unit_ids).items() if count > 1]
    assert not duplicate_source_ids, '❌ Duplicate canonical source_unit_id values:\n' + '\n'.join(duplicate_source_ids[:20])
    table_block_ids = {record['block_id'] for record in BLOCK_RECORDS if record['source_type'] == 'table'}
    orphan_cells = [record['cell_id'] for record in CELL_RECORDS if record['block_id'] not in table_block_ids]
    assert not orphan_cells, '❌ Table cells without canonical parent table:\n' + '\n'.join(orphan_cells[:20])
    return {'blocks': BLOCK_RECORDS, 'table_cells': CELL_RECORDS, 'source_registry': SOURCE_REGISTRY, 'synthesized_table_blocks': SYNTHESIZED_TABLE_BLOCKS}

