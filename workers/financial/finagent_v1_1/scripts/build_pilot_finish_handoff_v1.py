"""Close the bounded offline audit/technical acceptance/onboarding cycle.

This program verifies existing evidence and metadata only. It does not issue
questions, load BGE, call a provider, adjudicate humans or modify old artifacts.
"""
from datetime import datetime, timezone
from html import escape
import hashlib
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'scripts')]
OUT = ROOT / 'runs/pilot_finish_20261102_a'


def sha(path):
    result = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            result.update(block)
    return result.hexdigest()


def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def write(path, value):
    with Path(path).open('x', encoding='utf8', newline='\n') as stream:
        if isinstance(value, str):
            stream.write(value)
        else:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')


def xml_checks(path):
    rows = list(ET.parse(path).getroot().iter('testsuite'))
    assert rows and all(int(row.get(key, '0')) == 0 for row in rows for key in ('errors', 'failures'))
    return {'tests': sum(int(row.get('tests', '0')) for row in rows),
            'failures': 0, 'errors': 0, 'path': str(Path(path).relative_to(ROOT))}


def main():
    from finagent_onboarding.bundle import native_path, validate_bundle
    from finagent_pilot.retrieval import load_selected_config, resolve_path
    from finagent_pilot_catalog.cli import create_runtime
    from finagent_v11.frozen_reference_r5 import verify_frozen_package

    for name in ('index.html', 'handoff.json', 'locked_hashes.json', 'onboarding/metadata_runtime_verification.json'):
        assert not (OUT / name).exists(), 'append-only handoff already exists: ' + name
    audit_manifest = read(OUT / 'failure_audit/audit_manifest.json')
    protected = dict(audit_manifest['input_pins'])
    protected.update({str(OUT / 'failure_audit' / name): expected
                      for name, expected in audit_manifest['output_pins'].items()})
    technical = read(OUT / 'acceptance/technical_acceptance.json')
    protected.update({str(ROOT / name): expected for name, expected in technical['input_pins'].items()})
    for name, expected in protected.items():
        assert sha(native_path(name)) == expected, 'prior artifact hash drift: ' + name
    assert sha(ROOT / 'static/pilot_a_v4/style.css') == technical['served_style_sha256']
    selection, retrieval, implementation = load_selected_config(ROOT)
    frozen, package_pins = verify_frozen_package(ROOT.parent)
    assert selection['selection'] == 'A'
    for name, expected in implementation.items():
        assert sha(resolve_path(name, ROOT)) == expected
    audit = read(OUT / 'failure_audit/summary.json')
    assert audit['qa_count'] == 24 and sum(audit['bucket_counts'].values()) == 24
    assert audit['bucket_counts'] == {'INCORRECT': 5, 'PARTIAL': 4,
        'CORRECT_BUT_INSUFFICIENT_PROOF': 6, 'ABSTAIN': 9}
    assert technical['status'] == 'TECHNICAL_PILOT_CHECKS_PASS_HUMAN_ACCEPTANCE_PENDING'
    assert not technical['human_accepted'] and not technical['production_approved']
    receipt = read(OUT / 'onboarding/import_proof.json')
    document = receipt['document_entry']
    validation = validate_bundle(document['pdf_path'], chunks_path=document['chunks_path'],
        registry_path=document['registry_path'], tables_path=document['tables_path'],
        document_manifest_path=document['document_manifest_path'], expected_hashes=receipt['input_hashes'])
    assert validation['chunks'] == 187 and validation['source_units'] == 2663
    metadata = create_runtime(OUT / 'onboarding/neutral_runtime_config.json', prepare_only=True)
    assert metadata['status'] == 'PILOT_CATALOG_METADATA_VERIFIED_NO_INFERENCE'
    assert metadata['documents'][0]['document_id'] == receipt['document_id']
    assert not metadata['model_loaded'] and not metadata['query_encoded'] and metadata['API_calls'] == 0
    checks = [xml_checks(OUT / 'acceptance/synthetic_test_results.xml'),
              xml_checks(OUT / 'onboarding/onboarding_tests_final.xml'),
              xml_checks(OUT / 'onboarding/content_association_tests.xml')]
    assert checks[0]['tests'] == 34 and checks[1]['tests'] >= 18 and checks[2]['tests'] > 0
    for name in ('docs/candidate_a_24_failure_ledger_20261102.md',
                 'docs/pilot_technical_acceptance_20261102.md',
                 'docs/report_onboarding_20261102.md',
                 'runs/pilot_finish_20261102_a/acceptance/acceptance_matrix.json'):
        assert (ROOT / name).is_file(), name
    duplicate = read(OUT / 'onboarding/duplicate_detection_proof.json')
    assert duplicate['document_count'] == 3 and len(duplicate['ignored_duplicate_pdfs']) == 1
    assert not duplicate['server_restarted']
    timestamp = datetime.now(timezone.utc).isoformat()
    write(OUT / 'onboarding/metadata_runtime_verification.json', {
        **metadata, 'verified_at': timestamp, 'source_bundle_validation': validation,
        'new_report_accuracy_proven': False, 'existing_DEV_reuse_only': True,
        'parser_API_executed': False, 'server_activated': False})
    handoff = {
        'created_at': timestamp, 'status': 'BOUNDED_PILOT_TECHNICAL_CYCLE_COMPLETE_HUMAN_PENDING',
        'candidate': 'A', 'quality_decision_unchanged': 'NO_GO_M2_QUALITY',
        'audit_24_complete': True, 'failure_counts': audit['earliest_failure_counts'],
        'human_adjudication_ids': audit['human_adjudication_ids'],
        'technical_acceptance': technical['status'], 'human_accepted': False,
        'onboarding': 'SOURCE_PREPARATION_IMPORT_AND_METADATA_VERIFIED_ON_EXISTING_HPG_DEV',
        'new_PDF_parser_API_live_tested': False, 'new_corpus_embeddings_executed': False,
        'new_document_accuracy_proven': False, 'self_service_UI_upload_implemented': False,
        'current_three_document_service_restarted': False, 'tests': checks,
        'protected_prior_artifacts_verified': len(protected),
        'accepted_implementation_pins_verified': len(implementation),
        'frozen_package_pins_verified': len(package_pins),
        'new_Gemini_calls': 0, 'new_parser_API_calls': 0, 'new_predictions': 0,
        'retrieval_K_model_prompt_changed': False, 'Gold_or_v1_modified': False,
        'FPT_opened': False, 'production_approved': False,
        'next_human_action': 'Inspect failure_audit/index.html and acceptance/human_acceptance.html; export an actual review JSON.',
        'hash_design': 'locked_hashes.json pins external artifacts and this handoff; registry does not hash itself.'}
    write(OUT / 'handoff.json', handoff)
    html = '''<!doctype html><html lang="vi"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>FinAgent — bàn giao pilot</title>
<style>body{margin:0;background:#f2f6fb;color:#17304b;font:16px/1.65 system-ui,sans-serif}main{max-width:1040px;margin:32px auto;padding:26px}h1{font-size:30px;line-height:1.3}h2{font-size:21px}section{background:white;border:1px solid #d6e2ef;border-radius:12px;padding:22px;margin:18px 0}a{color:#175cab}li{margin:8px 0}.status{padding:14px 18px;border-left:4px solid #185eae;background:#e5effb}small{color:#526780}table{border-collapse:collapse;width:100%}td,th{padding:10px;border-bottom:1px solid #e3e9f1;text-align:left}code{overflow-wrap:anywhere} @media(max-width:650px){main{padding:14px;margin:0}section{padding:16px}}</style>
<main><h1>Bàn giao vòng hoàn thiện pilot</h1>
<p class="status"><strong>Đã chốt audit và kiểm kỹ thuật. Human nghiệm thu còn chờ.</strong><br>
Candidate A, ba tài liệu DEV; mọi đáp án vẫn là bản nháp cần đối chiếu nguồn.</p>
<p>Lượt này không gọi Gemini/parser API, không sinh đáp án mới, không đổi retrieval/model/prompt. Kết luận chất lượng M2 giữ nguyên; FPT chưa mở.</p>
<section><h2>1. Bảng lỗi 24 câu — đã hoàn tất</h2>
<p>Mỗi câu có đáp án thực tế, input/Top5, citation, nguồn đối chiếu, lỗi đầu tiên và hướng xử lý. Đây là đánh giá sau prediction lock; nguồn Gold trong bảng này chỉ phục vụ audit.</p>
<p><a href="failure_audit/index.html">Mở 24 câu và nguồn chứng minh</a> · <a href="../../docs/candidate_a_24_failure_ledger_20261102.md">Đọc kết luận</a></p>
<table><tr><th>Phân loại cũ được giữ nguyên</th><th>Số câu</th></tr><tr><td>Sai</td><td>5</td></tr><tr><td>Thiếu/sai một phần</td><td>4</td></tr><tr><td>Đúng nội dung, chưa đủ chứng minh</td><td>6</td></tr><tr><td>Từ chối, input thiếu nguồn</td><td>9</td></tr></table>
<p>Hai trường hợp cần human phân xử kỹ về dấu/diễn giải nguồn: ACB_H1_021, HPG_H1_045. Không ép chín câu từ chối thành câu trả lời.</p></section>
<section><h2>2. Pilot — kỹ thuật PASS, nghiệm thu người dùng chờ</h2>
<p>Đã đối chiếu 20 integration snapshots; ba PDF và Range; nguồn/highlight hai lớp; quyền analyst/reviewer; lưu bản nháp, lịch sử sửa, timeout/busy bằng tests. Không chấm lại semantic accuracy từ các kiểm kỹ thuật này.</p>
<ul><li><a href="http://127.0.0.1:8788/" target="_blank" rel="noopener">Mở pilot đang chạy</a></li>
<li><a href="acceptance/human_acceptance.html">Điền nghiệm thu pilot và xuất JSON</a> — người trực tiếp dùng/đọc nguồn tự điền; không đưa API key vào form.</li>
<li><a href="../../docs/pilot_technical_acceptance_20261102.md">Phạm vi đã kiểm và các mục còn chờ</a> · <a href="acceptance/technical_acceptance.json">Bằng chứng kỹ thuật</a></li></ul>
<p>Form không tự xác minh danh tính, không ghi review thay vào app và không tự phê duyệt production. Review từng bản nháp vẫn thực hiện bằng tài khoản reviewer độc lập trong pilot.</p></section>
<section><h2>3. Nhập báo cáo — luồng nguồn và config đã kiểm</h2>
<p>Tái dùng code notebook để dựng lại HPG: 187 chunks, 52 bảng, 2.663 source units; copy byte-exact, ID trung lập từ hash PDF, config riêng từng tài liệu, nhận diện PDF trùng. Không thêm rule theo công ty.</p>
<p><a href="../../docs/report_onboarding_20261102.md">Hướng dẫn nhập PDF/nguồn và đăng ký</a> · <a href="onboarding/metadata_runtime_verification.json">Kết quả kiểm metadata</a></p>
<p>HPG là DEV đã biết. Chưa chạy parser API hoặc embeddings của một báo cáo mới; chưa có upload UI, chưa chứng minh accuracy tài liệu mới. Config mới chưa thay service hiện tại.</p></section>
<section><h2>Điểm dừng và bước dùng ngay</h2><p>Vòng kỹ thuật này đã kết thúc. Bạn có thể dùng pilot để tra cứu có nguồn và review từng bản nháp. Việc còn cần người thực hiện là nghiệm thu trải nghiệm/đáp án đã xem, ghi blocker nếu có; chưa công nhận trả lời tự động.</p>
<p><a href="handoff.json">Trạng thái bàn giao</a> · <a href="locked_hashes.json">Hashes của giao phẩm</a></p></section>
<small>Kiểm lúc TIMESTAMP. Các thống kê chất lượng cũ vẫn là review AI hỗ trợ, không phải human nghiệm thu.</small></main></html>'''
    write(OUT / 'index.html', html.replace('TIMESTAMP', escape(timestamp)))
    artifacts = [p for p in OUT.rglob('*') if p.is_file()]
    artifacts += [ROOT / name for name in ('docs/candidate_a_24_failure_ledger_20261102.md',
        'docs/pilot_technical_acceptance_20261102.md', 'docs/report_onboarding_20261102.md',
        'scripts/audit_candidate_a_24_v1.py', 'scripts/verify_pilot_acceptance_v1.py',
        'scripts/prepare_report_sources_v1.py', 'scripts/onboard_financial_report_v1.py',
        'scripts/register_pilot_report_v1.py', 'scripts/build_pilot_finish_handoff_v1.py',
        'tests/test_report_onboarding.py', 'tests/test_report_onboarding_content.py')]
    for package in ('finagent_onboarding', 'finagent_pilot_catalog'):
        artifacts += list((ROOT / 'src' / package).glob('*.py'))
    # Metadata-only receipt/config/source files are nonsecret. No .env or access
    # credential file is part of this handoff or its hash registry.
    write(OUT / 'locked_hashes.json', {'created_at': timestamp, 'schema': 'pilot_finish_hashes_v1',
        'self_reference': False, 'pins': {str(path.relative_to(ROOT)): sha(path) for path in sorted(set(artifacts))}})
    print(json.dumps({'status': handoff['status'], 'audit_QA': 24,
        'tests': sum(row['tests'] for row in checks), 'API_calls': 0,
        'human_accepted': False, 'handoff': str(OUT / 'index.html')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
