"""Source-only arithmetic tests; no retrieval, provider, Gold or answer oracle."""
from copy import deepcopy
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

from finagent_pilot_task_completion import complete_request, _decimal
from source_id_contract_v1 import parse_id_answer


@pytest.fixture(scope='module')
def risk_source():
    # Read only this historical prepared source input, never its model answer,
    # outcome, expected answer, retrieval index, Gold or FPT files.
    path = ROOT / ('runs/source_catalog_v5_20261104_a/live_attempt_001/'
                   'statement_candidate/inference/acb_dev2/'
                   'db7967fa4967400383c3d29bb47dbfc9/prepared_request.json')
    prepared = json.loads(path.read_text(encoding='utf8'))['prepared']
    return prepared


def draft(prepared, ids=None, text='Hai số đã dẫn nguồn.'):
    return parse_id_answer({'status': 'ANSWER', 'claims': [{'text': text, 'source_ids': ids or
        ['table_cell-2902', 'table_cell-2903', 'table_cell-2904']}]}, prepared)


def without_fingerprints(prepared):
    result = deepcopy(prepared)
    result.pop('context_sha256', None)
    result.pop('source_catalog_sha256', None)
    return result


def test_actual_c5_source_only_fixture_completes_lost_operation(risk_source):
    parsed = draft(risk_source)
    before, raw = deepcopy(risk_source), deepcopy(parsed['raw_model_output'])
    assert 'trừ' not in risk_source['evidence_payload']['user_request']['resolved_search_query']
    result, decision = complete_request(risk_source, parsed)
    assert decision['action'] == 'APPEND_PROVEN_DIFFERENCE', decision
    assert result['status'] == 'ANSWER_DRAFT'
    assert result['claims'][:-1] == parsed['claims']
    assert result['raw_model_output'] == raw
    assert result['backend_generated_claims'][0]['result_decimal'] == '1589582'
    assert '8.521.343 - (6.931.761) = 1.589.582 Triệu VND' in result['claims'][-1]['text']
    assert decision['operand_source_ids'] == ['table_cell-2903', 'table_cell-2904']
    assert decision['source_scope'] == ['rieng']
    assert all(sid in risk_source['source_catalog'] for sid in result['claims'][-1]['source_ids'])
    assert result['citation_validation']['valid']
    assert result['human_review_required'] is True and result['automatic_release_authorized'] is False
    assert result['semantic_answer_verified'] is False
    assert risk_source == before
    # Idempotent: never append another arithmetic claim on a second invocation.
    again, repeated = complete_request(risk_source, result)
    assert repeated['reason'] == 'EXISTING_BACKEND_DIFFERENCE_IS_PROVEN'
    assert again is result
    assert again['claims'] == result['claims']


@pytest.mark.parametrize('current,prior,expected', [
    ('0', '10', '-10'), ('10', '0', '10'), ('0', '0', '0'),
    ('(20)', '-10', '-10'), ('-10', '(20)', '10'),
    ('1.200,50', '1.199,25', '1.25'), ('0,10', '0,20', '-0.10'),
    ('9999999999999999999999999999999', '1', '9999999999999999999999999999998'),
])
def test_exact_decimal_never_flips_sign_rounds_or_treats_zero_as_missing(risk_source, current, prior, expected):
    prepared = without_fingerprints(risk_source)
    for sid, text in [('table_cell-2903', current), ('table_cell-2904', prior)]:
        prepared['source_catalog'][sid]['text'] = text
        for state in prepared['source_context_states'][sid].values():
            for witness in state['witnesses']:
                if witness['source_unit_id'] == sid:
                    witness['exact_quote'] = text
    result, decision = complete_request(prepared, draft(prepared))
    assert decision['action'] == 'APPEND_PROVEN_DIFFERENCE', decision
    assert result['backend_generated_claims'][0]['result_decimal'] == expected


def test_date_order_in_question_and_ids_does_not_set_subtraction_sign(risk_source):
    prepared = without_fingerprints(risk_source)
    user = prepared['evidence_payload']['user_request']
    user['original_question'] = user['original_question'].replace('30/6/2025 và 31/12/2024', '31/12/2024 và 30/6/2025')
    result, decision = complete_request(prepared, draft(prepared,
        ['table_cell-2904', 'table_cell-2903', 'table_cell-2902']))
    assert decision['operand_dates'] == ['2025-06-30', '2024-12-31']
    assert result['backend_generated_claims'][0]['result_decimal'] == '1589582'


@pytest.mark.parametrize('change,expected', [
    ('period_unresolved', 'PERIOD_OR_UNIT_NOT_CANONICALLY_PROVEN'),
    ('period_wrong', 'PERIOD_OR_UNIT_NOT_CANONICALLY_PROVEN'),
    ('unit_contradicted', 'PERIOD_OR_UNIT_NOT_CANONICALLY_PROVEN'),
    ('unit_wrong', 'PERIOD_OR_UNIT_NOT_CANONICALLY_PROVEN'),
    ('cross_column_witness', 'PERIOD_OR_UNIT_NOT_CANONICALLY_PROVEN'),
    ('same_period', 'PERIOD_OR_UNIT_NOT_CANONICALLY_PROVEN'),
    ('different_row', 'OPERANDS_NOT_ONE_CANONICAL_ROW'),
    ('unknown_scope', 'REQUESTED_SOURCE_ROLE_OR_SCOPE_NOT_PROVEN'),
    ('wrong_source_role', 'REQUESTED_SOURCE_ROLE_OR_SCOPE_NOT_PROVEN'),
    ('ambiguous_number', 'EXACT_TWO_SELECTED_NUMERIC_CELLS_REQUIRED'),
])
def test_source_proof_failures_keep_review_and_original_raw(risk_source, change, expected):
    prepared = without_fingerprints(risk_source)
    current = prepared['source_context_states']['table_cell-2903']
    if change == 'period_unresolved': current['period']['status'] = 'UNRESOLVED'
    if change == 'period_wrong': current['period']['value']['period_end'] = '2023-12-31'
    if change == 'unit_contradicted': current['unit']['status'] = 'CONTRADICTED'
    if change == 'unit_wrong': current['unit']['value'] = 'billion_vnd'
    if change == 'cross_column_witness':
        current['period']['witnesses'][-2]['source_unit_id'] = 'table_cell-2876'
        current['period']['witnesses'][-2]['exact_quote'] = prepared['source_catalog']['table_cell-2876']['text']
    if change == 'same_period': current['period']['value']['period_end'] = '2024-12-31'
    if change == 'different_row': prepared['source_catalog']['table_cell-2904']['row'] = 10
    if change == 'unknown_scope':
        prepared['source_catalog']['text-367']['text'] = 'THUYẾT MINH BÁO CÁO TÀI CHÍNH'
    if change == 'wrong_source_role':
        prepared['source_catalog']['table_cell-2873']['text'] = 'Bảng khác'
    if change == 'ambiguous_number': prepared['source_catalog']['table_cell-2903']['text'] = '1.234'
    parsed = draft(prepared)
    result, decision = complete_request(prepared, parsed)
    assert decision['action'] == 'NEEDS_REVIEW', decision
    assert decision['reason'] == expected
    assert result['status'] == 'NEEDS_REVIEW'
    assert result['claims'] == parsed['claims'] and result['raw_model_output'] == parsed['raw_model_output']
    assert not result.get('backend_generated_claims')


@pytest.mark.parametrize('suffix', [
    ' Tính thêm tỷ lệ phần trăm.', ' Tính trung vị.', ' Tính thêm EBITDA.',
    ' Làm tròn đến tỷ VND.', ' Và nhân kết quả với 2.',
])
def test_additional_operations_are_outside_bounded_completion(risk_source, suffix):
    prepared = without_fingerprints(risk_source)
    prepared['evidence_payload']['user_request']['original_question'] += suffix
    result, decision = complete_request(prepared, draft(prepared))
    assert decision['action'] == 'NEEDS_REVIEW'
    assert not result.get('backend_generated_claims')


def test_unknown_operation_before_supported_direction_still_requires_review(risk_source):
    prepared = without_fingerprints(risk_source)
    user = prepared['evidence_payload']['user_request']
    user['original_question'] = user['original_question'].replace('Cho hai số và lấy', 'Tính EBITDA rồi lấy')
    result, decision = complete_request(prepared, draft(prepared))
    assert decision['action'] == 'NEEDS_REVIEW'
    assert not result.get('backend_generated_claims')


@pytest.mark.parametrize('change', ['reverse', 'unspecified', 'negated', 'extra_metric', 'wrong_note', 'wrong_scope', 'one_date'])
def test_task_request_must_be_unique_explicit_and_source_matched(risk_source, change):
    prepared = without_fingerprints(risk_source)
    user = prepared['evidence_payload']['user_request']
    if change == 'reverse': user['original_question'] = user['original_question'].replace('kỳ sau trừ kỳ trước', 'kỳ trước trừ kỳ sau')
    if change == 'unspecified': user['original_question'] = user['original_question'].replace('lấy kỳ sau trừ kỳ trước', 'tính chênh lệch')
    if change == 'negated': user['original_question'] = user['original_question'].replace('lấy kỳ sau', 'không lấy kỳ sau')
    if change == 'extra_metric': user['original_question'] = user['original_question'].replace('Các tài sản tài chính khác', 'Các tài sản tài chính khác và Cho vay khách hàng')
    if change == 'wrong_note': user['original_question'] = user['original_question'].replace('39(a)', '39(b)')
    if change == 'wrong_scope': user['original_question'] = 'Báo cáo hợp nhất: ' + user['original_question']
    if change == 'one_date': user['original_question'] = user['original_question'].replace(' và 31/12/2024', '')
    result, decision = complete_request(prepared, draft(prepared))
    assert decision['action'] == 'NEEDS_REVIEW', decision
    assert not result.get('backend_generated_claims')


def test_query_operation_and_unit_are_not_user_confirmation_or_source_facts(risk_source):
    prepared = without_fingerprints(risk_source)
    user = prepared['evidence_payload']['user_request']
    user['original_question'] = user['original_question'].replace('Cho hai số và lấy kỳ sau trừ kỳ trước, ', '')
    user['resolved_search_query'] += ' lấy kỳ sau trừ kỳ trước'
    result, decision = complete_request(prepared, draft(prepared))
    assert decision['reason'] == 'NO_EXPLICIT_SUBTRACTION_TASK'
    assert not result.get('backend_generated_claims')


def test_invalid_ids_are_never_repaired(risk_source):
    parsed = draft(risk_source, ['table_cell-2903', 'table_cell-2904', 'NOT_IN_INPUT'])
    result, decision = complete_request(risk_source, parsed)
    assert result is parsed and result['status'] == 'CITATION_INVALID_DRAFT'
    assert decision['reason'] == 'KEEP_CONTRACT_OR_OPERATIONAL_OUTCOME'


def test_selection_of_third_cell_cannot_be_summed_or_dropped(risk_source):
    result, decision = complete_request(risk_source, draft(risk_source,
        ['table_cell-2903', 'table_cell-2904', 'table_cell-2879']))
    assert decision['reason'] == 'EXACT_TWO_SELECTED_NUMERIC_CELLS_REQUIRED'
    assert result['status'] == 'NEEDS_REVIEW'


def test_ambiguous_third_numeric_cell_cannot_disappear_from_selection(risk_source):
    prepared = without_fingerprints(risk_source)
    prepared['source_catalog']['table_cell-2879']['text'] = '1.234'
    result, decision = complete_request(prepared, draft(prepared,
        ['table_cell-2903', 'table_cell-2904', 'table_cell-2879']))
    assert decision['reason'] == 'EXACT_TWO_SELECTED_NUMERIC_CELLS_REQUIRED'
    assert result['status'] == 'NEEDS_REVIEW'


def test_requested_unit_is_checked_against_source_never_used_to_set_scale(risk_source):
    prepared = without_fingerprints(risk_source)
    user = prepared['evidence_payload']['user_request']
    user['original_question'] = user['original_question'].replace('Triệu VND', 'Tỷ VND')
    result, decision = complete_request(prepared, draft(prepared))
    assert decision['reason'] == 'REQUESTED_UNIT_CONVERSION_OUTSIDE_POLICY'
    assert not result.get('backend_generated_claims')


def test_duplicate_canonical_table_pair_requires_review_instead_of_model_tiebreak(risk_source):
    prepared = without_fingerprints(risk_source)
    catalog = prepared['source_catalog']
    table_ids = {sid for sid, s in catalog.items() if s.get('table_id') == 'table-93'}
    mapped = {sid: 'duplicate-' + sid for sid in table_ids}
    for sid in table_ids:
        source = deepcopy(catalog[sid])
        source['source_id'] = mapped[sid]
        source['canonical_source_unit_ids'] = [mapped[sid]]
        source['table_id'] = mapped['table-93']
        if source.get('cell_id'): source['cell_id'] = mapped[sid]
        source['block_id'] = mapped['table-93']
        catalog[mapped[sid]] = source
        if sid in prepared['source_context_states']:
            state = deepcopy(prepared['source_context_states'][sid])
            for dimension in state.values():
                for witness in dimension['witnesses']:
                    witness['source_unit_id'] = mapped.get(witness['source_unit_id'], witness['source_unit_id'])
            prepared['source_context_states'][mapped[sid]] = state
    hit = deepcopy(prepared['evidence_payload']['evidence_top5'][0])
    hit['evidence_id'] = mapped['table-93']
    prepared['evidence_payload']['evidence_top5'].append(hit)
    result, decision = complete_request(prepared, draft(prepared))
    assert decision['reason'] == 'CANONICAL_OPERAND_PAIR_NOT_UNIQUE', decision
    assert result['status'] == 'NEEDS_REVIEW'


def test_company_metric_note_and_table_title_have_no_literal_special_case(risk_source):
    prepared = without_fingerprints(risk_source)
    user = prepared['evidence_payload']['user_request']
    replacements = {'Các tài sản tài chính khác': 'Một chỉ tiêu nguồn bất kỳ',
                    'Mức độ rủi ro tín dụng tối đa': 'Một tiêu đề bảng bất kỳ',
                    'ACB': 'Doanh nghiệp X', '39(a)': '7(c)'}
    for old, new in replacements.items():
        user['original_question'] = user['original_question'].replace(old, new)
    prepared['source_catalog']['table_cell-2902']['text'] = 'Một chỉ tiêu nguồn bất kỳ'
    prepared['source_catalog']['table_cell-2873']['text'] = 'Một tiêu đề bảng bất kỳ'
    owner = prepared['source_catalog']['text-368']['text'].replace('39 ', '7 ').replace('(a)', '(c)')
    prepared['source_catalog']['text-368']['text'] = owner
    for hit in prepared['evidence_payload']['evidence_top5']:
        for item in hit['source_context']['items']:
            if item['source_unit_id'] == 'text-368': item['quote'] = owner
    result, decision = complete_request(prepared, draft(prepared))
    assert decision['action'] == 'APPEND_PROVEN_DIFFERENCE', decision
    assert result['backend_generated_claims'][0]['result_decimal'] == '1589582'


def test_answer_text_numbers_are_never_operands(risk_source):
    result, decision = complete_request(risk_source, draft(risk_source, text='Giá trị là 999 và 123.'))
    assert decision['action'] == 'APPEND_PROVEN_DIFFERENCE'
    assert result['backend_generated_claims'][0]['operand_source_text'] == ['8.521.343', '6.931.761']
    assert result['backend_generated_claims'][0]['result_decimal'] == '1589582'
    assert result['claims'][0]['text'] == 'Giá trị là 999 và 123.'  # Raw remains reviewable, never repaired.


@pytest.mark.parametrize('text', ['-', '—', 'NaN', 'Infinity', '1e3', '(+2)', '(2)-', '1.234', '1,234', '1.00.00'])
def test_unknown_ambiguous_or_nonfinite_source_numbers_are_rejected(text):
    assert _decimal(text) is None
