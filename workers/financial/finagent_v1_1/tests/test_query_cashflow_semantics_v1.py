"""C4 cash-flow measure-kind checks plus the entire frozen C3 test suite.

All inputs are canonical source artifacts or synthetic source/proposal objects.
No generation records, partial outcomes, API calls, models or answer keys.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
from types import SimpleNamespace

import pytest

from finagent_query_dialogue.guard import fold, _clean_label
from finagent_query_source_semantics import core as c3
from finagent_query_cashflow_semantics import core
from finagent_query_cashflow_semantics.semantics import (
    verified_rows, exact_metric_proofs, _cash_balance_row)


# Reuse every C3 test against C4 without modifying its immutable source. Its
# imports (including imports inside test functions) are rebound only in this
# private test namespace. Helper globals and parametrization remain intact.
_C3_TEST = Path(__file__).with_name('test_query_source_semantics_v1.py')
_C3_TEST_SHA256 = '06ca71b9d46fd7cc1b376a143a1e50ab3e69abc4bb6a6cf8cd25737b9cd59c38'
_c3_bytes = _C3_TEST.read_bytes()
assert hashlib.sha256(_c3_bytes).hexdigest() == _C3_TEST_SHA256
_compat = {'__name__': __name__ + '_c3', '__file__': str(_C3_TEST)}
exec(compile(_c3_bytes.decode('utf8').replace('finagent_query_source_semantics',
    'finagent_query_cashflow_semantics'), str(_C3_TEST), 'exec'), _compat)
for _name, _test in list(_compat.items()):
    if _name.startswith('test_') and callable(_test):
        globals()['test_c3_' + _name[5:]] = _test

engine = _compat['engine']
proposal = _compat['proposal']
instant = _compat['instant']
duration = _compat['duration']
selected = _compat['selected']


@pytest.mark.parametrize('label', [
    'TIỀN VÀ CÁC KHOẢN TƯƠNG ĐƯƠNG TIỀN TẠI THỜI ĐIỂM ĐẦU KỲ',
    'TIỀN VÀ CÁC KHOẢN TƯƠNG ĐƯƠNG TIỀN TẠI THỜI ĐIỂM CUỐI KỲ',
    'Tiền và tương đương tiền đầu kỳ',
    'Tiền và tương đương tiền cuối kỳ',
    'Tiền và tương đương tiền cuối kỳ (70=50+60)',
    'Số dư tiền mặt đầu năm',
    'Số dư đầu kỳ của tiền và các khoản tương đương tiền',
    'Tiền và tương đương tiền tại ngày 30/06/2029',
    'Cash and cash equivalents at the beginning of the reporting period',
    'Cash and cash equivalents at end of year',
    'Opening balance of cash and cash equivalents',
    'Closing cash and cash equivalents balance',
    'Cash and cash equivalents, closing balance',
    'Cash balance at beginning of the year',
    'Cash and cash equivalents as at 30 June 2029',
    'Cash and cash equivalents as of June 30, 2029',
    'Cash and cash equivalents at reporting date',
    'Cash and cash equivalents at end of period (Note 12)',
])
def test_cashflow_cash_timepoint_balances_are_instant_with_full_canonical_row_proof(label):
    # A real cash-flow footer follows movement body rows. Including one also
    # preserves the inherited header/body boundary when the footer has a date.
    source = engine([('Báo cáo lưu chuyển tiền tệ riêng', ['Lưu chuyển tiền thuần trong kỳ', label])])
    before = deepcopy(source.document.registry)
    context = core.build_context(source)
    row = next(row for row in verified_rows(context)
               if fold(_clean_label(row['label'])) == fold(_clean_label(label)))
    assert row['status'] == 'VERIFIED' and row['temporal_kind'] == 'instant'
    assert row['occurrences'][0]['cash_timepoint_balance'] is True
    assert row['occurrences'][0]['label_proof']['exact_quote'] == label
    assert source.document.registry == before
    # Only the measure kind is inferred. No source opening/closing date or
    # interval is synthesized in this semantic metadata.
    assert set(row) == {'label', 'occurrences', 'status', 'temporal_kind'}


@pytest.mark.parametrize('label', [
    'Lưu chuyển tiền thuần trong kỳ',
    'Tiền thu từ bán hàng và cung cấp dịch vụ',
    'Tiền chi cho người cung cấp hàng hóa và dịch vụ',
    'Tăng, giảm tiền và tương đương tiền trong kỳ',
    'Tăng, giảm tiền và tương đương tiền giữa đầu kỳ và cuối kỳ',
    'Ảnh hưởng của thay đổi tỷ giá lên tiền và tương đương tiền cuối kỳ',
    'Tiền chi mua tài sản từ số dư tiền và tương đương tiền đầu kỳ',
    'Net cash flows during the period',
    'Net increase in cash and cash equivalents at end of period',
    'Cash payments from the opening balance of cash and cash equivalents',
    'Reconciliation of cash and cash equivalents at beginning and end of period',
    'Cash and cash equivalents at end of period and net increase during period',
])
def test_cash_movement_rows_keep_duration_even_if_they_mention_a_cash_balance(label):
    assert not _cash_balance_row(label)
    context = core.build_context(engine([('Statement of cash flows', [label])]))
    row = verified_rows(context)[0]
    assert row['status'] == 'VERIFIED' and row['temporal_kind'] == 'duration'
    assert row['occurrences'][0]['cash_timepoint_balance'] is False


def test_cash_balance_footer_and_net_flow_in_same_table_keep_distinct_kinds_and_calendar_guards():
    labels = ['Tiền và tương đương tiền cuối kỳ', 'Lưu chuyển tiền thuần trong kỳ']
    context = core.build_context(engine([('Báo cáo lưu chuyển tiền tệ riêng', labels)]))
    assert [row['temporal_kind'] for row in verified_rows(context)] == ['instant', 'duration']
    closing = f'{labels[0]} tại ngày 30/06/2029 là bao nhiêu?'
    result = core.validate_reply(proposal(closing, labels[:1]), closing, context)
    assert result['action'] == 'SEARCH' and result['facts']['period']['value'] == [instant()]
    flow = f'{labels[1]} sáu tháng đầu năm 2029 là bao nhiêu?'
    result = core.validate_reply(proposal(flow, labels[1:], [duration()]), flow, context)
    assert result['action'] == 'SEARCH' and result['facts']['period']['value'] == [duration()]
    ambiguous = f'{labels[1]} tại ngày 30/06/2029 là bao nhiêu?'
    result = core.validate_reply(proposal(ambiguous, labels[1:]), ambiguous, context)
    assert result['action'] == 'CLARIFY'
    assert 'FLOW_END_DATE_REQUIRES_INTERVAL' in result['intent_confirmation']['reason_codes']


@pytest.mark.parametrize('edge', ['đầu', 'cuối'])
def test_measure_kind_does_not_authorize_an_unstated_opening_or_closing_date(edge):
    label = f'Tiền và tương đương tiền {edge} kỳ'
    context = core.build_context(engine([('Báo cáo lưu chuyển tiền tệ riêng', [label])]))
    question = f'{label} trong báo cáo là bao nhiêu?'
    raw = proposal(question, [label], [instant('2029-01-01')])
    result = core.validate_reply(raw, question, context)
    assert result['action'] == 'CLARIFY' and 'period' in result['missing_fields']
    # A source duration ending on 30 June does not prove that its opening cash
    # is at 1 January; C4 does not calculate or insert that operand.
    context['period_options'] = [{'label': 'Sáu tháng đầu năm 2029', 'value': duration()}]
    result = core.validate_reply(raw, question, context)
    assert result['action'] == 'CLARIFY' and 'period' in result['missing_fields']


def test_cash_balance_explicit_date_mismatch_still_requires_confirmation():
    label = 'Tiền và tương đương tiền đầu kỳ'
    context = core.build_context(engine([('Báo cáo lưu chuyển tiền tệ riêng', [label])]))
    question = f'{label} tại ngày 01/01/2029 là bao nhiêu?'
    raw = proposal(question, [label], [instant('2029-06-30')])
    result = core.validate_reply(raw, question, context)
    assert result['action'] == 'CLARIFY'
    assert 'EXPLICIT_PERIOD_CONFLICT' in result['intent_confirmation']['reason_codes']


def test_cash_balance_lexicon_does_not_create_statement_ownership_or_erase_conflicting_kinds():
    label = 'Tiền và tương đương tiền cuối kỳ'
    unknown = core.build_context(engine([('Thuyết minh số dư tiền', [label])]))
    assert verified_rows(unknown)[0]['status'] == 'UNKNOWN'
    context = core.build_context(engine([('Báo cáo lưu chuyển tiền tệ riêng', [label]),
        ('Báo cáo kết quả hoạt động kinh doanh riêng', [label])]))
    assert verified_rows(context)[0]['status'] == 'CONFLICT'
    question = f'{label} tại ngày 30/06/2029 là bao nhiêu?'
    assert core.validate_reply(proposal(question, [label]), question, context)['action'] == 'CLARIFY'
    scoped = f'{label} theo báo cáo lưu chuyển tiền tệ tại ngày 30/06/2029 là bao nhiêu?'
    assert core.validate_reply(proposal(scoped, [label]), scoped, context)['action'] == 'SEARCH'


def test_instant_balance_override_requires_the_full_unforged_canonical_label():
    movement = 'Tăng tiền và tương đương tiền cuối kỳ'
    source = engine([('Báo cáo lưu chuyển tiền tệ riêng', [movement])])
    source.document.metadata['candidates']['table_0']['metrics'][0]['proof']['exact_quote'] = 'Tiền và tương đương tiền cuối kỳ'
    context = core.build_context(source)
    assert verified_rows(context) == []
    assert exact_metric_proofs(['Tiền và tương đương tiền cuối kỳ'],
        ['Tiền và tương đương tiền cuối kỳ'], context) == []


def test_cash_balance_source_label_does_not_authorize_false_compounds_or_excluded_metrics():
    labels = ['Tiền và tương đương tiền đầu kỳ', 'Tiền và tương đương tiền cuối kỳ',
              'Lưu chuyển tiền thuần trong kỳ']
    context = core.build_context(engine([('Báo cáo lưu chuyển tiền tệ riêng', labels)]))
    question = f'{labels[1]} tại ngày 30/06/2029 là bao nhiêu? Không lấy {labels[0]}.'
    assert exact_metric_proofs(labels[:1], [question], context) == []
    assert exact_metric_proofs([labels[1]], [question], context)
    assert exact_metric_proofs([labels[1]], [f'Không lấy {labels[1]}.'], context) == []
    assert exact_metric_proofs([labels[1]], [labels[1] + ' và ' + labels[2]], context) == []
    assert exact_metric_proofs(['Tiền', 'Tương đương tiền cuối kỳ'], [labels[1]], context) == []


def test_c3_package_and_its_query_contract_are_unchanged_by_c4():
    assert core.MODEL == c3.MODEL
    assert core.SYSTEM_PROMPT == c3.SYSTEM_PROMPT
    assert core.RESPONSE_SCHEMA == c3.RESPONSE_SCHEMA
    assert core.MAX_REQUEST_BYTES == c3.MAX_REQUEST_BYTES == 65536
    assert core.experiment_policy()['cashflow_balance_date_inference'] is False
    source = engine([('Statement of cash flows', ['Cash and cash equivalents at end of period'])])
    c3_context, c4_context = c3.build_context(source), core.build_context(source)
    from finagent_query_source_semantics.semantics import verified_rows as c3_rows
    assert c3_rows(c3_context)[0]['temporal_kind'] == 'duration'
    assert verified_rows(c4_context)[0]['temporal_kind'] == 'instant'
    c3_request = c3.make_request('A clear question', c3_context)
    c4_request = core.make_request('A clear question', c4_context)
    assert c4_request['generationConfig'] == c3_request['generationConfig']
    assert c4_request['systemInstruction'] == c3_request['systemInstruction']


def test_actual_registered_sources_have_instant_cash_opening_closing_rows_and_duration_flows():
    from finagent_pilot.retrieval import SourceDocument
    root = Path(__file__).resolve().parents[1]
    registration = json.loads((root / 'configs/pilot_source_manifest.json').read_text(encoding='utf8'))
    documents_checked, balances_checked = 0, 0
    for document_id in registration['documents']:
        document = SourceDocument(root, document_id)
        source = SimpleNamespace(document=document, document_id=document_id,
            source_document_id=document.source_document_id, title=document_id)
        context = core.build_context(source)
        rows = verified_rows(context)
        balances = [row for row in rows if re.fullmatch(
            r'tien va (?:cac khoan )?tuong duong tien (?:tai thoi diem )?(?:dau|cuoi) ky',
            fold(_clean_label(row['label']))) and any(
                'cash_flow' in occurrence['statement_types'] for occurrence in row['occurrences'])]
        assert len(balances) == 2
        assert all(row['status'] == 'VERIFIED' and row['temporal_kind'] == 'instant' for row in balances)
        flows = [row for row in rows if re.search(r'\bluu chuyen tien thuan\b', fold(row['label']))
                 and any('cash_flow' in occurrence['statement_types'] for occurrence in row['occurrences'])]
        assert flows and all(row['temporal_kind'] == 'duration' for row in flows)
        body = core.make_request('A clear source question', context)
        assert len(json.dumps(body, ensure_ascii=False).encode('utf8')) <= core.MAX_REQUEST_BYTES
        balances_checked += len(balances)
        documents_checked += 1
    assert documents_checked == 3 and balances_checked == 6
