"""Same C5 generation body; new answer seam alone fixes source admission."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from finagent_pilot.retrieval import canonical_hash
from finagent_pilot_source_catalog_v5.engine import SourceCatalogEngineV5
from finagent_pilot_scope_v2.engine import SourceScopeEngineV2
from finagent_pilot_sourceaware.request_scope import ANSWER_SCOPE
from test_primary_scope_v2 import acb_input, ByteEncoding, FrozenSourceTop5, raw_cell


ROOT = Path(__file__).resolve().parents[1]


class SyntheticProvider:
    def __init__(self, raw):
        self.raw, self.calls = raw, []

    def generate(self, body, identity, estimate):
        self.calls.append((deepcopy(body), estimate))
        return {'api_ok': True, 'status': 'RESPONSE_COMPLETE',
                'request_sha256': canonical_hash(body), 'raw_text': json.dumps(self.raw, ensure_ascii=False),
                'actual_model_version': 'offline-source-only-synthetic-proposal'}


@pytest.mark.parametrize('case,cell,label', [
    ('SRC_D_ACB_02', 'table_cell-146', 'table_cell-144'),
    ('SRC_D_ACB_03', 'table_cell-151', 'table_cell-149'),
    ('invalid_raw', None, None),
])
def test_exact_generation_request_is_preserved_and_only_scoped_parse_changes(
        acb_input, tmp_path, case, cell, label):
    prepared, cases, _, archive = acb_input
    request = json.loads(archive.read_text(encoding='utf8'))
    original = cases['SRC_D_ACB_02' if case == 'invalid_raw' else case]['question']
    raw = ({'status': 'ANSWER', 'claims': [{'text': '999 invalid', 'source_ids': ['not_in_input']}]}
           if case == 'invalid_raw' else raw_cell(prepared, cell, label))
    calls, results = [], []
    for engine_type in (SourceCatalogEngineV5, SourceScopeEngineV2):
        provider = SyntheticProvider(raw)
        engine = engine_type(ROOT, 'acb_dev2', provider=provider,
            retrieval=FrozenSourceTop5(request), encoding=ByteEncoding(), test_double=True,
            output_directory=tmp_path / engine_type.__name__)
        token = ANSWER_SCOPE.set({'document_id': 'acb_dev2', 'original_question': original,
                                 'clarifications': []})
        try:
            result = engine.answer(request['question'], request_id='same_source_request')
        finally:
            ANSWER_SCOPE.reset(token)
        assert len(provider.calls) == 1 and result['test_double']
        calls.append(provider.calls[0])
        results.append(result)
    assert calls[0] == calls[1]  # Includes complete schema and token estimate.
    assert results[0]['context_sha256'] == results[1]['context_sha256']
    assert results[0]['source_catalog'] == results[1]['source_catalog']
    assert results[0]['top5'] == results[1]['top5']
    if case == 'SRC_D_ACB_02':
        assert results[0]['status'] == 'ABSTAIN'
        assert results[1]['status'] == 'ANSWER_DRAFT'
        assert results[1]['claims'] == raw['claims']
        assert results[1]['statement_answer_selection']['reason'] == 'EXISTING_SINGLE_PRIMARY_HAS_CANONICAL_CELL'
    elif case == 'invalid_raw':
        assert all(result['status'] == 'CITATION_INVALID_DRAFT' for result in results)
        assert all('not_in_input' in result['raw_model_output'] for result in results)
        assert all(result['statement_answer_selection']['reason'] == 'KEEP_CONTRACT_OR_OPERATIONAL_OUTCOME'
                   for result in results)
    else:
        assert all(result['status'] == 'ANSWER_DRAFT' for result in results)
        assert all(result['claims'] == raw['claims'] for result in results)
    assert all(result['automatic_release_authorized'] is False for result in results)
