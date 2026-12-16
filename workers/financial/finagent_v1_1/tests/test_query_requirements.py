"""Source-only user requirement preservation; no retrieval/API/financial Gold."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

from finagent_query_requirements import core
from finagent_query_pilot_final import core as previous


def context():
    return {'source_only': True, 'document_id': 'sample', 'source_document_id': 'src_sample',
        'title': 'Báo cáo đang chọn', 'scope': {'status': 'KNOWN', 'value': 'separate'},
        'report_period': {'kind': 'duration', 'start': '2028-01-01', 'end': '2028-06-30'},
        'period_options': [{'label': 'Sáu tháng đầu năm 2028', 'value': {
            'kind': 'duration', 'start': '2028-01-01', 'end': '2028-06-30'}}],
        'metric_catalog': [{'label': 'Tiền gửi tại Ngân hàng Nhà nước'},
            {'label': 'Tài sản cố định'}, {'label': 'Lợi nhuận trước thuế'}, {'label': 'Lợi nhuận sau thuế'}]}


def instant(end='2028-06-30'):
    return {'kind': 'instant', 'start': None, 'end': end}


def ready(question, query, *, metrics=None, periods=None, scope='separate'):
    return {'action': 'SEARCH', 'original_question': question, 'resolved_question': query,
        'facts': {'metric': {'status': 'KNOWN', 'value': metrics or ['Tiền gửi tại Ngân hàng Nhà nước']}},
        'ai_interpretation': {'intent': {'metrics': metrics or ['Tiền gửi tại Ngân hàng Nhà nước'],
            'periods': periods if periods is not None else [instant()], 'scope': scope, 'task': 'lookup'},
            'guard_applied': True, 'semantic_answer_verified': False},
        'intent_confirmation': {'needed': False, 'reason_codes': [], 'fields': []}}


def test_lost_currency_risk_title_is_preserved_from_exact_user_span():
    question = 'Trong bảng phân tích rủi ro tiền tệ riêng của Ngân hàng Mẫu tại 30/06/2028, tổng tiền gửi tại Ngân hàng Nhà nước bằng ngoại tệ là bao nhiêu Triệu VND?'
    before = ready(question, 'Tiền gửi tại Ngân hàng Nhà nước riêng bằng ngoại tệ tại ngày 30/06/2028 là bao nhiêu?')
    result = core.preserve_requirements(before, question, context())
    assert 'bảng phân tích rủi ro tiền tệ riêng' in result['resolved_question']
    proof = result['query_requirements']['source_requirements'][0]
    assert question[proof['span']['start']:proof['span']['end']] == proof['text']
    assert proof['owner_sha256'] == hashlib.sha256(question.encode()).hexdigest()
    assert proof['origin'] == 'USER_TEXT'
    assert result['facts']['query_requirements']['source_requirements'] == [proof]
    assert result['facts']['query_requirements']['user_requirement_is_source_fact'] is False
    assert before == ready(question, 'Tiền gửi tại Ngân hàng Nhà nước riêng bằng ngoại tệ tại ngày 30/06/2028 là bao nhiêu?')


@pytest.mark.parametrize('source', ['bảng cân đối kế toán riêng', 'báo cáo tình hình tài chính riêng',
    'bảng phân tích rủi ro tiền tệ riêng', 'thuyết minh 39(a) về rủi ro tín dụng',
    'bảng phân tích kỳ hạn tài sản', 'bảng tỷ lệ sở hữu công ty con',
    'BẢNG PHÂN TÍCH RỦI RO TIỀN TỆ RIÊNG'])
def test_generic_source_phrases_not_company_specific(source):
    question = f'Theo {source} của Tổ chức Bất Kỳ tại 30/06/2028, Tiền gửi tại Ngân hàng Nhà nước là bao nhiêu?'
    result = core.preserve_requirements(ready(question, 'Tiền gửi tại Ngân hàng Nhà nước riêng tại 30/06/2028?'), question, context())
    assert core._fold(source) in core._fold(result['resolved_question'])


def test_subtraction_instruction_is_not_lost_and_negative_cash_balance_is_not_appended():
    question = 'Theo báo cáo lưu chuyển tiền tệ riêng Mẫu, Lưu chuyển tiền thuần trong kỳ lũy kế chín tháng năm 2025 và cùng kỳ năm 2024 là bao nhiêu? Nêu cả hai số và tính năm 2025 trừ năm 2024; không hỏi Tiền và tương đương tiền đầu kỳ hoặc cuối kỳ.'
    periods = [{'kind': 'duration', 'start': f'{year}-01-01', 'end': f'{year}-09-30'} for year in ('2025', '2024')]
    result = core.preserve_requirements(ready(question, 'Lưu chuyển tiền thuần trong kỳ lũy kế chín tháng năm 2025 và cùng kỳ năm 2024 của Mẫu là bao nhiêu?', metrics=['Lưu chuyển tiền thuần trong kỳ'], periods=periods), question, context())
    assert 'tính năm 2025 trừ năm 2024' in result['resolved_question']
    assert 'đầu kỳ hoặc cuối kỳ' not in result['resolved_question']
    assert result['query_requirements']['excluded_user_clauses'][0]['text'].startswith('không hỏi')
    assert result['query_requirements']['operation_requirements']
    assert result['query_requirements']['financial_answer_generated'] is False


def test_parent_request_keeps_whole_item_not_excluded_child():
    question = 'Trên bảng cân đối kế toán riêng tại 30/06/2028, toàn bộ mục Tài sản cố định là bao nhiêu? Không lấy Tài sản cố định hữu hình.'
    value = ready(question, 'Toàn bộ mục Tài sản cố định tại 30/06/2028 trên bảng cân đối kế toán riêng là bao nhiêu? Không lấy Tài sản cố định hữu hình.', metrics=['Tài sản cố định'])
    result = core.preserve_requirements(value, question, context())
    assert 'Toàn bộ mục Tài sản cố định' in result['resolved_question']
    assert 'hữu hình' not in result['resolved_question']
    assert result['query_requirements']['excluded_query_clauses']


def test_excluded_risk_table_does_not_become_a_positive_source_requirement():
    question = 'Tiền gửi tại Ngân hàng Nhà nước tại 30/06/2028 là bao nhiêu? Không dùng bảng rủi ro tiền tệ.'
    result = core.preserve_requirements(ready(question, 'Tiền gửi tại Ngân hàng Nhà nước riêng tại 30/06/2028?'), question, context())
    assert 'rủi ro tiền tệ' not in result['resolved_question']
    assert result['query_requirements']['source_requirements'] == []


def test_already_complete_query_has_no_duplicate_source_or_period():
    question = 'Tiền gửi tại Ngân hàng Nhà nước tại 30/06/2028 trên bảng cân đối kế toán riêng là bao nhiêu?'
    result = core.preserve_requirements(ready(question, question), question, context())
    assert result['resolved_question'].count('bảng cân đối kế toán riêng') == 1
    assert result['resolved_question'].count('30/06/2028') == 1
    assert result['query_requirements']['added_requirements'] == []


@pytest.mark.parametrize('periods,query,expected', [
    ([instant()], 'Tiền gửi tại Ngân hàng Nhà nước riêng?', ['30/06/2028']),
    ([instant(), instant('2027-12-31')], 'Tiền gửi tại Ngân hàng Nhà nước riêng tại 30/06/2028?', ['30/06/2028', '31/12/2027']),
    ([{'kind': 'duration', 'start': '2028-04-01', 'end': '2028-06-30'}], 'Lợi nhuận trước thuế riêng?', ['01/04/2028', '30/06/2028']),
])
def test_missing_guarded_calendar_roles_preserved_without_guessing(periods, query, expected):
    question = 'Theo yêu cầu đã rõ.'
    result = core.preserve_requirements(ready(question, query, periods=periods), question, context())
    assert all(value in result['resolved_question'] for value in expected)
    assert all(item['origin'] == 'INHERITED_GUARDED_INTENT' for item in result['query_requirements']['added_requirements'])


def test_model_dropped_metric_and_scope_are_rendered_from_guarded_intent():
    question = 'Yêu cầu rõ.'
    result = core.preserve_requirements(ready(question, 'Số tại 30/06/2028?', metrics=['Tài sản cố định']), question, context())
    assert 'Tài sản cố định' in result['resolved_question'] and 'báo cáo riêng' in result['resolved_question']


def selected(value, field='other'):
    return {'kind': 'user_clarification', 'document_id': 'sample', 'confirmed': True,
            'field': field, 'value': value}


def test_latest_confirmed_source_supersedes_old_explicit_source():
    question = 'Trong bảng rủi ro tiền tệ, tiền gửi tại Ngân hàng Nhà nước tại 30/06/2028 là bao nhiêu?'
    history = [selected('Mình đổi sang bảng cân đối kế toán riêng, tại 31/12/2027.')]
    value = ready(question, 'Tiền gửi tại Ngân hàng Nhà nước riêng tại 31/12/2027?', periods=[instant('2027-12-31')])
    result = core.preserve_requirements(value, question, context(), history)
    assert 'bảng cân đối kế toán riêng' in result['resolved_question']
    assert 'rủi ro tiền tệ' not in result['resolved_question']
    assert '30/06/2028' not in result['resolved_question']
    assert result['query_requirements']['source_requirements'][0]['origin'] == 'USER_CONFIRMED'


def test_confirmed_period_change_does_not_readd_old_original_date():
    question = 'Trong bảng cân đối kế toán riêng tại 30/06/2028, Tiền gửi tại Ngân hàng Nhà nước là bao nhiêu?'
    history = [selected('Tại ngày 31/12/2027', 'primary_period')]
    value = ready(question, 'Tiền gửi tại Ngân hàng Nhà nước riêng tại 31/12/2027?', periods=[instant('2027-12-31')])
    result = core.preserve_requirements(value, question, context(), history)
    assert '31/12/2027' in result['resolved_question'] and '30/06/2028' not in result['resolved_question']
    assert 'bảng cân đối kế toán riêng' in result['resolved_question']


def test_cancelled_comparison_does_not_reintroduce_old_operation():
    question = 'Tiền gửi tại Ngân hàng Nhà nước hai kỳ chênh lệch bao nhiêu?'
    history = [selected('Không cần so sánh; chỉ lấy ngày 30/06/2028.', 'comparison_relation')]
    result = core.preserve_requirements(ready(question, 'Tiền gửi tại Ngân hàng Nhà nước riêng tại 30/06/2028?'), question, context(), history)
    assert 'chênh lệch' not in result['resolved_question']
    assert result['query_requirements']['operation_requirements'] == []


def test_true_clarification_is_unchanged_no_query_invented():
    question = 'Lợi nhuận kỳ này?'
    value = {'action': 'CLARIFY', 'original_question': question, 'resolved_question': None,
        'prompt': 'Trước thuế hay sau thuế?', 'missing_fields': ['metric'],
        'intent_confirmation': {'needed': True}}
    assert core.preserve_requirements(value, question, context()) == value


@pytest.mark.parametrize('changed', ['cross_document', 'unconfirmed'])
def test_history_cannot_become_authority_from_invalid_turns(changed):
    history = [selected('Theo bảng rủi ro tiền tệ')]
    history[0]['document_id' if changed == 'cross_document' else 'confirmed'] = 'other' if changed == 'cross_document' else False
    with pytest.raises(core.ProposalValidationError):
        core.preserve_requirements(ready('Q', 'Metric?'), 'Q', context(), history)


def test_excess_requirements_are_not_silently_truncated_into_search():
    question = 'Theo bảng ' + 'nguồn ' * 650 + ', Tiền gửi tại Ngân hàng Nhà nước?'
    result = core.preserve_requirements(ready(question, 'Tiền gửi tại Ngân hàng Nhà nước riêng tại 30/06/2028?' + ' nội dung đã chuẩn hóa' * 80), question, context())
    assert result['action'] == 'NEEDS_REVIEW' and result['resolved_question'] is None
    assert result['query_requirements']['status'] == 'NOT_TRUNCATED_NEEDS_REVIEW'
    assert len(json.dumps(result['facts'], ensure_ascii=False)) <= 16000


def test_prompt_schema_and_provider_request_remain_frozen():
    assert core.MODEL == previous.MODEL and core.SYSTEM_PROMPT == previous.SYSTEM_PROMPT
    assert core.RESPONSE_SCHEMA == previous.RESPONSE_SCHEMA
    assert core.make_request('Q', context()) == previous.make_request('Q', context())


def raw_search(question):
    return {'action': 'SEARCH', 'query': question,
        'intent': {'metrics': ['Lợi nhuận trước thuế'], 'periods': [
            {'kind': 'duration', 'start': '2028-01-01', 'end': '2028-06-30'}],
            'scope': 'separate', 'task': 'lookup'},
        'missing_fields': [], 'prompt': '', 'options': [],
        'grounding': [{'field': 'metric', 'basis': 'USER_TEXT', 'quote': 'Lợi nhuận trước thuế'}],
        'clarification_target': 'none'}


def test_actual_validated_facade_has_one_unchanged_provider_request_and_preserved_source():
    question = 'Trong bảng kết quả kinh doanh riêng, Lợi nhuận trước thuế sáu tháng đầu năm 2028 là bao nhiêu?'
    raw = raw_search('Lợi nhuận trước thuế sáu tháng đầu năm 2028 riêng là bao nhiêu?')
    class Provider:
        policy = {'model': core.MODEL}
        def __init__(self): self.calls = []
        def generate(self, body, record_id, estimate):
            self.calls.append((body, record_id, estimate))
            return {'api_ok': True, 'status': 'RESPONSE_COMPLETE', 'text': json.dumps(raw), 'actual_model_version': core.MODEL}
    provider = Provider()
    result = core.AIQuestionInterpreterConfirm(provider)(question, context(), record_id='one_source_only_test')
    assert result['action'] == 'SEARCH'
    assert 'bảng kết quả kinh doanh riêng' in result['resolved_question']
    assert len(provider.calls) == 1 and provider.calls[0][0] == previous.make_request(question, context())
    assert result['facts']['query_requirements']['version'] == core.VERSION
    assert result['ai_interpretation']['semantic_intent_verified'] is False
