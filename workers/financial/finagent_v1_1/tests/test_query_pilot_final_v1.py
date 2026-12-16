"""Locked raw proposal/source replay and adversarial semantic contrasts.

No API, BGE, financial answer/expectation file or held-out document is read.
Every inherited C4 source/proposal regression also runs against the new guard.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from finagent_query_cashflow_semantics import core as previous
from finagent_query_pilot_final import core
from finagent_query_pilot_final.guard import parse_periods, _family
from finagent_query_pilot_final.semantics import exact_metric_proofs

ROOT = Path(__file__).resolve().parents[1]
LOCKED = ROOT / 'runs/source_catalog_v5_20261104_a/live_attempt_001'

# Rebind the complete frozen source/proposal regression suite in a private test
# namespace. It includes the C3 suite; old modules and tests remain unchanged.
_C4_TEST = Path(__file__).with_name('test_query_cashflow_semantics_v1.py')
_C4_SHA = '5a9ad7fe45d80593fa82ef97e1aefa529fe04521dac3a8526edc136f6fcd48a0'
_test_bytes = _C4_TEST.read_bytes()
assert hashlib.sha256(_test_bytes).hexdigest() == _C4_SHA
_compat = {'__name__': __name__ + '_c4', '__file__': str(_C4_TEST)}
exec(compile(_test_bytes.decode('utf8').replace('finagent_query_cashflow_semantics',
    'finagent_query_pilot_final'), str(_C4_TEST), 'exec'), _compat)
for _name, _test in list(_compat.items()):
    if _name.startswith('test_') and callable(_test):
        globals()['test_c4_' + _name[5:]] = _test

engine, proposal = _compat['engine'], _compat['proposal']
instant, duration, selected = _compat['instant'], _compat['duration'], _compat['selected']

_HISTORY_TEST = Path(__file__).with_name('test_query_dialogue_metric_history.py')
_history_namespace = {'__name__': __name__ + '_history', '__file__': str(_HISTORY_TEST)}
exec(compile(_HISTORY_TEST.read_text(encoding='utf8').replace('finagent_query_dialogue.guard',
    'finagent_query_pilot_final.guard'), str(_HISTORY_TEST), 'exec'), _history_namespace)
for _name, _test in list(_history_namespace.items()):
    if _name.startswith('test_') and callable(_test):
        globals()['test_confirmed_history_' + _name[5:]] = _test


@pytest.fixture(scope='module')
def source_contexts():
    from finagent_pilot.retrieval import SourceDocument
    contexts = {}
    for document_id in ('sawaco_dev', 'hpg_dev3'):
        document = SourceDocument(ROOT, document_id,
                                  manifest=ROOT / 'configs/pilot_source_manifest.json')
        source = SimpleNamespace(document=document, document_id=document_id,
            source_document_id=document.source_document_id, title=document.config['display_name'])
        contexts[document_id] = core.build_context(source)
    return contexts


def locked_proposal(record):
    terminal = json.loads((LOCKED / 'provider/records' / record / 'terminal.json').read_text(encoding='utf8'))
    assert terminal['api_ok'] and terminal['status'] == 'RESPONSE_COMPLETE'
    return json.loads(terminal['text'])


@pytest.mark.parametrize('case_id,document_id,records,reason', [
    ('SRC_E_SAW_03', 'sawaco_dev', ['query_confirm_e6f9c6229b344aefac6e69d2dbf1871b',
        'query_confirm_cefed2f0f34f485e8c8e0804daa6720d'], 'UNCONFIRMED_PERIOD_NARROWING'),
    ('SRC_E_HPG_01', 'hpg_dev3', ['query_confirm_d0a9ff2f98c74af6a65ca9674ab3873a',
        'query_confirm_096aae7e6db64652b387010e8f2ed6c7'], 'CURRENT_REFERENCE_EXCLUDES_PROPOSED_METRIC'),
    ('SRC_E_HPG_03', 'hpg_dev3', ['query_confirm_28b10cfda53b44319c4fd9e9c682c7ac',
        'query_confirm_e20cdc14094a4d5b88c463eacf45245f'], 'SOURCE_METRIC_FAMILY_HAS_MULTIPLE_PATHS'),
])
def test_actual_locked_search_proposals_reach_search_without_weakening_other_constraints(
        case_id, document_id, records, reason, source_contexts):
    # Cases contain user questions only, not numeric expectations or answers.
    questions = {row['case_id']: row['question'] for row in map(json.loads,
        (ROOT / 'runs/source_catalog_v5_20261104_a/cases.jsonl').read_text(encoding='utf8').splitlines())}
    question = questions[case_id]
    context = source_contexts[document_id]
    for record in records:
        raw = locked_proposal(record)
        assert raw['action'] == 'SEARCH'
        before = previous.validate_reply(raw, question, context)
        assert before['action'] == 'CLARIFY'
        assert reason in before['intent_confirmation']['reason_codes']
        after = core.validate_reply(raw, question, context)
        assert after['action'] == 'SEARCH', after['intent_confirmation']
        assert after['intent_confirmation']['reason_codes'] == []
        assert after['original_question'] == question
        assert after['ai_interpretation']['intent']['metrics'] == raw['intent']['metrics']
        assert after['ai_interpretation']['intent']['periods'] == raw['intent']['periods']
        assert after['ai_interpretation']['semantic_verified'] is False
        assert after['intent_confirmation']['automatic_financial_release'] is False
        assert raw == locked_proposal(record)


@pytest.mark.parametrize('record', ['query_confirm_b2b6695845df474e8c0efa2b7d744678',
                                  'query_confirm_c05808b7b84e4b84bd1631319b59822f'])
def test_actual_ambiguous_expense_raw_clarification_or_guessed_quarter_both_remain_clarify(record, source_contexts):
    question = 'Chi phí tài chính của SAWACO tại ngày 30/09/2025 là bao nhiêu?'
    result = core.validate_reply(locked_proposal(record), question, source_contexts['sawaco_dev'])
    assert result['action'] == 'CLARIFY' and 'period' in result['missing_fields']
    if locked_proposal(record)['action'] == 'SEARCH':
        assert 'FLOW_END_DATE_REQUIRES_INTERVAL' in result['intent_confirmation']['reason_codes']


@pytest.mark.parametrize('phrase,months', [('lũy kế chín tháng năm', 9), ('lũy kế 9 tháng năm', 9),
    ('chín tháng đầu năm', 9), ('6 tháng năm', 6), ('lũy kế ba tháng', 3), ('mười hai tháng năm', 12)])
def test_explicit_interval_words_digits_and_same_period_year_are_calendar_constraints(phrase, months):
    text = f'{phrase} 2032 và cùng kỳ năm 2031'
    assert parse_periods(text, flow=True) == [
        duration('2032-01-01', f'2032-{months:02d}-' + ('31' if months in (3, 12) else '30')),
        duration('2031-01-01', f'2031-{months:02d}-' + ('31' if months in (3, 12) else '30'))]


def test_cumulative_period_does_not_authorize_quarter_or_unanchored_same_period_year():
    assert parse_periods('cùng kỳ năm 2031', flow=True) == []
    label = 'Lưu chuyển tiền thuần trong kỳ'
    context = core.build_context(engine([('Báo cáo lưu chuyển tiền tệ riêng', [label])]))
    question = f'{label} lũy kế chín tháng năm 2032 và cùng kỳ năm 2031?'
    periods = [duration('2032-07-01', '2032-09-30'), duration('2031-07-01', '2031-09-30')]
    result = core.validate_reply(proposal(question, [label], periods), question, context)
    assert result['action'] == 'CLARIFY'
    assert 'EXPLICIT_PERIOD_CONFLICT' in result['intent_confirmation']['reason_codes']


@pytest.mark.parametrize('whole', ['Cả mục', 'Toàn bộ mục'])
def test_explicit_whole_source_parent_and_excluded_child_have_different_row_identity(whole):
    labels = ['Tài sản cố định', 'Tài sản cố định hữu hình', 'Tài sản cố định vô hình']
    context = core.build_context(engine([('Bảng cân đối kế toán riêng', labels)]))
    question = f'{whole} Tài sản cố định tại 30/06/2029; tôi cần tổng mục này, không lấy riêng Tài sản cố định hữu hình.'
    assert not exact_metric_proofs(labels[:1], ['Tài sản cố định tại 30/06/2029'], context)
    proof = exact_metric_proofs(labels[:1], [question], context)
    assert proof and proof[0]['source_label_proofs']
    parent = core.validate_reply(proposal(question, labels[:1]), question, context)
    assert parent['action'] == 'SEARCH'
    assert parent['intent_confirmation']['basis']['metric']['source_full_label_matches']
    child = core.validate_reply(proposal(question, labels[1:2]), question, context)
    assert child['action'] == 'CLARIFY'
    assert 'CURRENT_REFERENCE_EXCLUDES_PROPOSED_METRIC' in child['intent_confirmation']['reason_codes']
    excluded_parent = question.replace('không lấy riêng Tài sản cố định hữu hình', 'không lấy Tài sản cố định')
    rejected = core.validate_reply(proposal(excluded_parent, labels[:1]), excluded_parent, context)
    assert rejected['action'] == 'CLARIFY'


def test_negative_carrying_value_is_not_profit_and_true_profit_still_requires_interval():
    labels = ['Bất động sản đầu tư', 'Nguyên giá', 'Giá trị còn lại']
    context = core.build_context(engine([('Bảng cân đối kế toán riêng', labels),
        ('Báo cáo kết quả kinh doanh riêng', ['Lợi nhuận trước thuế', 'Lợi nhuận sau thuế'])]))
    question = 'Giá trị hợp lý Bất động sản đầu tư tại 30/06/2029; không thay bằng nguyên giá hoặc giá trị còn lại.'
    assert _family(question) is None
    assert exact_metric_proofs(labels[:1], [question], context)
    assert core.validate_reply(proposal(question, labels[:1]), question, context)['action'] == 'SEARCH'
    question = 'Lợi nhuận sau thuế tại 30/06/2029; không lấy Lợi nhuận trước thuế.'
    result = core.validate_reply(proposal(question, ['Lợi nhuận sau thuế']), question, context)
    assert result['action'] == 'CLARIFY'
    assert 'FLOW_END_DATE_REQUIRES_INTERVAL' in result['intent_confirmation']['reason_codes']


def test_frozen_contract_and_source_attestation_are_unchanged():
    assert core.verify_dependencies()
    assert core.MODEL == previous.MODEL
    assert core.SYSTEM_PROMPT == previous.SYSTEM_PROMPT
    assert core.RESPONSE_SCHEMA == previous.RESPONSE_SCHEMA
    context = core.build_context(engine())
    assert core.make_request('Câu hỏi rõ', context) == previous.make_request('Câu hỏi rõ', context)
    assert previous.validate_reply.__globals__['_apply_guard'] is not core._apply_guard
    assert previous._ENV['VERSION'] == previous.VERSION


def test_provider_compatible_facade_makes_one_identical_contract_request():
    label = 'Tài sản ngắn hạn'
    context = core.build_context(engine())
    question = f'{label} tại ngày 30/06/2029?'
    raw = proposal(question, [label])

    class CapturedProvider:
        policy = {'model': core.MODEL}

        def __init__(self):
            self.calls = []

        def generate(self, body, record_id, encoded_bytes):
            self.calls.append((body, record_id, encoded_bytes))
            return {'api_ok': True, 'status': 'RESPONSE_COMPLETE',
                    'text': json.dumps(raw, ensure_ascii=False),
                    'actual_model_version': core.MODEL, 'usage_metadata': {}}

    provider = CapturedProvider()
    result = core.AIQuestionInterpreterConfirm(provider)(question, context, record_id='source_only_facade')
    assert result['action'] == 'SEARCH'
    assert len(provider.calls) == 1
    assert provider.calls[0][0] == previous.make_request(question, context)
    assert provider.calls[0][1] == 'source_only_facade'
    assert result['ai_interpretation']['version'] == core.VERSION
