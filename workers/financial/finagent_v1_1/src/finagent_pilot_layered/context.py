"""Resolve display context only through explicit canonical source relationships."""
from copy import deepcopy

from finagent_pilot_visual.geometry import source_location

IDENTITY = ('source_id', 'source_document_id', 'source_type', 'page', 'pdf_page', 'table_id',
            'row', 'col', 'cell_id', 'block_id', 'locator_precision', 'text', 'grounding')
MAX_REGIONS = 32


def canonical_source(engine, catalog, source_id):
    source = catalog.get(source_id) if isinstance(catalog, dict) else None
    canonical = getattr(engine, '_canonical_sources', {}).get(source_id)
    if not isinstance(source, dict) or not isinstance(canonical, dict):
        raise KeyError('source is not in the saved input')
    if any(type(source.get(key)) is not type(canonical.get(key)) or source.get(key) != canonical.get(key)
           for key in IDENTITY):
        raise ValueError('saved source differs from its canonical source')
    if canonical.get('source_document_id') != engine.source_document_id or not engine.validate_citation(
            dict(canonical, quote=canonical['text'])):
        raise ValueError('source identity differs')
    return canonical


def registry_index(engine):
    document = getattr(engine, 'document', None)
    rows = getattr(document, 'registry', ())
    output = {}
    for row in rows:
        identity = row.get('source_unit_id')
        if not isinstance(identity, str) or identity in output:
            raise ValueError('canonical registry identities differ')
        if row.get('source_document_id') != engine.source_document_id:
            raise ValueError('canonical registry document differs')
        output[identity] = row
    return output


def parent_context(engine, source, *, registry, catalog, page_count):
    """Never use proximity or a bounding union to manufacture a parent."""
    source_id = source['source_id']
    row = registry.get(source_id)
    table_id = source.get('table_id')
    relation = None
    if source.get('locator_precision') == 'CELL':
        if not isinstance(row, dict) or row.get('source_type') != 'table_cell':
            return None
        if (row.get('cell_id') != source.get('cell_id') or row.get('block_id') != table_id
                or (row.get('table') or {}).get('table_id') != table_id):
            raise ValueError('explicit cell/table relationship differs')
        parent_id, relation = table_id, 'EXPLICIT_TABLE_PARENT'
    elif source.get('locator_precision') == 'TABLE':
        parent_id, relation = source_id, 'SOURCE_TABLE'
    elif source.get('locator_precision') == 'BLOCK':
        parent_id, relation = source_id, 'SOURCE_BLOCK'
    elif source.get('locator_precision') == 'CHUNK_PAGE' and table_id:
        # A table C1 carries the explicit table identity. Its source chunk has
        # no exact box, so only its canonical parent is shown as context.
        chunks = getattr(getattr(engine, 'document', None), 'chunks', ())
        chunk = next((item for item in chunks if item.get('chunk_id') == source_id), None)
        if (not isinstance(chunk, dict) or (chunk.get('table_id') or chunk.get('block_id')) != table_id
                or chunk.get('page') != source.get('pdf_page')):
            return None
        parent_id, relation = table_id, 'EXPLICIT_CHUNK_PARENT'
    else:
        return None
    parent = getattr(engine, '_canonical_sources', {}).get(parent_id)
    parent_row = registry.get(parent_id)
    if not isinstance(parent, dict) or not isinstance(parent_row, dict):
        return None
    if relation in {'EXPLICIT_TABLE_PARENT', 'SOURCE_TABLE'} and parent_row.get('source_type') != 'table':
        raise ValueError('registered parent is not a table')
    if parent.get('source_document_id') != source.get('source_document_id'):
        raise ValueError('parent escaped the source document')
    if parent.get('pdf_page') != source.get('pdf_page') or parent_row.get('page') != source.get('pdf_page'):
        return None
    if parent_row.get('grounding') != parent.get('grounding') or parent_row.get('text') != parent.get('text'):
        raise ValueError('canonical parent registry record differs')
    if not engine.validate_citation(dict(parent, quote=parent['text'])):
        raise ValueError('canonical parent validation differs')
    located = source_location(parent, page_count=page_count)
    if located['status'] != 'LOCATED':
        return None
    child = source_location(source, page_count=page_count)
    if child['status'] == 'LOCATED':
        for box in child['boxes']:
            if not any(outer['left'] <= box['left'] < box['right'] <= outer['right']
                       and outer['top'] <= box['top'] < box['bottom'] <= outer['bottom']
                       for outer in located['boxes']):
                return None
    return {key: deepcopy(located[key]) for key in ('source_id', 'source_document_id', 'pdf_page',
            'boxes', 'granularity')} | {'relationship': relation, 'outside_input': parent_id not in catalog,
            'label': 'Ngữ cảnh nguồn', 'child_source_ids': [source_id]}


def label_for(index):
    # Bound to 32; AA..AF after Z avoids changing labels by page navigation.
    return chr(65 + index) if index < 26 else 'A' + chr(65 + index - 26)


def build_layers(engine, result, selected_id, *, page_count):
    catalog = result.get('source_catalog', {})
    selected = canonical_source(engine, catalog, selected_id)
    base = source_location(selected, page_count=page_count)
    citations = result.get('citations', [])
    if not isinstance(citations, list) or len(citations) > 256:
        raise ValueError('saved citation count differs')
    cited_ids = {item.get('source_id') for item in citations if isinstance(item, dict)}
    group = [selected_id]
    group_kind = 'SOURCE_SELECTION'
    if selected_id in cited_ids:
        claim_ids = {selected_id}
        for claim in result.get('claims', []):
            if not isinstance(claim, dict) or not isinstance(claim.get('source_ids'), list):
                continue
            if selected_id not in claim['source_ids']:
                continue
            claim_ids.update(source_id for source_id in claim['source_ids']
                             if isinstance(source_id, str) and source_id in cited_ids)
            break
        same_table_ids = set()
        if selected.get('table_id') and selected.get('locator_precision') in {'CELL', 'TABLE'}:
            for item in citations:
                if not isinstance(item, dict):
                    continue
                source = catalog.get(item.get('source_id'))
                if (isinstance(source, dict) and source.get('table_id') == selected['table_id']
                        and source.get('pdf_page') == selected['pdf_page']
                        and source.get('source_document_id') == selected['source_document_id']):
                    same_table_ids.add(source['source_id'])
        group = list(dict.fromkeys(item['source_id'] for item in citations if isinstance(item, dict)
                                  and item.get('source_id') in claim_ids | same_table_ids))
        group_kind = 'SAVED_CLAIM_AND_SAME_TABLE_CITATIONS'
    if not group or selected_id not in group or len(group) > MAX_REGIONS:
        raise ValueError('saved claim group is invalid or exceeds its display bound')
    registry = registry_index(engine)
    contexts, evidence, pages = [], [], {}
    group_sources = [(source_id, canonical_source(engine, catalog, source_id)) for source_id in group]
    # Selected parent first is the context-fit target. Other parents remain
    # separate rectangles, never combined into a large geometric envelope.
    context_order = [selected_id] + [source_id for source_id in group if source_id != selected_id]
    by_id = dict(group_sources)
    for source_id in context_order:
        source = by_id[source_id]
        if source.get('pdf_page') != base['pdf_page']:
            continue
        region = parent_context(engine, source, registry=registry, catalog=catalog, page_count=page_count)
        if region is None:
            continue
        existing = next((item for item in contexts if item['source_id'] == region['source_id']), None)
        if existing is None:
            contexts.append(region)
        elif source_id not in existing['child_source_ids']:
            existing['child_source_ids'].append(source_id)
    for index, (source_id, source) in enumerate(group_sources):
        located = source_location(source, page_count=page_count)
        label = label_for(index)
        if located['pdf_page'] != base['pdf_page']:
            page = pages.setdefault(located['pdf_page'], {'pdf_page': located['pdf_page'], 'source_ids': [], 'labels': []})
            page['source_ids'].append(source_id)
            page['labels'].append(label)
            continue
        if located['status'] == 'LOCATED':
            evidence.append({key: deepcopy(located[key]) for key in ('source_id', 'source_document_id',
                'pdf_page', 'boxes', 'granularity')} | {'label': label, 'selected': source_id == selected_id,
                'is_answer_citation': source_id in cited_ids})
    focus = deepcopy(contexts[0]['boxes'] if contexts else base['boxes'])
    return base | {'context_regions': contexts, 'evidence_regions': evidence,
        'related_pages': list(pages.values()), 'focus_boxes': focus, 'default_view': 'CONTEXT',
        'group_kind': group_kind, 'label_meaning': 'SOURCE_REFERENCE_NOT_INFERRED_OPERAND_ROLE',
        'context_semantics': 'SOURCE_LOCATOR_ONLY_NOT_PROOF_OF_ANSWER',
        'selected_is_answer_citation': selected_id in cited_ids}
