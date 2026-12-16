"""Isolated Candidate A answer engine with a witnessed statement slot."""

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

from finagent_pilot.engine import CandidateAEngine
from finagent_pilot.retrieval import file_hash, require
from finagent_pilot_sourceaware.request_scope import ANSWER_SCOPE
from finagent_primary_scope import refine_answer

from .lookup import VERSION, choose


def _scope(document_id):
    value = ANSWER_SCOPE.get()
    if value and value.get('document_id') == document_id:
        return value['original_question'], tuple(value.get('clarifications', ()))
    return None


class StatementLaneRetrieval:
    """Keep Dense/BM25/RRF intact and add at most one proven candidate."""

    def __init__(self, base, document, resolve):
        self.base = base
        self.document = document
        self.resolve = resolve
        self.positions = {chunk['chunk_id']: n for n, chunk in enumerate(document.chunks)}

    def __getattr__(self, name):
        return getattr(self.base, name)

    def retrieve(self, question, request_id):
        result = self.base.retrieve(question, request_id)
        scope = _scope(self.document.document_id)
        if scope is None:
            return result
        pick = choose(self.document, *scope, self.resolve)
        baseline = result['retrieval_row']['results']
        require([item['rank'] for item in baseline] == list(range(1, 6)), 'baseline Top5 identity drift')
        old_ids = [h['chunk_id'] for h in baseline]
        trace = result['retrieval_trace']
        require(trace['top5_ids'] == old_ids, 'baseline retrieval trace drift')
        selection = pick['selection']
        added = selection['chunk_id'] if selection and selection['chunk_id'] not in old_ids else None
        rows = baseline
        if added is not None:
            pos = self.positions[added]
            source = self.document.chunks[pos]
            require(source['source_type'] == 'table' and source['page'] == selection['page'],
                    'supplemental canonical source identity drift')
            rows = [*baseline[:4], {'rank': 5, 'chunk_id': added, 'source_type': 'table', 'page': source['page'],
                    'table_id': selection['table_id'], 'row': source.get('row'), 'position': pos,
                    'content': source['content'], 'score': None, 'score_type': 'SOURCE_CATALOG_WITNESS_NO_RRF',
                    'dense_rank': None, 'bm25_rank': None, 'dense_score': None, 'bm25_score': None}]
        ids = [h['chunk_id'] for h in rows]
        return {**result, 'retrieval_row': {**result['retrieval_row'], 'results': rows},
                'retrieval_trace': {**trace, 'top5_ids': ids, 'baseline_top5_ids': old_ids,
                    'statement_catalog_lane': {'version': VERSION, 'reason': pick['reason'],
                       'selection': deepcopy(selection), 'added_chunk_id': added,
                       'displaced_chunk_id': old_ids[-1] if added else None,
                       'raw_lane_or_reranker_changed': False}}}


class StatementEngine(CandidateAEngine):
    """Reuse the V10 build/validate/journal path; substitute only two pure seams."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.retrieval = StatementLaneRetrieval(self.retrieval, self.document,
                                               self.helpers['resolver'].resolve_source_context)
        parse = self.helpers['contract'].parse_id_answer

        def scoped_parse(raw, prepared):
            base = parse(raw, prepared)
            scope = _scope(self.document_id)
            if scope is None:
                return base
            original, confirmed = scope
            result, decision = refine_answer(prepared, base, original, confirmed=confirmed, parse=parse)
            return {**result, 'statement_answer_selection': decision}

        self.helpers['contract'] = SimpleNamespace(parse_id_answer=scoped_parse)
        paths = (Path(__file__), Path(__file__).with_name('lookup.py'),
                 self.root / 'src/finagent_primary_scope/__init__.py',
                 self.root / 'src/finagent_pilot_sourceaware/request_scope.py')
        self.implementation_pins.update({p.relative_to(self.root).as_posix(): file_hash(p) for p in paths})
        self.verify()


__all__ = ['StatementEngine', 'StatementLaneRetrieval']
