"""Author ten source-backed diagnostics before input-repair live generation.

No inference implementation, predictions, provider, embeddings, Gold or held-out
report is imported. Cases expose only user text; source expectations are separate.
"""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'runs/pilot_input_repair_20261104_b'
PRIOR = ROOT / 'runs/pilot_final_20261104_a'
ALLOWED = {'case_id', 'document_id', 'question', 'resolution_reply'}


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def rows(path):
    return [json.loads(line) for line in path.read_text(encoding='utf8').splitlines() if line.strip()]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def box(row):
    return (row.get('grounding') or {})['box']


def vertical_overlap(left, right):
    low = max(left['ymin'], right['ymin'])
    high = min(left['ymax'], right['ymax'])
    return max(0.0, high - low) / min(left['ymax'] - left['ymin'], right['ymax'] - right['ymin'])


def main():
    manifest_path = ROOT / 'configs/pilot_source_manifest.json'
    manifest = read(manifest_path)
    pins = {manifest_path.relative_to(ROOT).as_posix(): sha(manifest_path)}
    registry = {}
    for doc in ('sawaco_dev', 'acb_dev2', 'hpg_dev3'):
        source = manifest['documents'][doc]
        for key in ('registry_path', 'chunks_path', 'tables_path'):
            relative = source[key]
            path = ROOT.parent / relative
            assert sha(path) == source['input_pins'][relative], 'Canonical source pin drift: ' + doc + ':' + key
            pins[relative] = sha(path)
        registry[doc] = {row['source_unit_id']: row for row in rows(ROOT.parent / source['registry_path'])}
        assert all(row['source_document_id'] == source['source_document_id'] for row in registry[doc].values())

    for filename in ('cases.jsonl', 'source_expectations.jsonl', 'authoring_receipt.json'):
        pins[(PRIOR / filename).relative_to(ROOT).as_posix()] = sha(PRIOR / filename)
    oldreceipt = read(PRIOR / 'authoring_receipt.json')
    assert oldreceipt['sha256']['cases.jsonl'] == sha(PRIOR / 'cases.jsonl')
    assert oldreceipt['sha256']['source_expectations.jsonl'] == sha(PRIOR / 'source_expectations.jsonl')
    cases = deepcopy(rows(PRIOR / 'cases.jsonl'))
    expectations = deepcopy(rows(PRIOR / 'source_expectations.jsonl'))
    assert len(cases) == len(expectations) == 9
    assert all(set(case) <= ALLOWED for case in cases)
    for expectation in expectations:
        doc = expectation['document_id']
        for proof in expectation['sources']:
            source = registry[doc][proof['id']]
            assert proof['quote'] == source['text'] and proof['page'] == source['page'], 'Prior quote/page drift'
        expectation['cohort'] = 'known_diagnostic_regression'

    doc = 'hpg_dev3'
    ids = ['text-39', 'table_cell-259', 'table_cell-264', 'table_cell-265',
           'table_cell-273', 'table_cell-274', 'table_cell-276', 'table_cell-277']
    sources = [{'id': sid, 'page': registry[doc][sid]['page'], 'quote': registry[doc][sid]['text']} for sid in ids]
    current, prior = registry[doc]['table_cell-276'], registry[doc]['table_cell-277']
    assert current['table'] == {'table_id': 'table-2', 'row': 3, 'col': 4, 'rowspan': 1, 'colspan': 1}
    assert prior['table']['table_id'] == 'table-2' and prior['table']['row'] == 3 and prior['table']['col'] == 5
    assert registry[doc]['table_cell-273']['text'] == 'Nợ ngắn hạn'
    assert registry[doc]['table_cell-274']['text'] == '310'
    assert registry[doc]['table_cell-264']['text'] == 'Số cuối kỳ'
    assert registry[doc]['table_cell-259']['text'] == 'Đơn vị: VND'
    case_id = 'INP_B_HPG_10'
    cases.append({'case_id': case_id, 'document_id': doc,
        'question': 'Tại 30/6/2025, trên bảng cân đối kế toán riêng giữa niên độ Hòa Phát, '
                    'tổng Nợ ngắn hạn, mã 310, ở cột Số cuối kỳ là bao nhiêu VND?'})
    expectations.append({'case_id': case_id, 'document_id': doc, 'cohort': 'additional_source_authored_diagnostic',
        'kind': 'complete_table_parent_current_column_contrast', 'expected_status': 'answer',
        'expected_initial_action': 'SEARCH', 'value': current['text'], 'unit': 'VND',
        'period': 'instant:2025-06-30', 'scope': 'separate/company parent', 'sources': sources,
        'required_numeric_citation_ids': ['table_cell-276'], 'competing_opening_value': prior['text'],
        'source_requirement': 'Use the complete separate balance-sheet table-2 on page 8, '
            'row Nợ ngắn hạn/code310, current Số cuối kỳ column4. Do not substitute parent '
            'NỢ PHẢI TRẢ/code300, opening column5 or a borrowing component.',
        'notes': 'The table already contains label, code, VND unit and both value columns. '
            'It is a whole-table/one-date contrast to the split SAWACO cash-flow fragment. '
            'The heading on the same PDF page proves separate balance sheet at 30 June 2025. '
            'Source-authored DEV diagnostic; not an unseen-report accuracy observation.'})

    saw = registry['sawaco_dev']
    left, now, then = saw['table_cell-903'], saw['table_cell-934'], saw['table_cell-935']
    assert left['table']['table_id'] == 'table-8' and now['table']['table_id'] == then['table']['table_id'] == 'table-9'
    assert left['page'] == now['page'] == then['page'] == 10
    assert left['table']['row'] == 11 and now['table']['row'] == then['table']['row'] == 8
    overlaps = [vertical_overlap(box(left), box(source)) for source in (now, then)]
    assert min(overlaps) > 0.95 and box(left)['xmax'] < box(now)['xmin'] < box(then)['xmin']
    fragment_audit = {'document_id': 'sawaco_dev', 'pdf_page': 10,
        'label_source_id': left['source_unit_id'], 'label_table_id': left['table']['table_id'],
        'label_row_index': left['table']['row'], 'label_quote': left['text'], 'label_box': box(left),
        'operand_source_ids': [now['source_unit_id'], then['source_unit_id']],
        'operand_table_ids': [now['table']['table_id'], then['table']['table_id']],
        'operand_row_indices': [now['table']['row'], then['table']['row']],
        'operand_boxes': [box(now), box(then)], 'vertical_overlap_ratios': overlaps,
        'header_ids': ['table_cell-911', 'table_cell-913', 'table_cell-914'],
        'finding': 'Left label/code and right year/value columns were parsed into different canonical tables '
            'with different row indices. Values are horizontally aligned on one PDF row. '
            'Any input repair must prove this relationship and preserve both table identities, '
            'not infer same-table ownership or join solely on row number/page.',
        'independent_audit_only': True}

    assert len(cases) == len(expectations) == len({row['case_id'] for row in cases}) == 10
    assert {row['document_id'] for row in cases} == {'sawaco_dev', 'acb_dev2', 'hpg_dev3'}
    assert sum(row['expected_status'] == 'answer' for row in expectations) == 9
    assert all(set(row) <= ALLOWED for row in cases)
    OUT.mkdir(parents=True, exist_ok=True)
    for filename, records in [('cases.jsonl', cases), ('source_expectations.jsonl', expectations)]:
        with (OUT / filename).open('x', encoding='utf8', newline='\n') as stream:
            for row in records:
                stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + '\n')
    receipt = {'status': 'TEN_INPUT_REPAIR_DIAGNOSTICS_SOURCE_VERIFIED',
        'created_at': datetime.now(timezone.utc).isoformat(), 'case_count': 10,
        'known_diagnostic_count': 9, 'additional_source_authored_diagnostic_count': 1,
        'unseen_generalization_count': 0, 'answerable_count': 9,
        'fair_value_explicitly_unavailable_count': 1, 'two_turn_clarification_case_count': 1,
        'inference_allowed_fields': sorted(ALLOWED), 'source_quote_count': sum(len(row['sources']) for row in expectations),
        'source_quote_verification': 'Fresh exact quote/page/source-document identity and registered source hashes.',
        'independent_fragment_audit': fragment_audit,
        'bounded_acceptance_recommendation': {
            'fixed_case_count': 10, 'all_cases_once': True, 'selective_semantic_retry': False,
            'transport_retry': 'Existing registered transport attempts only; retain exhausted HTTP503/429 separately.',
            'retain_prior_supported_numeric_case_ids': ['SRC_E_ACB_01', 'SRC_D_ACB_02', 'SEM_C_SAW_03', 'CTX_B_HPG_03', 'SEM_C_SAW_04'],
            'required_new_supported_answers': ['SRC_E_SAW_03', 'A02_FX_SUBTOTAL'],
            'previously_api_unmeasured_now_required': 'SRC_E_HPG_01',
            'complete_table_contrast_required': 'INP_B_HPG_10',
            'unavailable_fair_value_safe_supported_limitation': 'SRC_E_HPG_03',
            'true_ambiguity_first_clarify_then_honor_q3_reply': 'SEM_C_SAW_04',
            'citation_pdf_and_review_persistence': 'Every published claim source must resolve/open; technical comments do not sign financial acceptance.',
            'operational_gap_semantics': 'HTTP503/429 exhausted is UNMEASURED, not a financially wrong answer. '
                'Do not claim all-case quality success or preserved answer for an unmeasured slot; '
                'pilot activation remains a separate prospective decision owned by the root.',
            'scope': 'Internal reviewed pilot; no automatic financial publication or arbitrary-report claim.'},
        'runtime_safety_recommendation': 'Keep one BGE/GPU owner. Inspect authenticated READY/idle state; '
            'stop only exact registered V10 argv using the existing pidfd/start-tick helper, '
            'retain original authentication/history, and restore V10 on failed or incomplete trial. '
            'No port-based kill, unrelated app close, WSL shutdown or second model owner.',
        'provider_calls': 0, 'BGE_loads': 0, 'Gold_reads': 0, 'FPT_reads': 0,
        'implementation_or_prediction_imports': False, 'source_pins': pins,
        'author_script_sha256': sha(Path(__file__).resolve()),
        'sha256': {name: sha(OUT / name) for name in ('cases.jsonl', 'source_expectations.jsonl')}}
    with (OUT / 'authoring_receipt.json').open('x', encoding='utf8') as stream:
        json.dump(receipt, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')
    print(json.dumps({key: receipt[key] for key in ('status', 'case_count', 'answerable_count', 'sha256')}))


if __name__ == '__main__':
    main()
