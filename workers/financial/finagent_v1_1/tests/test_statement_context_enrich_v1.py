"""Canonical regression inputs and adversarial source-context contrasts."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from finagent_pilot.retrieval import SourceDocument, canonical_hash
from finagent_statement_context import enrich
from source_id_contract_v1 import validate_prepared_input


ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/statement_integrated_20261103_a/live_attempt_001/statement_candidate/inference'
REGRESSIONS = [
    ('hpg_dev3', '031a9f2656d1465390edee8c3f9283cc', '602bec72fd5822959c23c9f746c6d8f6e08939d26192db5a4018129410537e87',
     'table_cell-228', 'period', '2025-06-30'),
    ('hpg_dev3', 'a2c665693873486c9c25d13ebb67b7f6', '50b95fe1d48cf17336ae44581a77c4691860186f41204e34dff3273fea4f8059',
     'table_cell-330', 'period', '2025-06-30'),
    ('sawaco_dev', '2d94d15c17cc4a5b82d28114a6d0d0e6', 'c1c80e3f5015d27cfcb776d4df9884428f85f3cff77c138a522aeee912222467',
     'table_cell-318', 'unit', 'vnd'),
]


@pytest.fixture(scope='module')
def fixtures():
    docs = {}
    results = {}
    for doc, request, request_sha, sid, dimension, value in REGRESSIONS:
        payload = json.loads((RUN / doc / request / 'prepared_request.json').read_text(encoding='utf8'))
        assert canonical_hash(payload['request_body']) == payload['request_body_sha256'] == request_sha
        if doc not in docs:
            docs[doc] = SourceDocument(ROOT, doc)
        results[sid] = docs[doc], payload['prepared'], dimension, value
    return results


@pytest.mark.parametrize('sid', ['table_cell-228', 'table_cell-330', 'table_cell-318'])
def test_regression_resolves_canonical_metadata_without_changing_top5(fixtures, sid):
    doc, before, dimension, expected = fixtures[sid]
    old_hash = canonical_hash(before)
    after = enrich(doc, before)
    state = after['source_context_states'][sid][dimension]
    assert state['status'] == 'VERIFIED'
    assert (state['value']['period_end'] if dimension == 'period' else state['value']) == expected
    assert after['evidence_payload']['evidence_top5'] == before['evidence_payload']['evidence_top5']
    assert canonical_hash(before) == old_hash
    assert after is not before and after['source_catalog'] is not before['source_catalog']
    assert after['statement_context_enrichment']['new_numeric_body_evidence_added'] is False
    index_ids = {entry['source_id'] for entry in after['evidence_payload']['citation_index']}
    for proof in state['witnesses']:
        identity = proof['source_unit_id']
        assert identity in index_ids
        assert proof['exact_quote'] == doc.index['registry'][identity]['text'] == after['source_catalog'][identity]['text']
        assert proof['page'] == after['source_catalog'][identity]['page']
    assert 'statement_parent_context' in after['evidence_payload']
    assert after['context_sha256'] == canonical_hash(after['evidence_payload'])
    assert after['source_catalog_sha256'] == canonical_hash(after['source_catalog'])
    assert after['plain_user_prompt'] == after['user_prompt'] and 'statement_parent_context' in after['user_prompt']
    validate_prepared_input(after)
    assert enrich(doc, after) == after


def test_previous_relative_period_is_not_invented_from_current_title(fixtures):
    doc, prepared, _, _ = fixtures['table_cell-228']
    after = enrich(doc, prepared)
    assert after['source_context_states']['table_cell-229']['period']['status'] == 'UNRESOLVED'
    assert after['source_context_states']['table_cell-228']['period']['value']['period_end'] == '2025-06-30'


def test_existing_contradiction_is_never_overwritten_by_context(fixtures):
    doc, prepared, _, _ = fixtures['table_cell-228']
    changed = deepcopy(prepared)
    conflict = {'status': 'CONTRADICTED', 'value': None, 'reason': 'EXPLICIT_NEGATIVE_CONTROL',
                'witnesses': [{'source_unit_id': 'table_cell-24', 'page': 7, 'exact_quote': 'Số cuối kỳ'}]}
    changed['source_context_states']['table_cell-228']['period'] = deepcopy(conflict)
    after = enrich(doc, changed)
    assert after['source_context_states']['table_cell-228']['period'] == conflict


@pytest.mark.parametrize('mode', ['distant', 'note_title'])
def test_distant_or_nonstatement_title_cannot_supply_current_period(fixtures, mode):
    doc, prepared, _, _ = fixtures['table_cell-228']
    altered = SimpleNamespace(index=deepcopy(doc.index), manifest=deepcopy(doc.manifest))
    changed = deepcopy(prepared)
    title = altered.index['registry']['text-35']
    if mode == 'distant':
        # Keep the canonical representations internally consistent, but insert
        # an unowned gap. A same-page heading alone is not parent ownership.
        title['grounding']['range']['end'] -= 50
        changed['source_catalog']['text-35']['grounding'] = deepcopy(title['grounding'])
    else:
        title['text'] = title['text'].replace('BẢNG CÂN ĐỐI KẾ TOÁN', 'THUYẾT MINH BÁO CÁO TÀI CHÍNH')
        changed['source_catalog']['text-35']['text'] = title['text']
        for entry in changed['evidence_payload']['citation_index']:
            if entry['source_id'] == 'text-35':
                entry['text'] = title['text']
    changed['source_catalog_sha256'] = canonical_hash(changed['source_catalog'])
    changed['context_sha256'] = canonical_hash(changed['evidence_payload'])
    after = enrich(altered, changed)
    assert after['source_context_states']['table_cell-228']['period']['status'] == 'UNRESOLVED'


def test_continuation_adds_only_unit_title_and_header_metadata(fixtures):
    doc, prepared, _, _ = fixtures['table_cell-318']
    after = enrich(doc, prepared)
    added = set(after['source_catalog']) - set(prepared['source_catalog'])
    assert {'text-6', 'text-7'}.issubset(added)
    assert after['new_table_or_page_evidence_added'] is True
    for identity in added:
        item = after['source_catalog'][identity]
        assert item['locator_precision'] != 'TABLE'
        if item['source_type'] == 'table_cell':
            assert item['table_id'] == 'table-1' and item['row'] == 0
    assert not any(after['source_catalog'][identity]['locator_precision'] == 'CHUNK_PAGE' for identity in added)


def test_unrelated_statement_context_is_not_reused_across_documents(fixtures):
    hpg, _, _, _ = fixtures['table_cell-228']
    _, sawaco, _, _ = fixtures['table_cell-318']
    with pytest.raises(ValueError, match='document identity'):
        enrich(hpg, sawaco)
