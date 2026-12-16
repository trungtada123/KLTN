"""C5 real source/preparer/parser/routes with explicit offline transport doubles.

The C3 archive supplies only its locked, admitted ACB Top5 and retrieval trace.
Every response below is constructed afresh; no saved financial answer is used.
"""
from copy import deepcopy
import json
import math
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from finagent_input_citation_v2 import VERSION as CONSTRAINT_VERSION
from finagent_pilot.retrieval import canonical_hash
from finagent_pilot.reviews import ReviewStore
from finagent_pilot_context.api import create_app as create_context_app
from finagent_pilot_source_catalog_v5.api import VERSION, create_app as create_c5_app
from finagent_pilot_source_catalog_v5.engine import SourceCatalogEngineV5
from finagent_pilot_sourceaware.request_scope import ANSWER_SCOPE
from test_pilot_responsive_api import Runtime
from test_source_catalog_integration_v4 import (
    ROOT, ByteEstimate, InvalidIdTransport, SourceTop5, source_request,
)


DOC = 'acb_dev2'
TOKEN = 'synthetic-only-source-catalog-v5-test-token'
HEADERS = {'Authorization': 'Bearer ' + TOKEN}
CHILD = 'table_cell-246'
PARENT = 'table-4'


def make_engine(request, tmp_path, provider):
    retriever = SourceTop5(request)
    engine = SourceCatalogEngineV5(ROOT, DOC, retrieval=retriever, provider=provider,
        encoding=ByteEstimate(), test_double=True, output_directory=tmp_path / 'requests')
    canonical = {chunk['chunk_id']: chunk['content'] for chunk in engine.document.chunks}
    assert all(hit['content'] == canonical[hit['chunk_id']] for hit in request['top5'])
    return engine, retriever


def saved_request(result):
    return json.loads(Path(result['request_artifact']).read_text(encoding='utf8'))


def assert_exact_input_constraint(saved, call, result):
    prepared, body = saved['prepared'], saved['request_body']
    schema = body['generationConfig']['responseFormat']['text']['schema']
    ids = schema['properties']['claims']['items']['properties']['source_ids']['items']['enum']
    index_ids = [entry['source_id'] for entry in prepared['evidence_payload']['citation_index']]
    assert ids == index_ids
    assert len(ids) == len(set(ids)) == len(prepared['source_catalog'])
    assert set(ids) == set(prepared['source_catalog'])
    assert CHILD in ids and PARENT in ids
    assert body['contents'][0]['parts'][0]['text'] == prepared['user_prompt']
    assert prepared['plain_user_prompt'] == prepared['user_prompt']
    assert canonical_hash(prepared['evidence_payload']) == prepared['context_sha256']
    assert canonical_hash(prepared['source_catalog']) == prepared['source_catalog_sha256']
    assert call[0] == body
    assert canonical_hash(body) == saved['request_body_sha256'] == result['request_body_sha256']
    serialized = json.dumps(body, ensure_ascii=False, sort_keys=True,
                            separators=(',', ':'), allow_nan=False)
    # C5 charges the whole final request, including its finite response schema.
    estimate = math.ceil(1.5 * len(ByteEstimate().encode(serialized)))
    assert call[2] == saved['input_token_estimate'] == result['input_token_estimate'] == estimate
    prompt_only = sum(len(ByteEstimate().encode(part['text']))
        for group in [body['systemInstruction'], *body['contents']] for part in group['parts'])
    assert estimate > math.ceil(1.5 * prompt_only)
    record = prepared['citation_id_constraint']
    assert record['version'] == CONSTRAINT_VERSION
    assert record['allowed_source_id_count'] == record['citation_index_count'] == len(ids)
    assert record['source_catalog_count'] == len(ids)
    assert record['allowed_source_ids_sha256'] == canonical_hash(ids)
    assert record['response_schema_sha256'] == canonical_hash(schema)
    assert record['response_repair_used'] is False
    assert record['aliases_used'] is False and record['source_text_changed'] is False


@pytest.mark.parametrize('bound_document,extra_field', [
    (DOC, False), (None, False), ('hpg_dev3', False), (DOC, True),
])
def test_finite_schema_and_real_parser_preserve_invalid_draft_and_document_scope(
        source_request, tmp_path, bound_document, extra_field):
    original, request = source_request
    provider = InvalidIdTransport(extra_field)
    engine, retriever = make_engine(request, tmp_path, provider)
    confirmed = ['Giữ nguyên yêu cầu nguồn và ngày đã hỏi.']
    token = ANSWER_SCOPE.set(None if bound_document is None else {
        'document_id': bound_document, 'original_question': original,
        'clarifications': confirmed})
    try:
        result = engine.answer(request['question'])
    finally:
        ANSWER_SCOPE.reset(token)
    assert len(provider.calls) == len(retriever.calls) == 1
    assert result['test_double'] is True
    assert result['status'] == 'CITATION_INVALID_DRAFT'
    assert result['claims'] == [{'text': 'Fabricated model operand 999999999999.',
        'source_ids': ['synthetic_not_in_admitted_input']}]
    assert '999999999999' in result['raw_model_output']
    assert result['answer_text'] == result['claims'][0]['text']
    assert result['citations'] == [] and result['citation_validation']['valid'] is False
    codes = {error['code'] for error in result['citation_validation']['errors']}
    assert ('MISSING_OR_EXTRA_RESPONSE_FIELDS' if extra_field else 'SOURCE_ID_NOT_IN_INPUT') in codes
    assert 'canonical_primary_render' not in result and 'canonical_primary_selection' not in result
    if bound_document == DOC:
        assert result['statement_answer_selection']['action'] == 'PRESERVE'
        assert result['statement_answer_selection']['reason'] == 'KEEP_CONTRACT_OR_OPERATIONAL_OUTCOME'
    saved = saved_request(result)
    assert_exact_input_constraint(saved, provider.calls[0], result)
    bound = saved['prepared']['evidence_payload'].get('user_request')
    if bound_document == DOC:
        assert bound == {'original_question': original, 'confirmed_clarifications': confirmed,
            'resolved_search_query': request['question'],
            'origin': 'SERVER_BOUND_SAME_DOCUMENT_USER_TEXT',
            'model_proposal_is_user_confirmation': False}
        assert confirmed[0] in provider.calls[0][0]['contents'][0]['parts'][0]['text']
    else:
        assert bound is None
    trace = result['retrieval_trace']
    assert trace['top5_ids'] == request['retrieval_trace']['top5_ids']
    for key in ('dense_top20', 'bm25_top20', 'pool', 'ranking'):
        assert trace.get(key) == request['retrieval_trace'].get(key)
    if bound_document == DOC and not extra_field:
        # Reusing an engine must not keep a previous document-bound request.
        assert ANSWER_SCOPE.get() is None
        for scope in (None, {'document_id': 'hpg_dev3',
                'original_question': 'FOREIGN_DOCUMENT_MEMORY_MUST_NOT_ENTER_ACB',
                'clarifications': ['FOREIGN_CONFIRMED_TEXT']}):
            token = ANSWER_SCOPE.set(scope)
            try:
                next_result = engine.answer(request['question'])
            finally:
                ANSWER_SCOPE.reset(token)
            next_saved = saved_request(next_result)
            assert 'user_request' not in next_saved['prepared']['evidence_payload']
            assert confirmed[0] not in next_saved['prepared']['user_prompt']
            assert 'FOREIGN_DOCUMENT_MEMORY' not in next_saved['prepared']['user_prompt']
            assert next_result['status'] == 'CITATION_INVALID_DRAFT'
            assert_exact_input_constraint(next_saved, provider.calls[-1], next_result)


@pytest.mark.parametrize('extra', [
    ' và EBITDA là bao nhiêu?', ' trong đó riêng USD là bao nhiêu?',
    ' quy đổi sang USD.', ' đổi sang tỷ đồng.', ' lấy căn bậc hai của số đó.',
])
def test_unrecognized_metric_currency_and_calculation_remain_in_actual_input(
        source_request, tmp_path, extra):
    original, request = source_request
    provider = InvalidIdTransport()
    engine, _ = make_engine(request, tmp_path, provider)
    token = ANSWER_SCOPE.set({'document_id': DOC,
        'original_question': original + extra, 'clarifications': [extra]})
    try:
        result = engine.answer(request['question'])
    finally:
        ANSWER_SCOPE.reset(token)
    assert result['status'] == 'CITATION_INVALID_DRAFT'
    assert result['statement_answer_selection']['reason'] == 'KEEP_CONTRACT_OR_OPERATIONAL_OUTCOME'
    assert result['claims'][0]['source_ids'] == ['synthetic_not_in_admitted_input']
    assert 'canonical_primary_render' not in result
    saved = saved_request(result)
    user = saved['prepared']['evidence_payload']['user_request']
    assert user['original_question'] == original + extra
    assert user['confirmed_clarifications'] == [extra]
    assert original + extra in provider.calls[0][0]['contents'][0]['parts'][0]['text']
    assert_exact_input_constraint(saved, provider.calls[0], result)


class CanonicalInputTransport:
    """A fresh source-only draft derived from the actual request's citation index."""
    def __init__(self):
        self.calls = []
        self.replies = []

    def generate(self, body, request_id, estimate):
        self.calls.append((deepcopy(body), request_id, estimate))
        prompt = body['contents'][0]['parts'][0]['text']
        payload = json.loads(prompt[prompt.index('{'):])
        entries = {entry['source_id']: entry for entry in payload['citation_index']}
        assert entries[CHILD]['table_id'] == PARENT
        # The value comes from this newly prepared source input, not a saved answer.
        reply = {'status': 'ANSWER', 'claims': [{
            'text': 'Tổng tài sản tại 30/06/2025 là ' + entries[CHILD]['text'] + ' Triệu VND.',
            'source_ids': [CHILD, PARENT]}]}
        self.replies.append(deepcopy(reply))
        return {'api_ok': True, 'status': 'RESPONSE_COMPLETE',
            'request_sha256': canonical_hash(body), 'raw_text': json.dumps(reply, ensure_ascii=False),
            'actual_model_version': 'offline-source-input-test-double'}


def credentials():
    return {TOKEN: {'principal_id': 'c5_integration', 'tenant_id': 'c5_integration',
        'document_ids': [DOC], 'roles': ['analyst', 'reviewer']}}


def test_actual_bound_answer_and_canonical_parent_child_pdf_highlights(source_request, tmp_path):
    original, request = source_request
    provider = CanonicalInputTransport()
    engine, retriever = make_engine(request, tmp_path, provider)
    calls = []

    def interpreter(question, service, history):
        calls.append((question, service, deepcopy(history)))
        assert question == original and service is engine
        if not history:
            return {'action': 'CLARIFY', 'prompt': 'Giữ nguyên nguồn và ngày đã hỏi?',
                'options': [{'label': 'Giữ nguyên nguồn và ngày đã hỏi.',
                    'value': 'Giữ nguyên nguồn và ngày đã hỏi.'}], 'facts': {}}
        return {'action': 'SEARCH', 'resolved_question': request['question'], 'facts': {}}

    app = create_context_app({DOC: engine}, credentials(), interpreter=interpreter,
        review_store=ReviewStore(tmp_path / 'reviews', allowed_root=ROOT, max_snapshot_bytes=4_194_304),
        audit_path=tmp_path / 'audit.jsonl', clarification_journal_path=tmp_path / 'clarifications')
    app.state.runtime = Runtime()
    with TestClient(app) as client:
        interpreted = client.post('/v1/query/interpret', headers=HEADERS,
            json={'document_id': DOC, 'question': original})
        assert interpreted.status_code == 200
        value = interpreted.json()
        assert value['action'] == 'CLARIFY' and len(provider.calls) == len(retriever.calls) == 0
        resolved = client.post('/v1/query/resolve', headers=HEADERS, json={
            'document_id': DOC, 'session_id': value['session_id'],
            'expected_revision': value['revision'], 'selected_option_id': value['options'][0]['id']})
        assert resolved.status_code == 200
        value = resolved.json()
        assert value['action'] == 'SEARCH' and len(provider.calls) == len(retriever.calls) == 0
        answered = client.post('/v1/query/answer', headers=HEADERS, json={
            'document_id': DOC, 'session_id': value['session_id'], 'expected_revision': value['revision']})
        assert answered.status_code == 200
        response = answered.json()
        result = response['result']
        assert len(calls) == 2 and calls[0][2] == [] and calls[1][2]
        assert len(provider.calls) == len(retriever.calls) == 1
        assert result['test_double'] is True and result['status'] == 'ANSWER_DRAFT'
        assert result['citation_validation']['valid'] and not result['automatic_release_authorized']
        assert result['claims'] == provider.replies[0]['claims']
        assert {citation['source_id'] for citation in result['citations']} == {CHILD, PARENT}
        assert all(engine.validate_citation(citation) for citation in result['citations'])
        assert result['source_catalog'][CHILD]['table_id'] == PARENT
        saved = saved_request(result)
        assert_exact_input_constraint(saved, provider.calls[0], result)
        bound = saved['prepared']['evidence_payload']['user_request']
        assert bound['original_question'] == original
        assert bound['confirmed_clarifications'] == ['Giữ nguyên nguồn và ngày đã hỏi.']
        assert response['query_context']['original_question'] == original
        assert ANSWER_SCOPE.get() is None
        highlights = {}
        for sid in (CHILD, PARENT):
            opened = client.post('/v1/source-highlight', headers=HEADERS, json={
                'document_id': DOC, 'draft_id': response['review']['draft_id'], 'source_id': sid})
            assert opened.status_code == 200
            highlight = highlights[sid] = opened.json()
            assert highlight['status'] == 'LOCATED' and highlight['source_id'] == sid
            assert highlight['source_document_id'] == engine.source_document_id
            assert highlight['pdf_page'] == result['source_catalog'][sid]['pdf_page'] == 7
            assert highlight['boxes'] and highlight['selected_is_answer_citation']
            assert highlight['document_sha256'] == engine.document_pdf_sha256
            assert any(region['source_id'] == PARENT for region in highlight['context_regions'])
        context = next(region for region in highlights[CHILD]['context_regions']
                       if region['source_id'] == PARENT)
        assert context['relationship'] == 'EXPLICIT_TABLE_PARENT'
        assert CHILD in context['child_source_ids'] and context['outside_input'] is False
        image = client.get(f'/v1/documents/{DOC}/pages/7/image', headers=HEADERS)
        assert image.status_code == 200 and image.content.startswith(b'\x89PNG\r\n\x1a\n')


def test_c5_api_status_wiring_with_fake_provider_never_generates(source_request, tmp_path):
    _, request = source_request
    provider = InvalidIdTransport()
    engine, retriever = make_engine(request, tmp_path, provider)
    app = create_c5_app({DOC: engine}, credentials(), interpreter=SimpleNamespace(provider=provider),
        audit_path=tmp_path / 'audit.jsonl', clarification_journal_path=tmp_path / 'clarifications')
    app.state.runtime = Runtime()
    with TestClient(app) as client:
        values = [client.get(path).json() for path in (
            '/v1/query/status', '/v1/clarification/status', '/v1/ai-interpretation/status')]
    assert values[0] == values[1] == values[2]
    status = values[0]
    assert status['version'] == VERSION == 'pilot-a-source-catalog-v5'
    assert status['scoped_statement_label_catalog'] is True
    assert status['finite_input_citation_schema'] is True
    assert status['source_grounded_query_semantics'] is True
    assert status['canonical_primary_render'] is False
    assert status['production_verified'] is status['semantic_answer_verified'] is False
    assert provider.calls == retriever.calls == []
