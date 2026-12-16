"""Expose proved statement context without adding new numeric body evidence.

The source document is already registered/verified by the caller. This module
performs no I/O, model call, query parsing, or mutation of canonical objects.
"""
from copy import deepcopy
import hashlib
import json
import re

from citation_contract_v1 import _source_record
from source_context_resolver_v1 import (
    _continuation, _evidence, _period_value, _state, _UNIT_DECLARATION,
    _ordered_source_dates, fold, resolve_source_context, visible,
)
from source_id_contract_v1 import validate_prepared_input
from source_witness_period_catalog_v2 import (
    _canonical, _body_rows, _column_headers, _period_with_headers, table_column_period_metadata,
)


VERSION = 'statement_context_enrichment_v1'
_STATEMENT = re.compile(r'^(?:bang can doi(?: ke toan)?|bao cao tinh hinh tai chinh)\b')
_DATE_LINE = re.compile(r'^(?:tai ngay|ngay)\b')
_CURRENT = re.compile(r'^so cuoi ky$')


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':'), allow_nan=False).encode('utf8')).hexdigest()


def _span(source):
    return (source.get('grounding') or {}).get('range') or {}


def _sid(cell):
    return cell.get('id', cell.get('cell_id'))


def _canonical_row(index, row):
    source = index['registry'].get(row.get('source_unit_id'))
    return source is not None and source == row and source.get('source_document_id') == index['source_document_id']


def _owned_title(index, table):
    """A heading adjacent to this table, possibly separated by unit/date lines."""
    context = index['contexts'].get(table['table_id']) or {}
    if context.get('scope_conflict'):
        return None
    start = _span(table).get('start')
    if type(start) is not int:
        return None
    rows = [r for r in context.get('rows', ()) if _canonical_row(index, r)
            and r.get('page') == table.get('page') and r.get('source_type') not in {'table', 'table_cell'}]
    matches = []
    for row in rows:
        end = _span(row).get('end')
        if type(end) is not int or end > start:
            continue
        if not any(_STATEMENT.match(fold(line).strip(' #*_')) for line in row['text'].splitlines()):
            continue
        # Do not let an unbounded same-page title claim ownership across policy
        # paragraphs or a missing structural span.
        between = sorted((other for other in rows if other['source_unit_id'] != row['source_unit_id']
                          and type(_span(other).get('start')) is int
                          and end <= _span(other)['start'] < start), key=lambda r: _span(r)['start'])
        cursor, chain, valid = end, [row], True
        for other in between:
            span = _span(other)
            plain = fold(visible(other['text'])).strip(' #*_')
            dates = _ordered_source_dates(other['text'])
            if (type(span.get('end')) is not int or not 0 <= span['start'] - cursor <= 10
                    or not (_UNIT_DECLARATION.match(plain) or _DATE_LINE.match(plain) and len(dates) == 1)):
                valid = False
                break
            cursor = span['end']
            chain.append(other)
        if valid and 0 <= start - cursor <= 10:
            matches.append(chain)
    if len(matches) != 1:
        return None
    return matches[0]


def _headers(index, table):
    cells = _canonical(index, table)
    body = _body_rows(cells)
    return _column_headers(cells, min(body)) if body else []


def _current_end_period(candidate, table, cell, index, headers, title):
    covering = [h for h in headers if h['col'] <= cell['col'] < h['col'] + h.get('colspan', 1)]
    current = [h for h in covering if _CURRENT.fullmatch(fold(visible(h['markdown'])).strip(' :*_'))]
    if len(current) != 1 or any(_ordered_source_dates(h['markdown']) for h in covering):
        return None
    # Only the statement's own instant title, never report covers, signatures,
    # audit dates, arbitrary same-page paragraphs, or a date from the query.
    titled = [row for row in title if any(_STATEMENT.match(fold(line).strip(' #*_'))
                                         for line in row['text'].splitlines())]
    instant_rows = [row for row in title if re.search(r'\btai ngay\b',
                    fold(visible(row['text'])).replace('*', '').replace('_', ''))]
    days = {day for row in instant_rows for day in _ordered_source_dates(row['text'])}
    if not titled or len(days) != 1:
        return None
    witnesses = []
    for sid, kind, rule in [
        (candidate['candidate_id'], 'VALUE_CELL', 'CANONICAL_SOURCE_ID_COORDINATES_AND_VALUE_VERIFIED'),
        (_sid(current[0]), 'CANONICAL_COLUMN_HEADER', 'CURRENT_END_COLUMN_OWNED_BY_STATEMENT_INSTANT_TITLE'),
        *((row['source_unit_id'], 'LOCAL_REPORT_TITLE', 'ADJACENT_STATEMENT_INSTANT_TITLE') for row in instant_rows),
    ]:
        proof = _evidence(index, sid, kind, rule)
        if proof is None:
            return None
        witnesses.append(proof)
    return _state('VERIFIED', _period_value(None, next(iter(days)), kind='instant', relative=['cuoi ky']),
                  'CURRENT_END_COLUMN_PLUS_OWNED_STATEMENT_DATE', witnesses)


def _allowed_witnesses(index, table, title, headers):
    """Sources allowed as metadata parents, excluding all outside body values."""
    allowed = {_sid(h) for h in headers}
    allowed.update(r['source_unit_id'] for r in title)
    context = index['contexts'][table['table_id']]
    allowed.update(r['source_unit_id'] for r in context.get('units', ()) if _canonical_row(index, r))
    prior, _ = _continuation(index, table)
    if prior is not None:
        prior_title = _owned_title(index, prior)
        if prior_title is not None:
            allowed.update(_sid(h) for h in _headers(index, prior))
            allowed.update(r['source_unit_id'] for r in prior_title)
            allowed.update(r['source_unit_id'] for r in index['contexts'][prior['table_id']].get('units', ())
                           if _canonical_row(index, r))
    return allowed


def _safe_state(state, identity, index, allowed):
    if not state or state.get('status') != 'VERIFIED' or not state.get('witnesses'):
        return False
    for proof in state['witnesses']:
        sid = proof.get('source_unit_id')
        source = index['registry'].get(sid)
        if (sid not in allowed | {identity} or source is None or proof.get('exact_quote') != source.get('text')
                or proof.get('page') != source.get('page')):
            return False
    return True


def _visible_state(state):
    return {**deepcopy(state), 'witnesses': [
        {key: deepcopy(value) for key, value in w.items()
         if key in {'kind', 'source_unit_id', 'page', 'exact_quote', 'derivation_rule'}}
        for w in state['witnesses']]}


def enrich(document, prepared):
    """Return a fully copied source-bounded input with explicit parent metadata."""
    validate_prepared_input(prepared)
    index = document.index
    if prepared['source_document_id'] != index['source_document_id']:
        raise ValueError('statement enrichment document identity mismatch')
    output = deepcopy(prepared)
    old_catalog = prepared['source_catalog']
    catalog = output['source_catalog']
    states = output.setdefault('source_context_states', {})
    admitted = {old_catalog[hit['evidence_id']].get('table_id'): hit['evidence_id']
                for hit in prepared['evidence_payload']['evidence_top5']
                if old_catalog[hit['evidence_id']].get('table_id') in index['tables']}
    visible, enrichments = {}, []
    pdf = document.manifest.get('pdf') or {}
    for tid, origin in admitted.items():
        table = index['tables'][tid]
        title = _owned_title(index, table)
        if title is None:
            continue
        headers = _headers(index, table)
        numeric_ids = set(table_column_period_metadata(table, index)['numeric_source_ids'])
        allowed = _allowed_witnesses(index, table, title, headers)
        for sid, source in old_catalog.items():
            if (sid not in numeric_ids or source.get('source_type') != 'table_cell' or source.get('table_id') != tid
                    or not re.fullmatch(r'[+\-−(]?\d[\d.,\s]*\)?\s*%?', source['text'].strip())):
                continue
            located = index['cells'].get(sid)
            if located is None or located[0] != tid:
                continue
            cell = located[1]
            candidate = {'candidate_id': sid, 'table_id': tid, 'row': cell['row'], 'col': cell['col'],
                         'page': table['page'], 'value': source['text'],
                         'source_document_id': output['source_document_id']}
            full = resolve_source_context(candidate, index)
            period = _period_with_headers(candidate, table, cell, index, headers)
            if period['status'] == 'UNRESOLVED':
                period = _current_end_period(candidate, table, cell, index, headers, title) or period
            full['period'] = period
            for dimension, state in full.items():
                existing = states.get(sid, {}).get(dimension) or {}
                # Verified and contradicted existing semantics are not repaired
                # to suit an answer. Only missing proofs may be made explicit.
                if existing.get('status') in {'VERIFIED', 'CONTRADICTED'}:
                    continue
                if not _safe_state(state, sid, index, allowed):
                    continue
                ids = []
                for proof in state['witnesses']:
                    parent = proof['source_unit_id']
                    record = index['registry'][parent]
                    if parent not in catalog:
                        catalog[parent] = _source_record(record, origin_chunk_ids=[origin], manifest_pdf=pdf)
                        catalog[parent]['input_presence_proof'] = {
                            'chunk_id': origin, 'mode': 'OWNED_STATEMENT_PARENT_METADATA',
                            'owner_table_id': tid, 'derivation_rule': proof.get('derivation_rule')}
                    # Explicitly expose the canonical context even if an ID was
                    # already admitted; this section never imports body operands.
                    if parent != sid:
                        visible.setdefault(tid, {})[parent] = {
                            'source_id': parent, 'page': record['page'], 'quote': record['text'],
                            'kind': proof['kind'], 'derivation_rule': proof.get('derivation_rule')}
                    ids.append(parent)
                states.setdefault(sid, {})[dimension] = _visible_state(state)
                enrichments.append({'source_id': sid, 'dimension': dimension,
                                    'reason': state['reason'], 'witness_source_ids': list(dict.fromkeys(ids))})
    payload = output['evidence_payload']
    if enrichments:
        context = payload.setdefault('statement_parent_context', [])
        for tid, records in visible.items():
            context.append({'owner_table_id': tid, 'context_relation': 'CANONICAL_STATEMENT_METADATA_OWNERSHIP',
                            'items': list(records.values())})
        indexed = {entry['source_id'] for entry in payload['citation_index']}
        for sid, source in catalog.items():
            if sid not in indexed:
                payload['citation_index'].append({key: deepcopy(source[key])
                    for key in ('source_id', 'source_type', 'page', 'table_id', 'row', 'col', 'text')})
        added_ids = [sid for sid in catalog if sid not in old_catalog]
        output['statement_context_enrichment'] = {
            'version': VERSION, 'added_source_ids': added_ids, 'state_enrichments': enrichments,
            'new_numeric_body_evidence_added': False, 'top5_content_and_order_changed': False}
        if added_ids:
            output['new_table_or_page_evidence_added'] = True
    output['source_catalog_sha256'] = _hash(catalog)
    output['context_sha256'] = _hash(payload)
    prompt = ('CÂU HỎI:\n' + payload['question'] + '\n\nRAG EVIDENCE TOP-5 VÀ CITATION INDEX:\n'
              + json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False))
    output['user_prompt'] = prompt
    output['plain_user_prompt'] = prompt
    validate_prepared_input(output)
    return output
