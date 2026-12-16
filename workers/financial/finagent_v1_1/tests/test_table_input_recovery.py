"""Source-only split-table recovery; no provider, model, Gold or PDF parsing."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from citation_contract_v1 import _source_record
from finagent_pilot.retrieval import SourceDocument
from finagent_table_input_recovery import enrich, recoveries, _hash
from source_id_contract_v1 import parse_id_answer, validate_prepared_input

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope='module')
def documents():
    return {doc: SourceDocument(ROOT, doc) for doc in ('sawaco_dev', 'acb_dev2', 'hpg_dev3')}


def prepared(document, tid, question='Cho biết chỉ tiêu trong bảng đã chọn.'):
    source = _source_record(document.index['registry'][tid], origin_chunk_ids=['synthetic_source_fixture'],
                            manifest_pdf=document.manifest['pdf'])
    payload = {'source_document_id': document.index['source_document_id'], 'question': question,
        'evidence_top5': [{'evidence_id': tid, 'page': source['page'], 'text': source['text']}],
        'citation_index': [{'source_id': tid, 'text': source['text']}]}
    return {'source_document_id': document.index['source_document_id'], 'source_catalog': {tid: source},
        'evidence_payload': payload, 'context_sha256': _hash(payload),
        'source_catalog_sha256': _hash({tid: source}), 'user_prompt': 'Source fixture',
        'plain_user_prompt': 'Source fixture'}


def copied(document):
    return SimpleNamespace(index=deepcopy(document.index), manifest=deepcopy(document.manifest))


def change_cell(document, tid, sid, *, text=None, box=None):
    t = document.index['tables'][tid]
    c = next(c for c in t['cells'] if c['id'] == sid)
    r = document.index['registry'][sid]
    if text is not None:
        old = c['markdown']
        c['markdown'] = r['text'] = text
        t['markdown'] = t['markdown'].replace(old, text, 1)
        document.index['registry'][tid]['text'] = t['markdown']
    if box is not None:
        c['grounding']['box'] = deepcopy(box)
        r['grounding']['box'] = deepcopy(box)


def test_actual_fragment_restores_values_and_keeps_both_canonical_ids(documents):
    d = documents['sawaco_dev']
    old = prepared(d, 'table-8')
    snapshot = deepcopy(old)
    result = enrich(d, old)
    assert old == snapshot
    assert result['evidence_payload']['evidence_top5'] == old['evidence_payload']['evidence_top5']
    pair = result['evidence_payload']['table_fragment_recovery']['groups'][0]
    assert pair['table_source_ids'] == ['table-8', 'table-9']
    assert pair['synthetic_merged_table_created'] is False
    link = next(link for link in pair['aligned_rows'] if 'table_cell-934' in link['value_source_ids'])
    assert link['label_source_ids'] == ['table_cell-903', 'table_cell-904']
    assert link['label_table_row'] == 11 and link['value_table_row'] == 8
    for sid in ('table-9', 'table_cell-934', 'table_cell-935', 'table_cell-913', 'text-37'):
        source = result['source_catalog'][sid]
        canonical = d.index['registry'][sid]
        assert source['text'] == canonical['text']
        assert source['grounding'] == canonical['grounding']
    assert result['source_catalog']['table_cell-934']['table_id'] == 'table-9'
    assert result['source_catalog']['table_cell-934']['row'] == 8
    assert result['source_catalog']['table_cell-934']['text'] == '40.099.767.635'
    assert result['source_catalog']['table_cell-935']['text'] == '(27.097.973.854)'
    validate_prepared_input(result)
    assert enrich(d, result) == result


def test_relative_year_headers_use_shared_source_title_not_question(documents):
    d = documents['sawaco_dev']
    result = enrich(d, prepared(d, 'table-8', question='Cho biết số theo năm 2039, đơn vị USD.'))
    current = result['source_context_states']['table_cell-934']['period']
    prior = result['source_context_states']['table_cell-935']['period']
    assert current['status'] == prior['status'] == 'VERIFIED'
    assert current['value']['period_end'] == '2025-09-30'
    assert prior['value']['period_end'] == '2024-09-30'
    assert any(p['source_unit_id'] == 'text-28' for p in current['witnesses'])
    policy = result['evidence_payload']['table_fragment_recovery']['groups'][0]['accounting_currency_policy']
    assert policy['source_id'] == 'text-37'
    assert policy['table_scale_or_column_unit_asserted'] is False
    assert result['source_context_states']['table_cell-934']['unit']['status'] == 'UNRESOLVED'


@pytest.mark.parametrize('doc,tid', [('sawaco_dev', 'table-5'), ('acb_dev2', 'table-4'), ('hpg_dev3', 'table-0')])
def test_complete_tables_remain_exactly_unchanged(documents, doc, tid):
    d = documents[doc]
    p = prepared(d, tid)
    assert enrich(d, p) == p


@pytest.mark.parametrize('mutation', ['different_parent', 'different_page', 'overlapping_boxes',
    'misaligned_value', 'own_right_labels', 'left_complete_values', 'left_short_noncode_values', 'conflicting_quarter',
    'conflicting_scope', 'cross_document', 'canonical_text_drift'])
def test_conflicts_fail_closed_without_same_page_guess(documents, mutation):
    d = copied(documents['sawaco_dev'])
    if mutation == 'different_parent':
        d.index['registry']['table-9']['source_origin']['json_path'] = '$.children[99].children[4]'
    elif mutation == 'different_page':
        d.index['tables']['table-9']['page'] += 1
    elif mutation == 'overlapping_boxes':
        for node in (d.index['tables']['table-9'], d.index['registry']['table-9']):
            node['grounding']['box']['xmin'] = .4
    elif mutation == 'misaligned_value':
        box = deepcopy(d.index['registry']['table_cell-934']['grounding']['box'])
        box['ymin'], box['ymax'] = .6, .62
        change_cell(d, 'table-9', 'table_cell-934', box=box)
    elif mutation == 'own_right_labels':
        change_cell(d, 'table-9', 'table_cell-915', text='Chỉ tiêu của một bảng độc lập')
    elif mutation == 'left_complete_values':
        change_cell(d, 'table-8', 'table_cell-890', text='123456789')
    elif mutation == 'left_short_noncode_values':
        change_cell(d, 'table-8', 'table_cell-884', text='Tỷ lệ (%)')
    elif mutation == 'conflicting_quarter':
        d.index['contexts']['table-9']['quarters'] = {(2, 2025)}
    elif mutation == 'conflicting_scope':
        d.index['contexts']['table-9']['scope'] = 'consolidated'
    elif mutation == 'cross_document':
        d.index['registry']['table_cell-934']['source_document_id'] = 'different-document'
    elif mutation == 'canonical_text_drift':
        d.index['registry']['table_cell-934']['text'] = '999'
    assert recoveries(d.index, {'table-8'}) == []
    p = prepared(d, 'table-8')
    assert enrich(d, p) == p


def test_ambiguous_second_sibling_cannot_be_chosen_by_order(documents):
    d = copied(documents['sawaco_dev'])
    t = deepcopy(d.index['tables']['table-9'])
    t['table_id'] = 'table-shadow'
    source = deepcopy(d.index['registry']['table-9'])
    source['source_unit_id'] = source['block_id'] = 'table-shadow'
    source['table']['table_id'] = 'table-shadow'
    d.index['registry']['table-shadow'] = source
    for cell in t['cells']:
        old = cell['id']
        cell['id'] = old + '-shadow'
        r = deepcopy(d.index['registry'][old])
        r['source_unit_id'] = r['cell_id'] = cell['id']
        r['block_id'] = r['table']['table_id'] = 'table-shadow'
        d.index['registry'][cell['id']] = r
        d.index['cells'][cell['id']] = ('table-shadow', cell)
    d.index['tables']['table-shadow'] = t
    d.index['contexts']['table-shadow'] = deepcopy(d.index['contexts']['table-9'])
    assert recoveries(d.index, {'table-8'}) == []


def test_no_hardcoded_metric_or_company_required(documents):
    d = copied(documents['sawaco_dev'])
    change_cell(d, 'table-8', 'table_cell-903', text='Khoản mục tự nhiên của doanh nghiệp mới')
    result = enrich(d, prepared(d, 'table-8', question='Câu hỏi của một công ty khác.'))
    assert result['source_catalog']['table_cell-903']['text'] == 'Khoản mục tự nhiên của doanh nghiệp mới'
    assert result['source_catalog']['table_cell-934']['text'] == '40.099.767.635'


def test_contract_accepts_canonical_added_ids_but_keeps_invalid_ids_invalid(documents):
    d = documents['sawaco_dev']
    result = enrich(d, prepared(d, 'table-8'))
    valid = {'status': 'ANSWER', 'claims': [{'text': 'Các ô nguồn được dẫn.',
        'source_ids': ['table_cell-903', 'table_cell-934', 'table_cell-935']}]}
    assert parse_id_answer(valid, result)['status'] == 'ANSWER_DRAFT'
    valid['claims'][0]['source_ids'].append('not-in-input')
    assert parse_id_answer(valid, result)['status'] == 'CITATION_INVALID_DRAFT'


def test_document_and_prepared_hash_conflicts_raise(documents):
    d = documents['sawaco_dev']
    p = prepared(d, 'table-8')
    p['source_catalog']['table-8']['text'] += ' drift'
    with pytest.raises(ValueError):
        enrich(d, p)
    p = prepared(d, 'table-8')
    foreign = copied(d)
    foreign.index['source_document_id'] = 'different-doc'
    with pytest.raises(ValueError, match='DOCUMENT_IDENTITY'):
        enrich(foreign, p)
