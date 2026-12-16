"""Admit statement tables before reducing literal requested source labels.

This catalog returns an existing whole chunk. It never picks an amount or
resolves duplicate parent/detail rows. Frozen V2 owns the period-proof rules.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
from pathlib import Path
import re

from finagent_primary_scope import (
    _ALTERNATIVE, _BALANCE, _SCOPE, _dates, _label, _plain, _same_phrase)
from finagent_statement_catalog_v2.lookup import (
    DEPENDENCY_PINS as V2_DEPENDENCY_PINS, _EXCEPTION, _OUTSIDE,
    _canonical_proof, _period_cells, _title)
from source_context_resolver_v1 import _canonical_cell
from source_metric_binding_v1 import metric_identity


VERSION = 'explicit_statement_whole_table_catalog_v3'
DEPENDENCY_PINS = {
    **V2_DEPENDENCY_PINS,
    'src/finagent_statement_catalog_v2/__init__.py': 'a8910cf12ac4c824c80b276f487c964ea5cb4a750a00e5452abeafcbc31d0768',
    'src/finagent_statement_catalog_v2/lookup.py': '2b20b41b7888f60cd8d4200971316945f0a75051880ebcab5b02df3e031c7945',
    'src/finagent_primary_scope/__init__.py': '6736bb16ac0b7093903a6512184b19cbe4dcd9b850ef9a1559d947ef54d96a42',
    'scripts/source_metric_binding_v1.py': '4429479ca833ab812308ad7e5d411360720b8d40a6dea91b94c85b02a4a894d7',
}


def verify_dependencies():
    root = Path(__file__).resolve().parents[2]
    for name, expected in DEPENDENCY_PINS.items():
        if hashlib.sha256((root / name).read_bytes()).hexdigest() != expected:
            raise RuntimeError('STATEMENT_CATALOG_V3_DEPENDENCY_DRIFT:' + name)
    return deepcopy(DEPENDENCY_PINS)


verify_dependencies()


def _occurrences(label, text):
    if len(label.split()) < 2:
        return ()
    return tuple(match.span() for match in re.finditer(
        r'(?<!\w)' + re.escape(label) + r'(?!\w)', text))


def _maximal_requested(labels, text):
    """Keep a parent when the request also mentions it independently.

    A label contained only in another requested label is a substring match,
    rather than an additional metric. A separate parent occurrence remains a
    coverage obligation even when a child is requested in the same question.
    """
    spans = {label: _occurrences(label, text) for label in labels}
    return {label for label, positions in spans.items() if any(
        not any(other != label and left <= start and end <= right
                for other, ranges in spans.items() for left, right in ranges)
        for start, end in positions)}


def _canonical_features(index, table, item, text):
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
        if _same_phrase(label, text):
            features[(located[1]['row'], label, proof['source_id'])] = proof
    return features


def _uncovered_requested(rejected, admitted, text):
    """Ineligible labels cannot shadow admitted labels or hide missing metrics.

    Independent note-only/scope-mismatched metrics still prevent complete
    coverage. A rejected longer label may represent the same requested phrase
    when it adds only an aggregate request prefix. This is lexical request
    wording, not a row or amount decision. Additional submetric words remain
    uncovered, so a parent table cannot rescue a note-only specific metric.
    """
    admitted_spans = [span for label in admitted for span in _occurrences(label, text)]
    uncovered = set()
    for label in rejected:
        for start, end in _occurrences(label, text):
            represented = False
            for left, right in admitted_spans:
                if left <= start and end <= right:
                    represented = True
                    break
                if (start <= left < end <= right and re.fullmatch(
                        r'(?:tong(?: cong)?|toan bo)\s+', text[start:left])):
                    represented = True
                    break
            if not represented:
                uncovered.add(label)
                break
    return _maximal_requested(uncovered, text)


def choose(document, original, confirmed, resolve):
    """Return at most one existing table covering every admitted request label."""
    text = _EXCEPTION.split(_plain(' '.join((original, *confirmed))), maxsplit=1)[0]
    dates = _dates(text)
    scopes = set(_SCOPE.findall(text))
    if not _BALANCE.search(text) or _ALTERNATIVE.search(text) or not dates or len(scopes) > 1 or _OUTSIDE.search(text):
        return {'reason': 'OUTSIDE_EXPLICIT_STATEMENT_DATE_ROUTE', 'selection': None}
    scope = {'rieng': 'separate', 'hop nhat': 'consolidated'}.get(next(iter(scopes), None))
    index = document.index
    labels, rejected_labels, admitted = set(), set(), []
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
                       or chunk.get('source_document_id', index['source_document_id']) != index['source_document_id']
                       or chunk.get('table_id', chunk.get('block_id')) != table['table_id']
                       or chunk.get('page') != table.get('page')):
            continue
        # Role and requested scope are decided before any label is admitted
        # into the set used for maximal reduction. Notes cannot shadow it.
        heading = _title(index, table, item)
        eligible = heading is not None and (scope is None or heading['scope'] == scope)
        features = _canonical_features(index, table, item, text)
        if not eligible:
            rejected_labels.update(label for _, label, _ in features)
            continue
        labels.update(label for _, label, _ in features)
        admitted.append((chunk_id, item, table, heading, features))

    maximal = _maximal_requested(labels, text)
    uncovered = _uncovered_requested(rejected_labels, maximal, text)
    coverage, complete = [], []
    for chunk_id, item, table, heading, features in admitted:
        witnesses = []
        for (row, label, sid), proof in features.items():
            if label not in maximal:
                continue
            cells = _period_cells(index, table, item.get('numeric_source_ids', ()), row, dates, resolve)
            if cells is not None:
                witnesses.append({'row': row, 'normalized_metric': label,
                                  'metric': proof, 'period_cells': cells})
        if not witnesses:
            continue
        covered = {w['normalized_metric'] for w in witnesses}
        coverage.append({'table_id': table['table_id'], 'chunk_id': chunk_id,
                         'covered_labels': sorted(covered),
                         'missing_labels': sorted((maximal - covered) | uncovered)})
        if maximal and covered == maximal and not uncovered:
            by_label = {label: [w for w in witnesses if w['normalized_metric'] == label] for label in sorted(maximal)}
            unique = witnesses[0] if len(witnesses) == 1 else None
            complete.append({'chunk_id': chunk_id, 'table_id': table['table_id'],
                'page': table['page'], 'title': heading, 'row_witnesses': witnesses,
                'requested_labels': sorted(maximal),
                'metric': unique['metric'] if unique else None,
                'normalized_metric': next(iter(maximal)) if len(maximal) == 1 else None,
                'period_cells': unique['period_cells'] if unique else None,
                'row_ambiguity': {label: {'row_count': len({w['row'] for w in values}),
                    'row_source_ids': [w['metric']['source_id'] for w in values]}
                    for label, values in by_label.items()},
                'retrieval_unit': 'WHOLE_CANONICAL_TABLE_CHUNK',
                'atomic_operand_selected': False, 'financial_value_selected': False})
    trace = {'maximal_requested_labels': sorted(maximal),
             'uncovered_requested_labels': sorted(uncovered), 'table_coverage': coverage}
    if len(complete) == 1:
        return {'reason': 'UNIQUE_SOURCE_TABLE_COVERAGE', 'selection': complete[0], **trace}
    return {'reason': 'MISSING_OR_AMBIGUOUS_SOURCE_TABLE_COVERAGE', 'selection': None,
            **trace, 'complete_candidate_count': len(complete)}
