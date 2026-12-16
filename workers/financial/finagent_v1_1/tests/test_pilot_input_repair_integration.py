"""Actual source-input/API seams with synthetic proposals; no provider or BGE.

Locked requests supply only canonical admitted source inputs and retrieval
trace. Saved model answers are never reused as inference responses.
"""
from copy import deepcopy
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

from fastapi.testclient import TestClient
import pytest

from finagent_pilot_input_repair.api import create_app, VERSION
from finagent_pilot_input_repair.engine import SourceInputRepairEngine
from finagent_pilot_sourceaware.request_scope import ANSWER_SCOPE
from finagent_pilot.retrieval import canonical_hash, file_hash, resolve_path
from finagent_pilot.reviews import ReviewStore
from finagent_query_requirements import AIQuestionInterpreterRequirements
from test_pilot_a_api import FakeEngine, creds, headers
from test_pilot_responsive_api import Runtime
from test_primary_scope_v2 import ByteEncoding, FrozenSourceTop5
from test_source_scope_engine_v2 import SyntheticProvider
from test_pilot_final_integration import CapturingEngine, bind

ARCHIVE = ROOT / 'runs/pilot_final_20261104_a/live_attempt_001'
OUTCOMES_SHA = 'c664add8b6367bd8f015f7c819d066e6123cce92587ff78a0b421f43ca898237'


@pytest.fixture(scope='module')
def archived_inputs():
    lock = json.loads((ARCHIVE / 'predictions_lock.json').read_text(encoding='utf8'))
    path = ARCHIVE / 'outcomes.jsonl'
    assert file_hash(path) == lock['outcomes_sha256'] == OUTCOMES_SHA
    wanted = {'SRC_E_SAW_03', 'SRC_E_ACB_01', 'CTX_B_HPG_03', 'A02_FX_SUBTOTAL'}
    inputs = {}
    for row in map(json.loads, path.read_text(encoding='utf8').splitlines()):
        if row['case_id'] not in wanted:
            continue
        # Read only request/source artifacts, not an archived answer as a proposal.
        source_path = resolve_path(row['answer']['payload']['result']['request_artifact'], ROOT)
        assert source_path.is_relative_to(ARCHIVE / 'inference')
        request = json.loads(source_path.read_text(encoding='utf8'))
        assert canonical_hash(request['request_body']) == request['request_body_sha256']
        inputs[row['case_id']] = request
    assert set(inputs) == wanted
    return inputs


def execute(request, doc, raw, path, *, original_question=None):
    provider = SyntheticProvider(raw)
    engine = SourceInputRepairEngine(ROOT, doc, provider=provider,
        retrieval=FrozenSourceTop5(request), encoding=ByteEncoding(), test_double=True,
        output_directory=path)
    bound = request['prepared']['evidence_payload']['user_request']
    token = ANSWER_SCOPE.set({'document_id': doc, 'original_question': original_question or bound['original_question'],
        'clarifications': list(bound['confirmed_clarifications'])})
    try:
        result = engine.answer(request['question'], request_id='source_input_repair_seam')
    finally:
        ANSWER_SCOPE.reset(token)
    saved = json.loads(Path(result['request_artifact']).read_text(encoding='utf8'))
    return engine, provider, result, saved


def cashflow_proposal(*, invalid=False, fabricated_math=False):
    return {'status': 'ANSWER', 'claims': [{
        'text': 'Lưu chuyển tiền thuần trong kỳ lũy kế chín tháng năm 2025 là 40.099.767.635 VNĐ; '
                'cùng kỳ năm 2024 là (27.097.973.854) VNĐ. '
                'Năm 2025 trừ năm 2024 = ' + ('999' if fabricated_math else '67.197.741.489') + ' VNĐ.',
        'source_ids': ['table_cell-903', 'table_cell-904', 'table_cell-934',
            'INVALID_NOT_IN_ADMITTED_INPUT' if invalid else 'table_cell-935',
            'table_cell-911', 'table_cell-913', 'table_cell-914', 'text-37']}]}


@pytest.mark.parametrize('invalid', [False, True])
def test_real_split_table_adds_owned_values_and_finite_schema_without_changing_top5(
        archived_inputs, tmp_path, invalid):
    original = archived_inputs['SRC_E_SAW_03']
    assert 'table_cell-934' not in original['prepared']['source_catalog']
    assert 'table_cell-935' not in original['prepared']['source_catalog']
    assert any(hit['chunk_id'] == 'c1_table-8' for hit in original['top5'])
    raw = cashflow_proposal(invalid=invalid)
    engine, provider, result, saved = execute(original, 'sawaco_dev', raw, tmp_path / 'engine')
    prepared, body = saved['prepared'], saved['request_body']
    prompt_payload = json.loads(prepared['user_prompt'].split('RAG EVIDENCE TOP-5 VÀ CITATION INDEX:\n', 1)[1])
    prompt_sources = {source['source_id']: source for source in prompt_payload['citation_index']}
    assert len(provider.calls) == 1
    assert result['top5'] == original['top5']
    assert saved['top5'] == original['top5']
    for key in ('top5_ids', 'dense_top20', 'bm25_top20', 'pool', 'ranking'):
        assert result['retrieval_trace'].get(key) == original['retrieval_trace'].get(key)
    assert prepared['evidence_payload']['evidence_top5'] == original['prepared']['evidence_payload']['evidence_top5']
    assert prepared['evidence_payload']['user_request'] == original['prepared']['evidence_payload']['user_request']
    assert prepared['table_input_recovery']['top5_content_and_order_changed'] is False
    assert prepared['table_input_recovery']['new_numeric_body_evidence_added'] is True
    groups = prepared['evidence_payload']['table_fragment_recovery']['groups']
    group = next(group for group in groups if group['table_source_ids'] == ['table-8', 'table-9'])
    prompt_tables = {table['source_id']: table['text'] for table in group['table_text']}
    assert group['synthetic_merged_table_created'] is False
    assert group['accounting_currency_policy']['source_id'] == 'text-37'
    assert group['accounting_currency_policy']['table_scale_or_column_unit_asserted'] is False
    assert any(link['label_table_row'] == 11 and link['value_table_row'] == 8
        and link['value_source_ids'] == ['table_cell-934', 'table_cell-935'] for link in group['aligned_rows'])
    for sid in ('table-8', 'table-9', 'table_cell-934', 'table_cell-935',
                'table_cell-911', 'table_cell-913', 'table_cell-914', 'text-37'):
        source = prepared['source_catalog'][sid]
        canonical = engine.document.index['registry'][sid]
        assert source['text'] == canonical['text']
        assert source['grounding'] == canonical['grounding']
        assert source['source_document_id'] == canonical['source_document_id']
        assert source['page'] == canonical['page']
        assert sid in {entry['source_id'] for entry in prepared['evidence_payload']['citation_index']}
        # Existing whole-table citation entries may point to raw evidence text
        # instead of duplicating it. Recovery also exposes exact table_text.
        assert prompt_sources[sid].get('text', prompt_tables.get(sid)) == source['text']
    assert prepared['source_catalog']['table_cell-934']['table_id'] == 'table-9'
    assert prepared['source_catalog']['table_cell-934']['row'] == 8
    assert prepared['source_catalog']['table_cell-903']['table_id'] == 'table-8'
    assert prepared['source_catalog']['table_cell-903']['row'] == 11
    assert body['contents'][0]['parts'][0]['text'] == prepared['user_prompt']
    enum = body['generationConfig']['responseFormat']['text']['schema']['properties']['claims']['items']['properties']['source_ids']['items']['enum']
    assert set(enum) == set(prepared['source_catalog'])
    assert len(enum) == len(set(enum))
    assert {'table_cell-934', 'table_cell-935', 'text-37'} <= set(enum)
    assert 'INVALID_NOT_IN_ADMITTED_INPUT' not in enum
    serialized = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    estimate = math.ceil(1.5 * len(ByteEncoding().encode(serialized)))
    assert provider.calls[0][1] == saved['input_token_estimate'] == estimate
    assert canonical_hash(provider.calls[0][0]) == saved['request_body_sha256']
    assert canonical_hash(prepared['source_catalog']) == prepared['source_catalog_sha256']
    assert canonical_hash(prepared['evidence_payload']) == prepared['context_sha256']
    assert json.loads(result['raw_model_output']) == raw
    if invalid:
        assert result['status'] == 'CITATION_INVALID_DRAFT'
        assert result['citation_validation']['valid'] is False
        assert result['claims'] == raw['claims']
        # The parser may still expose valid references for inspection. It keeps
        # the malformed claim and invalid status; it never repairs/drops its ID.
        assert 'INVALID_NOT_IN_ADMITTED_INPUT' not in {cite['source_id'] for cite in result['citations']}
        assert any(error['code'] == 'SOURCE_ID_NOT_IN_INPUT'
                   for error in result['citation_validation']['errors'])
    else:
        # Existing backend difference policy covers two explicit instant dates;
        # this duration calculation remains visibly pending human verification.
        assert result['status'] == 'NEEDS_REVIEW'
        assert result['citation_validation']['valid'] is True
        assert result['answer_text'] == raw['claims'][0]['text']
        assert result['claims'] == raw['claims']
        assert {c['source_id'] for c in result['citations']} == set(raw['claims'][0]['source_ids'])
        assert result['task_completion']['action'] == 'NEEDS_REVIEW'
        assert result['task_completion']['reason'] == 'UNSUPPORTED_OR_AMBIGUOUS_OPERATION'
    assert result['human_review_required'] is True
    assert result['semantic_answer_verified'] is False
    assert result['automatic_release_authorized'] is False
    assert ANSWER_SCOPE.get() is None


def test_recovery_does_not_upgrade_fabricated_arithmetic_to_verified(
        archived_inputs, tmp_path):
    raw = cashflow_proposal(fabricated_math=True)
    _, provider, result, _ = execute(archived_inputs['SRC_E_SAW_03'], 'sawaco_dev', raw, tmp_path / 'engine')
    assert len(provider.calls) == 1
    assert result['status'] == 'NEEDS_REVIEW'
    assert result['semantic_answer_verified'] is False
    assert result['automatic_release_authorized'] is False
    assert result['raw_model_output'] == json.dumps(raw, ensure_ascii=False)
    assert '= 999 VNĐ' in result['answer_text']
    assert not result.get('backend_generated_claims')


@pytest.mark.parametrize('case,doc,raw', [
    ('SRC_E_ACB_01', 'acb_dev2', {'status': 'ANSWER', 'claims': [{
        'text': 'Hai giá trị nguồn được giữ nguyên.',
        'source_ids': ['table_cell-2902', 'table_cell-2903', 'table_cell-2904']}]}),
    ('CTX_B_HPG_03', 'hpg_dev3', {'status': 'ANSWER', 'claims': [{
        'text': 'Chi phí trả trước dài hạn tại 30/6/2025 là 26.751.722.928 VND.',
        'source_ids': ['table_cell-246']}]}),
])
def test_unrelated_complete_table_keeps_exact_generation_body(
        archived_inputs, tmp_path, case, doc, raw):
    original = archived_inputs[case]
    _, provider, result, saved = execute(original, doc, raw, tmp_path / 'engine')
    assert len(provider.calls) == 1
    assert canonical_hash(provider.calls[0][0]) == original['request_body_sha256']
    # A new request has a fresh backend QA identity, outside the model body.
    assert {key: value for key, value in saved['prepared'].items() if key != 'qa_id'} == {
        key: value for key, value in original['prepared'].items() if key != 'qa_id'}
    assert result['top5'] == original['top5']
    assert result['source_catalog'] == original['prepared']['source_catalog']
    assert 'table_input_recovery' not in saved['prepared']
    assert result['semantic_answer_verified'] is False


class SuppliedRequirementsInterpreter(AIQuestionInterpreterRequirements):
    def __init__(self):
        self.calls = []

    def __call__(self, question, engine, history):
        self.calls.append((question, engine, deepcopy(history)))
        return {'action': 'SEARCH', 'resolved_question': 'Giữ bảng rủi ro tiền tệ trong query.',
            'facts': {}, 'ai_interpretation': {'status': 'VALIDATED_INTERPRETATION'}}


def app_for(tmp_path, interpreter):
    engine = CapturingEngine()
    app = create_app({'a': engine, 'b': FakeEngine('source_b')}, creds(), interpreter=interpreter,
        audit_path=tmp_path / 'audit.jsonl', clarification_journal_path=tmp_path / 'journal',
        review_store=ReviewStore(tmp_path / 'reviews', allowed_root=tmp_path))
    app.state.runtime = Runtime()
    return app, engine


def test_actual_app_keeps_new_interpreter_bound_original_and_pending_review(tmp_path):
    interpreter = SuppliedRequirementsInterpreter()
    app, engine = app_for(tmp_path, interpreter)
    paths = ('/v1/query/status', '/v1/clarification/status', '/v1/ai-interpretation/status')
    assert all(len([route for route in app.routes if getattr(route, 'path', None) == path]) == 1 for path in paths)
    with TestClient(app) as client:
        for path in paths:
            status = client.get(path).json()
            assert status['version'] == VERSION
            assert status['source_owned_table_fragment_recovery'] is True
            assert status['explicit_user_requirement_retention'] is True
            assert status['human_review_required'] is True
            assert status['automatic_release_authorized'] is False
            assert status['production_verified'] is False
        original = '  Chỉ dùng bảng rủi ro tiền tệ để trả lời yêu cầu gốc.  '
        session_response = client.post('/v1/query/interpret', headers=headers(),
            json={'document_id': 'a', 'question': original})
        assert session_response.status_code == 200
        session = session_response.json()
        assert session['action'] == 'SEARCH'
        assert session['original_question'] == original
        assert session['resolved_question'] == 'Giữ bảng rủi ro tiền tệ trong query.'
        response = client.post('/v1/query/answer', headers=headers(), json=bind(session))
        assert response.status_code == 200, response.text
        body = response.json()
        assert body['query_context']['original_question'] == original
        assert engine.scopes[-1]['original_question'] == original
        assert body['review']['human_review_status'] == 'PENDING_HUMAN_REVIEW'
        assert body['quality_decision'] == 'NO_GO'
        assert body['automatic_release_authorized'] is False
        assert client.post('/v1/query/answer', headers=headers(), json=bind(session)).status_code == 409
        assert client.get('/assets/pilot_a_v10/app.js').status_code == 200
        assert client.get('/assets/pilot_a_v10/style.css').status_code == 200
    assert len(interpreter.calls) == 1 and interpreter.calls[0][1] is engine
    assert engine.calls == ['Giữ bảng rủi ro tiền tệ trong query.']
    assert ANSWER_SCOPE.get() is None


def test_app_does_not_silently_replace_missing_requirements_interpreter(tmp_path):
    app, engine = app_for(tmp_path, None)
    with TestClient(app) as client:
        response = client.post('/v1/query/interpret', headers=headers(),
            json={'document_id': 'a', 'question': 'A clear new task'})
        assert response.status_code == 503
        assert response.json()['detail'] == 'QUESTION_INTERPRETER_UNAVAILABLE'
    assert engine.calls == []


def fx_proposal():
    return {'status': 'ANSWER', 'claims': [{
        'text': 'Trong bảng phân tích rủi ro tiền tệ riêng của ACB tại 30/06/2025, '
                'tổng tiền gửi tại Ngân hàng Nhà nước bằng ngoại tệ là 1.190.986 Triệu VND.',
        'source_ids': ['table_cell-3583']}]}


def test_actual_fx_context_is_declared_outside_top5_and_survives_source_scope(
        archived_inputs, tmp_path):
    original = archived_inputs['A02_FX_SUBTOTAL']
    assert 'table_cell-3583' not in original['prepared']['source_catalog']
    assert [hit['chunk_id'] for hit in original['top5']] == [
        'c1_table-96', 'c1_table-29', 'c1_table-83', 'c1_table-34', 'c1_table-46']
    raw = fx_proposal()
    engine, provider, result, saved = execute(original, 'acb_dev2', raw, tmp_path / 'engine')
    prepared, body = saved['prepared'], saved['request_body']
    assert len(provider.calls) == 1
    assert result['top5'] == saved['top5'] == original['top5']
    assert prepared['evidence_payload']['evidence_top5'] == original['prepared']['evidence_payload']['evidence_top5']
    assert prepared['evidence_payload']['user_request'] == original['prepared']['evidence_payload']['user_request']
    assert prepared['new_table_or_page_evidence_added'] is True
    assert prepared['context_sha256'] != original['prepared']['context_sha256']
    assert prepared['source_catalog_sha256'] != original['prepared']['source_catalog_sha256']
    canonical = engine.document.index['registry']['table_cell-3583']
    admitted = prepared['source_catalog']['table_cell-3583']
    assert admitted['text'] == canonical['text'] == '1.190.986'
    assert admitted['table_id'] == 'table-99'
    assert admitted['page'] == canonical['page']
    assert admitted['grounding'] == canonical['grounding']
    assert admitted['source_document_id'] == canonical['source_document_id']
    assert 'table-99' in prepared['source_catalog']
    assert any(entry['source_id'] == 'table_cell-3583' for entry in prepared['evidence_payload']['citation_index'])
    # This is explicitly additional source context, never relabeled as a raw hit.
    assert 'c1_table-99' not in {hit['chunk_id'] for hit in result['top5']}
    assert '1.190.986' in prepared['user_prompt']
    assert body['contents'][0]['parts'][0]['text'] == prepared['user_prompt']
    enum = body['generationConfig']['responseFormat']['text']['schema']['properties']['claims']['items']['properties']['source_ids']['items']['enum']
    assert 'table_cell-3583' in enum and set(enum) == set(prepared['source_catalog'])
    assert canonical_hash(body) == saved['request_body_sha256'] == canonical_hash(provider.calls[0][0])
    assert result['status'] == 'ANSWER_DRAFT'
    assert result['citation_validation']['valid'] is True
    assert json.loads(result['raw_model_output']) == raw
    assert len(result['claims']) == 1 and 'table_cell-3583' in result['claims'][0]['source_ids']
    assert '1.190.986' in result['answer_text'] and '5.439.484' not in result['answer_text']
    assert result['statement_answer_selection']['action'] == 'REPLACE_PRIMARY'
    assert result['statement_answer_selection']['reason'] == 'FX_TOTAL'
    assert result['semantic_answer_verified'] is False
    assert result['human_review_required'] is True


@pytest.mark.parametrize('other_question', [
    'Trong bảng phân tích rủi ro tiền tệ riêng của ACB tại 30/06/2028, '
        'tổng tiền gửi tại Ngân hàng Nhà nước bằng ngoại tệ là bao nhiêu Triệu VND?',
    'Trên bảng cân đối kế toán riêng ACB tại 30/06/2025, '
        'tổng Tiền gửi tại Ngân hàng Nhà nước là bao nhiêu Triệu VND?',
])
def test_fx_value_cannot_be_approved_for_a_different_explicit_period_or_source_role(
        archived_inputs, tmp_path, other_question):
    original = archived_inputs['A02_FX_SUBTOTAL']
    _, provider, result, saved = execute(original, 'acb_dev2', fx_proposal(),
        tmp_path / 'engine', original_question=other_question)
    assert len(provider.calls) == 1
    assert saved['prepared']['evidence_payload']['user_request']['original_question'] == other_question
    assert result['status'] in {'CITATION_INVALID_DRAFT', 'ABSTAIN', 'NEEDS_SOURCE', 'NEEDS_REVIEW'}
    assert result['status'] != 'ANSWER_DRAFT'
    assert result['semantic_answer_verified'] is False
    assert result['automatic_release_authorized'] is False


def test_actual_api_opens_canonical_fx_context_cell_from_saved_draft(
        archived_inputs, tmp_path):
    original = archived_inputs['A02_FX_SUBTOTAL']
    provider = SyntheticProvider(fx_proposal())
    engine = SourceInputRepairEngine(ROOT, 'acb_dev2', provider=provider,
        retrieval=FrozenSourceTop5(original), encoding=ByteEncoding(), test_double=True,
        output_directory=tmp_path / 'engine')

    class BoundSourceInterpreter:
        def __call__(self, question, selected, history):
            assert selected is engine
            return {'action': 'SEARCH', 'resolved_question': original['question'],
                'facts': {}, 'ai_interpretation': {'status': 'VALIDATED_INTERPRETATION'}}

    token = 'synthetic-only-input-repair-fx-author-token'
    auth = {'Authorization': 'Bearer ' + token}
    credentials = {token: {'principal_id': 'synthetic_source_author', 'tenant_id': 'local',
        'document_ids': ['acb_dev2'], 'roles': ['analyst']}}
    app = create_app({'acb_dev2': engine}, credentials, interpreter=BoundSourceInterpreter(),
        audit_path=tmp_path / 'audit.jsonl', clarification_journal_path=tmp_path / 'journal',
        review_store=ReviewStore(tmp_path / 'reviews', allowed_root=tmp_path, max_snapshot_bytes=4_194_304))
    app.state.runtime = Runtime()
    question = original['prepared']['evidence_payload']['user_request']['original_question']
    with TestClient(app) as client:
        response = client.post('/v1/query/interpret', headers=auth,
            json={'document_id': 'acb_dev2', 'question': question})
        assert response.status_code == 200, response.text
        session = response.json()
        response = client.post('/v1/query/answer', headers=auth, json={
            'document_id': 'acb_dev2', 'session_id': session['session_id'],
            'expected_revision': session['revision']})
        assert response.status_code == 200, response.text
        answer = response.json()
        assert answer['result']['status'] == 'ANSWER_DRAFT'
        assert answer['review']['human_review_status'] == 'PENDING_HUMAN_REVIEW'
        response = client.post('/v1/source-highlight', headers=auth, json={
            'document_id': 'acb_dev2', 'draft_id': answer['review']['draft_id'], 'source_id': 'table_cell-3583'})
        assert response.status_code == 200, response.text
        location = response.json()
        canonical = engine.document.index['registry']['table_cell-3583']
        assert location['source_id'] == 'table_cell-3583'
        assert location['pdf_page'] == canonical['page']
        assert location['source_document_id'] == canonical['source_document_id']
        assert location['status'] == 'LOCATED' and location['boxes']
        image = client.get(f'/v1/documents/acb_dev2/pages/{canonical["page"]}/image', headers=auth)
        assert image.status_code == 200 and image.content.startswith(b'\x89PNG\r\n\x1a\n')
    assert len(provider.calls) == 1
