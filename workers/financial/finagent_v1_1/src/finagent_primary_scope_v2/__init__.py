"""Isolated primary-scope revision: admit source role before label specificity.

The frozen projection/hold policy is rebound to one new source-choice seam.
No provider, retry, schema, raw parsing or financial rendering policy is added.
This package is not imported by the frozen C5 engine.
"""
from collections import defaultdict
from copy import deepcopy
import hashlib
from pathlib import Path
import re
from types import FunctionType

import finagent_primary_scope as original
from finagent_primary_scope import (
    _TOTAL, _SCOPE, _balance_title, _continued_unit, _id, _label, _number,
    _plain, _report_title, _same_phrase, _verified)
from finagent_statement_catalog_v3.lookup import (
    DEPENDENCY_PINS as CATALOG_DEPENDENCY_PINS, _maximal_requested,
    _uncovered_requested)

VERSION = 'primary_source_scope_v2'
DEPENDENCY_PINS = {
    **CATALOG_DEPENDENCY_PINS,
    'src/finagent_primary_scope/__init__.py': '6736bb16ac0b7093903a6512184b19cbe4dcd9b850ef9a1559d947ef54d96a42',
    'src/finagent_source_aware/scope.py': '1c1d8b8c52fbbff138cf52a8ee5d34c512e54939d161b8706e207f0e56e6eb26',
    'src/finagent_statement_catalog_v3/__init__.py': 'ca47bd7cc5110d674240432f9d8e03e9bfb80de3fb4be66cafb3903bc9b47b48',
    'src/finagent_statement_catalog_v3/lookup.py': 'e0203e1400d70bb2ead710b28ad65a054eba853c1ae1a6e98f86f1d62aede8af',
}


def verify_dependencies():
    root = Path(__file__).resolve().parents[2]
    for name, expected in DEPENDENCY_PINS.items():
        if hashlib.sha256((root / name).read_bytes()).hexdigest() != expected:
            raise RuntimeError('PRIMARY_SCOPE_V2_DEPENDENCY_DRIFT:' + name)
    return deepcopy(DEPENDENCY_PINS)


verify_dependencies()


def _choices(index, prepared, question, role, allow_equivalent, scope, dates):
    by_table = defaultdict(lambda: defaultdict(list))
    for source in index.catalog.values():
        if source.get('locator_precision') == 'CELL' and source.get('table_id') in index.tables:
            by_table[source['table_id']][source['row']].append(source)
    contexts = {}
    for hit in prepared['evidence_payload']['evidence_top5']:
        key = index.catalog.get(hit['evidence_id'], {}).get('table_id')
        if key in index.tables:
            contexts[key] = hit['source_context']['items']

    choices, admitted_labels, rejected_labels, roles, seen_dates = [], set(), set(), set(), set()
    for tid, rows in by_table.items():
        state, table = index.tables[tid], index.catalog[tid]
        title = state.get('title') or _balance_title(index, table, contexts.get(tid, ()))
        foreign = state.get('foreign') or {}
        inherited_unit, inherited_ids = (_continued_unit(index, table, title, rows, by_table, contexts)
                                          if title and role == 'BALANCE' else (None, []))
        note_titles = list(_report_title(index, contexts.get(tid, ()), table))
        row_items = [(r, s) for r, row in rows.items() for s in row if s['col'] == 0]
        provision = [(r, s) for r, s in row_items if re.match(r'^tru\s*:\s*du phong\b', _plain(s['text']))]
        for row_no, row in rows.items():
            leading = [s for s in row if s['col'] <= 2 and _same_phrase(_label(s['text']), question)]
            rejected_labels.update(_label(s['text']) for s in leading)
            net = next((s for s in row if s['col'] == 0 and _label(s['text']) == 'gia tri rong'), None)
            for cell in row:
                if _number(cell['text']) is None or cell['col'] <= 0:
                    continue
                proofs, name, kind = [], None, None
                period, period_ids = _verified(index, cell, 'period')
                actual = (period or {}).get('period_end')
                declared = None
                if role == 'BALANCE' and title and not foreign and row_no not in state['basis'] and row_no not in state['geo']:
                    name = next((s for s in leading if s['col'] < cell['col']), None)
                    if name:
                        kind, declared, proofs = 'BALANCE', title, [title, name]
                elif role == 'FX_TOTAL' and foreign and row_no > foreign['header_row']:
                    header = next((s for s in rows[foreign['header_row']] if s['col'] == cell['col']
                                   and _plain(s['text']) in _TOTAL), None)
                    name = next((s for s in leading if s['col'] == 0), None)
                    if name and header:
                        kind, proofs = 'FX_TOTAL', [name, header]
                        # Make the currency-only basis inspectable alongside the total.
                        proofs.extend(index.catalog[w['source_id']] for w in foreign['witnesses'])
                elif role == 'BALANCE' and allow_equivalent and net and not foreign and note_titles:
                    # A net row after explicit risk-provision deduction, with
                    # the requested metric in the owning column, proves more
                    # than a similarly named component or matching number.
                    name = next((index.catalog[sid] for sid in period_ids
                                 if index.catalog[sid].get('table_id') == tid
                                 and index.catalog[sid].get('col') == cell['col']
                                 and _same_phrase(_label(index.catalog[sid]['text']), question)), None)
                    preceding = next((s for r, s in provision if r == row_no - 1), None)
                    if name and preceding and re.search(r'\b(?:tai san tai chinh noi bang|chat luong tin dung)\b',
                            _plain(note_titles[0]['text'])):
                        kind, declared = 'EQUIVALENT_NET_NOTE', note_titles[0]
                        proofs = [declared, name, net, preceding]
                        rejected_labels.add(_label(name['text']))
                if not kind:
                    continue
                if declared is None and len(note_titles) == 1:
                    declared = note_titles[0]
                    proofs.append(declared)
                if scope and (not declared or set(_SCOPE.findall(_plain(declared['text']))) != scope):
                    continue
                admitted_labels.add(_label(name['text']))
                roles.add(kind)
                if actual:
                    seen_dates.add(actual)
                if not actual or actual not in dates or period.get('period_kind') != 'instant':
                    continue
                unit, unit_ids = _verified(index, cell, 'unit')
                unit_state = (index.periods.get(_id(cell), {}).get('unit') or {}).get('status')
                if not unit and kind == 'BALANCE' and unit_state in (None, 'UNRESOLVED'):
                    unit, unit_ids = inherited_unit, inherited_ids
                choices.append({'cell': cell, 'name': name, 'label': _label(name['text']),
                    'kind': kind, 'date': actual, 'unit': unit, 'unit_ids': unit_ids,
                    'unit_contradicted': unit_state == 'CONTRADICTED',
                    'sources': list(dict.fromkeys([_id(cell), *map(_id, proofs), *period_ids, *unit_ids]))})
    # Role/scope admission precedes specificity. Date and unit remain later
    # coverage checks: a requested child with an unavailable period cannot
    # disappear and authorize a parent-only scalar projection.
    maximal = _maximal_requested(admitted_labels, question)
    missing = _uncovered_requested(rejected_labels - admitted_labels, maximal, question)
    # Occurrence-based reduction preserves an independently requested parent
    # and child, while a child-only request cannot be rescued by its substring.
    distinct = _maximal_requested(maximal | missing, question)
    choices = [c for c in choices if c['label'] in distinct]
    return choices, roles, seen_dates, distinct

# Preserve the exact original raw-error guard, source/period/unit policy,
# comparison/exclusion behavior and rendering, changing only _choices.
refine_answer = FunctionType(original.refine_answer.__code__,
    {**original.refine_answer.__globals__, '_choices': _choices},
    original.refine_answer.__name__, original.refine_answer.__defaults__,
    original.refine_answer.__closure__)
refine_answer.__kwdefaults__ = deepcopy(original.refine_answer.__kwdefaults__)

__all__ = ['VERSION', 'DEPENDENCY_PINS', 'verify_dependencies', 'refine_answer']
