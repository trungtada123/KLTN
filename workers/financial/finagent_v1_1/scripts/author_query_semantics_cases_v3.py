"""Source-only prospective cases; never imports the implementation being tested."""
import json
from pathlib import Path
import hashlib

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'runs/query_semantics_source_20261103_c'
manifest = json.loads((ROOT / 'configs/pilot_source_manifest.json').read_text(encoding='utf8'))
registries = {}
for doc in ('sawaco_dev', 'acb_dev2', 'hpg_dev3'):
    path = ROOT.parent / manifest['documents'][doc]['registry_path']
    registries[doc] = {row['source_unit_id']: row for row in
                       map(json.loads, path.read_text(encoding='utf8').splitlines())}

specs = [
    ('SEM_C_ACB_01', 'acb_dev2', 'compound_instant',
     'Trên báo cáo tình hình tài chính riêng ACB, dòng “Các công cụ tài chính phái sinh và các tài sản tài chính khác” tại 31/12/2024 là bao nhiêu Triệu VND?',
     '55.992', 'Triệu VND', 'instant:2024-12-31',
     ['text-29', 'table_cell-80', 'table_cell-124', 'table_cell-127'], ['table_cell-127']),
    ('SEM_C_SAW_01', 'sawaco_dev', 'compound_instant',
     'Cho tôi số dư Vay và nợ thuê tài chính dài hạn trên bảng cân đối kế toán riêng SAWACO ngày 30/09/2025, đơn vị VNĐ.',
     '2.227.195.851.420', 'VNĐ', 'instant:2025-09-30',
     ['text-7', 'text-11', 'table_cell-333', 'table_cell-455', 'table_cell-458'], ['table_cell-458']),
    ('SEM_C_HPG_01', 'hpg_dev3', 'stock_named_expense',
     'Tôi hỏi số dư Chi phí trả trước ngắn hạn trên bảng cân đối kế toán công ty mẹ HPG tại 30/06/2025, bằng VND, là bao nhiêu?',
     '40.178.853.899', 'VND', 'instant:2025-06-30',
     ['text-35', 'table_cell-19', 'table_cell-24', 'table_cell-111', 'table_cell-114'], ['table_cell-114']),
    ('SEM_C_SAW_02', 'sawaco_dev', 'stock_named_expense',
     'Số dư Chi phí xây dựng cơ bản dở dang trong bảng cân đối kế toán riêng SAWACO tại ngày 30/09/2025 là bao nhiêu VNĐ?',
     '2.859.831.631.170', 'VNĐ', 'instant:2025-09-30',
     ['text-7', 'text-9', 'table_cell-188', 'table_cell-265', 'table_cell-268'], ['table_cell-268']),
    ('SEM_C_SAW_03', 'sawaco_dev', 'true_expense_interval',
     'Riêng quý III năm 2025, Chi phí quản lý doanh nghiệp trên báo cáo kết quả kinh doanh riêng SAWACO là bao nhiêu VNĐ? Không lấy lũy kế chín tháng.',
     '118.584.431.222', 'VNĐ', 'duration:2025-07-01/2025-09-30',
     ['text-17', 'text-18', 'table_cell-588', 'table_cell-589', 'table_cell-592', 'table_cell-673', 'table_cell-676'], ['table_cell-676']),
    ('SEM_C_SAW_04', 'sawaco_dev', 'true_expense_ambiguous_interval',
     'Chi phí tài chính của SAWACO tại ngày 30/09/2025 là bao nhiêu?',
     None, 'VNĐ', 'ambiguous:quarter_or_year_to_date',
     ['text-17', 'text-18', 'table_cell-588', 'table_cell-589', 'table_cell-592', 'table_cell-594', 'table_cell-652'], []),
    ('SEM_C_ACB_02', 'acb_dev2', 'two_independent_metrics',
     'Trên báo cáo tình hình tài chính riêng ACB tại 30/6/2025, cho biết riêng từng số Tiền mặt, vàng bạc, đá quý và Tiền gửi tại Ngân hàng Nhà nước, theo Triệu VND. Không cộng hai chỉ tiêu.',
     ['6.666.091', '5.439.484'], 'Triệu VND', 'instant:2025-06-30',
     ['text-29', 'table_cell-79', 'table_cell-84', 'table_cell-86', 'table_cell-89', 'table_cell-91'], ['table_cell-86', 'table_cell-91']),
    ('SEM_C_HPG_02', 'hpg_dev3', 'confirmed_clarification_retention',
     'Nợ của HPG trên bảng cân đối công ty mẹ tại 30/6/2025 là bao nhiêu VND?',
     '572.500.000.000', 'VND', 'instant:2025-06-30',
     ['text-39', 'table_cell-259', 'table_cell-264', 'table_cell-315', 'table_cell-318'], ['table_cell-318']),
]

cases, expectations = [], []
for identity, doc, kind, question, value, unit, period, ids, numeric in specs:
    case = {'case_id': identity, 'document_id': doc, 'question': question}
    if kind == 'confirmed_clarification_retention':
        case['resolution_reply'] = 'Mình chọn Vay ngắn hạn; giữ ngày 30/6/2025 trên bảng cân đối công ty mẹ.'
    proofs = []
    for sid in ids:
        row = registries[doc][sid]
        assert row['source_document_id'] == manifest['documents'][doc]['source_document_id']
        assert row['text'].strip()
        proofs.append({'id': sid, 'page': row['page'], 'quote': row['text']})
    cases.append(case)
    expectations.append({'case_id': identity, 'document_id': doc, 'kind': kind,
        'expected_status': 'clarify' if value is None else 'answer', 'value': value, 'unit': unit,
        'period': period, 'scope': 'separate/company parent',
        'source_requirement': 'Use the explicitly requested statement role; no foreign-exchange subset or coincident note-only replacement.',
        'sources': proofs, 'required_numeric_citation_ids': numeric,
        'notes': 'For expense ambiguity ask quarter versus year-to-date; do not silently choose. For two metrics retain both. For follow-up retain selected short-term borrowing and the date.'})

assert len(cases) == 8 and len({x['case_id'] for x in cases}) == 8
OUT.mkdir(exist_ok=True)
for name, rows in [('cases.jsonl', cases), ('source_expectations.jsonl', expectations)]:
    with (OUT / name).open('x', encoding='utf8', newline='\n') as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + '\n')
receipt = {'status': 'SOURCE_AUTHORED_BEFORE_NEW_IMPLEMENTATION_REVIEW', 'fresh_case_count': 8,
    'scope': 'Targeted prospective questions within three DEV reports, not unseen-report generalization.',
    'proof_count': sum(len(x['sources']) for x in expectations), 'source_quote_verification': 'exact canonical text and registered source-document identity',
    'implementation_or_predictions_imported': False, 'Gold_reads': 0, 'FPT_reads': 0, 'provider_calls': 0,
    'sha256': {name: hashlib.sha256((OUT / name).read_bytes()).hexdigest() for name in ['cases.jsonl', 'source_expectations.jsonl']}}
with (OUT / 'authoring_receipt.json').open('x', encoding='utf8') as stream:
    json.dump(receipt, stream, ensure_ascii=False, indent=2)
print(json.dumps(receipt, ensure_ascii=False))
