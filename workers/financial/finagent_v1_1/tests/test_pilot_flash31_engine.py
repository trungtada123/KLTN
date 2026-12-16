"""Real source/body seams, synthetic provider; no live BGE/API or quality score."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from finagent_pilot_flash31_runtime.engine import Flash31ScopeEngine
from finagent_pilot_flash31_runtime.model import MODEL_ID
from finagent_pilot.retrieval import canonical_hash
from finagent_pilot_sourceaware.request_scope import ANSWER_SCOPE
from test_primary_scope_v2 import ByteEncoding, FrozenSourceTop5
from test_source_scope_engine_v2 import SyntheticProvider
import probe_pilot_real_payloads_20261105 as archived

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('case_id,doc', [
    ('SRC_E_SAW_03', 'sawaco_dev'), ('A02_FX_SUBTOTAL', 'acb_dev2'),
    ('SRC_E_HPG_03', 'hpg_dev3')])
def test_unchanged_real_document_body_and_honest_model_backend_receipts(tmp_path, case_id, doc):
    meta, body, prepared = next(row for row in archived.prepare() if row[0]['case_id'] == case_id)
    request = archived.read(ROOT / meta['archive_request'])
    proposal = {'status': 'ABSTAIN', 'claims': []}
    # Deliberately cite the wrong role in the same real FX table. The engine
    # must repair only the source selection, leaving the raw proposal inspectable.
    if case_id == 'A02_FX_SUBTOTAL':
        proposal = {'status': 'ANSWER', 'claims': [{'text': '1.190.986',
            'source_ids': ['table_cell-3576', 'table_cell-869']}]}
    provider = SyntheticProvider(proposal)
    engine = Flash31ScopeEngine(ROOT, doc, provider=provider,
        retrieval=FrozenSourceTop5(request), encoding=ByteEncoding(), test_double=True,
        output_directory=tmp_path / 'engine')
    user = prepared['evidence_payload']['user_request']
    token = ANSWER_SCOPE.set({'document_id': doc, 'original_question': user['original_question'],
        'clarifications': deepcopy(user['confirmed_clarifications'])})
    try:
        result = engine.answer(request['question'], request_id='flash31_engine_seam')
    finally:
        ANSWER_SCOPE.reset(token)
    assert len(provider.calls) == 1
    assert canonical_hash(provider.calls[0][0]) == canonical_hash(body)
    assert result['top5'] == request['top5']
    assert result['model'] == result['requested_model'] == MODEL_ID
    assert result['actual_model_version'] == 'offline-source-only-synthetic-proposal'
    assert json.loads(result['raw_model_output']) == proposal
    assert result['test_double'] is True
    assert result['human_review_required'] is True
    assert result['automatic_release_authorized'] is False
    assert result['semantic_answer_verified'] is False
    saved = archived.read(Path(result['request_artifact']))
    assert saved['model'] == MODEL_ID
    assert saved['prepared'] == {**prepared, 'qa_id': saved['prepared']['qa_id']}
    if case_id == 'A02_FX_SUBTOTAL':
        cited = {c['source_id'] for c in result['citations']}
        assert 'table_cell-3583' in cited
        assert not {'table_cell-3576', 'table_cell-869'} & cited
        assert '1.190.986' in result['answer_text']
        assert result['statement_answer_selection']['action'] == 'REPLACE_PRIMARY'
    assert ANSWER_SCOPE.get() is None
