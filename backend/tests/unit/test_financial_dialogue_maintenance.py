from copy import deepcopy
from pathlib import Path
from runpy import run_path
from types import ModuleType
import sys

import pytest

EXT = run_path(str(Path(__file__).resolve().parents[2] / 'scripts/financial_dialogue_maintenance.py'))


@pytest.fixture
def context(monkeypatch):
    state = ModuleType('finagent_query_dialogue.state')

    def project(history, document):
        assert document == 'doc'
        for item in history:
            if item['document_id'] != document or item['server_confirmed'] is not True:
                raise ValueError('untrusted history')
        return deepcopy(history)

    state.project_history = project
    monkeypatch.setitem(sys.modules, state.__name__, state)
    return {'document_id': 'doc', 'source_document_id': 'pdf-sha', 'source_only': True,
            'report_period':{'kind':'duration','start':'2025-07-01','end':'2025-09-30'}}


def proposal(question, action='SEARCH', task='lookup'):
    return {
        'action': action, 'original_question': question,
        'resolved_question': question + ' tại 30/09/2025 là bao nhiêu?',
        'missing_fields': ['period'] if action == 'CLARIFY' else [],
        'ai_interpretation': {'intent': {'task': task, 'metrics': ['Tiền và các khoản tương đương tiền'],
                                        'scope': 'separate', 'periods': [{'kind': 'instant', 'start': None, 'end': '2025-09-30'}]}},
        'grounding': [{'field':'period','basis':'ASSUMPTION'}, {'field':'metric','basis':'USER_TEXT'}],
        'facts': {'period': {'status':'KNOWN','value':'model-selected-date'}},
    }


@pytest.mark.parametrize('action', ['SEARCH', 'CLARIFY'])
def test_definition_drops_model_date_narrowing_but_preserves_literal_request(context, action):
    question = 'Theo thuyết minh SAWACO, tiền và các khoản tương đương tiền gồm những gì?'
    original = proposal(question, action)
    value = EXT['normalize_disclosure'](original, question, context)
    assert value['action'] == 'SEARCH'
    assert value['resolved_question'] == question
    assert value['ai_interpretation']['intent']['task'] == 'narrative'
    assert value['ai_interpretation']['intent']['periods'] == []
    assert value['facts']['period']['status'] == 'UNKNOWN'
    assert value['disclosure_period_role']['financial_answer_generated'] is False
    assert original['ai_interpretation']['intent']['task'] == 'lookup'


def test_confirmed_document_period_is_kept_verbatim_not_replaced_by_model_date(context):
    question = 'Theo thuyết minh công ty, tiền và tương đương tiền gồm những gì?'
    history = [{'kind':'user_clarification','value':'Chính sách báo cáo riêng quý 3/2025.',
                'document_id':'doc','server_confirmed':True}]
    value = EXT['normalize_disclosure'](proposal(question), question, context, history)
    assert value['resolved_question'] == question + '\n' + history[0]['value']
    assert '30/09/2025' not in value['resolved_question']
    history[0]['document_id'] = 'other'
    with pytest.raises(ValueError, match='untrusted'):
        EXT['normalize_disclosure'](proposal(question), question, context, history)


@pytest.mark.parametrize('question,task', [
    ('Lợi nhuận kỳ này bao nhiêu?', 'narrative'),
    ('Theo thuyết minh tiền gồm những gì, mỗi khoản bao nhiêu?', 'lookup'),
    ('Chính sách năm 2024 khác năm 2025 thế nào?', 'comparison'),
    ('Tổng tài sản tại 30/6/2025 trừ nợ phải trả.', 'calculation'),
    ('Theo chính sách kế toán, giá trị hàng tồn kho là bao nhiêu?', 'narrative'),
    ('Phương pháp khấu hao này là gì?', 'narrative'),
    ('Không hỏi chính sách, hỏi số dư.', 'narrative'),
    ('Các khoản tiền gồm những gì?', 'lookup'),
    ('Nguyên tắc ghi nhận là gì và tỷ lệ trích lập bao nhiêu?', 'narrative'),
])
def test_quantity_comparison_reference_or_missing_topic_keeps_normal_interpreter(context, question, task):
    original = proposal(question, task=task)
    assert EXT['normalize_disclosure'](original, question, context) is original


def test_other_missing_fields_are_not_waived(context):
    question = 'Phương pháp khấu hao theo báo cáo là gì?'
    original = proposal(question, action='CLARIFY', task='narrative')
    original['missing_fields'] = ['scope', 'period']
    assert EXT['normalize_disclosure'](original, question, context) is original


@pytest.mark.parametrize('period', ['năm 2035', 'quý 2/2025', 'tại 30/06/2025', 'tại 31/09/2025',
                                  'quý IV/2025', 'quý tư năm 2025', 'tại 30.06.2025',
                                  'tại 2025-06-30', 'quý IV', 'tại 30.06',
                                  'tại ngày 30 tháng 6 năm 2025', 'quý V/2025',
                                  'năm hai nghìn không trăm ba mươi lăm'])
def test_policy_date_outside_selected_report_is_not_erased(context, period):
    question = f'Phương pháp khấu hao theo báo cáo {period} là gì?'
    original = proposal(question, task='narrative')
    assert EXT['normalize_disclosure'](original, question, context) is original


@pytest.mark.parametrize('period', ['quý III/2025','quý 3/2025','tại 30/09/2025',
                                  'tại 30.09.2025','tại 2025-09-30','tại ngày 30 tháng 9 năm 2025'])
def test_equivalent_source_report_calendar_is_preserved(context, period):
    question = f'Phương pháp khấu hao theo báo cáo {period} là gì?'
    value = EXT['normalize_disclosure'](proposal(question, task='narrative'), question, context)
    assert value['resolved_question'] == question
    assert value['ai_interpretation']['intent']['task'] == 'narrative'


def test_request_guidance_does_not_mutate_schema_or_builder_body():
    initial = {'systemInstruction': {'parts':[{'text':'existing'}]}, 'generationConfig': {'responseSchema':{'old':True}}}
    value = EXT['augment_request'](lambda *_: initial, 'question', {}, [])
    assert len(value['systemInstruction']['parts']) == 2
    assert value['generationConfig'] == initial['generationConfig']
    assert len(initial['systemInstruction']['parts']) == 1
