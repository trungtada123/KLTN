"""Synthetic source/proposal boundary checks; no provider, models or answers."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from finagent_query_dialogue import core as v10
from finagent_query_source_semantics import core
from finagent_query_source_semantics.semantics import verified_rows


def instant(end='2029-06-30'):
    return {'kind': 'instant', 'start': None, 'end': end}


def duration(start='2029-01-01', end='2029-06-30'):
    return {'kind': 'duration', 'start': start, 'end': end}


def engine(tables=None):
    definitions = tables or [('Bảng cân đối kế toán riêng', [
        'Góp vốn, đầu tư dài hạn', 'Chi phí trả trước dài hạn',
        'Vốn chủ sở hữu', 'Vốn điều lệ', 'Tài sản ngắn hạn'])]
    registry, table_rows, candidates = [], [], {}
    for index, (heading, labels) in enumerate(definitions):
        page, tid = index + 2, 'table_' + str(index)
        hid = 'heading_' + str(index)
        registry.append({'source_unit_id': hid, 'source_document_id': 'src_sample',
            'source_type': 'heading', 'block_id': hid, 'page': page, 'text': heading,
            'grounding': {'range': {'start': 0, 'end': len(heading)}}})
        cells = []
        for row, values in enumerate([['Chỉ tiêu', '30/06/2029'],
                                      *[[label, '987654321'] for label in labels]]):
            for col, text in enumerate(values):
                identity = f'{tid}_{row}_{col}'
                cells.append({'id': identity, 'row': row, 'col': col,
                              'rowspan': 1, 'colspan': 1, 'markdown': text})
                registry.append({'source_unit_id': identity, 'source_document_id': 'src_sample',
                    'source_type': 'table_cell', 'cell_id': identity, 'page': page, 'text': text,
                    'table': {'table_id': tid, 'row': row, 'col': col}})
        table_rows.append({'table_id': tid, 'page': page, 'cells': cells,
                           'grounding': {'range': {'start': 100, 'end': 1000}}})
        candidates[tid] = {'source_document_id': 'src_sample', 'source_type': 'table',
            'status': 'VERIFIED', 'table_id': tid, 'page': page,
            'headings': [{'proof': {'source_unit_id': hid, 'exact_quote': heading}}],
            'metrics': [{'proof': {'source_unit_id': f'{tid}_{row}_0', 'exact_quote': label}}
                        for row, label in enumerate(labels, 1)],
            'period': {'states': []}, 'scope': {'status': 'VERIFIED', 'value': 'separate',
                'witnesses': [{'source_unit_id': hid, 'exact_quote': heading}]}}
    document = SimpleNamespace(registry=registry, tables={'tables': table_rows},
        manifest={'source_document_id': 'src_sample'}, metadata={'candidates': candidates},
        verify=lambda: None)
    return SimpleNamespace(document=document, source_document_id='src_sample',
                           document_id='sample', title='Báo cáo được chọn')


def proposal(question, metrics, periods=None, *, action='SEARCH', task='lookup'):
    return {'action': action, 'query': question if action == 'SEARCH' else '',
        'intent': {'metrics': metrics, 'periods': [instant()] if periods is None else periods,
                   'scope': 'separate', 'task': task},
        'missing_fields': [] if action == 'SEARCH' else ['metric'],
        'prompt': '' if action == 'SEARCH' else 'Bạn muốn chọn chỉ tiêu nào?', 'options': [],
        'grounding': [], 'clarification_target': 'none' if action == 'SEARCH' else 'metric'}


def selected(field, value):
    return {'kind': 'user_clarification', 'confirmed': True, 'document_id': 'sample',
            'field': field, 'slot_target': field, 'label': value, 'value': value,
            'origin': 'SERVER_OPTION_SELECTED_BY_USER'}


def test_full_source_compound_is_one_metric_and_bypasses_only_coarse_family_choice():
    context = core.build_context(engine())
    question = 'Góp vốn, đầu tư dài hạn tại ngày 30/06/2029 là bao nhiêu?'
    raw = proposal(question, ['Góp vốn, đầu tư dài hạn'])
    assert v10.validate_reply(raw, question, context)['action'] == 'CLARIFY'
    result = core.validate_reply(raw, question, context)
    assert result['action'] == 'SEARCH'
    assert result['facts']['metric']['value'] == ['Góp vốn, đầu tư dài hạn']
    proof = result['intent_confirmation']['basis']['metric']['source_full_label_matches'][0]
    assert proof['basis'] == 'USER_TEXT' and proof['source_label_proofs']


@pytest.mark.parametrize('label', ['Chi phí trả trước dài hạn', 'Thu nhập phải thu dài hạn',
                                  'Giá vốn tài sản nhận bảo đảm'])
def test_source_stock_kind_precedes_flow_sounding_metric_words(label):
    context = core.build_context(engine([('Bảng cân đối kế toán riêng', [label])]))
    question = f'{label} tại ngày 30/06/2029 là bao nhiêu?'
    result = core.validate_reply(proposal(question, [label]), question, context)
    assert result['action'] == 'SEARCH'
    assert result['facts']['period']['value'] == [instant()]
    assert result['intent_confirmation']['basis']['period']['source_temporal_kind']['kind'] == 'instant'


@pytest.mark.parametrize('heading', ['Báo cáo kết quả hoạt động kinh doanh riêng',
                                     'Báo cáo kết quả hoạt động riêng giữa niên độ',
                                     'Báo cáo lưu chuyển tiền tệ riêng'])
def test_true_statement_expense_requires_duration_and_preserves_explicit_interval(heading):
    label = 'Chi phí quản lý doanh nghiệp'
    context = core.build_context(engine([(heading, [label])]))
    question = f'{label} sáu tháng đầu năm 2029 là bao nhiêu?'
    result = core.validate_reply(proposal(question, [label], [duration()]), question, context)
    assert result['action'] == 'SEARCH'
    question = f'{label} tại ngày 30/06/2029 là bao nhiêu?'
    result = core.validate_reply(proposal(question, [label]), question, context)
    assert result['action'] == 'CLARIFY'
    assert 'FLOW_END_DATE_REQUIRES_INTERVAL' in result['intent_confirmation']['reason_codes']


def test_true_expense_end_date_with_multiple_source_intervals_is_ambiguous():
    label = 'Chi phí bán hàng'
    context = core.build_context(engine([('Báo cáo kết quả kinh doanh riêng', [label])]))
    context['period_options'] = [{'label': 'Sáu tháng đầu năm', 'value': duration()},
        {'label': 'Quý hai', 'value': duration('2029-04-01')}]
    question = f'{label} tại ngày 30/06/2029 là bao nhiêu?'
    result = core.validate_reply(proposal(question, [label], [duration()]), question, context)
    assert result['action'] == 'CLARIFY' and 'period' in result['missing_fields']


def test_two_explicit_source_metrics_remain_two_and_cannot_silently_drop_one():
    context = core.build_context(engine())
    labels = ['Góp vốn, đầu tư dài hạn', 'Tài sản ngắn hạn']
    question = 'Góp vốn, đầu tư dài hạn và Tài sản ngắn hạn tại ngày 30/06/2029 là bao nhiêu?'
    result = core.validate_reply(proposal(question, labels), question, context)
    assert result['action'] == 'SEARCH' and result['facts']['metric']['value'] == labels
    result = core.validate_reply(proposal(question, labels[:1]), question, context)
    assert result['action'] == 'CLARIFY'


def test_compound_source_label_cannot_be_split_into_component_source_metrics():
    labels = ['Tiền gửi và cho vay dài hạn', 'Tiền gửi', 'Cho vay dài hạn',
              'Tiền gửi khách hàng', 'Tiền gửi tại tổ chức tín dụng']
    context = core.build_context(engine([('Bảng cân đối kế toán riêng', labels)]))
    question = 'Tiền gửi và cho vay dài hạn tại ngày 30/06/2029 là bao nhiêu?'
    good = core.validate_reply(proposal(question, labels[:1]), question, context)
    assert good['action'] == 'SEARCH' and good['facts']['metric']['value'] == labels[:1]
    bad = core.validate_reply(proposal(question, ['Tiền gửi khách hàng', 'Cho vay dài hạn']), question, context)
    assert bad['action'] == 'CLARIFY'


def test_generic_profit_does_not_select_a_source_child_even_with_literal_parent_row():
    labels = ['Lợi nhuận', 'Lợi nhuận trước thuế', 'Lợi nhuận sau thuế']
    context = core.build_context(engine([('Báo cáo kết quả kinh doanh riêng', labels)]))
    question = 'Lợi nhuận sáu tháng đầu năm 2029 là bao nhiêu?'
    for metrics in [labels[:1], labels[2:]]:
        result = core.validate_reply(proposal(question, metrics, [duration()]), question, context)
        assert result['action'] == 'CLARIFY' and 'metric' in result['missing_fields']


def test_conflicting_statement_ownership_is_not_resolved_by_keyword_or_first_match():
    label = 'Khoản mục điều chỉnh dài hạn'
    context = core.build_context(engine([('Bảng cân đối kế toán riêng', [label]),
        ('Báo cáo kết quả kinh doanh riêng', [label])]))
    assert verified_rows(context)[0]['status'] == 'CONFLICT'
    question = f'{label} tại ngày 30/06/2029 là bao nhiêu?'
    result = core.validate_reply(proposal(question, [label]), question, context)
    assert result['action'] == 'CLARIFY'
    assert 'SOURCE_TEMPORAL_KIND_CONFLICT' in result['intent_confirmation']['reason_codes']


def test_explicit_statement_role_retains_its_proof_despite_unknown_note_occurrence():
    label = 'Chi phí trả trước dài hạn'
    context = core.build_context(engine([('Bảng cân đối kế toán riêng', [label]),
        ('Thuyết minh chính sách kế toán', [label])]))
    assert verified_rows(context)[0]['status'] == 'UNKNOWN'
    question = f'{label} trong Bảng cân đối kế toán tại ngày 30/06/2029 là bao nhiêu?'
    result = core.validate_reply(proposal(question, [label]), question, context)
    assert result['action'] == 'SEARCH'
    assert result['intent_confirmation']['basis']['period']['source_temporal_kind']['kind'] == 'instant'


def test_explicit_statement_role_selects_only_its_owned_occurrence_from_a_conflict():
    label = 'Khoản mục điều chỉnh dài hạn'
    context = core.build_context(engine([('Bảng cân đối kế toán riêng', [label]),
        ('Báo cáo kết quả kinh doanh riêng', [label])]))
    question = f'{label} trong Bảng cân đối kế toán tại ngày 30/06/2029 là bao nhiêu?'
    result = core.validate_reply(proposal(question, [label]), question, context)
    assert result['action'] == 'SEARCH' and result['facts']['period']['value'] == [instant()]


@pytest.mark.parametrize('corrupt', ['quote', 'source_document', 'unowned_heading', 'coordinates'])
def test_forged_or_unowned_proofs_cannot_grant_a_stock_override(corrupt):
    source = engine()
    candidate = source.document.metadata['candidates']['table_0']
    heading = candidate['headings'][0]['proof']
    if corrupt == 'quote':
        heading['exact_quote'] = 'Báo cáo tình hình tài chính giả'
    elif corrupt == 'source_document':
        heading['source_document_id'] = 'other_source'
    elif corrupt == 'unowned_heading':
        heading['source_unit_id'] = 'unowned'
        source.document.registry.append({'source_unit_id': 'unowned',
            'source_document_id': 'src_sample', 'source_type': 'heading', 'page': 99,
            'text': heading['exact_quote'], 'grounding': {'range': {'start': 0, 'end': 50}}})
    else:
        next(row for row in source.document.registry
             if row['source_unit_id'] == 'table_0_2_0')['table']['row'] = 99
    context = core.build_context(source)
    question = 'Chi phí trả trước dài hạn tại ngày 30/06/2029 là bao nhiêu?'
    result = core.validate_reply(proposal(question, ['Chi phí trả trước dài hạn']), question, context)
    assert result['action'] == 'CLARIFY'


def test_real_header_title_can_prove_kind_when_metadata_heading_list_is_missing():
    source = engine()
    candidate = source.document.metadata['candidates']['table_0']
    candidate['headings'] = []
    table = source.document.tables['tables'][0]
    cell = table['cells'][0]
    cell['markdown'] = 'Bảng cân đối kế toán riêng'
    next(row for row in source.document.registry if row['source_unit_id'] == cell['id'])['text'] = cell['markdown']
    context = core.build_context(source)
    assert all(row['temporal_kind'] == 'instant' for row in verified_rows(context))


def test_forged_or_json_reloaded_audit_dictionary_cannot_grant_semantic_override():
    context = core.build_context(engine())
    reloaded = json.loads(json.dumps(context))
    assert verified_rows(reloaded) == []
    question = 'Chi phí trả trước dài hạn tại ngày 30/06/2029 là bao nhiêu?'
    assert core.validate_reply(proposal(question, ['Chi phí trả trước dài hạn']), question, reloaded)['action'] == 'CLARIFY'
    context['source_semantic_facts']['rows'][1]['temporal_kind'] = 'duration'
    assert verified_rows(context) == []
    assert verified_rows(deepcopy(context)) == []


def test_confirmed_two_date_comparison_uses_source_stock_kind_before_keyword_fallback():
    context = core.build_context(engine())
    label = 'Chi phí trả trước dài hạn'
    history = [selected('metric', label), selected('primary_period', 'Tại ngày 30/06/2029'),
               selected('comparison_period', 'Tại ngày 31/12/2028')]
    question = 'Chi phí trả trước dài hạn thay đổi thế nào?'
    raw = proposal(question, [], [], action='CLARIFY', task='comparison')
    result = core.validate_reply(raw, question, context, history)
    assert result['action'] == 'SEARCH'
    assert result['facts']['period']['value'] == [instant(), instant('2028-12-31')]
    assert result['facts']['metric']['value'] == [label]
    assert result['server_confirmed_constraints_applied']['financial_answer_generated'] is False


def test_followup_retains_source_stock_kind_from_confirmed_same_document_metric():
    context = core.build_context(engine())
    label = 'Chi phí trả trước dài hạn'
    original = f'{label} tại ngày 30/06/2029 là bao nhiêu?'
    first = core.validate_reply(proposal(original, [label]), original, context)
    history = [{'kind': 'confirmed_intent', 'confirmed': True, 'document_id': 'sample',
        'original_question': original, 'resolved_question': first['resolved_question'], 'facts': first['facts']}]
    question = 'Còn cùng ngày năm trước?'
    result = core.validate_reply(proposal(question, [label], [instant('2028-06-30')]), question, context, history)
    assert result['action'] == 'SEARCH'
    assert result['facts']['period']['value'] == [instant('2028-06-30')]


def test_model_clarify_is_preserved_without_complete_user_confirmed_comparison():
    context = core.build_context(engine())
    question = 'Góp vốn, đầu tư dài hạn tại ngày 30/06/2029 là bao nhiêu?'
    result = core.validate_reply(proposal(question, ['Góp vốn, đầu tư dài hạn'], action='CLARIFY'), question, context)
    assert result['action'] == 'CLARIFY' and result['resolved_question'] is None


def test_narrative_policy_question_remains_narrative_without_amount_or_invented_period():
    context = core.build_context(engine())
    question = 'Giải thích chính sách ghi nhận Chi phí trả trước dài hạn.'
    result = core.validate_reply(proposal(question, ['Chi phí trả trước dài hạn'], [], task='narrative'), question, context)
    assert result['action'] == 'SEARCH'
    assert result['ai_interpretation']['intent']['task'] == 'narrative'
    assert result['facts']['period']['status'] == 'UNKNOWN'


def test_false_scope_or_calendar_assumption_still_blocked_with_exact_source_label():
    context = core.build_context(engine())
    question = 'Góp vốn, đầu tư dài hạn tại ngày 30/06/2029 là bao nhiêu?'
    raw = proposal(question, ['Góp vốn, đầu tư dài hạn'], [instant('2028-06-30')])
    assert core.validate_reply(raw, question, context)['action'] == 'CLARIFY'
    raw = proposal(question, ['Góp vốn, đầu tư dài hạn']); raw['intent']['scope'] = 'consolidated'
    assert core.validate_reply(raw, question, context)['action'] == 'CLARIFY'


def test_request_projection_has_no_amounts_and_preserves_prompt_schema_model_temperature_and_history():
    source = engine()
    before = deepcopy(source.document.registry)
    context = core.build_context(source)
    body = core.make_request('Một yêu cầu rõ', context)
    packet = json.loads(body['contents'][0]['parts'][0]['text'])
    assert source.document.registry == before
    assert '987654321' not in json.dumps(body)
    assert packet['source_context']['metric_catalog'][0]['source_temporal_kind'] == 'instant'
    assert body['systemInstruction'] == v10.make_request('Một yêu cầu rõ', context)['systemInstruction']
    assert body['generationConfig'] == v10.make_request('Một yêu cầu rõ', context)['generationConfig']
    assert core.experiment_policy()['model'] == v10.MODEL
    assert core.verify_dependencies() == core.DEPENDENCY_PINS


@pytest.mark.parametrize('wanted,excluded', [
    ('Chi phí trả trước dài hạn', 'Chi phí trả trước ngắn hạn'),
    ('Chi phí trả trước ngắn hạn', 'Chi phí trả trước dài hạn'),
])
def test_affirmative_full_label_before_exclusion_uses_only_requested_stock(wanted, excluded):
    context = core.build_context(engine([('Bảng cân đối kế toán riêng', [wanted, excluded])]))
    question = f'Theo bảng cân đối kế toán riêng, {wanted} tại 30/06/2029 là bao nhiêu? Không lấy {excluded}.'
    value = core.validate_reply(proposal(question, [wanted]), question, context)
    assert value['action'] == 'SEARCH'
    proofs = value['intent_confirmation']['basis']['metric']['source_full_label_matches']
    assert len(proofs) == 1 and proofs[0]['metric'] == wanted
    from finagent_query_source_semantics.semantics import exact_metric_proofs
    assert exact_metric_proofs([excluded], [question], context) == []


def test_negative_first_phrase_cannot_certify_its_excluded_source_label():
    label = 'Chi phí trả trước dài hạn'
    context = core.build_context(engine([('Bảng cân đối kế toán riêng', [label])]))
    from finagent_query_source_semantics.semantics import exact_metric_proofs
    assert exact_metric_proofs([label], [f'Không lấy {label}.'], context) == []


def test_facade_uses_own_context_builder_and_one_ai_call():
    label = 'Chi phí trả trước dài hạn'
    question = f'{label} tại ngày 30/06/2029 là bao nhiêu?'
    class Provider:
        policy = {'model': core.MODEL}
        calls = []
        def generate(self, body, record_id, estimate):
            self.calls.append(body)
            return {'api_ok': True, 'status': 'RESPONSE_COMPLETE',
                'text': json.dumps(proposal(question, [label])), 'actual_model_version': core.MODEL}
    provider = Provider()
    result = core.AIQuestionInterpreterSourceSemantics(provider)(question, engine())
    assert result['action'] == 'SEARCH' and len(provider.calls) == 1
    assert result['ai_interpretation']['primary_interpreter'] == 'AI'
    assert result['ai_interpretation']['semantic_verified'] is False
