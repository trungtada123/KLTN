"""Source-owned horizontal table fragments, exposed without changing raw Top5.

The two original table IDs, exact canonical text and cell coordinates survive.
This pure adapter never combines unrelated same-page tables or invents a merged
table/cell. A relation requires adjacent structure, compatible geometry and a
bijective value-row to label-row alignment.
"""
from copy import deepcopy
import hashlib
import json
import math
import re

from citation_contract_v1 import _source_record
from source_context_resolver_v1 import fold, visible, resolve_source_context
from source_id_contract_v1 import validate_prepared_input
from source_witness_period_catalog_v2 import _canonical, _body_rows, _column_headers, _period_with_headers

VERSION = 'source_owned_horizontal_table_fragments_v1'


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode('utf8')).hexdigest()


def _box(value):
    value = (value.get('grounding') or {}).get('box')
    if not isinstance(value, dict):
        return None
    names = ('xmin', 'ymin', 'xmax', 'ymax')
    if any(type(value.get(k)) not in (int, float) or not math.isfinite(value[k]) for k in names):
        return None
    if not (0 <= value['xmin'] < value['xmax'] <= 1 and 0 <= value['ymin'] < value['ymax'] <= 1):
        return None
    return value


def _sid(cell):
    return cell.get('id', cell.get('cell_id'))


def _numeric(text):
    return bool(re.fullmatch(r'[+\-−(]?\d[\d.,\s]*\)?\s*%?', visible(text).strip()))


def _structural_siblings(left, right):
    a, b = left.get('source_origin') or {}, right.get('source_origin') or {}
    x = re.fullmatch(r'(.*\.children)\[(\d+)\]', a.get('json_path', ''))
    y = re.fullmatch(r'(.*\.children)\[(\d+)\]', b.get('json_path', ''))
    return bool(x and y and a.get('artifact') == b.get('artifact') == 'report_structure.json'
        and x[1] == y[1] and int(y[2]) == int(x[2]) + 1)


def _table(index, tid):
    table, source = index['tables'].get(tid), index['registry'].get(tid)
    if not table or not source or source.get('source_type') != 'table':
        return None
    if (source.get('source_document_id') != index['source_document_id']
            or table.get('page') != source.get('page') or source.get('text') != table.get('markdown')
            or source.get('grounding') != table.get('grounding') or _box(table) is None):
        return None
    cells = table.get('cells', [])
    if not cells or len({_sid(c) for c in cells}) != len(cells):
        return None
    for cell in cells:
        record = index['registry'].get(_sid(cell))
        address = (record or {}).get('table') or {}
        if (not record or record.get('source_type') != 'table_cell'
                or record.get('source_document_id') != index['source_document_id']
                or record.get('page') != table['page'] or address.get('table_id') != tid
                or any(address.get(key) != cell.get(key) for key in ('row', 'col', 'rowspan', 'colspan'))
                or record.get('text') != cell.get('markdown') or record.get('grounding') != cell.get('grounding')
                or _box(cell) is None):
            return None
        parent_box, cell_box = _box(table), _box(cell)
        if (cell_box['xmin'] < parent_box['xmin'] - .015 or cell_box['xmax'] > parent_box['xmax'] + .015
                or cell_box['ymin'] < parent_box['ymin'] - .015 or cell_box['ymax'] > parent_box['ymax'] + .015):
            return None
    return table, source


def _relation(index, left_id, right_id):
    a, b = _table(index, left_id), _table(index, right_id)
    if not a or not b:
        return None
    left, ls = a
    right, rs = b
    if (left['page'] != right['page'] or not _structural_siblings(ls, rs)
            or (index['contexts'].get(left_id) or {}).get('scope_conflict')
            or (index['contexts'].get(right_id) or {}).get('scope_conflict')):
        return None
    lcontext, rcontext = index['contexts'].get(left_id) or {}, index['contexts'].get(right_id) or {}
    if (lcontext.get('scope') and rcontext.get('scope') and lcontext['scope'] != rcontext['scope']
            or len(set(lcontext.get('quarters', ())) | set(rcontext.get('quarters', ()))) > 1):
        return None
    lb, rb = _box(left), _box(right)
    if (not 0 <= rb['xmin'] - lb['xmax'] <= .025
            or abs(lb['ymin'] - rb['ymin']) > .015 or abs(lb['ymax'] - rb['ymax']) > .015):
        return None
    ranges = [((s.get('grounding') or {}).get('range') or {}) for s in (ls, rs)]
    if not (type(ranges[0].get('end')) is int and type(ranges[1].get('start')) is int
            and 0 <= ranges[1]['start'] - ranges[0]['end'] <= 10):
        return None
    lc, rc = left['cells'], right['cells']
    # Left side must be description/code only, not another complete number table.
    text = fold(visible(left['markdown']))
    if not re.search(r'\b(?:chi tieu|khoan muc|noi dung|dien giai)\b', text):
        return None
    if any(_numeric(c['markdown']) and (c['col'] == 0 or not re.fullmatch(r'\d{1,3}', visible(c['markdown']).strip())) for c in lc):
        return None
    left_numbers = [c for c in lc if _numeric(c['markdown'])]
    if left_numbers:
        boundary = min(c['row'] for c in left_numbers)
        for col in {c['col'] for c in left_numbers}:
            if not any(c['row'] < boundary and c['col'] <= col < c['col'] + c.get('colspan', 1)
                    and fold(visible(c['markdown'])).strip(' :') in ('ma', 'ma so') for c in lc):
                return None
    # A nonempty first-column description on the right means an independent table.
    numeric_rows = [c['row'] for c in rc if c['col'] > 0 and _numeric(c['markdown'])]
    if not numeric_rows:
        return None
    start = min(numeric_rows)
    right_first = [c for c in rc if c['row'] >= start and c['col'] == 0]
    if any(visible(c['markdown']).strip() for c in right_first):
        return None
    headers = _column_headers(_canonical(index, right), start)
    if not re.search(r'\b(?:nam nay|nam truoc|quy nay|quy truoc|\d{4})\b',
                     fold(' '.join(c['markdown'] for c in headers))):
        return None
    values = [c for c in rc if c['row'] >= start and c['col'] > 0 and _numeric(c['markdown'])]
    grouped = {}
    for cell in values:
        grouped.setdefault(cell['row'], []).append(cell)
    if len(grouped) < 3 or len({c['col'] for c in values}) < 2:
        return None
    labels = [c for c in lc if c['col'] == 0 and visible(c['markdown']).strip() and not _numeric(c['markdown'])]
    links, used = [], set()
    for row, cells in sorted(grouped.items()):
        matches = []
        for label in labels:
            lbox = _box(label)
            good = True
            for cell in cells:
                cbox = _box(cell)
                overlap = max(0, min(lbox['ymax'], cbox['ymax']) - max(lbox['ymin'], cbox['ymin']))
                if overlap / min(lbox['ymax'] - lbox['ymin'], cbox['ymax'] - cbox['ymin']) < .8:
                    good = False
            if good:
                matches.append(label)
        if len(matches) != 1 or matches[0]['row'] in used:
            return None
        label = matches[0]
        used.add(label['row'])
        label_ids = [_sid(c) for c in lc if c['row'] == label['row'] and visible(c['markdown']).strip()]
        links.append({'label_source_ids': label_ids, 'value_source_ids': [_sid(c) for c in cells],
            'label_table_row': label['row'], 'value_table_row': row,
            'relation': 'UNIQUE_CANONICAL_CELL_VERTICAL_OVERLAP_AT_LEAST_80_PERCENT'})
    return {'left_table_id': left_id, 'right_table_id': right_id, 'page': left['page'],
        'relation': 'ADJACENT_STRUCTURAL_SIBLINGS_HORIZONTAL_FRAGMENTS_WITH_BIJECTIVE_ROW_GEOMETRY',
        'table_source_ids': [left_id, right_id], 'aligned_rows': links,
        'source_origin': [deepcopy(ls['source_origin']), deepcopy(rs['source_origin'])],
        'table_boxes': [deepcopy(lb), deepcopy(rb)], 'synthetic_merged_table_created': False}


def recoveries(index, admitted_table_ids):
    """Return only uniquely paired canonical sibling fragments."""
    pairs = [relation for left in index['tables'] for right in index['tables']
             if left != right and (left in admitted_table_ids or right in admitted_table_ids)
             and (relation := _relation(index, left, right))]
    counts = {}
    for pair in pairs:
        for tid in pair['table_source_ids']:
            counts[tid] = counts.get(tid, 0) + 1
    return [pair for pair in pairs if all(counts[tid] == 1 for tid in pair['table_source_ids'])]


def _currency_policy(index, pair):
    # Expose one explicit accounting-currency policy as policy context only.
    # It is not silently asserted as a scaled unit for every table or cell.
    context = index['contexts'].get(pair['left_table_id']) or {}
    titles = context.get('titles') or []
    if not any(re.search(r'bao cao (?:luu chuyen tien te|ket qua)|bang can doi|bao cao tinh hinh tai chinh', fold(r.get('text', ''))) for r in titles):
        return None
    matches = [row for row in index['registry'].values()
        if row.get('source_type') not in ('table', 'table_cell')
        and re.search(r'don vi tien te (?:su dung )?trong ke toan la dong viet nam\s*\(\s*vnd\s*\)', fold(row['text']))]
    return matches[0] if len(matches) == 1 else None


def _paired_context_index(index, pair):
    """Share owned preceding metadata across the proved horizontal siblings."""
    output = dict(index)
    output['contexts'] = dict(index['contexts'])
    left = index['contexts'][pair['left_table_id']]
    right = deepcopy(index['contexts'][pair['right_table_id']])
    for dimension in ('titles', 'period_rows', 'units'):
        rows = {row['source_unit_id']: deepcopy(row) for row in right.get(dimension, ())}
        for row in left.get(dimension, ()):
            canonical = index['registry'].get(row['source_unit_id'])
            if canonical != row or row.get('page') != pair['page']:
                continue
            rows.setdefault(row['source_unit_id'], deepcopy(row))
        right[dimension] = list(rows.values())
    right['quarters'] = set(left.get('quarters', ())) | set(right.get('quarters', ()))
    output['contexts'][pair['right_table_id']] = right
    return output


def enrich(document, prepared):
    """Pure source-backed input recovery; preserve every raw Top5 byte/order."""
    validate_prepared_input(prepared)
    index = document.index
    if index['source_document_id'] != prepared['source_document_id']:
        raise ValueError('TABLE_RECOVERY_DOCUMENT_IDENTITY_MISMATCH')
    original = prepared['source_catalog']
    admitted = {original[hit['evidence_id']].get('table_id')
        for hit in prepared['evidence_payload']['evidence_top5']}
    pairs = recoveries(index, admitted)
    if not pairs:
        return deepcopy(prepared)
    output = deepcopy(prepared)
    catalog, payload = output['source_catalog'], output['evidence_payload']
    pdf = document.manifest.get('pdf') or {}
    origins = {original[hit['evidence_id']].get('table_id'): hit['evidence_id']
               for hit in payload['evidence_top5']}
    added = []
    def add(record, pair, origin):
        sid = record['source_unit_id']
        if not record['text'].strip():
            return
        expected = _source_record(record, origin_chunk_ids=[origin], manifest_pdf=pdf)
        if sid in catalog:
            if any(catalog[sid].get(k) != expected.get(k) for k in ('text', 'grounding', 'table_id', 'row', 'col', 'source_document_id')):
                raise ValueError('TABLE_RECOVERY_CANONICAL_SOURCE_CONFLICT')
            return
        catalog[sid] = expected
        catalog[sid]['input_presence_proof'] = {'mode': VERSION, 'origin_chunk_id': origin,
            'canonical_table_ids': list(pair['table_source_ids']), 'relationship': pair['relation']}
        added.append(sid)
    for pair in pairs:
        origin = next(origins[tid] for tid in pair['table_source_ids'] if tid in origins)
        paired_index = _paired_context_index(index, pair)
        for tid in pair['table_source_ids']:
            add(index['registry'][tid], pair, origin)
            for cell in index['tables'][tid]['cells']:
                add(index['registry'][_sid(cell)], pair, origin)
        pair['table_text'] = [{'source_id': tid, 'text': index['registry'][tid]['text']}
                              for tid in pair['table_source_ids']]
        currency = _currency_policy(index, pair)
        if currency:
            add(currency, pair, origin)
            pair['accounting_currency_policy'] = {'source_id': currency['source_unit_id'],
                'quote': currency['text'], 'context_relation': 'EXPLICIT_DOCUMENT_ACCOUNTING_CURRENCY_POLICY',
                'table_scale_or_column_unit_asserted': False}
        for tid in (pair['right_table_id'],):
            table = index['tables'][tid]
            canonical = _canonical(index, table)
            numeric_rows = [c['row'] for c in canonical if c['col'] > 0 and _numeric(c['markdown'])]
            headers = _column_headers(canonical, min(numeric_rows)) if numeric_rows else []
            for cell in table['cells']:
                sid = _sid(cell)
                if sid not in catalog or not _numeric(cell['markdown']):
                    continue
                candidate = {'candidate_id': sid, 'table_id': tid, 'row': cell['row'], 'col': cell['col'],
                    'page': table['page'], 'value': cell['markdown'], 'source_document_id': index['source_document_id']}
                states = resolve_source_context(candidate, paired_index)
                states['period'] = _period_with_headers(candidate, table, cell, paired_index, headers)
                for state in states.values():
                    for proof in state.get('witnesses', []):
                        if proof.get('source_unit_id') in {row['source_unit_id']
                                for row in index['contexts'][pair['left_table_id']].get('period_rows', ())}:
                            proof['derivation_rule'] = 'PROVED_HORIZONTAL_SIBLINGS_SHARE_OWNED_STATEMENT_TITLE'
                for dimension, state in states.items():
                    existing = output.setdefault('source_context_states', {}).setdefault(sid, {}).get(dimension) or {}
                    if existing.get('status') in ('VERIFIED', 'CONTRADICTED'):
                        continue
                    safe = all((proof.get('source_unit_id') in index['registry']
                        and proof.get('exact_quote') == index['registry'][proof['source_unit_id']]['text']
                        and (index['registry'][proof['source_unit_id']].get('source_type') not in ('table_cell','table')
                             or (index['registry'][proof['source_unit_id']].get('table') or {}).get('table_id') in pair['table_source_ids']))
                        for proof in state.get('witnesses', []))
                    if not safe:
                        continue
                    for proof in state.get('witnesses', []):
                        add(index['registry'][proof['source_unit_id']], pair, origin)
                    output['source_context_states'][sid][dimension] = deepcopy(state)
    payload['table_fragment_recovery'] = {'version': VERSION, 'groups': pairs,
        'source_owned_numeric_body_evidence_added': True, 'raw_top5_changed': False}
    indexed = {entry['source_id'] for entry in payload['citation_index']}
    for sid, source in catalog.items():
        if sid not in indexed:
            payload['citation_index'].append({key: deepcopy(source[key])
                for key in ('source_id', 'source_type', 'page', 'table_id', 'row', 'col', 'text')})
    if (catalog == original and payload == prepared['evidence_payload']
            and output.get('source_context_states') == prepared.get('source_context_states')):
        return deepcopy(prepared)
    output['table_input_recovery'] = {'version': VERSION, 'added_source_ids': added,
        'groups': len(pairs), 'new_numeric_body_evidence_added': True, 'top5_content_and_order_changed': False}
    output['new_table_or_page_evidence_added'] = bool(added) or output.get('new_table_or_page_evidence_added', False)
    output['source_catalog_sha256'] = _hash(catalog)
    output['context_sha256'] = _hash(payload)
    output['user_prompt'] = ('CÂU HỎI:\n' + payload['question'] + '\n\nRAG EVIDENCE TOP-5 VÀ CITATION INDEX:\n'
        + json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False))
    output['plain_user_prompt'] = output['user_prompt']
    validate_prepared_input(output)
    return output


__all__ = ['VERSION', 'enrich', 'recoveries']
