"""Reuse scope policy while indexing separately admitted explicit source context.

The model's raw Top5, factual prepared payload, hashes and parse input stay intact.
Only the source-choice index can additionally inspect a separately proven table
that was actually serialized in explicit_required_source_context.
"""
from collections import defaultdict
from types import FunctionType

from finagent_primary_scope_v2 import refine_answer as previous_refine, _choices as previous_choices
from finagent_source_aware.scope import ScopeIndex as PreviousScopeIndex


def _context_hits(prepared):
    from finagent_explicit_source_context import scope_context_hits
    return scope_context_hits(prepared)


class InputRepairScopeIndex(PreviousScopeIndex):
    def __init__(self, prepared):
        super().__init__(prepared)
        rows = defaultdict(lambda: defaultdict(list))
        for source in self.catalog.values():
            if source.get('locator_precision') == 'CELL':
                rows[source['table_id']][source['row']].append(source)
        for hit in _context_hits(prepared):
            table = self.catalog[hit['evidence_id']]
            if table['source_id'] not in self.tables:
                self._index(table, rows[table['source_id']], hit['source_context']['items'])


def _choices(index, prepared, *args):
    hits = _context_hits(prepared)
    if not hits:
        return previous_choices(index, prepared, *args)
    # This local context-only view feeds the existing source-choice routine;
    # it is never passed to the provider, canonical parser or answer provenance.
    payload = dict(prepared['evidence_payload'])
    payload['evidence_top5'] = [*payload['evidence_top5'], *hits]
    view = {**prepared, 'evidence_payload': payload}
    return previous_choices(index, view, *args)


refine_answer = FunctionType(previous_refine.__code__,
    {**previous_refine.__globals__, 'ScopeIndex': InputRepairScopeIndex, '_choices': _choices},
    previous_refine.__name__, previous_refine.__defaults__, previous_refine.__closure__)
refine_answer.__kwdefaults__ = previous_refine.__kwdefaults__
