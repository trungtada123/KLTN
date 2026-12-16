"""Prospective combined-source questions; no prediction or implementation imports."""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'runs/source_catalog_v4_20261103_d'
manifest = json.loads((ROOT / 'configs/pilot_source_manifest.json').read_text(encoding='utf8'))
registries = {doc: {r['source_unit_id']: r for r in map(json.loads,
    (ROOT.parent / manifest['documents'][doc]['registry_path']).read_text(encoding='utf8').splitlines())}
    for doc in ('acb_dev2', 'sawaco_dev', 'hpg_dev3')}

specs = [
 ('SRC_D_ACB_01', 'acb_dev2', 'cash_balance_two_instants',
  'Theo báo cáo lưu chuyển tiền tệ riêng ACB, TIỀN VÀ CÁC KHOẢN TƯƠNG ĐƯƠNG TIỀN TẠI THỜI ĐIỂM CUỐI KỲ tại 30/6/2025 chênh bao nhiêu Triệu VND so với 30/6/2024? Cho biết hai số và lấy số năm 2025 trừ số năm 2024.',
  ['124.053.148', '115.233.508', '8.819.640'], 'Triệu VND',
  ['text-48','table_cell-696','table_cell-700','table_cell-701','table_cell-754','table_cell-756','table_cell-757'], ['table_cell-756','table_cell-757']),
 ('SRC_D_HPG_01', 'hpg_dev3', 'cash_movement_duration',
  'Lưu chuyển tiền thuần trong kỳ trên báo cáo lưu chuyển tiền tệ riêng HPG cho sáu tháng đầu năm 2025 là bao nhiêu VND? Tôi hỏi dòng biến động tiền mã 50, không phải số dư tiền cuối kỳ.',
  '502.551.290.386', 'VND',
  ['text-52','table_cell-636','table_cell-637','table_cell-664','table_cell-666'], ['table_cell-666']),
 ('SRC_D_HPG_02', 'hpg_dev3', 'two_metrics_relative_current_header',
  'Trên bảng cân đối kế toán công ty mẹ HPG tại 30/6/2025, cho biết riêng từng số Chi phí phải trả ngắn hạn và Doanh thu chưa thực hiện ngắn hạn theo VND. Không cộng hai khoản.',
  ['2.919.690.669', '3.250.488.025'], 'VND',
  ['text-39','table_cell-259','table_cell-264','table_cell-297','table_cell-300','table_cell-303','table_cell-306'], ['table_cell-300','table_cell-306']),
 ('SRC_D_SAW_01', 'sawaco_dev', 'two_metrics_split_statement_pages',
  'Cho biết riêng từng số Chi phí trả trước ngắn hạn và Chi phí trả trước dài hạn trên bảng cân đối kế toán riêng SAWACO ngày 30/09/2025, đơn vị VNĐ. Tôi cần hai số riêng, không tính tổng.',
  ['13.187.467.059','75.588.721.262'], 'VNĐ',
  ['text-6','text-7','text-9','table_cell-13','table_cell-188','table_cell-115','table_cell-118','table_cell-305','table_cell-308'], ['table_cell-118','table_cell-308']),
 ('SRC_D_ACB_02', 'acb_dev2', 'parent_total_different_from_child',
  'Trên báo cáo tình hình tài chính riêng ACB tại 30/6/2025, dòng tổng Chứng khoán đầu tư là bao nhiêu Triệu VND? Tôi hỏi tổng khoản đầu tư, không lấy riêng loại sẵn sàng để bán.',
  '145.778.688', 'Triệu VND',
  ['text-29','table_cell-79','table_cell-143','table_cell-144','table_cell-146','table_cell-149','table_cell-151'], ['table_cell-146']),
 ('SRC_D_ACB_03', 'acb_dev2', 'child_value_different_from_parent',
  'Trên báo cáo tình hình tài chính riêng ACB tại 30/6/2025, riêng dòng Chứng khoán đầu tư sẵn sàng để bán là bao nhiêu Triệu VND? Không lấy dòng tổng Chứng khoán đầu tư.',
  '133.862.829', 'Triệu VND',
  ['text-29','table_cell-79','table_cell-144','table_cell-146','table_cell-148','table_cell-149','table_cell-151'], ['table_cell-151']),
]
cases, expectations = [], []
for identity, doc, kind, question, value, unit, ids, numeric in specs:
    cases.append({'case_id': identity, 'document_id': doc, 'question': question})
    sources = []
    for sid in ids:
        row = registries[doc][sid]
        assert row['source_document_id'] == manifest['documents'][doc]['source_document_id'] and row['text'].strip()
        sources.append({'id':sid, 'page':row['page'], 'quote':row['text']})
    expectations.append({'case_id':identity, 'document_id':doc, 'kind':kind, 'expected_status':'answer',
        'value':value, 'unit':unit, 'scope':'separate/company parent', 'sources':sources,
        'required_numeric_citation_ids':numeric,
        'source_requirement':'Requested statement role, full metric/parent-child meaning, period and unit are mandatory. Numerically equal note-only evidence is not correct-supported.',
        'notes':'A whole-table citation can support the corresponding canonical row if the requested source, value, period and unit are fully present. Parent/child have different values. Split-page coverage is not satisfied by only one table.'})
OUT.mkdir(exist_ok=True)
for name, rows in [('cases.jsonl',cases),('source_expectations.jsonl',expectations)]:
    with (OUT/name).open('x',encoding='utf8',newline='\n') as f:
        for row in rows:f.write(json.dumps(row,ensure_ascii=False)+'\n')
receipt={'status':'PROSPECTIVE_COMBINED_QUERIES_SOURCE_AUTHORED','case_count':6,
    'scope':'New combined questions on DEV; source layouts and error families were already inspected during development. Not unseen-document generalization.',
    'source_proof_count':sum(len(x['sources']) for x in expectations), 'provider_calls':0,'Gold_reads':0,'FPT_reads':0,
    'sha256':{n:hashlib.sha256((OUT/n).read_bytes()).hexdigest() for n in ['cases.jsonl','source_expectations.jsonl']}}
with (OUT/'authoring_receipt.json').open('x',encoding='utf8') as f:json.dump(receipt,f,ensure_ascii=False,indent=2)
print(json.dumps(receipt,ensure_ascii=False))
