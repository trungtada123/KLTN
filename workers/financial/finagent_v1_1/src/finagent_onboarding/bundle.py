"""Append-only import of canonical financial-report sources.

The producers remain the notebook-derived parser, table reconstruction, C1 and
source registry. This module validates and relocates their outputs; it does not
author facts, alter source IDs, normalize values or perform retrieval.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import uuid

MAX_PDF_BYTES = 134_217_728
MAX_SOURCE_BYTES = 67_108_864
MAX_UNITS = 200_000
ROLES = ('pdf', 'chunks', 'registry', 'tables', 'document_manifest')
NAMES = {'pdf': 'input/document.pdf', 'chunks': 'sources/chunks_c1.jsonl',
         'registry': 'sources/source_registry.jsonl', 'tables': 'sources/tables_reconstructed.json',
         'document_manifest': 'sources/document_manifest.json'}


class OnboardingError(ValueError):
    pass


def require(condition, code):
    if not condition:
        raise OnboardingError(code)


def native_path(value):
    text = str(value).replace('\\', '/')
    if os.name != 'nt' and re.match(r'^[A-Za-z]:/', text):
        text = '/mnt/' + text[0].lower() + text[2:]
    elif os.name == 'nt' and re.match(r'^/mnt/[a-zA-Z]/', text):
        text = text[5] + ':/' + text[7:]
    return Path(text)


def source_path(value):
    candidate = native_path(value).absolute()
    parts = {part.casefold() for part in candidate.parts}
    require(not any(part.startswith(('fpt', 'qa_gold')) for part in parts)
            and not parts.intersection({'predictions', 'evaluation', 'qa'})
            and not any(word in candidate.name.casefold() for word in ('question', 'gold', 'prediction'))
            and candidate.name.casefold() != '.env', 'FORBIDDEN_SOURCE_PATH')
    require(not candidate.is_symlink() and not any(parent.is_symlink() for parent in candidate.parents),
            'SOURCE_SYMLINK_REFUSED')
    candidate = candidate.resolve(strict=True)
    require(candidate.is_file(), 'SOURCE_NOT_REGULAR_FILE')
    return candidate


def digest(path):
    result = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for part in iter(lambda: stream.read(1 << 20), b''):
            result.update(part)
    return result.hexdigest()


def inspect_pdf(pdf_path):
    path = source_path(pdf_path)
    require(path.suffix.casefold() == '.pdf' and 0 < path.stat().st_size <= MAX_PDF_BYTES,
            'PDF_SIZE_OR_EXTENSION_INVALID')
    with path.open('rb') as stream:
        require(stream.read(5) == b'%PDF-', 'PDF_SIGNATURE_INVALID')
    import fitz
    with fitz.open(path) as document:
        require(not document.is_encrypted and 1 <= document.page_count <= 2000,
                'PDF_ENCRYPTION_OR_PAGE_COUNT_UNSUPPORTED')
        pages = document.page_count
    sha = digest(path)
    return {'pdf_path': str(path), 'pdf_sha256': sha, 'size_bytes': path.stat().st_size,
            'page_count': pages, 'document_id': 'report_' + sha[:24],
            'source_document_id': 'doc_' + sha[:24], 'parser_executed': False, 'API_calls': 0}


def _json(path, *, lines=False):
    require(path.stat().st_size <= MAX_SOURCE_BYTES, 'SOURCE_FILE_TOO_LARGE')
    try:
        text = path.read_text(encoding='utf-8-sig')
        return [json.loads(line) for line in text.splitlines() if line.strip()] if lines else json.loads(text)
    except (UnicodeError, json.JSONDecodeError):
        raise OnboardingError('SOURCE_JSON_INVALID') from None


def _annotations(value):
    if isinstance(value, dict):
        for key, item in value.items():
            lower = str(key).casefold()
            require(not any(word in lower for word in ('gold', 'adjudicat', 'expected_answer', 'expected_trace'))
                    and lower not in {'category', 'question', 'qa_id', 'answer_text', 'answer_components',
                        'calculation_trace', 'routing_label', 'information_required', 'trap_note',
                        'top5_support_label', 'predictions', 'evaluation'}, 'INFERENCE_ANNOTATION_IN_SOURCE')
            _annotations(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _annotations(item)


def _page(value, count):
    require(type(value) is int and 1 <= value <= count, 'SOURCE_PAGE_INVALID')


def _grounding(value, page, count):
    if value is None:
        return False
    require(isinstance(value, dict), 'SOURCE_GROUNDING_INVALID')
    if value.get('page') is not None:
        _page(value['page'], count)
        require(value['page'] == page, 'SOURCE_GROUNDING_PAGE_DRIFT')
    box = value.get('box')
    if box is None:
        return False
    require(isinstance(box, dict) and set(box) == {'xmin', 'ymin', 'xmax', 'ymax'},
            'SOURCE_BOX_SCHEMA_INVALID')
    coords = [box[key] for key in ('xmin', 'ymin', 'xmax', 'ymax')]
    require(all(type(item) in (int, float) and math.isfinite(item) for item in coords),
            'SOURCE_BOX_NUMBER_INVALID')
    left, top, right, bottom = coords
    require(0 <= left < right <= 1 and 0 <= top < bottom <= 1, 'SOURCE_BOX_BOUNDS_INVALID')
    return True


def _unique(rows, key, code):
    require(isinstance(rows, list) and 0 < len(rows) <= MAX_UNITS, code + '_COUNT_INVALID')
    ids = [row.get(key) if isinstance(row, dict) else None for row in rows]
    require(all(isinstance(item, str) and re.fullmatch(r'[A-Za-z0-9_.:-]{1,256}', item) for item in ids)
            and len(ids) == len(set(ids)), code + '_IDS_INVALID')
    return dict(zip(ids, rows))


def _chunk_content(chunk, block_ids, sources):
    """Check the byte/string association used by the exact frozen C1 format.

    Phase4 ``chunk_c1`` joins stripped text blocks with exactly two newlines,
    keeps a stripped whole-table markdown string, and splits large single text
    blocks only at character boundaries. This check does not normalize, repair,
    reserialize or re-chunk either input. The split case checks an exact source
    substring, not a word/token overlap that could permit changed numbers.
    """
    blocks = [sources.get(source_id) for source_id in block_ids]
    require(all(isinstance(block, dict) for block in blocks), 'CHUNK_CANONICAL_BLOCK_MISSING')
    if chunk['source_type'] == 'table':
        require(block_ids == [chunk.get('block_id')] and blocks[0].get('source_type') == 'table',
                'CHUNK_TABLE_SOURCE_MEMBERSHIP_DRIFT')
        require(chunk['content'] == blocks[0]['text'].strip(), 'CHUNK_TABLE_CONTENT_DRIFT')
        if 'grounding' in chunk:
            require(chunk['grounding'] == blocks[0].get('grounding'), 'CHUNK_SOURCE_GROUNDING_DRIFT')
        return
    require(all(block.get('source_type') == 'text' for block in blocks), 'CHUNK_TEXT_SOURCE_TYPE_DRIFT')
    split = chunk.get('split_from_large_block', False)
    require(type(split) is bool, 'CHUNK_SPLIT_METADATA_INVALID')
    if split:
        require(len(blocks) == 1 and type(chunk.get('split_part')) is int and chunk['split_part'] >= 1,
                'CHUNK_SPLIT_METADATA_INVALID')
        require(chunk['content'] in blocks[0]['text'].strip(), 'CHUNK_SPLIT_CONTENT_DRIFT')
    else:
        expected = '\n\n'.join(block['text'].strip() for block in blocks if block['text'].strip())
        require(chunk['content'] == expected, 'CHUNK_TEXT_CONTENT_DRIFT')
    if 'source_groundings' in chunk:
        require(chunk['source_groundings'] == [block.get('grounding') for block in blocks],
                'CHUNK_SOURCE_GROUNDING_DRIFT')


def validate_bundle(pdf_path, *, chunks_path, registry_path, tables_path, document_manifest_path,
                    expected_hashes=None):
    pdf = inspect_pdf(pdf_path)
    paths = {'pdf': source_path(pdf_path), 'chunks': source_path(chunks_path),
             'registry': source_path(registry_path), 'tables': source_path(tables_path),
             'document_manifest': source_path(document_manifest_path)}
    hashes = {role: digest(path) for role, path in paths.items()}
    if expected_hashes is not None:
        require(isinstance(expected_hashes, dict) and set(expected_hashes) == set(ROLES),
                'EXPECTED_HASH_ROLES_INVALID')
        require(all(expected_hashes[role] == hashes[role] for role in ROLES), 'INPUT_HASH_DRIFT')
    chunks = _json(paths['chunks'], lines=True)
    registry = _json(paths['registry'], lines=True)
    tables = _json(paths['tables'])
    manifest = _json(paths['document_manifest'])
    _annotations((chunks, registry, tables, manifest))
    # Accept both full Phase8 and identity-only saved upstream manifests.
    require(isinstance(manifest, dict) and manifest.get('source_document_id') == pdf['source_document_id']
            and isinstance(manifest.get('pdf'), dict) and manifest['pdf'].get('sha256') == pdf['pdf_sha256'],
            'DOCUMENT_MANIFEST_IDENTITY_DRIFT')
    if manifest['pdf'].get('size_bytes') is not None:
        require(manifest['pdf']['size_bytes'] == pdf['size_bytes'], 'DOCUMENT_MANIFEST_SIZE_DRIFT')
    sources = _unique(registry, 'source_unit_id', 'REGISTRY')
    chunk_index = _unique(chunks, 'chunk_id', 'CHUNKS')
    require(isinstance(tables, dict), 'TABLES_SCHEMA_INVALID')
    table_rows = tables.get('tables')
    require(isinstance(table_rows, list) and len(table_rows) <= MAX_UNITS, 'TABLES_SCHEMA_INVALID')
    table_index = _unique(table_rows, 'table_id', 'TABLES') if table_rows else {}
    if tables.get('total_tables') is not None:
        require(tables['total_tables'] == len(table_rows), 'TABLE_COUNT_DRIFT')
    cell_index, box_count = {}, 0
    for table_id, table in table_index.items():
        _page(table.get('page'), pdf['page_count'])
        require(type(table.get('rows')) is int and table['rows'] > 0
                and type(table.get('cols')) is int and table['cols'] > 0, 'TABLE_DIMENSIONS_INVALID')
        _grounding(table.get('grounding'), table['page'], pdf['page_count'])
        parent = sources.get(table_id)
        require(isinstance(parent, dict) and parent.get('source_type') == 'table'
                and parent.get('page') == table['page'], 'TABLE_REGISTRY_PARENT_MISSING')
        require(parent.get('text') == table.get('markdown') and parent.get('grounding') == table.get('grounding'),
                'TABLE_REGISTRY_CONTENT_DRIFT')
        require(isinstance(table.get('cells'), list), 'TABLE_CELLS_INVALID')
        for cell in table['cells']:
            require(isinstance(cell, dict), 'TABLE_CELL_INVALID')
            identity = cell.get('id')
            require(isinstance(identity, str) and identity not in cell_index, 'TABLE_CELL_ID_DUPLICATE')
            for field, bound in (('row', table['rows']), ('col', table['cols'])):
                require(type(cell.get(field)) is int and 0 <= cell[field] < bound, 'TABLE_CELL_COORDINATE_INVALID')
            for field, position, bound in (('rowspan', 'row', table['rows']), ('colspan', 'col', table['cols'])):
                require(type(cell.get(field)) is int and 1 <= cell[field] <= bound
                        and cell[position] + cell[field] <= bound, 'TABLE_CELL_SPAN_INVALID')
            _grounding(cell.get('grounding'), table['page'], pdf['page_count'])
            cell_index[identity] = (table_id, table['page'], cell)
    types = Counter()
    for source_id, source in sources.items():
        require(source.get('source_document_id') == pdf['source_document_id'], 'REGISTRY_DOCUMENT_DRIFT')
        _page(source.get('page'), pdf['page_count'])
        require(isinstance(source.get('text'), str), 'REGISTRY_TEXT_INVALID')
        types[source.get('source_type')] += 1
        box_count += _grounding(source.get('grounding'), source['page'], pdf['page_count'])
        atomic = source.get('atomic_grounding', [])
        require(isinstance(atomic, list) and len(atomic) <= MAX_UNITS, 'ATOMIC_GROUNDING_INVALID')
        for item in atomic:
            _grounding(item, source['page'], pdf['page_count'])
        if source.get('source_type') == 'table_cell':
            expected = cell_index.get(source_id)
            require(expected is not None and source.get('cell_id') == source_id, 'ORPHAN_SOURCE_CELL')
            table_id, page, cell = expected
            coordinates = source.get('table')
            require(isinstance(coordinates, dict) and coordinates.get('table_id') == table_id
                    and source.get('block_id') == table_id and source['page'] == page,
                    'SOURCE_CELL_PARENT_DRIFT')
            require(all(type(coordinates.get(key)) is type(cell[key]) and coordinates.get(key) == cell[key]
                        for key in ('row', 'col', 'rowspan', 'colspan')), 'SOURCE_CELL_COORDINATE_DRIFT')
            require(source['text'] == cell.get('markdown') and source.get('grounding') == cell.get('grounding'),
                    'SOURCE_CELL_CONTENT_DRIFT')
        else:
            require(source.get('block_id') == source_id and source.get('cell_id') is None,
                    'SOURCE_BLOCK_IDENTITY_INVALID')
            if source.get('source_type') == 'table':
                require(source_id in table_index, 'REGISTRY_TABLE_NOT_IN_TABLES')
    require(set(cell_index) == {identity for identity, row in sources.items() if row.get('source_type') == 'table_cell'},
            'TABLE_REGISTRY_CELL_MEMBERSHIP_DRIFT')
    by_block = {}
    for row in registry:
        by_block.setdefault(row['block_id'], []).append(row)
    for chunk in chunk_index.values():
        _page(chunk.get('page'), pdf['page_count'])
        require(chunk.get('source_document_id', pdf['source_document_id']) == pdf['source_document_id'],
                'CHUNK_DOCUMENT_DRIFT')
        require(isinstance(chunk.get('content'), str) and chunk['content'].strip(), 'CHUNK_CONTENT_MISSING')
        require(chunk.get('strategy') == 'c1_element' and chunk.get('source_type') in {'text', 'table'},
                'CANONICAL_C1_SCHEMA_REQUIRED')
        blocks = chunk.get('source_block_ids') or [chunk.get('block_id')]
        require(isinstance(blocks, list) and blocks and len(blocks) == len(set(blocks))
                and all(block in by_block for block in blocks), 'CHUNK_SOURCE_BLOCK_MISSING')
        require(all(row['page'] == chunk['page'] for block in blocks for row in by_block[block]),
                'CHUNK_SOURCE_PAGE_DRIFT')
        if chunk['source_type'] == 'table':
            require(chunk.get('block_id') in table_index
                    and chunk.get('table_id', chunk['block_id']) == chunk['block_id'], 'CHUNK_TABLE_DRIFT')
        _chunk_content(chunk, blocks, sources)
        for item in chunk.get('source_groundings', []):
            _grounding(item, chunk['page'], pdf['page_count'])
    counts = manifest.get('registry')
    if counts is not None:
        require(isinstance(counts, dict) and counts.get('total_source_units') == len(registry)
                and counts.get('table_cells') == len(cell_index)
                and counts.get('blocks') == len(registry) - len(cell_index), 'DOCUMENT_MANIFEST_COUNTS_DRIFT')
    return {'status': 'SOURCE_BUNDLE_VALIDATED', **pdf, 'paths': {key: str(value) for key, value in paths.items()},
            'input_hashes': hashes, 'hash_authority': 'EXTERNALLY_PINNED' if expected_hashes is not None else 'OBSERVED_AT_IMPORT',
            'chunks': len(chunks), 'tables': len(table_index), 'source_units': len(registry),
            'table_cells': len(cell_index), 'source_type_counts': dict(types), 'units_with_boxes': box_count,
            'candidate_minimum_chunk_guard_satisfied': len(chunks) >= 20,
            'chunk_content_source_association_verified': True,
            'chunk_content_check': 'EXACT_FROZEN_C1_TABLE_TEXT_JOIN_OR_SINGLE_BLOCK_SUBSTRING_NO_NORMALIZATION',
            'semantic_human_review_accepted': False, 'retrieval_executed': False, 'Gemini_calls': 0}


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf8', newline='\n') as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write('\n')
        handle.flush()
        os.fsync(handle.fileno())


def onboard_bundle(pdf_path, *, chunks_path, registry_path, tables_path, document_manifest_path,
                   catalog_root, display_name=None, expected_hashes=None):
    validation = validate_bundle(pdf_path, chunks_path=chunks_path, registry_path=registry_path,
        tables_path=tables_path, document_manifest_path=document_manifest_path, expected_hashes=expected_hashes)
    catalog = native_path(catalog_root).absolute()
    require(not catalog.is_symlink() and not any(parent.is_symlink() for parent in catalog.parents),
            'CATALOG_SYMLINK_REFUSED')
    catalog = catalog.resolve()
    catalog.mkdir(parents=True, exist_ok=True)
    document_id = validation['document_id']
    target = catalog / 'reports' / document_id
    require(target.is_relative_to(catalog) and target != catalog, 'CATALOG_TARGET_INVALID')
    if target.exists():
        require(target.is_dir() and not target.is_symlink(), 'CATALOG_EXISTING_TARGET_INVALID')
        existing = _json(target / 'receipt.json')
        require(existing.get('status') == 'SOURCE_BUNDLE_READY'
                and existing.get('input_hashes') == validation['input_hashes'], 'EXISTING_DOCUMENT_SOURCE_CONFLICT')
        for role, relative in NAMES.items():
            require(digest(target / relative) == validation['input_hashes'][role], 'CATALOG_SOURCE_DRIFT')
        require(digest(target / 'source_manifest.json') == existing['source_manifest_sha256'], 'CATALOG_MANIFEST_DRIFT')
        return {**existing, 'idempotent': True}
    require(display_name is None or isinstance(display_name, str) and 1 <= len(display_name.strip()) <= 200,
            'DISPLAY_NAME_INVALID')
    from finagent_pilot.retrieval import SELECTED_CONFIG_SHA256
    title = display_name.strip() if display_name else Path(validation['pdf_path']).stem
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    stage = catalog / 'attempts' / (stamp + '_' + uuid.uuid4().hex[:12])
    require(stage.is_relative_to(catalog) and stage != target, 'CATALOG_STAGE_INVALID')
    stage.mkdir(parents=True)
    try:
        for role, relative in NAMES.items():
            destination = stage / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            with Path(validation['paths'][role]).open('rb') as source, destination.open('xb') as output:
                shutil.copyfileobj(source, output)
                output.flush()
                os.fsync(output.fileno())
            require(digest(destination) == validation['input_hashes'][role]
                    and digest(validation['paths'][role]) == validation['input_hashes'][role], 'SOURCE_CHANGED_DURING_IMPORT')
        paths = {role: str(target / relative) for role, relative in NAMES.items()}
        entry = {'document_id': document_id, 'display_name': title, 'source_document_id': validation['source_document_id'],
            'pdf_path': paths['pdf'], 'pdf_sha256': validation['pdf_sha256'],
            'chunks_path': paths['chunks'], 'registry_path': paths['registry'], 'tables_path': paths['tables'],
            'document_manifest_path': paths['document_manifest'],
            'input_pins': {paths[role]: validation['input_hashes'][role] for role in ROLES}}
        manifest = {'schema': 'pilot_source_manifest_v1', 'created_at': datetime.now(timezone.utc).isoformat(),
            'candidate_config_sha256': SELECTED_CONFIG_SHA256, 'documents': {document_id: entry}}
        _write(stage / 'source_manifest.json', manifest)
        receipt = {**{key: value for key, value in validation.items() if key not in {'paths', 'status'}},
            'status': 'SOURCE_BUNDLE_READY', 'created_at': datetime.now(timezone.utc).isoformat(),
            'source_manifest_path': str(target / 'source_manifest.json'), 'receipt_path': str(target / 'receipt.json'),
            'source_manifest_sha256': digest(stage / 'source_manifest.json'), 'document_entry': entry,
            'idempotent': False, 'byte_exact_source_copies': True, 'source_ids_unchanged': True,
            'native_values_units_periods_unchanged': True, 'corpus_embeddings_created': False,
            'new_report_accuracy_proven': False, 'runtime_registration_automatic': False,
            'parser_execution': 'NOT_EXECUTED_SOURCE_BUNDLE_IMPORT_ONLY', 'production_approved': False,
            'hash_design': 'Receipt hashes external source manifest and source files only, not itself.'}
        _write(stage / 'receipt.json', receipt)
        target.parent.mkdir(parents=True, exist_ok=True)
        require(not target.exists() and not target.parent.is_symlink() and target.parent.resolve().is_relative_to(catalog),
                'CATALOG_PUBLICATION_TARGET_CHANGED')
        stage.rename(target)
        return receipt
    except Exception as exc:
        if stage.exists() and not (stage / 'failure.json').exists():
            _write(stage / 'failure.json', {'status': 'SOURCE_BUNDLE_IMPORT_FAILED', 'error_type': type(exc).__name__,
                'code': str(exc) if isinstance(exc, OnboardingError) else 'INTERNAL_ERROR_NO_SOURCE_CONTENT_LOGGED',
                'API_calls': 0, 'Gemini_calls': 0})
        raise
