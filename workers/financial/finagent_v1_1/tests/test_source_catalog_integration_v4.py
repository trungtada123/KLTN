"""Real C4 engine seams with canonical source inputs and synthetic transport.

The archived fixture supplies only an already admitted source Top5 and its
retrieval trace. No archived model answer is used as an inference input.
"""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from finagent_pilot.retrieval import canonical_hash, file_hash, resolve_path
from finagent_pilot_sourceaware.request_scope import ANSWER_SCOPE
from finagent_pilot_source_catalog.engine import SourceCatalogEngine


ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / 'runs/query_semantics_source_20261103_c/live_attempt_001'
OUTCOMES_SHA = '4116033c6fe6754aec2ca8abdb9b5d702679a262e318356fe92a10d274087776'


@pytest.fixture(scope='module')
def source_request():
    lock = json.loads((ARCHIVE / 'predictions_lock.json').read_text(encoding='utf8'))
    outcomes = ARCHIVE / 'paired_outcomes.jsonl'
    assert file_hash(outcomes) == lock['outcomes_sha256'] == OUTCOMES_SHA
    row = next(row for row in map(json.loads, outcomes.read_text(encoding='utf8').splitlines())
               if row['case_id'] == 'smoke_A09')['arms']['statement_candidate']
    result = row['answer']['payload']['result']
    path = resolve_path(result['request_artifact'], ROOT)
    assert path.is_relative_to(ARCHIVE / 'statement_candidate/inference')
    request = json.loads(path.read_text(encoding='utf8'))
    assert canonical_hash(request['request_body']) == result['request_body_sha256']
    return row['question'], request


class SourceTop5:
    def __init__(self, request):
        self.request = request
        self.calls = []

    def retrieve(self, question, request_id):
        self.calls.append((question, request_id))
        return {'retrieval_row': {'question': question, 'qa_id': request_id,
                                 'results': deepcopy(self.request['top5'])},
                'retrieval_trace': deepcopy(self.request['retrieval_trace'])}


class ByteEstimate:
    def encode(self, text):
        return text.encode('utf8')


class InvalidIdTransport:
    """Always create a new synthetic contract failure; never use saved claims."""
    def __init__(self, extra_field=False):
        self.calls = []
        self.extra_field = extra_field

    def generate(self, body, request_id, estimate):
        self.calls.append((deepcopy(body), request_id, estimate))
        reply = {'status': 'ANSWER', 'claims': [
            {'text': 'Fabricated model operand 999999999999.',
             'source_ids': ['synthetic_not_in_admitted_input']}]}
        if self.extra_field:
            reply['unexpected_field'] = True
        return {'api_ok': True, 'status': 'RESPONSE_COMPLETE',
                'request_sha256': canonical_hash(body), 'raw_text': json.dumps(reply),
                'actual_model_version': 'offline-synthetic-no-provider'}


@pytest.mark.parametrize('bound_document,extra_field', [
    ('acb_dev2', False), (None, False), ('hpg_dev3', False), ('acb_dev2', True),
])
def test_engine_preserves_invalid_model_id_and_same_document_user_request(
        source_request, tmp_path, bound_document, extra_field):
    original, request = source_request
    retriever, provider = SourceTop5(request), InvalidIdTransport(extra_field)
    engine = SourceCatalogEngine(ROOT, 'acb_dev2', retrieval=retriever, provider=provider,
                                encoding=ByteEstimate(), test_double=True,
                                output_directory=tmp_path / 'requests')
    canonical = {chunk['chunk_id']: chunk['content'] for chunk in engine.document.chunks}
    assert all(hit['content'] == canonical[hit['chunk_id']] for hit in request['top5'])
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
    assert 'canonical_primary_render' not in result
    assert 'canonical_primary_selection' not in result
    assert '999999999999' in result['raw_model_output']
    saved = json.loads(Path(result['request_artifact']).read_text(encoding='utf8'))
    bound = saved['prepared']['evidence_payload'].get('user_request')
    if bound_document == 'acb_dev2':
        assert bound['original_question'] == original
        assert bound['confirmed_clarifications'] == confirmed
        assert bound['resolved_search_query'] == request['question']
        assert bound['model_proposal_is_user_confirmation'] is False
        assert original in provider.calls[0][0]['contents'][0]['parts'][0]['text']
    else:
        assert bound is None
    assert canonical_hash(saved['request_body']) == result['request_body_sha256']
    trace = result['retrieval_trace']
    if bound_document == 'acb_dev2':
        assert trace['baseline_top5_ids'] == [hit['chunk_id'] for hit in request['top5']]
    else:
        assert trace == request['retrieval_trace']
    assert len(trace['top5_ids']) == 5
    for key in ('dense_top20', 'bm25_top20', 'pool', 'ranking'):
        assert trace.get(key) == request['retrieval_trace'].get(key)


@pytest.mark.parametrize('extra', [
    ' trong đó riêng USD là bao nhiêu?', ' quy đổi sang USD.', ' đổi sang tỷ đồng.',
    ' lấy căn bậc hai của số đó.', ' và EBITDA là bao nhiêu?',
])
def test_unknown_extra_constraints_never_authorize_scalar_fallback(source_request, tmp_path, extra):
    original, request = source_request
    retriever, provider = SourceTop5(request), InvalidIdTransport()
    engine = SourceCatalogEngine(ROOT, 'acb_dev2', retrieval=retriever, provider=provider,
                                encoding=ByteEstimate(), test_double=True,
                                output_directory=tmp_path / 'requests')
    token = ANSWER_SCOPE.set({'document_id': 'acb_dev2',
                             'original_question': original + extra, 'clarifications': []})
    try:
        result = engine.answer(request['question'])
    finally:
        ANSWER_SCOPE.reset(token)
    assert result['status'] == 'CITATION_INVALID_DRAFT'
    assert 'canonical_primary_render' not in result
    saved = json.loads(Path(result['request_artifact']).read_text(encoding='utf8'))
    assert saved['prepared']['evidence_payload']['user_request']['original_question'] == original + extra
