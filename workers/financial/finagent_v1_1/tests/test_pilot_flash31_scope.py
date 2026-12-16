"""Archived 3.1 proposal and source/intent contrasts; no API or retrieval calls."""
from copy import deepcopy
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

from citation_transport_v1 import canonical_hash
from probe_pilot_real_payloads_20261105 import prepare
from source_id_contract_v1 import parse_id_answer
from finagent_pilot_input_repair.scope import refine_answer as previous_refine
from finagent_pilot_flash31_scope import refine_answer, _basis_qualifies_metric


@pytest.fixture(scope='module')
def actual():
    meta, _body, prepared = next(row for row in prepare() if row[0]['case_id'] == 'A02_FX_SUBTOTAL')
    saved = json.loads((ROOT / 'runs/pilot_flash31_real_preflight_20261105_a/A02_FX_SUBTOTAL_result.json')
                       .read_text(encoding='utf8'))
    assert saved['request_body_sha256'] == meta['request_body_sha256']
    assert saved['actual_model_version'] == 'gemini-3.1-flash-lite'
    assert saved['http_status'] == 200
    return prepared, {'status': 'ANSWER', 'claims': saved['claims']}


def apply(prepared, raw, *, refine=refine_answer):
    parsed = parse_id_answer(raw, prepared)
    user = prepared['evidence_payload']['user_request']
    return refine(prepared, parsed, user['original_question'],
        confirmed=user['confirmed_clarifications'], parse=parse_id_answer)


def changed_request(prepared, question):
    revised = deepcopy(prepared)
    revised['evidence_payload']['user_request']['original_question'] = question
    revised['context_sha256'] = canonical_hash(revised['evidence_payload'])
    return revised


def test_actual_wrong_equal_value_ids_become_canonical_fx_total(actual):
    prepared, raw = actual
    snapshot = canonical_hash(prepared)
    old, old_decision = apply(prepared, raw, refine=previous_refine)
    assert old_decision['reason'] == 'MULTIPLE_REQUESTED_METRICS_OUTSIDE_SCALAR_POLICY'
    assert set(old['claims'][0]['source_ids']) == {'table_cell-869', 'table_cell-3576'}
    output, decision = apply(prepared, raw)
    assert decision['action'] == 'REPLACE_PRIMARY'
    assert decision['reason'] == 'FX_TOTAL'
    assert decision['primary_cell_id'] == 'table_cell-3583'
    assert {'table_cell-3583', 'table_cell-3575', 'table_cell-3564'} <= set(output['claims'][0]['source_ids'])
    assert not {'table_cell-869', 'table_cell-3576'} & set(output['claims'][0]['source_ids'])
    assert output['answer_text'].count('1.190.986') == 1
    assert output['citation_validation']['valid']
    assert output['status'] == 'ANSWER_DRAFT'
    assert output['human_review_required'] is True
    assert output['semantic_answer_verified'] is False
    assert output['automatic_release_authorized'] is False
    assert canonical_hash(prepared) == snapshot


@pytest.mark.parametrize('addition', [
    ' và tổng cho vay khách hàng bằng ngoại tệ',
    ' và đầu tư trái phiếu',
    ' cùng với các khoản phải thu',
    ' và bằng ngoại tệ được trình bày riêng',
])
def test_independently_requested_metric_is_never_collapsed(actual, addition):
    prepared, raw = actual
    question = prepared['evidence_payload']['user_request']['original_question']
    revised = changed_request(prepared, question.rstrip('?') + addition + '?')
    expected = apply(revised, raw, refine=previous_refine)
    assert apply(revised, raw) == expected
    assert expected[1]['action'] != 'REPLACE_PRIMARY'


@pytest.mark.parametrize('replacement', [
    '30/06/2025 và 31/12/2024',
    '31/12/2024',
    '30/06/2025, cột USD',
])
def test_two_period_wrong_period_and_currency_column_keep_original_policy(actual, replacement):
    prepared, raw = actual
    q = prepared['evidence_payload']['user_request']['original_question'].replace('30/06/2025', replacement)
    revised = changed_request(prepared, q)
    assert apply(revised, raw) == apply(revised, raw, refine=previous_refine)
    assert apply(revised, raw)[1]['action'] != 'REPLACE_PRIMARY'


def test_short_table_name_is_not_a_currency_qualifier(actual):
    prepared, raw = actual
    question = prepared['evidence_payload']['user_request']['original_question'].replace('bằng ngoại tệ', 'bảng ngoại tệ')
    revised = changed_request(prepared, question)
    assert apply(revised, raw) == apply(revised, raw, refine=previous_refine)
    assert apply(revised, raw)[1]['action'] != 'REPLACE_PRIMARY'


def test_no_currency_basis_witness_keeps_old_multiple_metric_guard(actual):
    prepared, raw = actual
    revised = deepcopy(prepared)
    # Remove domestic dimension witnesses without inventing another source.
    for sid, source in list(revised['source_catalog'].items()):
        if source.get('locator_precision') == 'CELL' and 'Bằng Đồng Việt Nam' in source['text']:
            del revised['source_catalog'][sid]
    revised['source_catalog_sha256'] = canonical_hash(revised['source_catalog'])
    result, decision = apply(revised, raw)
    assert decision['reason'] == 'MULTIPLE_REQUESTED_METRICS_OUTSIDE_SCALAR_POLICY'
    assert result['claims'] == raw['claims']


@pytest.mark.parametrize('status', ['CONTRADICTED', 'UNRESOLVED'])
def test_unproved_target_unit_does_not_enable_projection(actual, status):
    prepared, raw = actual
    revised = deepcopy(prepared)
    revised['source_context_states']['table_cell-3583']['unit']['status'] = status
    assert apply(revised, raw) == apply(revised, raw, refine=previous_refine)
    assert apply(revised, raw)[1]['action'] != 'REPLACE_PRIMARY'


def test_invalid_id_remains_invalid_in_exact_parser(actual):
    prepared, raw = actual
    invalid = deepcopy(raw)
    invalid['claims'][0]['source_ids'].append('NOT_IN_SOURCE_INPUT')
    output, decision = apply(prepared, invalid)
    assert output['status'] == 'CITATION_INVALID_DRAFT'
    assert output['citation_validation']['valid'] is False
    assert decision['reason'] == 'KEEP_CONTRACT_OR_OPERATIONAL_OUTCOME'
    assert output['claims'] == invalid['claims']


def test_user_binding_mismatch_cannot_authorize_choice_change(actual):
    prepared, raw = actual
    parsed = parse_id_answer(raw, prepared)
    question = prepared['evidence_payload']['user_request']['original_question']
    output = refine_answer(prepared, parsed, question + ' ', parse=parse_id_answer)
    assert output == previous_refine(prepared, parsed, question + ' ', parse=parse_id_answer)


@pytest.mark.parametrize('text,metric,accepted', [
    ('tổng tiền gửi bằng ngoại tệ là bao nhiêu', 'tien gui', True),
    ('tổng khoản cho vay riêng bằng ngoại tệ', 'khoan cho vay', True),
    ('tổng tiền gửi và cho vay bằng ngoại tệ', 'tien gui va cho vay', True),
    ('tổng tiền gửi bảng ngoại tệ', 'tien gui', False),
    ('tổng tiền gửi bang ngoai te', 'tien gui', False),
    ('tổng tiền gửi và bằng ngoại tệ', 'tien gui', False),
    ('tổng tiền gửi bằng ngoại tệ và cho vay', 'tien gui', False),
])
def test_language_boundary_is_shared_and_not_company_specific(text, metric, accepted):
    assert _basis_qualifies_metric(text, metric) is accepted
