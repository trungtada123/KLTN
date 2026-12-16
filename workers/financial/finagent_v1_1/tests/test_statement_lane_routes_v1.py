"""Bound routes + real source/quote validation; offline retriever/provider fixtures."""

from copy import deepcopy
import json

from fastapi.testclient import TestClient
import pytest

from finagent_pilot.retrieval import canonical_hash
from finagent_pilot.reviews import ReviewStore
from finagent_pilot_statement.api import create_app
from finagent_statement_lane import StatementEngine
from run_primary_scope_live_v1 import OLD, ROOT, V10_SOURCE, loaded_input, records
from test_pilot_responsive_api import Runtime


TOKEN = 'synthetic-only-statement-lane-token-v1'
HEADERS = {'Authorization': 'Bearer ' + TOKEN}
DOC = 'acb_dev2'
CELLS = {'A02': 'table_cell-91', 'A06': 'table_cell-292', 'A09': 'table_cell-246'}


class ArchivedTop5:
    def __init__(self, artifacts):
        self.artifacts = {a['question']: a for a in artifacts}
        self.calls = []

    def retrieve(self, question, request_id):
        self.calls.append(question)
        a = self.artifacts[question]
        return {'retrieval_row': {'qa_id': request_id, 'question': question, 'results': deepcopy(a['top5'])},
                'retrieval_trace': deepcopy(a['retrieval_trace'])}


class AbstentionFixture:
    def __init__(self):
        self.calls = []

    def generate(self, body, identity, estimate):
        self.calls.append((identity, estimate))
        return {'api_ok': True, 'status': 'RESPONSE_COMPLETE', 'request_sha256': canonical_hash(body),
                'raw_text': json.dumps({'status': 'ABSTAIN', 'claims': []}), 'actual_model_version': 'offline-test-fixture'}


class ByteEstimate:
    def encode(self, text):
        return text.encode()


@pytest.fixture(scope='module')
def archived():
    items = records(OLD)
    return {case: (items[(case, 1)][1], loaded_input(items[(case, 1)], V10_SOURCE)[1])
            for case in ('A02', 'A03', 'A06', 'A09')}


@pytest.fixture(scope='module')
def scoped_app(archived, tmp_path_factory):
    directory = tmp_path_factory.mktemp('statement_lane')
    retriever = ArchivedTop5([a for _, a in archived.values()])
    provider = AbstentionFixture()
    engine = StatementEngine(ROOT, DOC, retrieval=retriever, provider=provider, encoding=ByteEstimate(),
                             test_double=True, output_directory=directory / 'requests')

    def interpreter(question, service, history):
        case, archive = next((name, a) for name, (t, a) in archived.items() if t['question'] == question)
        if case == 'A06' and not history:
            return {'action': 'CLARIFY', 'prompt': 'Bạn hỏi tiền gửi của ai?',
                    'options': [{'label': 'Tiền gửi khách hàng', 'value': 'Tiền gửi khách hàng'}], 'facts': {}}
        return {'action': 'SEARCH', 'resolved_question': archive['question'], 'facts': {}}

    credentials = {TOKEN: {'principal_id': 'statement_test', 'tenant_id': 'statement_test',
                           'document_ids': [DOC], 'roles': ['analyst', 'reviewer']}}
    store = ReviewStore(directory / 'reviews', allowed_root=ROOT, max_snapshot_bytes=4_194_304)
    app = create_app({DOC: engine}, credentials, interpreter=interpreter, review_store=store,
                     audit_path=directory / 'audit.jsonl', clarification_journal_path=directory / 'clarifications')
    app.state.runtime = Runtime()
    return app, retriever, provider


def bound(value):
    return {'document_id': DOC, 'session_id': value['session_id'], 'expected_revision': value['revision']}


@pytest.mark.parametrize('case', ['A02', 'A03', 'A06', 'A09'])
def test_projected_top5_source_proven_through_actual_bound_answer_and_pdf(case, scoped_app, archived):
    app, retriever, provider = scoped_app
    turn, old = archived[case]
    with TestClient(app) as client:
        before = len(provider.calls)
        rv = client.post('/v1/query/interpret', headers=HEADERS,
                         json={'document_id': DOC, 'question': turn['question']})
        assert rv.status_code == 200
        value = rv.json()
        if case == 'A06':
            assert value['action'] == 'CLARIFY'
            response = client.post('/v1/query/resolve', headers=HEADERS,
                json={**bound(value), 'free_text': turn['resolution']['body']['free_text']})
            assert response.status_code == 200
            value = response.json()
        assert value['action'] == 'SEARCH'
        response = client.post('/v1/query/answer', headers=HEADERS, json=bound(value))
        assert response.status_code == 200
        result = response.json()['result']
        trace = result['retrieval_trace']
        addition = trace['statement_catalog_lane']
        assert len(provider.calls) == before + 1 and retriever.calls[-1] == old['question']
        assert trace['baseline_top5_ids'] == old['retrieval_trace']['top5_ids']
        for key in ('dense_top20', 'bm25_top20', 'pool', 'ranking'):
            assert trace[key] == old['retrieval_trace'][key]
        assert len(result['top5']) == 5 and result['top5'][4]['chunk_id'] == addition['added_chunk_id']
        assert result['top5'][4]['score'] is None and result['test_double']
        if case == 'A03':
            assert result['status'] == 'ABSTAIN'  # The mock did not perform arithmetic.
            assert {v['source_id'] for v in addition['selection']['period_cells'].values()} == {
                'table_cell-292', 'table_cell-293'}
            assert all(result['source_context_states'][sid]['period']['status'] == 'VERIFIED'
                       for sid in ('table_cell-292', 'table_cell-293'))
            return
        sid = CELLS[case]
        assert result['statement_answer_selection']['primary_cell_id'] == sid
        assert result['status'] == 'ANSWER_DRAFT' and len(result['claims']) == 1
        assert result['citation_validation']['valid'] and result['automatic_release_authorized'] is False
        assert result['source_catalog'][sid]['table_id'] == addition['selection']['table_id']
        highlight = client.post('/v1/source-highlight', headers=HEADERS, json={'document_id': DOC,
            'draft_id': response.json()['review']['draft_id'], 'source_id': sid})
        assert highlight.status_code == 200
        page = highlight.json()['pdf_page']
        assert page == addition['selection']['page']
        image = client.get(f'/v1/documents/{DOC}/pages/{page}/image', headers=HEADERS)
        assert image.status_code == 200 and image.content.startswith(b'\x89PNG\r\n\x1a\n')
