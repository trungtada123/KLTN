"""Targeted final-pilot seams; synthetic providers, no API or lifecycle writes."""
from copy import deepcopy
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

from fastapi.testclient import TestClient
import pytest

from finagent_pilot_final.api import create_app, VERSION
from finagent_pilot_final.engine import FinalPilotEngine
from finagent_pilot_sourceaware.request_scope import ANSWER_SCOPE
from finagent_pilot.retrieval import canonical_hash
from finagent_pilot.reviews import ReviewStore
from finagent_query_pilot_final import AIQuestionInterpreterPilotFinal
from test_pilot_a_api import FakeEngine, creds, headers
from test_pilot_responsive_api import Runtime
from test_primary_scope_v2 import ByteEncoding, FrozenSourceTop5
from test_source_scope_engine_v2 import SyntheticProvider

RISK_INPUT = ROOT / ('runs/source_catalog_v5_20261104_a/live_attempt_001/'
    'statement_candidate/inference/acb_dev2/db7967fa4967400383c3d29bb47dbfc9/prepared_request.json')


@pytest.mark.parametrize('invalid', [False, True])
def test_actual_final_engine_keeps_c5_request_and_chains_scope_then_completion(tmp_path, invalid):
    source = json.loads(RISK_INPUT.read_text(encoding='utf8'))
    prepared = source['prepared']
    raw = {'status': 'ANSWER', 'claims': [{'text': 'Hai giá trị được dẫn nguồn.',
        'source_ids': ['table_cell-2902', 'table_cell-2903',
                       'NOT_AN_INPUT_ID' if invalid else 'table_cell-2904']}]}
    provider = SyntheticProvider(raw)
    engine = FinalPilotEngine(ROOT, 'acb_dev2', provider=provider,
        retrieval=FrozenSourceTop5(source), encoding=ByteEncoding(), test_double=True,
        output_directory=tmp_path / 'engine')
    original = prepared['evidence_payload']['user_request']['original_question']
    token = ANSWER_SCOPE.set({'document_id': 'acb_dev2', 'original_question': original,
                             'clarifications': []})
    try:
        result = engine.answer(source['question'], request_id='final_seam_source_only')
    finally:
        ANSWER_SCOPE.reset(token)
    assert len(provider.calls) == 1
    assert canonical_hash(provider.calls[0][0]) == source['request_body_sha256']
    assert result['context_sha256'] == prepared['context_sha256']
    assert result['source_catalog'] == prepared['source_catalog']
    assert result['top5'] == source['top5']
    assert json.loads(result['raw_model_output']) == raw
    assert 'statement_answer_selection' in result  # Actual parent parser ran first.
    assert 'task_completion' in result
    if invalid:
        assert result['status'] == 'CITATION_INVALID_DRAFT'
        assert result['statement_answer_selection']['reason'] == 'KEEP_CONTRACT_OR_OPERATIONAL_OUTCOME'
        assert result['task_completion']['reason'] == 'KEEP_CONTRACT_OR_OPERATIONAL_OUTCOME'
        assert result['claims'] == raw['claims']
    else:
        assert result['status'] == 'ANSWER_DRAFT'
        assert result['task_completion']['action'] == 'APPEND_PROVEN_DIFFERENCE'
        assert result['task_completion']['result_decimal'] == '1589582'
        assert result['claims'][:-1] == raw['claims']
    assert result['human_review_required'] is True
    assert result['automatic_release_authorized'] is False
    assert result['semantic_answer_verified'] is False
    assert ANSWER_SCOPE.get() is None


class CapturingEngine(FakeEngine):
    def __init__(self):
        super().__init__()
        self.scopes = []

    def answer(self, *args, **kwargs):
        self.scopes.append(deepcopy(ANSWER_SCOPE.get()))
        return super().answer(*args, **kwargs)


class SuppliedFinalInterpreter(AIQuestionInterpreterPilotFinal):
    """Exercise dependency injection with the final class, without a provider."""
    def __init__(self):
        self.calls = []

    def __call__(self, question, engine, history):
        self.calls.append((question, engine, deepcopy(history)))
        return {'action': 'SEARCH', 'resolved_question': 'Resolved by the supplied final interpreter',
                'facts': {}, 'ai_interpretation': {'status': 'VALIDATED_INTERPRETATION'}}


def app_for(tmp_path, *, interpreter):
    engine = CapturingEngine()
    app = create_app({'a': engine, 'b': FakeEngine('source_b')}, creds(), interpreter=interpreter,
        audit_path=tmp_path / 'audit.jsonl',
        clarification_journal_path=tmp_path / 'journal',
        review_store=ReviewStore(tmp_path / 'reviews', allowed_root=tmp_path))
    app.state.runtime = Runtime()
    return app, engine


def bind(session):
    return {'document_id': 'a', 'session_id': session['session_id'],
            'expected_revision': session['revision']}


def test_final_api_keeps_supplied_final_interpreter_same_engine_and_review_gate(tmp_path):
    interpreter = SuppliedFinalInterpreter()
    app, engine = app_for(tmp_path, interpreter=interpreter)
    status_paths = ['/v1/query/status', '/v1/clarification/status', '/v1/ai-interpretation/status']
    for path in status_paths:
        assert len([r for r in app.routes if getattr(r, 'path', None) == path]) == 1
    assert '/v1/answer' not in {getattr(r, 'path', None) for r in app.routes}
    with TestClient(app) as client:
        for path in status_paths:
            status = client.get(path).json()
            assert status['version'] == VERSION
            assert status['experimental_internal_pilot'] is True
            assert status['human_review_required'] is True
            assert status['automatic_release_authorized'] is False
            assert status['production_verified'] is False
        for index in range(2):
            original = f'  Original user task {index}.  '
            response = client.post('/v1/query/interpret', headers=headers(),
                json={'document_id': 'a', 'question': original})
            assert response.status_code == 200, response.text
            session = response.json()
            assert session['action'] == 'SEARCH'
            assert session['original_question'] == original
            assert session['resolved_question'] == 'Resolved by the supplied final interpreter'
            result = client.post('/v1/query/answer', headers=headers(), json=bind(session))
            assert result.status_code == 200, result.text
            data = result.json()
            assert data['requires_human_review'] is True
            assert data['production_verified'] is False
            assert data['quality_decision'] == 'NO_GO'
            assert data['review']['human_review_status'] == 'PENDING_HUMAN_REVIEW'
            assert data['query_context']['original_question'] == original
            assert engine.scopes[-1]['original_question'] == original
            assert engine.scopes[-1]['document_id'] == 'a'
            assert client.post('/v1/query/answer', headers=headers(), json=bind(session)).status_code == 409
        assert client.post('/v1/answer', headers=headers(),
            json={'document_id': 'a', 'question': 'bypass'}).status_code in {404, 405}
        assert client.get('/assets/pilot_a_v10/app.js').status_code == 200
    assert len(interpreter.calls) == 2
    assert all(call[1] is engine for call in interpreter.calls)
    assert engine.calls == ['Resolved by the supplied final interpreter'] * 2
    assert ANSWER_SCOPE.get() is None


def test_final_api_requires_lifecycle_to_supply_interpreter_explicitly(tmp_path):
    app, engine = app_for(tmp_path, interpreter=None)
    with TestClient(app) as client:
        response = client.post('/v1/query/interpret', headers=headers(),
            json={'document_id': 'a', 'question': 'A clear task'})
        assert response.status_code == 503
        assert response.json()['detail'] == 'QUESTION_INTERPRETER_UNAVAILABLE'
    assert engine.calls == []
