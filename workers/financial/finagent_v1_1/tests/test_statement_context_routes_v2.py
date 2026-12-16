"""Actual bound routes with archived Top5 and mock generation, no live models."""
from copy import deepcopy
import json

from fastapi.testclient import TestClient
import pytest

from finagent_pilot.retrieval import canonical_hash, file_hash, resolve_path
from finagent_pilot.reviews import ReviewStore
from finagent_pilot_context.api import create_app
from finagent_statement_context.engine import ContextStatementEngine
from test_pilot_responsive_api import Runtime


from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/statement_integrated_20261103_a/live_attempt_001'
OUTCOME_SHA = '185517d16d5d8b60f120118680c5cb3ffe7036def021c1dd0112f0e28d472e51'
TOKEN = 'synthetic-only-statement-context-token-v2'
HEADERS = {'Authorization': 'Bearer ' + TOKEN}
TARGETS = {
    'NEW_SAWACO_01': ('sawaco_dev', 'table_cell-318', '357.003.443.098', 4),
    'NEW_HPG_01': ('hpg_dev3', 'table_cell-228', '89.765.849.440.000', 7),
    'NEW_HPG_03': ('hpg_dev3', 'table_cell-330', '4.350.000.000.000', 8),
}


class ArchivedTop5:
    def __init__(self, requests):
        self.by_question = {request['question']: request for request in requests}
        self.calls = []

    def retrieve(self, question, request_id):
        self.calls.append((question, request_id))
        archive = self.by_question[question]
        return {'retrieval_row': {'qa_id': request_id, 'question': question, 'results': deepcopy(archive['top5'])},
                'retrieval_trace': deepcopy(archive['retrieval_trace'])}


class AbstentionFixture:
    def __init__(self):
        self.calls = []

    def generate(self, body, identity, estimate):
        self.calls.append((deepcopy(body), identity, estimate))
        return {'api_ok': True, 'status': 'RESPONSE_COMPLETE', 'request_sha256': canonical_hash(body),
                'raw_text': json.dumps({'status': 'ABSTAIN', 'claims': []}),
                'actual_model_version': 'offline-no-provider-fixture'}


class ByteEstimate:
    def encode(self, text):
        return text.encode('utf8')


@pytest.fixture(scope='module')
def archives():
    lock = json.loads((RUN / 'predictions_lock.json').read_text(encoding='utf8'))
    path = RUN / 'paired_outcomes.jsonl'
    assert file_hash(path) == lock['outcomes_sha256'] == OUTCOME_SHA
    result = {}
    for line in path.read_text(encoding='utf8').splitlines():
        record = json.loads(line)
        if record['case_id'] not in TARGETS:
            continue
        source = record['arms']['statement_candidate']
        answer = source['answer']['payload']['result']
        request_path = resolve_path(answer['request_artifact'], ROOT)
        assert request_path.is_relative_to(RUN / 'statement_candidate/inference')
        request = json.loads(request_path.read_text(encoding='utf8'))
        assert canonical_hash(request['request_body']) == answer['request_body_sha256']
        assert request['question'] == answer['question']
        assert request['top5'] == answer['top5']
        result[record['case_id']] = source['question'], request
    assert set(result) == set(TARGETS)
    return result


@pytest.fixture(scope='module')
def app_and_engines(archives, tmp_path_factory):
    directory = tmp_path_factory.mktemp('statement_context_v2')
    provider = AbstentionFixture()
    engines, retrievers = {}, {}
    for doc in ('sawaco_dev', 'hpg_dev3'):
        selected = [request for case, (_, request) in archives.items() if TARGETS[case][0] == doc]
        retrieval = ArchivedTop5(selected)
        retrievers[doc] = retrieval
        engines[doc] = ContextStatementEngine(ROOT, doc, retrieval=retrieval, provider=provider,
            encoding=ByteEstimate(), test_double=True, output_directory=directory / 'requests' / doc)

    def interpreter(question, engine, history):
        assert history == []
        _, request = next(value for value in archives.values() if value[0] == question)
        return {'action': 'SEARCH', 'resolved_question': request['question'], 'facts': {}}

    credentials = {TOKEN: {'principal_id': 'context_test', 'tenant_id': 'context_test',
                           'document_ids': list(engines), 'roles': ['analyst', 'reviewer']}}
    app = create_app(engines, credentials, interpreter=interpreter,
        review_store=ReviewStore(directory / 'reviews', allowed_root=ROOT, max_snapshot_bytes=4_194_304),
        audit_path=directory / 'audit.jsonl', clarification_journal_path=directory / 'clarifications')
    app.state.runtime = Runtime()
    return app, engines, retrievers, provider


@pytest.mark.parametrize('case', list(TARGETS))
def test_owned_period_and_unit_context_restores_bound_primary_with_openable_pdf(case, archives, app_and_engines):
    app, engines, retrievers, provider = app_and_engines
    doc, sid, amount, page = TARGETS[case]
    original, request = archives[case]
    before = len(provider.calls)
    with TestClient(app) as client:
        interpreted = client.post('/v1/query/interpret', headers=HEADERS,
                                  json={'document_id': doc, 'question': original})
        assert interpreted.status_code == 200
        value = interpreted.json()
        assert value['action'] == 'SEARCH'
        answered = client.post('/v1/query/answer', headers=HEADERS, json={'document_id': doc,
            'session_id': value['session_id'], 'expected_revision': value['revision']})
        assert answered.status_code == 200
        response = answered.json()
        result = response['result']
        assert len(provider.calls) == before + 1
        body, identity, _ = provider.calls[-1]
        assert retrievers[doc].calls[-1] == (request['question'], identity)
        assert result['top5'] == request['top5']
        assert result['test_double'] is True and result['model'] == 'gemini-3.5-flash-lite'
        assert result['statement_answer_selection']['action'] == 'REPLACE_PRIMARY'
        assert result['statement_answer_selection']['primary_cell_id'] == sid
        assert result['status'] == 'ANSWER_DRAFT' and len(result['claims']) == 1
        assert amount in result['answer_text']
        assert result['citation_validation']['valid'] and not result['automatic_release_authorized']
        assert result['source_catalog'][sid]['page'] == page
        assert all(engines[doc].validate_citation(c) for c in result['citations'])

        saved = json.loads(Path(result['request_artifact']).read_text(encoding='utf8'))
        prepared = saved['prepared']
        assert prepared['statement_context_enrichment']['new_numeric_body_evidence_added'] is False
        assert prepared['statement_context_enrichment']['top5_content_and_order_changed'] is False
        assert prepared['evidence_payload']['evidence_top5'] == request['prepared']['evidence_payload']['evidence_top5']
        assert body['contents'][0]['parts'][0]['text'] == prepared['user_prompt']
        period = result['source_context_states'][sid]['period']
        assert period['status'] == 'VERIFIED'
        assert period['value']['period_end'] == ('2025-09-30' if doc == 'sawaco_dev' else '2025-06-30')
        assert any(w['source_unit_id'] != sid and w['kind'] in {'LOCAL_REPORT_TITLE', 'CANONICAL_COLUMN_HEADER'}
                   for w in period['witnesses'])

        if doc == 'sawaco_dev':
            unit = result['source_context_states'][sid]['unit']
            assert unit['status'] == 'VERIFIED' and unit['value'] == 'vnd'
            assert any(w['source_unit_id'] == 'text-7' and w['page'] == 3 for w in unit['witnesses'])
            # The prior-page source is newly exposed as explicit metadata,
            # not merely consulted by backend while hidden from the model.
            assert 'text-7' in prepared['statement_context_enrichment']['added_source_ids']
            source = prepared['source_catalog']['text-7']
            assert source['text'] == 'Đơn vị tính: VNĐ\n' and source['page'] == 3
            assert source['input_presence_proof']['mode'] == 'OWNED_STATEMENT_PARENT_METADATA'
            assert any(item['source_id'] == 'text-7' and item['quote'] == source['text']
                       for block in prepared['evidence_payload']['statement_parent_context']
                       for item in block['items'])
            assert 'Đơn vị tính: VNĐ' in prepared['user_prompt']

        opened = client.post('/v1/source-highlight', headers=HEADERS, json={'document_id': doc,
            'draft_id': response['review']['draft_id'], 'source_id': sid})
        assert opened.status_code == 200
        highlight = opened.json()
        assert highlight['source_id'] == sid and highlight['pdf_page'] == page
        assert highlight['boxes'] and highlight['status'] == 'LOCATED'
        image = client.get(f'/v1/documents/{doc}/pages/{page}/image', headers=HEADERS)
        assert image.status_code == 200 and image.content.startswith(b'\x89PNG\r\n\x1a\n')
