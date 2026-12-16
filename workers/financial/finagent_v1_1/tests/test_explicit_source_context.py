"""Source-only contrasts for explicitly required currency-risk evidence."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from finagent_explicit_source_context import enrich, locate, scope_context_hits
from finagent_pilot.retrieval import SourceDocument, canonical_hash, file_hash, resolve_path


ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / 'runs/pilot_final_20261104_a/live_attempt_001'


@pytest.fixture(scope='module')
def source_input():
    outcomes = ARCHIVE / 'outcomes.jsonl'
    lock = json.loads((ARCHIVE / 'predictions_lock.json').read_text(encoding='utf8'))
    assert file_hash(outcomes) == lock['outcomes_sha256']
    case = next(row for row in map(json.loads, outcomes.read_text(encoding='utf8').splitlines())
                if row['case_id'] == 'A02_FX_SUBTOTAL')
    path = resolve_path(case['answer']['payload']['result']['request_artifact'], ROOT)
    assert path.is_relative_to(ARCHIVE / 'inference')
    request = json.loads(path.read_text(encoding='utf8'))
    assert canonical_hash(request['request_body']) == request['request_body_sha256']
    return SourceDocument(ROOT, 'acb_dev2'), request['prepared']


def with_user_request(prepared, **changes):
    result = deepcopy(prepared)
    payload = result['evidence_payload']
    payload['user_request'].update(changes)
    result['context_sha256'] = canonical_hash(payload)
    return result


def test_actual_named_table_requires_unique_canonical_row_date_unit_and_scope(source_input):
    document, prepared = source_input
    snapshot = deepcopy(prepared)
    assert 'table-99' not in prepared['source_catalog']
    result = locate(document, prepared)
    assert result['reason'] == 'UNIQUE_CANONICAL_REQUIRED_SOURCE'
    assert result['candidate_count'] == 1
    selected = result['selection']
    assert selected['table_id'] == 'table-99'
    assert selected['proofs']['scope'] == 'rieng'
    assert selected['source_fact_from_question'] is False
    assert [cell['source_id'] for cell in selected['period_cell_witnesses']] == ['table_cell-3583']

    enriched = enrich(document, prepared)
    assert prepared == snapshot
    assert enriched['evidence_payload']['evidence_top5'] == prepared['evidence_payload']['evidence_top5']
    proof = enriched['evidence_payload']['explicit_required_source_context']
    assert proof['raw_top5_changed'] is False
    assert proof['new_numeric_body_evidence_added'] is True
    assert len(proof['tables']) == 1
    table = proof['tables'][0]
    catalog = enriched['source_catalog']
    assert table['table_text'] == document.index['registry']['table-99']['text']
    for sid in ('table_cell-3583', table['source_requirement_proof']['heading_source_id'],
                table['source_requirement_proof']['scope_source_id']):
        record = document.index['registry'][sid]
        assert (catalog[sid]['text'], catalog[sid]['grounding']) == (record['text'], record['grounding'])
    state = enriched['source_context_states']['table_cell-3583']
    assert state['period']['value']['period_end'] == '2025-06-30'
    assert state['unit']['status'] == 'VERIFIED'
    assert [hit['evidence_id'] for hit in scope_context_hits(enriched)] == ['table-99']
    assert enrich(document, enriched) == enriched


@pytest.mark.parametrize('replace,expected_reason', [
    (('30/06/2025', '30/06/2028'), 'MISSING_OR_AMBIGUOUS_REQUIRED_SOURCE'),
    (('riêng', 'hợp nhất'), 'MISSING_OR_AMBIGUOUS_REQUIRED_SOURCE'),
    (('bảng phân tích rủi ro tiền tệ', 'bảng cân đối kế toán'),
     'NO_SUPPORTED_EXPLICIT_CURRENCY_RISK_REQUIREMENT'),
    (('bảng phân tích rủi ro tiền tệ', 'bảng phân tích rủi ro lãi suất'),
     'NO_SUPPORTED_EXPLICIT_CURRENCY_RISK_REQUIREMENT'),
])
def test_other_source_scope_or_period_never_admits_currency_subtotal(source_input, replace, expected_reason):
    document, prepared = source_input
    original = prepared['evidence_payload']['user_request']['original_question']
    altered = original.replace(*replace)
    assert altered != original
    changed = with_user_request(prepared, original_question=altered)
    result = locate(document, changed)
    assert result['reason'] == expected_reason
    assert result['selection'] is None
    assert enrich(document, changed) == changed


def test_model_proposal_is_not_user_authority(source_input):
    document, prepared = source_input
    changed = with_user_request(prepared, model_proposal_is_user_confirmation=True)
    assert locate(document, changed)['selection'] is None
    assert enrich(document, changed) == changed


def test_competing_structurally_valid_table_has_no_unique_admission(source_input):
    document, prepared = source_input
    index = deepcopy(document.index)
    tid, duplicate = 'table-99', 'table-fixture-duplicate'
    table = deepcopy(index['tables'][tid])
    table['table_id'] = duplicate
    table_source = deepcopy(index['registry'][tid])
    table_source['source_unit_id'] = duplicate
    if table_source.get('table'):
        table_source['table']['table_id'] = duplicate
    index['registry'][duplicate] = table_source
    index['tables'][duplicate] = table
    index['contexts'][duplicate] = deepcopy(index['contexts'][tid])
    for cell in table['cells']:
        old = cell.get('id', cell.get('cell_id'))
        sid = 'duplicate-' + old
        for key in ('id', 'cell_id'):
            if key in cell:
                cell[key] = sid
        record = deepcopy(index['registry'][old])
        record.update(source_unit_id=sid, cell_id=sid)
        record['table']['table_id'] = duplicate
        index['registry'][sid] = record
        index['cells'][sid] = (duplicate, cell)
    duplicate_doc = SimpleNamespace(index=index, manifest=document.manifest)
    result = locate(duplicate_doc, prepared)
    assert result['candidate_count'] == 2
    assert result['selection'] is None
    assert enrich(duplicate_doc, prepared) == prepared
