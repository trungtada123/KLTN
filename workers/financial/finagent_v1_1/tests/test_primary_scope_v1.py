"""Grounded primary lookup contrasts using the locked registered input bytes."""
import pytest

from finagent_primary_scope import refine_answer
from run_primary_scope_live_v1 import make_payloads
from source_id_contract_v1 import parse_id_answer


@pytest.fixture(scope='module')
def inputs():
    return {meta['case_id']: (meta, prepared) for meta, prepared, _ in make_payloads()}


def run(inputs, case, raw=None, *, question=None):
    meta, prepared = inputs[case]
    parsed = parse_id_answer(raw or {'status': 'ABSTAIN', 'claims': []}, prepared)
    result, decision = refine_answer(prepared, parsed, question or meta['original_question'],
        confirmed=meta['confirmed'], resolved_question=meta['resolved_question'], parse=parse_id_answer)
    return result, decision


def test_strict_lookup_does_not_relabel_equivalent_or_fx_as_balance_sheet(inputs):
    meta, _ = inputs['A02_t1']
    result, decision = run(inputs, 'A02_EQUIVALENT', question=meta['original_question'])
    assert decision['action'] == 'NEEDS_SOURCE'
    assert decision['reason'] == 'REQUIRED_TABLE_NOT_PROVEN'
    assert result['status'] == 'ABSTAIN' and not result['claims'] and not result['citations']


def test_equivalent_lookup_uses_full_net_cell_and_names_alternative(inputs):
    raw = {'status': 'ANSWER', 'claims': [{'text': 'Tổng tiền gửi là 1.190.986 Triệu VND.',
                                           'source_ids': ['table_cell-3583']}]}
    result, decision = run(inputs, 'A02_EQUIVALENT', raw)
    assert decision['reason'] == 'EQUIVALENT_NET_NOTE'
    assert decision['primary_cell_id'] == 'table_cell-2954'
    assert {'table_cell-2912', 'table_cell-2914', 'table_cell-2953', 'table_cell-2954'}.issubset(decision['source_ids'])
    assert len(result['claims']) == 1 and result['citation_validation']['valid']
    assert '5.439.484 Triệu VND' in result['answer_text'] and 'thuyết minh' in result['answer_text']
    assert '1.190.986' not in result['answer_text']


def test_explicit_fx_lookup_uses_total_column_not_coincident_usd_value(inputs):
    result, decision = run(inputs, 'A02_FX_SUBTOTAL')
    assert decision['reason'] == 'FX_TOTAL'
    assert decision['primary_cell_id'] == 'table_cell-3583'
    assert len(result['claims']) == 1 and result['citation_validation']['valid']
    assert '1.190.986 Triệu VND' in result['answer_text'] and 'cột tổng' in result['answer_text']


def test_individual_currency_is_not_silently_replaced_with_fx_total(inputs):
    meta, _ = inputs['A02_FX_SUBTOTAL']
    question = meta['original_question'].replace('bằng ngoại tệ', 'bằng USD')
    result, decision = run(inputs, 'A02_FX_SUBTOTAL', question=question)
    assert decision['action'] == 'PRESERVE'
    assert decision['reason'] == 'CURRENCY_COLUMN_LOOKUP_OUTSIDE_TOTAL_POLICY'
    assert result['status'] == 'ABSTAIN' and not result['claims']


def test_exact_continued_statement_recovers_one_primary_and_source_unit(inputs):
    result, decision = run(inputs, 'S02_t1')
    assert decision['reason'] == 'BALANCE' and decision['primary_cell_id'] == 'table_cell-348'
    assert {'text-6', 'text-7', 'text-11', 'table_cell-333'}.issubset(decision['source_ids'])
    assert len(result['claims']) == 1 and result['citation_validation']['valid']
    assert '622.443.367.764 VND' in result['answer_text']


def test_resolved_rewrite_cannot_waive_explicit_source(inputs):
    meta, p = inputs['A02_EQUIVALENT']
    raw = parse_id_answer({'status': 'ABSTAIN', 'claims': []}, p)
    original = inputs['A02_t1'][0]['original_question']
    after, decision = refine_answer(p, raw, original, resolved_question=meta['original_question'])
    assert decision['action'] == 'NEEDS_SOURCE' and not after['claims']


def test_wrong_unit_is_corrected_from_registered_continuation_not_repeated(inputs):
    raw = {'status': 'ANSWER', 'claims': [{'text': 'Phải trả người bán ngắn hạn tại ngày 30/09/2025 là 622.443.367.764 Triệu VND.',
                                           'source_ids': ['table_cell-348']}]}
    result, decision = run(inputs, 'S02_t1', raw)
    assert decision['action'] == 'REPLACE_PRIMARY'
    assert '622.443.367.764 VND' in result['answer_text'] and 'Triệu VND' not in result['answer_text']


def test_same_day_wrong_scope_and_wrong_period_are_not_validated(inputs):
    meta, _ = inputs['S02_t1']
    for question in (meta['original_question'].replace('riêng', 'hợp nhất'),
                     meta['original_question'].replace('30/09/2025', '30/09/2024')):
        result, decision = run(inputs, 'S02_t1', question=question)
        assert decision['action'] == 'NEEDS_SOURCE' and not result['claims']
