"""Gold-free read-only delivery for a strict new composite300 verification.

This wrapper does not use or bypass the original runtime/joint gate. It invokes
the legitimate composite verifier, then reuses only the pure review projection.
"""
import argparse
import json
from pathlib import Path
import sys

OWN = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(OWN / 'scripts'))
import review_source_contract_composite_v1 as delivery

VERSION = 'NEW_COMPOSITE_SOURCE_CONTRACT_WORKBENCH_PRESENTATION_V2'
CODE_FILES = {'tool': Path(__file__).resolve(),
    'delivery_metadata': OWN / 'scripts/review_source_contract_composite_v1.py',
    'composite_verifier': OWN / 'scripts/verify_source_contract_composite_v1.py',
    'projection': OWN / 'scripts/source_contract_display_projection_v2.py',
    'source_sanitizer': OWN / 'scripts/build_citation_answer_workbench_v1.py',
    'pdf_registration': OWN / 'scripts/prepare_citation_answer_workbench_v1.py',
    'source_id_validation': OWN / 'scripts/source_id_contract_v1.py'}


def verify_composite(suite):
    from verify_source_contract_composite_v1 import verify_composite as verifier
    return verifier(suite)


def _code_pins():
    return {name: {'path': str(Path(path).resolve()), 'sha256': delivery._sha(path)} for name, path in CODE_FILES.items()}


def _check_code(pins):
    delivery.require(pins == _code_pins(), 'workbench delivery code drift')


def _project(verified):
    # Strict composite verification has already completed before this import/use.
    from source_contract_display_projection_v2 import compose_payload, PAGE, encode_payload, _register_local_pdf
    value = compose_payload(verified['prepared'], verified['rows'], verified['lock'], verified['lock_sha256'])
    metadata = delivery.delivery_metadata(verified)
    value['schema_version'] = VERSION
    value['prediction_lock'].update(classification=delivery.CLASSIFICATION, retained_parent_records=187,
        orphan_closure_records=1, new_live_records=112, fresh300=False, original_runtime_pass=False,
        logical_outcome_count=300, durable_provider_terminal_count=299, ops_timeout_closure_count=1,
        terminal_count_semantics='LOGICAL_OUTCOMES_INCLUDING_ONE_OPS_CLOSURE',
        parent_status=metadata['parent_status'], outer_window_from_registration_seconds=7200, segment_transport_cap_seconds=5400)
    origins = {'parent': 'Parent checkpoint · giữ nguyên',
        'orphan_closure': 'Orphan Timeout closure · NOPOST',
        'continuation': 'Continuation live mới · request chưa từng POST trước đăng ký'}
    byanswer = {(r['dataset'], r['qa_id'], r['arm']): r['record_id'] for r in verified['rows']}
    for ds, data in value['datasets'].items():
        for row in data['rows']:
            for arm, answer in row['answers'].items():
                record_id = byanswer[ds, row['qa_id'], arm]
                segment = verified['origin_ledger'][record_id]['segment']
                answer['delivery_origin'] = {'segment': segment, 'record_id': record_id, 'label': origins[segment]}
    for ds, data in verified['prepared']['datasets'].items():
        value['datasets'][ds]['pdf'] = _register_local_pdf(data['pdf'], data['source_document_id'])
    notice = ('Đây là dự thảo cần người kiểm; citation và số học đúng chưa chứng minh nội dung đúng. '
        'Composite giữ 187 kết quả cũ, 1 closure Timeout và 112 kết quả mới; không phải 300 outputs mới.')
    audit = ('<details class="panel composite-audit"><summary>Nguồn gốc composite và giới hạn vận hành</summary><p>'
        + delivery.DELIVERY_TEXT + '</p><p>300 logical outcomes gồm 299 durable provider terminals và 1 OPS Timeout closure. '
        'Citation attribution: <code>APPLICATION_MATERIALIZED_FROM_MODEL_SELECTED_IDS</code>; không phải quote model tự chép. '
        'Source IDs hợp lệ và arithmetic verified chưa xác minh chỉ tiêu, kỳ, đơn vị, phạm vi hoặc nguồn bắt buộc.</p></details>')
    start = PAGE.index('<p class="notice">'); end = PAGE.index('</p>', start) + len('</p>')
    page = PAGE[:start] + '<p class="notice">' + notice + '</p>' + audit + PAGE[end:]
    page = page.replace('<h1>', '<h1>Composite · ', 1)
    page = page.replace('<p id="identity"></p>', '<p id="identity"></p><p id="composite-status" class="meta"></p>')
    page = page.replace("if(!r)return;", "if(!r){$('composite-status').textContent='';return;}$('composite-status').textContent=D.arms.map(arm=>arm+': '+r.answers[arm].status).join(' · ');")
    page = page.replace("parent.append(node('p','APPLICATION_MATERIALIZED_FROM_MODEL_SELECTED_IDS · Backend lấy nguyên văn từ IDs model chọn. Đây không phải quote model tự chép.','meta'));",
        "parent.append(node('p','Ứng dụng trích nguyên nguồn theo IDs model chọn.','meta'));")
    page = page.replace('function decimalPanel(parent,a,pdf){',
        "function decimalPanel(parent,a,pdf){if(a.delivery_origin)parent.append(node('p',a.delivery_origin.label+' · '+a.delivery_origin.record_id,'meta origin-line'));" )
    page = page.replace('</style>', '.origin-line{font-size:12px;padding:6px 8px;margin:8px 0;background:#eef4fa;border-left:3px solid #779bbb}</style>')
    return page.replace('__PAYLOAD__', encode_payload(value))


def build_workbench(suite, output):
    suite, output = Path(suite).resolve(), Path(output).resolve()
    delivery.require(not output.exists() and output.parent == OWN / 'runs'
        and output.name.startswith('source_contract_composite_workbench_'), 'append-only workbench output boundary')
    code = _code_pins(); verified = verify_composite(suite); delivery.check_ops_code(verified)
    metadata = delivery.delivery_metadata(verified); _check_code(code)
    html = _project(verified); _check_code(code); delivery.check_ops_code(verified); output.mkdir()
    with (output / 'index.html').open('x', encoding='utf8', newline='\n') as stream: stream.write(html)
    manifest = {'status': 'OFFLINE_COMPOSITE300_WORKBENCH_HUMAN_PENDING_NOT_PRODUCTION', 'schema_version': VERSION,
        'classification': delivery.CLASSIFICATION, 'qa_count': 150, 'arm_records': 300,
        'logical_outcome_count': 300, 'durable_provider_terminal_count': 299, 'ops_timeout_closure_count': 1,
        'terminal_count_semantics': 'LOGICAL_OUTCOMES_INCLUDING_ONE_OPS_CLOSURE',
        'source_composite_lock_sha256': verified['lock_sha256'], 'html_sha256': delivery._sha(output / 'index.html'),
        'presentation_only_change': 'NULLABLE_GROUNDING_CONFIDENCE_METADATA_ACCEPTED', 'code_pins': code, 'pre_API_ops_code_pins': verified['ops_code_pins'], 'delivery': metadata, 'Gold_content_reads': 0, 'new_model_API_calls': 0,
        'semantic_answer_verified': False, 'human_review_required': True, 'human_review_accepted': False,
        'service_promoted': False, 'automatic_release_authorized': False, 'original_runtime_pass': False,
        'PDF_contents_decoded': False, 'PDF_hash_and_magic_verified': True, 'FPT_opened': False}
    delivery.LEGACY._write(output / 'manifest.json', manifest)
    delivery.LEGACY._write(output / 'origin_ledger.json', verified['origin_ledger'])
    delivery.LEGACY._write(output / 'access_log.json', {'composite_gate_reads': verified.get('read_log', []),
        'stage': 'POST_STRICT_COMPOSITE300_GATE_GOLD_FREE_WORKBENCH', 'Gold_content_reads': 0, 'new_model_API_calls': 0})
    return {'workbench': str(output / 'index.html'), 'manifest': str(output / 'manifest.json'), 'qa_count': 150,
            'arm_records': 300, 'html_sha256': manifest['html_sha256'], 'source_composite_lock_sha256': verified['lock_sha256']}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__); parser.add_argument('--suite', required=True); parser.add_argument('--output', required=True)
    a = parser.parse_args(); print(json.dumps(build_workbench(a.suite, a.output), ensure_ascii=True))
