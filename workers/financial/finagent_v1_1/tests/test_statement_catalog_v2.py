"""Source-only whole-table selection tests, with no generation/answer artifacts."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from finagent_statement_catalog_v2 import choose, verify_dependencies, DEPENDENCY_PINS
from finagent_statement_lane.lookup import choose as original_choose
from source_context_resolver_v1 import build_context_index, resolve_source_context
from source_metric_binding_v1 import metric_identity


def document(definitions=None, *, headers=None, title=None):
    definitions = definitions or [['Chứng khoán đầu tư', 'Chứng khoán đầu tư']]
    headers = headers or ['Chỉ tiêu', 'Mã số', '30/06/2029', '31/12/2028']
    title = title or 'BẢNG CÂN ĐỐI KẾ TOÁN RIÊNG\nTại ngày 30/06/2029'
    registry, tables, candidates, chunks = [], [], {}, []
    for number, labels in enumerate(definitions):
        tid, hid, chunk_id, page = f'table-{number}', f'title-{number}', f'chunk-{number}', number + 1
        registry.append({'source_unit_id': hid, 'source_document_id': 'source-synthetic',
            'source_type': 'heading', 'page': page, 'block_id': hid, 'text': title,
            'grounding': {'range': {'start': 0, 'end': len(title)}}})
        cells = []
        matrix = [headers, *[[label, str(row), str(100111 + row), str(200222 + row)]
                            for row, label in enumerate(labels, 1)]]
        for row, values in enumerate(matrix):
            for col, text in enumerate(values):
                identity = f'{tid}-{row}-{col}'
                cell = {'id': identity, 'row': row, 'col': col, 'rowspan': 1,
                        'colspan': 1, 'markdown': text}
                cells.append(cell)
                registry.append({'source_unit_id': identity, 'source_document_id': 'source-synthetic',
                    'source_type': 'table_cell', 'cell_id': identity, 'page': page, 'text': text,
                    'table': {'table_id': tid, 'row': row, 'col': col}})
        tables.append({'table_id': tid, 'page': page, 'cells': cells,
                       'grounding': {'range': {'start': len(title) + 1, 'end': len(title) + 1000}}})
        chunks.append({'chunk_id': chunk_id, 'source_type': 'table', 'source_document_id': 'source-synthetic',
                       'table_id': tid, 'page': page, 'content': 'Whole canonical table'})
        candidates[chunk_id] = {'source_type': 'table', 'status': 'VERIFIED', 'table_id': tid,
            'source_document_id': 'source-synthetic', 'page': page,
            'scope': {'status': 'VERIFIED', 'value': 'separate'},
            'headings': [{'phrase': metric_identity(title), 'proof': {'source_unit_id': hid,
                'kind': 'LOCAL_SOURCE_HEADING', 'exact_quote': title}}],
            'metrics': [{'phrase': metric_identity(label), 'proof': {'source_unit_id': f'{tid}-{row}-0',
                'kind': 'CANONICAL_ROW_LABEL', 'exact_quote': label}} for row, label in enumerate(labels, 1)],
            'numeric_source_ids': [f'{tid}-{row}-{col}' for row in range(1, len(labels) + 1) for col in (2, 3)]}
    index = build_context_index({'tables': tables}, registry, {'source_document_id': 'source-synthetic'})
    return SimpleNamespace(index=index, metadata={'candidates': candidates}, chunks=chunks)


def question(labels='Chứng khoán đầu tư', date='30/06/2029'):
    return f'Theo bảng cân đối kế toán riêng, {labels} tại ngày {date} là bao nhiêu?'


def test_duplicate_parent_detail_rows_admit_the_unique_whole_table_without_choosing_a_number():
    source = document()
    before = deepcopy(source.__dict__)
    old = original_choose(source, question(), (), resolve_source_context)
    assert old['selection'] is None
    result = choose(source, question(), (), resolve_source_context)
    selection = result['selection']
    assert selection['chunk_id'] == 'chunk-0' and selection['table_id'] == 'table-0'
    assert len(selection['row_witnesses']) == 2
    assert selection['row_ambiguity']['chung khoan dau tu']['row_count'] == 2
    assert selection['metric'] is None and selection['period_cells'] is None
    assert selection['atomic_operand_selected'] is False and selection['financial_value_selected'] is False
    assert '100112' not in json.dumps(result) and '100113' not in json.dumps(result)
    assert source.__dict__ == before


def test_two_explicit_metrics_admit_only_a_chunk_covering_both():
    labels = ['Tiền mặt', 'Tiền gửi tại Ngân hàng Nhà nước']
    source = document([labels])
    text = question(' và '.join(labels))
    assert original_choose(source, text, (), resolve_source_context)['selection'] is None
    selection = choose(source, text, (), resolve_source_context)['selection']
    assert selection['requested_labels'] == sorted(map(metric_identity, labels))
    assert len(selection['row_witnesses']) == 2 and selection['normalized_metric'] is None
    assert selection['atomic_operand_selected'] is False


@pytest.mark.parametrize('definitions', [
    [['Tiền mặt'], ['Tiền gửi tại Ngân hàng Nhà nước']],
    [['Tiền mặt', 'Tiền gửi tại Ngân hàng Nhà nước'], ['Tiền mặt', 'Tiền gửi tại Ngân hàng Nhà nước']],
])
def test_multiple_partial_or_complete_tables_remain_unselected(definitions):
    source = document(definitions)
    result = choose(source, question('Tiền mặt và Tiền gửi tại Ngân hàng Nhà nước'), (), resolve_source_context)
    assert result['selection'] is None


def test_unique_full_coverage_excludes_partial_table_candidates():
    labels = ['Tiền mặt', 'Tiền gửi tại Ngân hàng Nhà nước']
    source = document([labels, labels[:1]])
    result = choose(source, question(' và '.join(labels)), (), resolve_source_context)
    assert result['selection']['table_id'] == 'table-0'
    assert any(row['missing_labels'] for row in result['table_coverage'])


def test_every_requested_label_requires_each_requested_period_in_the_same_table():
    labels = ['Tiền mặt', 'Tiền gửi tại Ngân hàng Nhà nước']
    source = document([labels])
    item = source.metadata['candidates']['chunk-0']
    item['numeric_source_ids'].remove('table-0-2-2')
    result = choose(source, question(' và '.join(labels)), (), resolve_source_context)
    assert result['selection'] is None
    source = document([labels])
    text = question(' và '.join(labels)) + ' So với ngày 31/12/2028.'
    selection = choose(source, text, (), resolve_source_context)['selection']
    assert all(set(row['period_cells']) == {'2029-06-30', '2028-12-31'} for row in selection['row_witnesses'])


def test_more_specific_maximal_label_cannot_be_rescued_by_a_parent_row():
    source = document([['Chứng khoán', 'Chứng khoán đầu tư']])
    selection = choose(source, question(), (), resolve_source_context)['selection']
    assert selection['requested_labels'] == ['chung khoan dau tu']
    assert len(selection['row_witnesses']) == 1
    assert selection['row_witnesses'][0]['metric']['source_id'] == 'table-0-2-0'
    source.metadata['candidates']['chunk-0']['numeric_source_ids'].remove('table-0-2-2')
    assert choose(source, question(), (), resolve_source_context)['selection'] is None


def test_two_chunks_for_the_same_table_are_not_arbitrarily_ranked():
    source = document()
    source.chunks.append({**source.chunks[0], 'chunk_id': 'another-chunk'})
    source.metadata['candidates']['another-chunk'] = deepcopy(source.metadata['candidates']['chunk-0'])
    result = choose(source, question(), (), resolve_source_context)
    assert result['selection'] is None and result['complete_candidate_count'] == 2


def test_current_header_and_its_owned_title_prove_the_current_date_before_lookup():
    source = document(headers=['Chỉ tiêu', 'Mã số', 'Số cuối kỳ', 'Số đầu kỳ'])
    assert original_choose(source, question(), (), resolve_source_context)['selection'] is None
    selection = choose(source, question(), (), resolve_source_context)['selection']
    assert selection is not None
    for row in selection['row_witnesses']:
        proof = row['period_cells']['2029-06-30']
        assert proof['period_reason'] == 'CURRENT_END_COLUMN_PLUS_OWNED_STATEMENT_DATE'
        assert any(w['source_id'] == 'title-0' for w in proof['metadata_witnesses'])
        for witness in proof['metadata_witnesses']:
            assert witness['quote'] == source.index['registry'][witness['source_id']]['text']
            assert witness['source_document_id'] == 'source-synthetic'
    # A report's closing date cannot create an opening date operand.
    assert choose(source, question(date='31/12/2028'), (), resolve_source_context)['selection'] is None


@pytest.mark.parametrize('mode', ['missing_date', 'title_conflict', 'distant_title', 'foreign_document', 'forged_heading'])
def test_relative_current_header_cannot_be_grounded_in_an_unowned_conflicting_or_forged_title(mode):
    title = 'BẢNG CÂN ĐỐI KẾ TOÁN RIÊNG'
    if mode != 'missing_date':
        title += '\nTại ngày 30/06/2029'
    if mode == 'title_conflict':
        title += '\nTại ngày 31/12/2028'
    source = document(headers=['Chỉ tiêu', 'Mã số', 'Số cuối kỳ', 'Số đầu kỳ'], title=title)
    if mode == 'distant_title':
        source.index['registry']['title-0']['grounding']['range']['end'] -= 50
    elif mode == 'foreign_document':
        source.index['registry']['title-0']['source_document_id'] = 'other-document'
    elif mode == 'forged_heading':
        source.metadata['candidates']['chunk-0']['headings'][0]['proof']['exact_quote'] = 'Forged statement title'
    assert choose(source, question(), (), resolve_source_context)['selection'] is None


@pytest.mark.parametrize('mode', ['contradicted', 'forged_quote', 'wrong_column', 'wrong_day'])
def test_existing_period_contradiction_or_forged_verified_witness_is_not_repaired(mode):
    source = document()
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
    assert choose(source, question(), (), resolve)['selection'] is None


def test_literal_date_mismatch_scope_and_foreign_currency_source_stay_outside_admission():
    source = document()
    assert choose(source, question(date='29/06/2029'), (), resolve_source_context)['selection'] is None
    assert choose(source, question().replace('riêng', 'hợp nhất'), (), resolve_source_context)['selection'] is None
    assert choose(source, question() + ' Dùng bảng ngoại tệ USD.', (), resolve_source_context)['selection'] is None
    foreign = document(title='BẢNG PHÂN TÍCH RỦI RO TIỀN TỆ RIÊNG\nTại ngày 30/06/2029')
    assert choose(foreign, question(), (), resolve_source_context)['selection'] is None


def test_forged_metric_phrase_or_substring_quote_does_not_replace_the_full_canonical_label():
    source = document()
    for feature in source.metadata['candidates']['chunk-0']['metrics']:
        feature['phrase'] = 'Tiền mặt'
        feature['proof']['exact_quote'] = 'Chứng khoán'
    assert choose(source, question('Tiền mặt'), (), resolve_source_context)['selection'] is None
    assert choose(source, question('Chứng khoán'), (), resolve_source_context)['selection'] is None


def test_dependencies_are_pinned_and_no_retrieval_or_model_configuration_is_changed():
    assert verify_dependencies() == DEPENDENCY_PINS
    result = choose(document(), question(), (), resolve_source_context)
    assert result['selection']['retrieval_unit'] == 'WHOLE_CANONICAL_TABLE_CHUNK'
    assert 'score' not in result['selection'] and 'top_k' not in result['selection']


def test_actual_registered_sources_support_duplicate_labels_multi_metric_and_relative_current_headers():
    from finagent_pilot.retrieval import SourceDocument
    root = Path(__file__).resolve().parents[1]
    registrations = json.loads((root / 'configs/pilot_source_manifest.json').read_text(encoding='utf8'))
    checked, duplicate_tables, multi_metric_tables, relative_tables = 0, 0, 0, 0
    for document_id in registrations['documents']:
        source = SourceDocument(root, document_id)
        checked += 1
        # Construct questions only from complete canonical row labels and
        # source-owned column/title dates. No generation or answer artifacts.
        for chunk_id, item in source.metadata['candidates'].items():
            if item.get('source_type') != 'table' or item.get('status') != 'VERIFIED':
                continue
            table = source.index['tables'].get(item.get('table_id'))
            if table is None:
                continue
            from finagent_statement_catalog_v2.lookup import _title, _source_period
            heading = _title(source.index, table, item)
            if not heading or heading['scope'] != 'separate':
                continue
            current_rows = []
            for feature in item.get('metrics', ()):
                sid = feature['proof']['source_unit_id']
                located = source.index['cells'].get(sid)
                if located is None or located[0] != table['table_id']:
                    continue
                label = source.index['registry'][sid]['text']
                row = located[1]['row']
                values = [numeric for numeric in item['numeric_source_ids']
                          if source.index['cells'][numeric][1]['row'] == row]
                for numeric in values:
                    cell = source.index['cells'][numeric][1]
                    identity = {'candidate_id': numeric, 'source_document_id': source.source_document_id,
                        'table_id': table['table_id'], 'page': table['page'], 'row': row,
                        'col': cell['col'], 'value': cell['markdown']}
                    period = _source_period(source.index, table, cell, identity, resolve_source_context)
                    value = (period or {}).get('value') or {}
                    if value.get('period_kind') == 'instant':
                        current_rows.append((label, value['period_end'], period.get('reason')))
            by_label = {}
            for label, day, reason in current_rows:
                by_label.setdefault((metric_identity(label), day), []).append((label, reason))
            # Exercise duplicate-row labels before a simpler unique row can
            # satisfy this table's source-only smoke check.
            for (label, day), matches in sorted(by_label.items(), key=lambda pair: len(pair[1]), reverse=True):
                text = question(label, '/'.join(reversed(day.split('-'))))
                result = choose(source, text, (), resolve_source_context)
                if result['selection'] and result['selection']['table_id'] == table['table_id']:
                    if len(matches) > 1:
                        duplicate_tables += 1
                    if any(reason == 'CURRENT_END_COLUMN_PLUS_OWNED_STATEMENT_DATE' for _, reason in matches):
                        relative_tables += 1
                    break
            distinct = list(dict.fromkeys((metric_identity(label), day) for label, day, _ in current_rows))
            if len(distinct) >= 2:
                (first, day), second = distinct[0], next((pair for pair in distinct[1:]
                    if pair[1] == distinct[0][1] and pair[0] != distinct[0][0]), distinct[0])
                if first != second[0]:
                    result = choose(source, question(first + ' và ' + second[0], '/'.join(reversed(day.split('-')))), (), resolve_source_context)
                    if result['selection'] and result['selection']['table_id'] == table['table_id']:
                        multi_metric_tables += 1
    assert checked == 3
    assert duplicate_tables >= 1 and multi_metric_tables >= 3 and relative_tables >= 1, (
        duplicate_tables, multi_metric_tables, relative_tables)
