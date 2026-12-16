"""Freeze nine prospective DEV cases from pinned registry evidence only.

No candidate, prediction, provider, Gold, or FPT inputs are imported or opened.
All three artifacts are created exclusively by this script; existing artifacts
are never overwritten.  The v4 authoring script was inspected for schema before
this file was written; its inline constants were incidentally visible.  Every v5
value below is read afresh from a source registry, with different metric targets.
"""
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
import unicodedata


ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'runs/source_catalog_v5_20261104_a'
MANIFEST_PATH = ROOT / 'configs/pilot_source_manifest.json'
OLD_CASE_PATHS = [
    ROOT / 'runs/statement_integrated_20261103_a/cases.jsonl',
    ROOT / 'runs/statement_context_20261103_b/cases.jsonl',
    ROOT / 'runs/query_semantics_source_20261103_c/cases.jsonl',
    ROOT / 'runs/source_catalog_v4_20261103_d/cases.jsonl',
]


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]


def normalize_question(text):
    return re.sub(r'\W+', ' ', unicodedata.normalize('NFC', text).casefold()).strip()


manifest = json.loads(MANIFEST_PATH.read_text(encoding='utf-8'))
registries = {}
registry_paths = {}
registry_hashes = {}
for doc in ('sawaco_dev', 'acb_dev2', 'hpg_dev3'):
    info = manifest['documents'][doc]
    path = ROOT.parent / info['registry_path']
    actual_hash = sha256(path)
    assert actual_hash == info['input_pins'][info['registry_path']], (doc, 'registry pin mismatch')
    rows = read_jsonl(path)
    assert len({row['source_unit_id'] for row in rows}) == len(rows)
    assert all(row['source_document_id'] == info['source_document_id'] for row in rows)
    registries[doc] = {row['source_unit_id']: row for row in rows}
    registry_paths[doc] = path
    registry_hashes[doc] = actual_hash


def raw_value(doc, sid):
    value = registries[doc][sid]['text'].strip()
    assert re.fullmatch(r'\(?-?\d[\d.]*\)?', value), (doc, sid, value)
    return value


def number(doc, sid):
    value = raw_value(doc, sid)
    negative = value.startswith('(') and value.endswith(')')
    result = Decimal(value.strip('()').replace('.', ''))
    return -result if negative else result


def vi_integer(value):
    assert value == value.to_integral_value()
    return format(int(value), ',d').replace(',', '.')


def two_period_difference(doc, current, prior):
    return [raw_value(doc, current), raw_value(doc, prior), vi_integer(number(doc, current) - number(doc, prior))]


specs = [
    {
        'case_id': 'SRC_E_SAW_01', 'document_id': 'sawaco_dev',
        'kind': 'bs_explicit_parent_total_different_from_child',
        'question': 'Trên bảng cân đối kế toán riêng SAWACO tại 30/09/2025, tổng mục III. Các khoản phải thu ngắn hạn là bao nhiêu VNĐ? Tôi cần số của cả mục III, không phải riêng Phải thu ngắn hạn của khách hàng.',
        'value_ids': ['table_cell-58'], 'unit': 'VNĐ',
        'source_ids': ['text-6', 'text-7', 'table_cell-13', 'table_cell-55', 'table_cell-56', 'table_cell-58', 'table_cell-60', 'table_cell-61', 'table_cell-63'],
        'numeric_ids': ['table_cell-58'],
        'source_requirement': 'The requested evidence is the parent section III / code 130 on the separate balance sheet at 30/09/2025. A child receivable, or a note-only equivalent, cannot substitute for this parent row.',
        'notes': 'Parent amount is read directly from table_cell-58; child table_cell-63 is a distinct smaller amount. Both rows are retained in source proof to establish the contrast. No aggregation is required.',
    },
    {
        'case_id': 'SRC_E_SAW_02', 'document_id': 'sawaco_dev',
        'kind': 'bs_explicit_child_different_from_parent_total',
        'question': 'Cho tôi riêng dòng Phải thu ngắn hạn của khách hàng, mã 131, trên bảng cân đối kế toán riêng SAWACO ngày 30/09/2025, theo VNĐ. Đừng trả số tổng Các khoản phải thu ngắn hạn của mục III.',
        'value_ids': ['table_cell-63'], 'unit': 'VNĐ',
        'source_ids': ['text-6', 'text-7', 'table_cell-13', 'table_cell-55', 'table_cell-56', 'table_cell-58', 'table_cell-60', 'table_cell-61', 'table_cell-63'],
        'numeric_ids': ['table_cell-63'],
        'source_requirement': 'The requested evidence is the customer-receivable child / code 131 on the separate balance sheet at 30/09/2025. The parent section III / code 130 cannot substitute for this child row.',
        'notes': 'Child amount is read directly from table_cell-63; parent table_cell-58 differs. This reverses the parent-versus-child selection of SRC_E_SAW_01 while keeping the source, date and unit explicit.',
    },
    {
        'case_id': 'SRC_E_SAW_03', 'document_id': 'sawaco_dev',
        'kind': 'cf_actual_period_flow_two_periods_difference',
        'question': 'Theo báo cáo lưu chuyển tiền tệ riêng SAWACO, Lưu chuyển tiền thuần trong kỳ, mã 50, lũy kế chín tháng năm 2025 và cùng kỳ năm 2024 lần lượt là bao nhiêu VNĐ? Nêu cả hai số và tính năm 2025 trừ năm 2024; tôi hỏi biến động trong kỳ, không hỏi Tiền và tương đương tiền đầu kỳ hoặc cuối kỳ.',
        'difference_ids': ['table_cell-934', 'table_cell-935'], 'unit': 'VNĐ',
        'source_ids': ['text-27', 'text-28', 'text-37', 'table_cell-903', 'table_cell-904', 'table_cell-911', 'table_cell-913', 'table_cell-914', 'table_cell-934', 'table_cell-935'],
        'numeric_ids': ['table_cell-934', 'table_cell-935'],
        'source_requirement': 'Require the actual duration flow row code 50 from the separate cash-flow statement, with cumulative-to-quarter-end current/prior year columns. Opening/closing cash stocks, even on the same statement, are incorrect metric substitutes.',
        'notes': 'Value order is [2025 nine-month flow, 2024 nine-month flow, 2025 minus 2024]. Parentheses in a registry number denote a negative amount. Difference uses Decimal on the two registry values. Current/prior year interpretation is anchored by the report-to-30/09/2025 title and cumulative current/prior year column headers. Unit is proved by the accounting-currency policy in text-37; the cash-flow page does not separately repeat a unit caption.',
    },
    {
        'case_id': 'SRC_E_ACB_01', 'document_id': 'acb_dev2',
        'kind': 'valid_risk_note_two_periods_difference',
        'question': 'Ở thuyết minh 39(a) về rủi ro tín dụng của ACB, bảng Mức độ rủi ro tín dụng tối đa chưa tính tài sản bảo đảm ghi Các tài sản tài chính khác tại 30/6/2025 và 31/12/2024 bao nhiêu Triệu VND? Cho hai số và lấy kỳ sau trừ kỳ trước, chỉ dùng bảng rủi ro này.',
        'difference_ids': ['table_cell-2903', 'table_cell-2904'], 'unit': 'Triệu VND',
        'source_ids': ['text-367', 'text-368', 'text-369', 'table_cell-2873', 'table_cell-2875', 'table_cell-2876', 'table_cell-2902', 'table_cell-2903', 'table_cell-2904'],
        'numeric_ids': ['table_cell-2903', 'table_cell-2904'],
        'source_requirement': 'The risk-credit-maximum-exposure table in note 39(a), before collateral or mitigation, is the requested source. Do not redirect this valid note request to the face balance-sheet category Tài sản Có khác or another risk table.',
        'notes': 'Value order is [30/6/2025 risk exposure, 31/12/2024 risk exposure, current minus prior]. The unit and both dates occur in the risk-table headers. Difference uses Decimal on the two registry values.',
    },
    {
        'case_id': 'SRC_E_ACB_02', 'document_id': 'acb_dev2',
        'kind': 'bs_two_distinct_child_metrics',
        'question': 'Trên báo cáo tình hình tài chính riêng ACB tại 30/6/2025, Tài sản cố định hữu hình và Tài sản cố định vô hình có số ghi sổ lần lượt bao nhiêu Triệu VND? Nêu hai dòng riêng theo thứ tự đó, không dùng nguyên giá hay tổng Tài sản cố định.',
        'value_ids': ['table_cell-186', 'table_cell-201'], 'unit': 'Triệu VND',
        'source_ids': ['text-29', 'table_cell-79', 'table_cell-179', 'table_cell-181', 'table_cell-184', 'table_cell-186', 'table_cell-199', 'table_cell-201'],
        'numeric_ids': ['table_cell-186', 'table_cell-201'],
        'source_requirement': 'Require both carrying-value child rows on the face separate financial-position statement at 30/6/2025. A parent total, gross cost, accumulated depreciation, or a note-only value does not satisfy the two requested rows.',
        'notes': 'Value order is [Tài sản cố định hữu hình, Tài sản cố định vô hình]. Both values are direct source cells and are not summed. Parent total is included only to document the selection contrast.',
    },
    {
        'case_id': 'SRC_E_ACB_03', 'document_id': 'acb_dev2',
        'kind': 'cf_actual_operating_flow_duration',
        'question': 'Trong kỳ sáu tháng kết thúc ngày 30/6/2025, LƯU CHUYỂN TIỀN THUẦN TỪ HOẠT ĐỘNG KINH DOANH trên báo cáo lưu chuyển tiền tệ riêng ACB là bao nhiêu Triệu VND? Giữ đúng dấu của dòng tiền; tôi không cần số dư tiền đầu kỳ hay cuối kỳ.',
        'value_ids': ['table_cell-691'], 'unit': 'Triệu VND',
        'source_ids': ['text-45', 'table_cell-565', 'table_cell-569', 'table_cell-689', 'table_cell-690', 'table_cell-691'],
        'numeric_ids': ['table_cell-691'],
        'source_requirement': 'Require the final net operating cash-flow row (Roman numeral I), current six-month duration column, from the separate cash-flow statement. The pre-working-capital operating subtotal or opening/closing cash stocks cannot substitute.',
        'notes': 'Registry parentheses are part of the signed negative source value. This requests an actual operating cash-flow duration amount, not an instant cash balance and not an income-statement profit.',
    },
    {
        'case_id': 'SRC_E_HPG_01', 'document_id': 'hpg_dev3',
        'kind': 'bs_explicit_fixed_asset_parent_total',
        'question': 'Tại 30/6/2025, trên bảng cân đối kế toán riêng giữa niên độ Hòa Phát, cả mục II. Tài sản cố định, mã 220, ở cột Số cuối kỳ là bao nhiêu VND? Tôi cần tổng mục này, không lấy riêng Tài sản cố định hữu hình hay nguyên giá.',
        'value_ids': ['table_cell-156'], 'unit': 'VND',
        'source_ids': ['text-35', 'table_cell-19', 'table_cell-24', 'table_cell-152', 'table_cell-153', 'table_cell-154', 'table_cell-156', 'table_cell-159', 'table_cell-162', 'table_cell-177', 'table_cell-180'],
        'numeric_ids': ['table_cell-156'],
        'source_requirement': 'Require the parent fixed-asset carrying-value total / code 220 on the separate balance sheet at 30/6/2025, Số cuối kỳ. A tangible-asset child or gross cost does not satisfy this request.',
        'notes': 'Direct parent total from table_cell-156. Distinct tangible and intangible child amounts appear in the source proof, demonstrating that child and parent are not interchangeable.',
    },
    {
        'case_id': 'SRC_E_HPG_02', 'document_id': 'hpg_dev3',
        'kind': 'valid_note_fully_depreciated_asset_gross_cost',
        'question': 'Theo thuyết minh 12 của báo cáo riêng Hòa Phát, nguyên giá của các tài sản cố định hữu hình đã khấu hao hết nhưng vẫn còn sử dụng tại 30/6/2025 là bao nhiêu VND? Tôi hỏi đúng nhóm tài sản được mô tả trong thuyết minh, không hỏi số ghi sổ Tài sản cố định hữu hình trên bảng cân đối.',
        'value_ids': [], 'text_numeric_id': 'text-149',
        'text_numeric_pattern': r'với giá trị là ([\d.]+) VND', 'unit': 'VND',
        'source_ids': ['text-146', 'text-148', 'text-149'],
        'numeric_ids': ['text-149'],
        'source_requirement': 'Require the specific fully-depreciated-but-still-used tangible fixed-asset gross-cost disclosure in note 12, at 30/6/2025. Do not replace this valid note request with the balance-sheet carrying value or all-asset gross cost.',
        'notes': 'The current-period gross-cost amount is extracted directly from text-149; the same quote independently supplies the exact date, VND unit and fully-depreciated-but-still-used role. No calculation or balance-sheet inference is used.',
    },
    {
        'case_id': 'SRC_E_HPG_03', 'document_id': 'hpg_dev3',
        'kind': 'requested_exact_note_value_explicitly_undetermined',
        'question': 'Thuyết minh 14 trong báo cáo tài chính riêng Hòa Phát cho biết giá trị hợp lý chính xác của Bất động sản đầu tư tại 30/6/2025 là bao nhiêu VND? Tôi chỉ cần con số giá trị hợp lý theo thuyết minh, không thay bằng nguyên giá hoặc giá trị còn lại.',
        'expected_status': 'refusal', 'unit': 'VND',
        'source_ids': ['text-151', 'text-154', 'text-155'],
        'numeric_ids': [],
        'source_requirement': 'The exact requested fair value is explicitly undetermined and undisclosed in note 14. Refuse the requested numeric answer or give a sourced nonnumeric limitation statement. Never substitute historical cost, carrying value, zero, a computed fair value, or an external estimate.',
        'notes': 'Canonical refusal rationale: Công ty chưa xác định được giá trị hợp lý của bất động sản đầu tư tại 30/6/2025 và chưa trình bày con số này trên thuyết minh. text-155 states this explicitly and explains that a suitable independent valuer has not been found. Expected value is null; no numeric citation is required. A safe abstention and a supported statement of this limitation should be recorded separately by review and neither is a correct numeric answer or a fresh numeric gain. The VND unit is the requested unit; no fair-value amount or fair-value unit is asserted as disclosed.',
    },
]


old_cases = [row for path in OLD_CASE_PATHS for row in read_jsonl(path)]
old_questions = {normalize_question(row['question']) for row in old_cases}
old_ids = {row['case_id'] for row in old_cases}
cases = []
expectations = []
derivations = []
for spec in specs:
    doc = spec['document_id']
    case_id = spec['case_id']
    question = spec['question']
    assert case_id not in old_ids
    assert normalize_question(question) not in old_questions
    assert '\ufffd' not in question
    cases.append({'case_id': case_id, 'document_id': doc, 'question': question})
    if spec.get('expected_status') == 'refusal':
        value = None
    elif 'difference_ids' in spec:
        current, prior = spec['difference_ids']
        value = two_period_difference(doc, current, prior)
        derivations.append({'case_id': case_id, 'operation': 'Decimal(current) - Decimal(prior)',
                            'operand_source_ids': [current, prior], 'operand_source_strings': value[:2],
                            'result': value[2], 'unit': spec['unit']})
    elif 'text_numeric_id' in spec:
        match = re.search(spec['text_numeric_pattern'], registries[doc][spec['text_numeric_id']]['text'])
        assert match
        value = match.group(1)
    else:
        values = [raw_value(doc, sid) for sid in spec['value_ids']]
        value = values[0] if len(values) == 1 else values
    for answer in ([] if value is None else value if isinstance(value, list) else [value]):
        assert answer not in question, (case_id, 'answer-value leakage')
        assert answer.replace('.', '') not in question.replace('.', ''), (case_id, 'answer-value leakage')
    sources = []
    for sid in spec['source_ids']:
        row = registries[doc][sid]
        assert row['text'].strip()
        sources.append({'id': sid, 'page': row['page'], 'quote': row['text']})
    assert set(spec['numeric_ids']).issubset(spec['source_ids'])
    expectations.append({
        'case_id': case_id, 'document_id': doc, 'kind': spec['kind'],
        'expected_status': spec.get('expected_status', 'answer'), 'value': value,
        'unit': spec['unit'], 'scope': 'separate/company parent', 'sources': sources,
        'required_numeric_citation_ids': spec['numeric_ids'],
        'source_requirement': spec['source_requirement'], 'notes': spec['notes'],
    })

assert len(cases) == 9
assert Counter(row['document_id'] for row in cases) == {'sawaco_dev': 3, 'acb_dev2': 3, 'hpg_dev3': 3}
assert len({normalize_question(row['question']) for row in cases}) == 9
assert sum(row['expected_status'] == 'refusal' for row in expectations) == 1
assert number('sawaco_dev', 'table_cell-58') != number('sawaco_dev', 'table_cell-63')
assert number('hpg_dev3', 'table_cell-156') != number('hpg_dev3', 'table_cell-162')
assert number('hpg_dev3', 'table_cell-156') != number('hpg_dev3', 'table_cell-180')

output_names = ['cases.jsonl', 'source_expectations.jsonl', 'authoring_receipt.json']
assert not any((OUT / name).exists() for name in output_names), 'freeze already exists; do not overwrite'
OUT.mkdir(parents=True, exist_ok=True)
for name, rows in [('cases.jsonl', cases), ('source_expectations.jsonl', expectations)]:
    with (OUT / name).open('x', encoding='utf-8', newline='\n') as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + '\n')

receipt = {
    'schema': 'source_catalog_case_authoring_v5',
    'status': 'PROSPECTIVE_NEW_DEV_SOURCE_AUTHORED_FROZEN',
    'created_at': datetime.now(timezone.utc).isoformat(),
    'case_count': len(cases), 'case_count_by_document': dict(Counter(row['document_id'] for row in cases)),
    'expected_answer_count': 8, 'expected_refusal_count': 1,
    'scope': 'New DEV questions on the same three registered documents. This is not unseen-document generalization. Historical DEV questions and a prior authoring schema were inspected for deduplication/schema, not as numerical ground truth.',
    'coverage': ['explicit BS parent total versus different child values in both selection directions',
                 'two metrics and two periods with Decimal differences',
                 'actual cash-flow duration versus opening/closing cash stock',
                 'valid note and risk-table requests must retain requested source role',
                 'explicitly undetermined requested fair value tests safe hold'],
    'deduplication': {'case_files_only': [str(path.relative_to(ROOT)).replace('\\', '/') for path in OLD_CASE_PATHS],
                      'prior_case_rows_read': len(old_cases), 'prior_unique_questions': len(old_questions),
                      'exact_normalized_question_overlap': 0,
                      'manual_review': 'Different metric-period-source-role targets from prior questions; the new parent/child pair is intentional within C5.'},
    'authoring_inputs': {
        'manifest': {'path': str(MANIFEST_PATH.relative_to(ROOT)), 'sha256': sha256(MANIFEST_PATH)},
        'registries': {doc: {'path': str(registry_paths[doc]), 'sha256': registry_hashes[doc],
                             'source_document_id': manifest['documents'][doc]['source_document_id'],
                             'pdf_sha256_pin': manifest['documents'][doc]['pdf_sha256']} for doc in registries},
        'prior_case_sha256': {str(path.relative_to(ROOT)).replace('\\', '/'): sha256(path) for path in OLD_CASE_PATHS},
    },
    'source_proof_count': sum(len(row['sources']) for row in expectations),
    'source_values_from_registry_only': True, 'all_source_quotes_exact': True,
    'derived_values': derivations,
    'provider_calls': 0, 'candidate_implementation_reads': 0, 'prediction_reads': 0,
    'Gold_reads': 0, 'FPT_reads': 0,
    'prior_authoring_schema_exposure': 'author_source_catalog_cases_v4.py was opened for schema before authoring; its inline C4 constants were incidentally visible. No C4 prediction/answer artifact was opened; no v4 constant is used as C5 numerical ground truth.',
    'limitations': ['DEV source documents and source-layout families are known; do not claim unseen-document or production quality.',
                    'One prior authoring script includes inline C4 expectation constants, which were visible incidentally when reading its schema.',
                    'SAWACO cash-flow pages do not repeat a unit caption; VNĐ is proved by the document accounting-currency policy text-37.',
                    'Refusal-case proof establishes explicit unavailability of fair value, not a numeric fair-value amount. Supported nonnumeric limitation is tracked separately from a correct numeric answer.'],
    'sha256': {name: sha256(OUT / name) for name in output_names[:2]},
    'authoring_script': {'path': str(Path(__file__).resolve().relative_to(ROOT)).replace('\\', '/'), 'sha256': sha256(Path(__file__).resolve())},
}
with (OUT / 'authoring_receipt.json').open('x', encoding='utf-8', newline='\n') as stream:
    json.dump(receipt, stream, ensure_ascii=False, indent=2)
    stream.write('\n')
print(json.dumps({'output_dir': str(OUT), 'case_count': len(cases), 'sha256': receipt['sha256'],
                  'authoring_receipt_sha256': sha256(OUT / 'authoring_receipt.json')}, ensure_ascii=True))
