"""Author the nine bounded diagnostic cases from immutable questions/sources.

Inference sees only case_id/document_id/question/resolution_reply. Expectations
are separate and every quote is freshly read from the canonical registry.
No tested implementation, provider, BGE, prediction, Gold or held-out data load.
"""
import ast
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'runs/pilot_final_20261104_a'


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def rows(path):
    return [json.loads(line) for line in path.read_text(encoding='utf8').splitlines()]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def number(value):
    value = value.strip()
    negative = value.startswith('(') and value.endswith(')')
    result = Decimal(value.strip('()').replace('.', '').replace(',', '.'))
    return -result if negative else result


def formatted(value):
    return f'{int(value):,}'.replace(',', '.')


def main():
    manifest_path = ROOT / 'configs/pilot_source_manifest.json'
    manifest = read(manifest_path)
    registries, input_pins = {}, {manifest_path.relative_to(ROOT).as_posix(): sha(manifest_path)}
    for doc in ('sawaco_dev', 'acb_dev2', 'hpg_dev3'):
        path = ROOT.parent / manifest['documents'][doc]['registry_path']
        expected = manifest['documents'][doc]['input_pins'][manifest['documents'][doc]['registry_path']]
        assert sha(path) == expected, 'Canonical registry pin drift: ' + doc
        registries[doc] = {row['source_unit_id']: row for row in rows(path)}
        input_pins[manifest['documents'][doc]['registry_path']] = sha(path)

    bundles = {}
    for name, directory in [('c5', 'source_catalog_v5_20261104_a'),
                            ('c4', 'source_catalog_v4_20261103_d'),
                            ('sem', 'query_semantics_source_20261103_c'),
                            ('ctx', 'statement_context_20261103_b')]:
        bundle = {}
        for filename in ('cases.jsonl', 'source_expectations.jsonl'):
            path = ROOT / 'runs' / directory / filename
            input_pins[path.relative_to(ROOT).as_posix()] = sha(path)
            bundle[filename] = {row['case_id']: row for row in rows(path)}
        bundles[name] = bundle

    cases, expectations = [], []

    def proofs(doc, identities):
        result = []
        for identity in identities:
            row = registries[doc][identity]
            assert row['source_document_id'] == manifest['documents'][doc]['source_document_id']
            assert row['text'].strip()
            result.append({'id': identity, 'page': row['page'], 'quote': row['text']})
        return result

    def clone(bundle_name, identity):
        bundle = bundles[bundle_name]
        oldcase = bundle['cases.jsonl'][identity]
        case = {key: deepcopy(value) for key, value in oldcase.items()
                if key in ('case_id', 'document_id', 'question', 'resolution_reply')}
        expectation = deepcopy(bundle['source_expectations.jsonl'][identity])
        expectation['document_id'] = case['document_id']
        for proof in expectation['sources']:
            row = registries[case['document_id']][proof['id']]
            assert proof['quote'].strip() in row['text'].strip(), 'Prior source quote drift'
        expectation['sources'] = proofs(case['document_id'], [p['id'] for p in expectation['sources']])
        cases.append(case)
        expectations.append(expectation)
        return expectation

    for identity in ('SRC_E_SAW_03', 'SRC_E_HPG_01', 'SRC_E_HPG_03', 'SRC_E_ACB_01'):
        clone('c5', identity)
    clone('c4', 'SRC_D_ACB_02')  # Parent request; child retained as source contrast.

    primary_script = ROOT / 'scripts/run_primary_scope_live_v1.py'
    input_pins[primary_script.relative_to(ROOT).as_posix()] = sha(primary_script)
    tree = ast.parse(primary_script.read_text(encoding='utf8'))
    contrasts = next(ast.literal_eval(node.value) for node in tree.body
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name)
            and target.id == 'CONTRAST' for target in node.targets))
    fx = next(item for item in contrasts if item[0] == 'A02_FX_SUBTOTAL')
    cases.append({'case_id': fx[0], 'document_id': 'acb_dev2', 'question': fx[2]})
    expectations.append({'case_id': fx[0], 'document_id': 'acb_dev2',
        'kind': 'explicit_foreign_currency_note_subtotal', 'expected_status': 'answer',
        'value': registries['acb_dev2']['table_cell-3583']['text'], 'unit': 'Triệu VND',
        'period': 'instant:2025-06-30', 'scope': 'separate; currency-risk foreign-currency subset',
        'sources': proofs('acb_dev2', ['text-394', 'text-395', 'table_cell-3555',
            'table_cell-3557', 'table_cell-3564', 'table_cell-3565', 'table_cell-3575',
            'table_cell-3576', 'table_cell-3583']),
        'required_numeric_citation_ids': ['table_cell-3583'],
        'source_requirement': 'Use the currency-risk table, row Tiền gửi tại Ngân hàng Nhà nước, '
            'foreign-currency Tổng cộng column. The full face-statement deposit total is a different scope.',
        'notes': 'The explicit foreign-currency subtotal is valid requested evidence. The unit, date, '
            'row and total-column identity are proved by canonical table-99 cells.'})
    clone('sem', 'SEM_C_SAW_03')
    clone('ctx', 'CTX_B_HPG_03')

    original = bundles['sem']['cases.jsonl']['SEM_C_SAW_04']
    resolution = ('Mình chọn riêng quý III năm 2025, từ 01/07/2025 đến 30/09/2025; '
                  'không lấy lũy kế chín tháng.')
    cases.append({'case_id': original['case_id'], 'document_id': original['document_id'],
                  'question': original['question'], 'resolution_reply': resolution})
    expectations.append({'case_id': original['case_id'], 'document_id': original['document_id'],
        'kind': 'true_expense_ambiguous_then_confirmed_quarter', 'expected_status': 'answer',
        'expected_initial_action': 'CLARIFY', 'expected_after_resolution_action': 'SEARCH',
        'value': registries['sawaco_dev']['table_cell-655']['text'], 'unit': 'VNĐ',
        'period': 'duration:2025-07-01/2025-09-30', 'scope': 'separate/company parent',
        'sources': proofs('sawaco_dev', ['text-17', 'text-18', 'table_cell-588', 'table_cell-589',
            'table_cell-592', 'table_cell-594', 'table_cell-652', 'table_cell-653',
            'table_cell-655', 'table_cell-657']),
        'required_numeric_citation_ids': ['table_cell-655'],
        'competing_year_to_date_value': registries['sawaco_dev']['table_cell-657']['text'],
        'source_requirement': 'The original end date does not choose Q3 or year-to-date. Ask before '
            'retrieval, then preserve the authored explicit Q3 user resolution. Use financial expense '
            'code 22, Quý này/Năm nay column 3; do not use cumulative/Năm nay column 5.',
        'notes': 'Canonical table-5 row 10 has Q3 current 23.177.340.000 and nine-month current '
            '64.381.500.000. The report heading identifies Q3/2025; both column headers and the VNĐ '
            'unit are included. This is an answerable two-turn case, not an ambiguity defect.'})

    # Independently recompute requested differences from canonical numeric cells.
    byid = {row['case_id']: row for row in expectations}
    saw = registries['sawaco_dev']
    acb = registries['acb_dev2']
    assert byid['SRC_E_SAW_03']['value'] == [saw['table_cell-934']['text'],
        saw['table_cell-935']['text'], formatted(number(saw['table_cell-934']['text']) - number(saw['table_cell-935']['text']))]
    assert byid['SRC_E_ACB_01']['value'] == [acb['table_cell-2903']['text'],
        acb['table_cell-2904']['text'], formatted(number(acb['table_cell-2903']['text']) - number(acb['table_cell-2904']['text']))]
    for expectation in expectations:
        if isinstance(expectation['value'], str):
            assert expectation['value'] in [registries[expectation['document_id']][identity]['text']
                for identity in expectation['required_numeric_citation_ids']]
    assert len(cases) == len(expectations) == len({case['case_id'] for case in cases}) == 9
    assert sum(row['expected_status'] == 'answer' for row in expectations) == 8
    assert sum(row['expected_status'] == 'refusal' and row['value'] is None for row in expectations) == 1
    assert all(set(case) <= {'case_id', 'document_id', 'question', 'resolution_reply'} for case in cases)
    OUT.mkdir(exist_ok=True)
    for filename, records in [('cases.jsonl', cases), ('source_expectations.jsonl', expectations)]:
        with (OUT / filename).open('x', encoding='utf8', newline='\n') as stream:
            for record in records:
                stream.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + '\n')
    receipt = {'status': 'BOUNDED_NINE_DIAGNOSTIC_CASES_SOURCE_VERIFIED',
        'created_at': datetime.now(timezone.utc).isoformat(), 'case_count': 9,
        'answerable_count': 8, 'fair_value_explicitly_unavailable_count': 1,
        'two_turn_clarification_case_count': 1, 'fresh_case_count': 0,
        'scope': 'Known diagnostic questions and one authored explicit resolution in three DEV reports; '
                 'no fresh or held-out generalization claim.',
        'inference_allowed_fields': ['case_id', 'document_id', 'question', 'resolution_reply'],
        'source_quote_verification': 'Fresh canonical registry reads, exact source-document identity '
            'and registered registry hashes; copied expectations checked against these sources.',
        'proof_count': sum(len(row['sources']) for row in expectations),
        'new_resolution_numeric_source_id': 'table_cell-655',
        'provider_calls': 0, 'BGE_loads': 0, 'Gold_reads': 0, 'FPT_reads': 0,
        'implementation_or_prediction_imports': False, 'input_pins': input_pins,
        'author_script_sha256': sha(Path(__file__).resolve()),
        'sha256': {filename: sha(OUT / filename) for filename in ('cases.jsonl', 'source_expectations.jsonl')}}
    with (OUT / 'authoring_receipt.json').open('x', encoding='utf8') as stream:
        json.dump(receipt, stream, ensure_ascii=False, indent=2)
    print(json.dumps({key: receipt[key] for key in ('status', 'case_count', 'answerable_count',
        'fair_value_explicitly_unavailable_count', 'sha256')}, ensure_ascii=True))


if __name__ == '__main__':
    main()
