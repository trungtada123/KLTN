"""Model/runtime isolation using synthetic transports; no Gemini or embeddings."""
from copy import deepcopy
import json
from pathlib import Path
import sys

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

from finagent_pilot_flash31_runtime import model
from finagent_pilot_flash31_runtime.api import create_app, VERSION
from finagent_pilot import provider as frozen_provider
from finagent_query_requirements import core as requirements
from finagent_query_pilot_final import core as frozen_interpreter
from test_pilot_a_api import FakeEngine, creds, headers
from test_pilot_responsive_api import Runtime
from test_query_confirm_core import context, search


def policy():
    return {'model': model.MODEL_ID, 'min_interval_seconds': 6.5,
        'requests_per_60_seconds': 10, 'input_tokens_per_60_seconds': 180000,
        'max_attempts': 2, 'request_timeout_seconds': 120, 'max_calls': 100,
        'max_wall_seconds': 5400}


def test_provider_has_independent_pin_and_same_generation_guard(tmp_path, monkeypatch):
    import citation_transport_v1
    class Transport:
        def __init__(self, secret, output, config, **kw):
            self.config = deepcopy(config)
        def snapshot(self):
            return {'calls_total': 0}
    monkeypatch.setattr(citation_transport_v1, 'PersistentGeminiTransport', Transport)
    original = frozen_provider.MODEL
    provider = model.CandidateAProvider('synthetic-secret', tmp_path, policy())
    try:
        assert provider.transport.config['model'] == model.MODEL_ID
        assert provider.status()['requested_model'] == model.MODEL_ID
        assert provider.status()['key_rotation'] is False
        assert frozen_provider.MODEL == original == 'gemini-3.5-flash-lite'
        with pytest.raises(ValueError, match='generation parameters'):
            provider.generate({'generationConfig': {'temperature': 1, 'maxOutputTokens': 2048}}, 'x', 1)
        with pytest.raises(ValueError, match='policy changed'):
            model.CandidateAProvider('synthetic', tmp_path, policy() | {'model': original})
    finally:
        provider.close()


def test_interpreter_uses_same_request_guard_and_requirements_with_true_model():
    question, source = search()['query'], context()
    class Provider:
        policy = {'model': model.MODEL_ID}
        def generate(self, body, record_id, estimate):
            self.body = body
            return {'api_ok': True, 'status': 'RESPONSE_COMPLETE',
                'text': json.dumps(search()), 'actual_model_version': model.MODEL_ID}
    provider = Provider()
    result = model.AIQuestionInterpreterRequirements(provider)(question, source, record_id='test_intent')
    assert provider.body == requirements.make_request(question, source)
    assert result['ai_interpretation']['model'] == model.MODEL_ID
    assert result['ai_interpretation']['actual_model_version'] == model.MODEL_ID
    assert result['ai_interpretation']['guard_applied'] is True
    assert result['query_requirements']['user_requirement_is_source_fact'] is False
    assert frozen_interpreter.MODEL == 'gemini-3.5-flash-lite'
    assert model.AIQuestionInterpreterConfirm is model.AIQuestionInterpreterRequirements


def test_interpreter_rejects_old_model_provider():
    class Provider:
        policy = {'model': 'gemini-3.5-flash-lite'}
        def generate(self, *args):
            pytest.fail('provider must not execute')
    with pytest.raises(requirements.ProposalValidationError, match='MODEL_PIN_DRIFT'):
        model.AIQuestionInterpreterRequirements(Provider())


def test_real_transport_receipt_targets_flash31_without_changing_request(tmp_path):
    class Response:
        status_code, headers = 200, {}
        def json(self):
            return {'modelVersion': model.MODEL_ID, 'candidates': [{
                'finishReason': 'STOP', 'content': {'parts': [{'text': '{"status":"ABSTAIN","claims":[]}'}]}}]}
    class Session:
        trust_env = True
        def post(self, url, **kwargs):
            self.url, self.kwargs = url, deepcopy(kwargs)
            return Response()
        def close(self):
            pass
    session = Session()
    provider = model.CandidateAProvider('synthetic-only-token', tmp_path, policy(), session=session)
    body = {'generationConfig': {'temperature': 0, 'maxOutputTokens': 2048},
        'contents': [{'parts': [{'text': 'synthetic input'}]}]}
    result = provider.generate(body, 'offline_transport', 100)
    assert session.url.endswith('/gemini-3.1-flash-lite:generateContent')
    assert session.kwargs['json'] == body
    assert session.kwargs['allow_redirects'] is False
    assert provider.status()['requested_model'] == result['actual_model_version'] == model.MODEL_ID
    with pytest.raises(ValueError, match='already submitted'):
        provider.generate(body, 'offline_transport', 100)


def test_api_session_status_and_private_journal_use_actual_model(tmp_path):
    def interpreter(question, engine, history):
        return {'action': 'SEARCH', 'resolved_question': question, 'facts': {},
            'ai_interpretation': {'model': model.MODEL_ID, 'status': 'INTERPRETED'}}
    interpreter.interpreter_model = model.MODEL_ID
    app = create_app({'a': FakeEngine(), 'b': FakeEngine('source_b')}, creds(), audit_path=tmp_path / 'audit.jsonl',
        interpreter=interpreter, clarification_journal_path=tmp_path / 'journal')
    app.state.runtime = Runtime()
    with TestClient(app) as client:
        for route in ('/v1/query/status', '/v1/clarification/status', '/v1/ai-interpretation/status'):
            status = client.get(route).json()
            assert status['version'] == VERSION
            assert status['model'] == status['interpreter_model'] == model.MODEL_ID
            assert status['production_verified'] is False
        response = client.post('/v1/query/interpret', headers=headers(),
            json={'document_id': 'a', 'question': 'Clear question'})
        assert response.status_code == 200, response.text
        value = response.json()
        assert value['interpreter_model'] == model.MODEL_ID
        assert value['ai_interpretation']['model'] == model.MODEL_ID
        assert client.post('/v1/answer', headers=headers(), json={
            'document_id': 'a', 'question': 'bypass'}).status_code in (404, 405)
    events = [json.loads(p.read_text(encoding='utf8')) for p in (tmp_path / 'journal').glob('*.json')]
    assert events and all(event['ai_interpretation']['model'] == model.MODEL_ID
        for event in events if event.get('ai_interpretation'))


def test_api_refuses_mismatched_interpreter():
    def interpreter(*args):
        pass
    interpreter.interpreter_model = 'gemini-3.5-flash-lite'
    with pytest.raises(ValueError, match='model-pinned'):
        create_app({'a': FakeEngine()}, creds(), interpreter=interpreter)
