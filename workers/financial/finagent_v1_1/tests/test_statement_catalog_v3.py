"""Source-only contrasts for scoped statement-label admission; no provider."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from finagent_statement_catalog_v3 import choose, verify_dependencies, DEPENDENCY_PINS
from finagent_statement_catalog_v2 import choose as frozen_choose
from finagent_statement_catalog_v2.lookup import _canonical_proof, _source_period, _title
from source_context_resolver_v1 import build_context_index, resolve_source_context
from source_metric_binding_v1 import metric_identity
from test_statement_catalog_v2 import document, question


PARENT = 'Chứng khoán đầu tư'
CHILD = 'Chứng khoán đầu tư sẵn sàng để bán'
OTHER = 'Tiền mặt'


def retitle(source, number, title, scope='separate'):
    """Change only synthetic canonical input, then reconstruct its contexts."""
    table = source.index['tables'][f'table-{number}']
    heading = source.index['registry'][f'title-{number}']
    heading['text'] = title
    heading['grounding']['range']['end'] = len(title)
    table['grounding']['range'] = {'start': len(title) + 1, 'end': len(title) + 1000}
    item = source.metadata['candidates'][f'chunk-{number}']
    item['scope'] = {'status': 'VERIFIED', 'value': scope}
    item['headings'][0]['phrase'] = metric_identity(title)
    item['headings'][0]['proof']['exact_quote'] = title
    source.index = build_context_index({'tables': list(source.index['tables'].values())},
        list(source.index['registry'].values()), {'source_document_id': 'source-synthetic'})
    return source


def note(source, number):
    return retitle(source, number, 'THUYẾT MINH BÁO CÁO TÀI CHÍNH RIÊNG\nTại ngày 30/06/2029')


def test_parent_and_child_with_different_values_admit_the_requested_row_table_without_picking_a_value():
    source = document([[PARENT, CHILD]])
    parent_id, child_id = 'table-0-1-2', 'table-0-2-2'
    assert source.index['registry'][parent_id]['text'] != source.index['registry'][child_id]['text']
    before = deepcopy(source.__dict__)
    parent = choose(source, question('dòng tổng ' + PARENT), (), resolve_source_context)['selection']
    child = choose(source, question(CHILD), (), resolve_source_context)['selection']
    assert parent['requested_labels'] == ['chung khoan dau tu']
    assert child['requested_labels'] == ['chung khoan dau tu san sang de ban']
    assert [w['metric']['source_id'] for w in parent['row_witnesses']] == ['table-0-1-0']
    assert [w['metric']['source_id'] for w in child['row_witnesses']] == ['table-0-2-0']
    assert parent['chunk_id'] == child['chunk_id'] == 'chunk-0'
    assert parent['financial_value_selected'] is child['financial_value_selected'] is False
    assert parent['atomic_operand_selected'] is child['atomic_operand_selected'] is False
    assert source.index['registry'][parent_id]['text'] not in json.dumps(parent)
    assert source.__dict__ == before


@pytest.mark.parametrize('prefix', ['Tổng ', 'Tổng cộng ', 'Toàn bộ '])
def test_longer_note_total_label_cannot_shadow_admitted_statement_label(prefix):
    source = note(document([[PARENT], [prefix + PARENT]]), 1)
    text = question('dòng ' + prefix + PARENT)
    assert frozen_choose(source, text, (), resolve_source_context)['selection'] is None
    result = choose(source, text, (), resolve_source_context)
    assert result['selection']['chunk_id'] == 'chunk-0'
    assert result['maximal_requested_labels'] == ['chung khoan dau tu']
    assert result['uncovered_requested_labels'] == []
    assert all(row['table_id'] != 'table-1' for row in result['table_coverage'])


def test_scope_mismatch_is_decided_before_maximal_reduction_and_never_supplies_coverage():
    source = retitle(document([[PARENT], ['Tổng ' + PARENT]]), 1,
        'BẢNG CÂN ĐỐI KẾ TOÁN HỢP NHẤT\nTại ngày 30/06/2029', 'consolidated')
    result = choose(source, question('Tổng ' + PARENT), (), resolve_source_context)
    assert result['selection']['table_id'] == 'table-0'
    assert result['maximal_requested_labels'] == ['chung khoan dau tu']
    assert choose(source, question(OTHER), (), resolve_source_context)['selection'] is None
    only_wrong_scope = retitle(document([[PARENT]]), 0,
        'BẢNG CÂN ĐỐI KẾ TOÁN HỢP NHẤT\nTại ngày 30/06/2029', 'consolidated')
    assert choose(only_wrong_scope, question(PARENT), (), resolve_source_context)['selection'] is None


@pytest.mark.parametrize('mode', ['currency_table', 'nonstatement', 'foreign_candidate', 'foreign_chunk', 'foreign_metric'])
def test_foreign_or_nonstatement_labels_cannot_shadow_the_valid_statement(mode):
    source = document([[PARENT], ['Tổng ' + PARENT]])
    if mode == 'currency_table':
        retitle(source, 1, 'BẢNG PHÂN TÍCH RỦI RO TIỀN TỆ RIÊNG\nTại ngày 30/06/2029')
    elif mode == 'nonstatement':
        note(source, 1)
    elif mode == 'foreign_candidate':
        source.metadata['candidates']['chunk-1']['source_document_id'] = 'foreign'
    elif mode == 'foreign_chunk':
        source.chunks[1]['source_document_id'] = 'foreign'
    else:
        source.index['registry']['table-1-1-0']['source_document_id'] = 'foreign'
    result = choose(source, question('Tổng ' + PARENT), (), resolve_source_context)
    assert result['selection']['table_id'] == 'table-0'
    assert result['maximal_requested_labels'] == ['chung khoan dau tu']


@pytest.mark.parametrize('labels', [[OTHER], [CHILD]])
def test_note_only_independent_or_specific_metrics_prevent_partial_coverage(labels):
    source = note(document([[PARENT], labels]), 1)
    requested = PARENT + ' và ' + labels[0] if labels == [OTHER] else labels[0]
    result = choose(source, question(requested), (), resolve_source_context)
    assert result['selection'] is None
    assert metric_identity(labels[0]) in result['uncovered_requested_labels']
    assert result['complete_candidate_count'] == 0


def test_multiple_criteria_and_dates_do_not_hide_a_note_only_metric():
    source = note(document([[PARENT], [OTHER]]), 1)
    text = question(PARENT + ' và ' + OTHER) + ' So với 31/12/2028, đơn vị Triệu VND.'
    result = choose(source, text, (), resolve_source_context)
    assert result['selection'] is None
    assert result['uncovered_requested_labels'] == ['tien mat']
    assert result['table_coverage'][0]['missing_labels'] == ['tien mat']
    wrong_scope = retitle(document([[PARENT], [OTHER]]), 1,
        'BẢNG CÂN ĐỐI KẾ TOÁN HỢP NHẤT\nTại ngày 30/06/2029', 'consolidated')
    assert choose(wrong_scope, text, (), resolve_source_context)['selection'] is None


def test_parent_and_child_requested_separately_both_require_period_coverage():
    source = document([[PARENT, CHILD]])
    text = question(PARENT + ' và ' + CHILD)
    selection = choose(source, text, (), resolve_source_context)['selection']
    assert selection['requested_labels'] == sorted(map(metric_identity, [PARENT, CHILD]))
    assert len(selection['row_witnesses']) == 2
    source.metadata['candidates']['chunk-0']['numeric_source_ids'].remove('table-0-1-2')
    assert choose(source, text, (), resolve_source_context)['selection'] is None


def test_genuine_longer_admitted_metric_still_dominates_its_substring():
    source = document([[PARENT, CHILD]])
    result = choose(source, question(CHILD), (), resolve_source_context)
    assert result['maximal_requested_labels'] == [metric_identity(CHILD)]
    source.metadata['candidates']['chunk-0']['numeric_source_ids'].remove('table-0-2-2')
    assert choose(source, question(CHILD), (), resolve_source_context)['selection'] is None


def test_note_total_of_a_parent_cannot_veto_a_requested_statement_child():
    source = note(document([[PARENT, CHILD], ['Tổng ' + PARENT]]), 1)
    result = choose(source, question('Tổng ' + CHILD), (), resolve_source_context)
    assert result['selection']['requested_labels'] == [metric_identity(CHILD)]
    assert result['uncovered_requested_labels'] == []


def test_excluded_note_metric_and_child_do_not_become_positive_requirements():
    source = note(document([[PARENT], [OTHER, CHILD]]), 1)
    text = question('dòng tổng ' + PARENT) + ', không lấy riêng ' + CHILD + ' và ' + OTHER
    result = choose(source, text, (), resolve_source_context)
    assert result['selection']['requested_labels'] == [metric_identity(PARENT)]
    assert result['uncovered_requested_labels'] == []


def test_duplicate_parent_detail_rows_keep_the_whole_table_and_all_witnesses():
    source = document([[PARENT, PARENT]])
    selection = choose(source, question(PARENT), (), resolve_source_context)['selection']
    assert selection['row_ambiguity'][metric_identity(PARENT)]['row_count'] == 2
    assert len(selection['row_witnesses']) == 2
    assert selection['metric'] is selection['period_cells'] is None
    assert selection['retrieval_unit'] == 'WHOLE_CANONICAL_TABLE_CHUNK'
    assert selection['atomic_operand_selected'] is selection['financial_value_selected'] is False


def test_two_competing_complete_tables_or_chunks_remain_ambiguous():
    source = document([[PARENT], [PARENT]])
    result = choose(source, question(PARENT), (), resolve_source_context)
    assert result['selection'] is None and result['complete_candidate_count'] == 2
    source = document([[PARENT]])
    source.chunks.append({**source.chunks[0], 'chunk_id': 'another'})
    source.metadata['candidates']['another'] = deepcopy(source.metadata['candidates']['chunk-0'])
    result = choose(source, question(PARENT), (), resolve_source_context)
    assert result['selection'] is None and result['complete_candidate_count'] == 2


def test_multi_metric_complete_and_partial_tables_require_all_requested_dates():
    source = document([[PARENT, OTHER], [PARENT]])
    text = question(PARENT + ' và ' + OTHER) + ' So với 31/12/2028.'
    selection = choose(source, text, (), resolve_source_context)['selection']
    assert selection['table_id'] == 'table-0'
    assert all(set(w['period_cells']) == {'2029-06-30', '2028-12-31'} for w in selection['row_witnesses'])
    source.metadata['candidates']['chunk-0']['numeric_source_ids'].remove('table-0-2-3')
    assert choose(source, text, (), resolve_source_context)['selection'] is None


def test_relative_headers_require_an_owned_canonical_current_date():
    source = document([[PARENT]], headers=['Chỉ tiêu', 'Mã số', 'Số cuối kỳ', 'Số đầu kỳ'])
    result = choose(source, question(PARENT), (), resolve_source_context)
    proof = result['selection']['row_witnesses'][0]['period_cells']['2029-06-30']
    assert proof['period_reason'] == 'CURRENT_END_COLUMN_PLUS_OWNED_STATEMENT_DATE'
    assert any(w['source_id'] == 'title-0' for w in proof['metadata_witnesses'])
    assert choose(source, question(PARENT, date='31/12/2028'), (), resolve_source_context)['selection'] is None
    source.index['registry']['title-0']['grounding']['range']['end'] -= 50
    assert choose(source, question(PARENT), (), resolve_source_context)['selection'] is None


@pytest.mark.parametrize('mode', ['contradicted', 'forged_quote', 'wrong_column', 'wrong_day'])
def test_period_contradictions_and_forged_verified_witnesses_are_never_repaired(mode):
    source = document([[PARENT]])
    def resolve(identity, index):
        state = deepcopy(resolve_source_context(identity, index))
        if mode == 'contradicted':
            state['period']['status'] = 'CONTRADICTED'
        elif mode == 'forged_quote':
            state['period']['witnesses'][-1]['exact_quote'] = '31/02/2029'
        elif mode == 'wrong_column':
            for proof in state['period']['witnesses']:
                if proof['kind'] == 'CANONICAL_COLUMN_HEADER':
                    other = index['registry']['table-0-0-3' if identity['col'] == 2 else 'table-0-0-2']
                    proof.update(source_unit_id=other['source_unit_id'], exact_quote=other['text'])
        else:
            state['period']['value']['period_end'] = '2030-06-30'
        return state
    assert choose(source, question(PARENT), (), resolve)['selection'] is None


def test_forged_feature_phrases_and_substring_quotes_cannot_replace_canonical_labels():
    source = document([[PARENT]])
    feature = source.metadata['candidates']['chunk-0']['metrics'][0]
    feature['phrase'] = OTHER
    feature['proof']['exact_quote'] = 'Chứng khoán'
    assert choose(source, question(OTHER), (), resolve_source_context)['selection'] is None
    assert choose(source, question('Chứng khoán'), (), resolve_source_context)['selection'] is None


def test_frozen_dependencies_and_whole_chunk_contract():
    assert verify_dependencies() == DEPENDENCY_PINS
    assert 'src/finagent_statement_catalog_v2/lookup.py' in DEPENDENCY_PINS
    selection = choose(document([[PARENT]]), question(PARENT), (), resolve_source_context)['selection']
    assert selection['retrieval_unit'] == 'WHOLE_CANONICAL_TABLE_CHUNK'
    assert 'score' not in selection and 'top_k' not in selection


def test_all_three_registered_sources_and_actual_parent_child_contrast():
    from finagent_pilot.retrieval import SourceDocument
    root = Path(__file__).resolve().parents[1]
    registrations = json.loads((root / 'configs/pilot_source_manifest.json').read_text(encoding='utf8'))
    checked, admitted_documents, contrasts, rescued_contrasts = 0, set(), [], []
    for document_id in registrations['documents']:
        source = SourceDocument(root, document_id)
        checked += 1
        # Input consists of registered source bundles only. Requests and
        # comparisons below are constructed from canonical labels and dates.
        for chunk_id, item in source.metadata['candidates'].items():
            table = source.index['tables'].get(item.get('table_id'))
            if item.get('source_type') != 'table' or table is None:
                continue
            heading = _title(source.index, table, item)
            if heading is None or heading['scope'] != 'separate':
                continue
            rows = []
            for feature in item.get('metrics', ()):
                proof = _canonical_proof(source.index, feature.get('proof'))
                if not proof:
                    continue
                sid = proof['source_id']
                located = source.index['cells'].get(sid)
                if located is None or located[0] != table['table_id']:
                    continue
                for numeric in item.get('numeric_source_ids', ()):
                    tid, cell = source.index['cells'][numeric]
                    if tid != table['table_id'] or cell['row'] != located[1]['row']:
                        continue
                    identity = {'candidate_id': numeric, 'source_document_id': source.source_document_id,
                        'table_id': tid, 'page': table['page'], 'row': cell['row'],
                        'col': cell['col'], 'value': cell['markdown']}
                    period = _source_period(source.index, table, cell, identity, resolve_source_context)
                    value = (period or {}).get('value') or {}
                    if value.get('period_kind') == 'instant':
                        rows.append((metric_identity(proof['quote']), value['period_end'], sid, numeric))
            for label, day, sid, numeric in rows:
                text = question('dòng tổng ' + label, '/'.join(reversed(day.split('-'))))
                result = choose(source, text, (), resolve_source_context)
                if result['selection'] and result['selection']['table_id'] == table['table_id']:
                    admitted_documents.add(document_id)
                # Parent and child names, source IDs, dates and unequal values
                # are discovered in the actual same canonical table.
                for child, child_day, child_sid, child_numeric in rows:
                    if (child == label or child_day != day or not child.startswith(label + ' ')
                            or source.index['registry'][numeric]['text'] == source.index['registry'][child_numeric]['text']):
                        continue
                    child_result = choose(source, question(child, '/'.join(reversed(day.split('-')))), (), resolve_source_context)
                    if not result['selection'] or not child_result['selection']:
                        continue
                    parent_ids = {w['metric']['source_id'] for w in result['selection']['row_witnesses']}
                    child_ids = {w['metric']['source_id'] for w in child_result['selection']['row_witnesses']}
                    if sid in parent_ids and child_sid in child_ids and parent_ids.isdisjoint(child_ids):
                        contrast = {'document_id': document_id, 'table_id': table['table_id'],
                            'parent_label_source_id': sid, 'parent_value_source_id': numeric,
                            'child_label_source_id': child_sid, 'child_value_source_id': child_numeric,
                            'day': day}
                        contrasts.append(contrast)
                        if frozen_choose(source, text, (), resolve_source_context)['selection'] is None:
                            rescued_contrasts.append(contrast)
        assert {entry['role'] for entry in source.access_log} <= {'chunks', 'registry', 'tables', 'document_manifest', 'pdf'}
    assert checked == 3 and admitted_documents == set(registrations['documents'])
    assert contrasts, 'Expected an actual canonical parent/child contrast with differing source values'
    assert rescued_contrasts, 'Expected a real parent/child contrast rescued from frozen V2 admission failure'
