"""Source-only whole-table admission; no atomic operand or amount selection.

The supplemental lane returns at most one existing canonical table chunk. A
table may contain several explicitly requested labels and several matching
rows for one label. Those row choices remain visible and unresolved downstream.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
from pathlib import Path
import re

from finagent_primary_scope import (
    _ALTERNATIVE, _BALANCE, _SCOPE, _dates, _label, _plain, _same_phrase)
from finagent_statement_lane.lookup import _title as _legacy_title
from finagent_statement_context.enrich import (
    _owned_title, _headers, _current_end_period, _allowed_witnesses, _safe_state)
from source_context_resolver_v1 import _canonical_cell
from source_metric_binding_v1 import metric_identity
from source_witness_period_catalog_v2 import _period_with_headers

VERSION = 'explicit_statement_whole_table_catalog_v2'
_EXCEPTION = re.compile(r'\b(?:khong (?:lay|dung|hoi|chap nhan|cho phep)|khong phai|loai tru)\b')
_OUTSIDE = re.compile(r'\b(?:rui ro tien te|bang ngoai te|truoc du phong|hop nhat hay rieng)\b')
_PREVIOUS = re.compile(r'\b(?:so dau ky|dau nam|nam truoc|ky truoc)\b')

DEPENDENCY_PINS = {
    'src/finagent_statement_lane/lookup.py': 'e5b2de9abfc586a47b691085af733156364c827c924789e010829c0bff38f6cd',
    'src/finagent_statement_context/enrich.py': 'df8adb46505604b013fe99e016a7145202da24cd6a31133436ae7ba46822ed7f',
    'scripts/source_context_resolver_v1.py': '9676a495823f2849117c37cb33b54ff6cabc9698c149ae54b3ad1cc034d17944',
    'scripts/source_witness_period_catalog_v2.py': '89b6b1b35efcd876427f7554a11cbd838e69b2beecc5d3a7445c488921f28e82',
}


def verify_dependencies():
    root = Path(__file__).resolve().parents[2]
    for name, expected in DEPENDENCY_PINS.items():
        if hashlib.sha256((root / name).read_bytes()).hexdigest() != expected:
            raise RuntimeError('STATEMENT_CATALOG_V2_DEPENDENCY_DRIFT:' + name)
    return deepcopy(DEPENDENCY_PINS)


verify_dependencies()


def _canonical_proof(index, raw):
    if not isinstance(raw, dict):
        return None
    sid = raw.get('source_unit_id', raw.get('source_id'))
    source = index['registry'].get(sid)
    quote = raw.get('exact_quote', raw.get('quote'))
    if (source is None or source.get('source_document_id') != index['source_document_id']
            or raw.get('source_document_id', index['source_document_id']) != index['source_document_id']
            or not isinstance(quote, str) or not quote.strip() or quote not in source.get('text', '')
            or raw.get('page', source.get('page')) != source.get('page')):
        return None
    # Project the complete canonical source record's quote, even when the
    # original presentation feature referred to only a canonical line/span.
    result = {'source_id': sid, 'source_document_id': index['source_document_id'],
              'page': source.get('page'), 'quote': source['text']}
    if raw.get('kind'):
        result['kind'] = raw['kind']
    if raw.get('derivation_rule'):
        result['derivation_rule'] = raw['derivation_rule']
    return result


def _title(index, table, info):
    headings = [feature for feature in info.get('headings', ())
                if isinstance(feature, dict) and _canonical_proof(index, feature.get('proof'))]
    heading = _legacy_title(index, table, {**info, 'headings': headings})
    if not heading:
        return None
    proof = _canonical_proof(index, heading)
    return {**proof, 'scope': heading['scope']} if proof else None


def _period_key(state):
    value = state.get('value') or {}
    return value.get('period_kind'), value.get('period_start'), value.get('period_end')


def _source_period(index, table, cell, identity, resolve):
    """Reuse C2's canonical period proof before the table is retrieved.

    Query dates are deliberately absent from this function. Existing verified
    or contradicted resolver states are never rewritten to fit a request.
    """
    existing = resolve(identity, index).get('period') or {}
    if existing.get('status') == 'CONTRADICTED':
        return None
    headers = _headers(index, table)
    title = _owned_title(index, table)
    # For a literal column date, a local statement title need not carry a date.
    # Relative current-end resolution still requires _owned_title's strict
    # canonical same-table adjacency chain.
    allowed = ({header.get('id', header.get('cell_id')) for header in headers}
               | {row['source_unit_id'] for row in (title or [])})
    own_headers = {header.get('id', header.get('cell_id')) for header in headers
                   if header['col'] <= cell['col'] < header['col'] + header.get('colspan', 1)}
    if title is not None:
        allowed |= _allowed_witnesses(index, table, title, headers)
    if existing.get('status') == 'VERIFIED' and (
            not _safe_state(existing, identity['candidate_id'], index, allowed)
            or any(_canonical_proof(index, proof) is None for proof in existing.get('witnesses', ()))
            or any(proof.get('source_unit_id') not in own_headers for proof in existing.get('witnesses', ())
                   if proof.get('kind') == 'CANONICAL_COLUMN_HEADER')):
        return None
    period = _period_with_headers(identity, table, cell, index, headers)
    if period.get('status') == 'CONTRADICTED':
        return None
    if period.get('status') == 'UNRESOLVED' and title is not None:
        covering = [header for header in headers if header['col'] <= cell['col']
                    < header['col'] + header.get('colspan', 1)]
        # A current caption cannot repair a column also marked as previous.
        if not any(_PREVIOUS.search(_plain(header.get('markdown', ''))) for header in covering):
            period = _current_end_period(identity, table, cell, index, headers, title) or period
    if (period.get('status') != 'VERIFIED'
            or not _safe_state(period, identity['candidate_id'], index, allowed)
            or any(_canonical_proof(index, proof) is None for proof in period.get('witnesses', ()))):
        return None
    if existing.get('status') == 'VERIFIED' and _period_key(existing) != _period_key(period):
        return None
    column_proofs = [proof for proof in period['witnesses'] if proof.get('kind') == 'CANONICAL_COLUMN_HEADER']
    if not column_proofs or any(proof.get('source_unit_id') not in own_headers for proof in column_proofs):
        return None
    return period


def _period_cells(index, table, source_ids, row, dates, resolve):
    by_date = {}
    for sid in dict.fromkeys(source_ids):
        located = index['cells'].get(sid)
        if located is None:
            continue
        table_id, cell = located
        if table_id != table['table_id'] or cell['row'] != row or not _canonical_cell(index, cell, table):
            continue
        identity = {'candidate_id': sid, 'source_document_id': index['source_document_id'],
                    'table_id': table_id, 'page': table['page'], 'row': row,
                    'col': cell['col'], 'value': cell['markdown']}
        period = _source_period(index, table, cell, identity, resolve)
        value = (period or {}).get('value') or {}
        day = value.get('period_end')
        if value.get('period_kind') != 'instant' or day not in dates:
            continue
        metadata = [_canonical_proof(index, proof) for proof in period['witnesses']
                    if proof.get('kind') != 'VALUE_CELL']
        headers = [proof for proof in metadata if proof and proof.get('kind') == 'CANONICAL_COLUMN_HEADER']
        if headers:
            by_date.setdefault(day, []).append({'source_id': sid, 'headers': headers,
                'metadata_witnesses': metadata, 'period_reason': period.get('reason')})
    if all(len(by_date.get(day, ())) == 1 for day in dates):
        return {day: by_date[day][0] for day in sorted(dates)}
    return None


def choose(document, original, confirmed, resolve):
    """Return a unique whole chunk covering every maximal requested label."""
    text = _EXCEPTION.split(_plain(' '.join((original, *confirmed))), maxsplit=1)[0]
    dates = _dates(text)
    scopes = set(_SCOPE.findall(text))
    if not _BALANCE.search(text) or _ALTERNATIVE.search(text) or not dates or len(scopes) > 1 or _OUTSIDE.search(text):
        return {'reason': 'OUTSIDE_EXPLICIT_STATEMENT_DATE_ROUTE', 'selection': None}
    scope = {'rieng': 'separate', 'hop nhat': 'consolidated'}.get(next(iter(scopes), None))
    index = document.index
    labels, groups = set(), {}
    chunks = {chunk['chunk_id']: chunk for chunk in getattr(document, 'chunks', ())}
    for chunk_id, item in document.metadata['candidates'].items():
        if (item.get('source_type') != 'table' or item.get('status') != 'VERIFIED'
                or item.get('source_document_id', index['source_document_id']) != index['source_document_id']):
            continue
        table = index['tables'].get(item.get('table_id'))
        if table is None:
            continue
        chunk = chunks.get(chunk_id)
        if chunks and (not chunk or chunk.get('source_type') != 'table'
                       or chunk.get('table_id', chunk.get('block_id')) != table['table_id']
                       or chunk.get('page') != table.get('page')):
            continue
        features = {}
        for feature in item.get('metrics', ()):
            proof = _canonical_proof(index, feature.get('proof')) if isinstance(feature, dict) else None
            if proof is None:
                continue
            located = index['cells'].get(proof['source_id'])
            if (located is None or located[0] != table['table_id']
                    or not _canonical_cell(index, located[1], table)):
                continue
            label = _label(metric_identity(proof['quote']))
            if not _same_phrase(label, text):
                continue
            labels.add(label)
            features[(located[1]['row'], label, proof['source_id'])] = proof
        heading = _title(index, table, item)
        if heading is None or (scope is not None and heading['scope'] != scope):
            continue
        witnesses = []
        for (row, label, sid), proof in features.items():
            cells = _period_cells(index, table, item.get('numeric_source_ids', ()), row, dates, resolve)
            if cells is not None:
                witnesses.append({'row': row, 'normalized_metric': label,
                                  'metric': proof, 'period_cells': cells})
        if witnesses:
            groups[(table['table_id'], chunk_id)] = {'chunk_id': chunk_id,
                'table_id': table['table_id'], 'page': table['page'], 'title': heading,
                'row_witnesses': witnesses}
    maximal = {label for label in labels if not any(
        label != other and _same_phrase(label, other) for other in labels)}
    coverage, complete = [], []
    for group in groups.values():
        witnesses = [w for w in group['row_witnesses'] if w['normalized_metric'] in maximal]
        covered = {w['normalized_metric'] for w in witnesses}
        coverage.append({'table_id': group['table_id'], 'chunk_id': group['chunk_id'],
                         'covered_labels': sorted(covered), 'missing_labels': sorted(maximal - covered)})
        if maximal and covered == maximal:
            by_label = {label: [w for w in witnesses if w['normalized_metric'] == label] for label in sorted(maximal)}
            unique = witnesses[0] if len(witnesses) == 1 else None
            complete.append({**group, 'row_witnesses': witnesses,
                'requested_labels': sorted(maximal),
                'metric': unique['metric'] if unique else None,
                'normalized_metric': next(iter(maximal)) if len(maximal) == 1 else None,
                'period_cells': unique['period_cells'] if unique else None,
                'row_ambiguity': {label: {'row_count': len({w['row'] for w in values}),
                    'row_source_ids': [w['metric']['source_id'] for w in values]}
                    for label, values in by_label.items()},
                'retrieval_unit': 'WHOLE_CANONICAL_TABLE_CHUNK',
                'atomic_operand_selected': False, 'financial_value_selected': False})
    if len(complete) == 1:
        return {'reason': 'UNIQUE_SOURCE_TABLE_COVERAGE', 'selection': complete[0],
                'maximal_requested_labels': sorted(maximal), 'table_coverage': coverage}
    return {'reason': 'MISSING_OR_AMBIGUOUS_SOURCE_TABLE_COVERAGE', 'selection': None,
            'maximal_requested_labels': sorted(maximal), 'table_coverage': coverage,
            'complete_candidate_count': len(complete)}
