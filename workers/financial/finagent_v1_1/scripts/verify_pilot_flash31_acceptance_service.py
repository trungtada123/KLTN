"""Check the real loopback service, saved review, source page and PDF without generation."""
import argparse
import hashlib
import json
import urllib.error
import urllib.request

from run_pilot_flash31_acceptance import ROOT, RUN, read, require, sha, stamp, write, MODEL_ID


def main(expect_candidate):
    private = ROOT / '.runtime_cache/pilot_a_v1/demo_access.json'
    token = read(private)['api_key']

    def request(path, data=None, *, authenticated=True):
        headers = {'Authorization': 'Bearer ' + token} if authenticated else {}
        if data is not None:
            headers['Content-Type'] = 'application/json'
            data = json.dumps(data).encode('utf8')
        req = urllib.request.Request('http://127.0.0.1:8788' + path, data=data, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as response:
                return response.status, response.read(), response.headers
        except urllib.error.HTTPError as error:
            return error.code, error.read(), error.headers

    status, raw, _ = request('/v1/runtime/status')
    runtime = json.loads(raw)
    require(status == 200 and runtime['model_state'] == 'READY', 'SERVING_MODEL_NOT_READY')
    status, raw, _ = request('/v1/ai-interpretation/status')
    observed = json.loads(raw)
    from finagent_pilot_flash31_runtime.api import VERSION
    expected = VERSION if expect_candidate else 'pilot-a-v10-dialogue'
    require(status == 200 and observed['version'] == expected, 'SERVING_VERSION_MISMATCH')
    require(request('/')[0] == 200 and request('/assets/pilot_a_v10/app.js')[0] == 200, 'SERVING_UI_FAILED')
    require(request('/v1/documents', authenticated=False)[0] == 401, 'SERVING_AUTH_FAILED')
    status, raw, _ = request('/v1/documents')
    require(status == 200, 'EXISTING_ACCESS_FAILED')
    ready = RUN / 'runtime_ready.json'
    if ready.exists():
        require(sha(private) == read(ready)['credential_file_sha256'], 'ACCESS_FILE_CHANGED')

    if expect_candidate:
        require(observed.get('model') == observed.get('interpreter_model') == MODEL_ID,
                'SERVING_MODEL_METADATA_MISMATCH')
        require(observed['human_review_required'] is True and observed['production_verified'] is False
                and observed['automatic_release_authorized'] is False, 'SERVING_REVIEW_POLICY_MISMATCH')
        attempt = RUN / read(RUN / 'selected_attempt.json')['selected_attempt']
        case, source_id = 'A02_FX_SUBTOTAL', 'table_cell-3583'
    else:
        attempt = ROOT / 'runs/pilot_final_20261104_a/live_attempt_001'
        case, source_id = 'SRC_E_ACB_01', 'table_cell-2903'
    rows = [json.loads(line) for line in (attempt / 'outcomes.jsonl').read_text(encoding='utf8').splitlines()]
    row = next(row for row in rows if row['case_id'] == case)
    draft = row['answer']['payload']['review']['draft_id']
    status, raw, _ = request('/v1/reviews/' + draft)
    detail = json.loads(raw)
    require(status == 200 and detail['human_review_status'] == 'PENDING_HUMAN_REVIEW'
            and detail['revision'] == row['technical_review']['after_revision'], 'SERVING_REVIEW_NOT_RETAINED')
    document = row['document_id']
    status, raw, _ = request('/v1/source-highlight', {'document_id': document, 'draft_id': draft, 'source_id': source_id})
    source = json.loads(raw)
    require(status == 200 and source['source_id'] == source_id and source['boxes'], 'SERVING_SOURCE_FAILED')
    page = source['pdf_page']
    status, png, _ = request(f'/v1/documents/{document}/pages/{page}/image')
    require(status == 200 and png.startswith(b'\x89PNG\r\n\x1a\n'), 'SERVING_PAGE_FAILED')
    status, pdf, headers = request(f'/v1/documents/{document}/pdf')
    expected_pdf = read(ROOT / 'configs/pilot_source_manifest.json')['documents'][document]['pdf_sha256']
    require(status == 200 and pdf.startswith(b'%PDF-') and headers.get_content_type() == 'application/pdf'
            and hashlib.sha256(pdf).hexdigest() == expected_pdf, 'SERVING_PDF_FAILED')
    receipt = {'status': 'ACTIVE_PILOT_READY_AND_SOURCE_VERIFIED', 'at': stamp(), 'version': expected,
        'model': observed.get('model'), 'interpreter_model': observed.get('interpreter_model'),
        'candidate_active': expect_candidate, 'url': 'http://127.0.0.1:8788/', 'runtime': runtime,
        'existing_access_works': True, 'review_retained': True, 'human_review_required': True,
        'source_id': source_id, 'pdf_page': page, 'pdf_sha256': expected_pdf,
        'ui_and_assets_http_200': True, 'unauthorized_documents_http_status': 401,
        'provider_calls': 0, 'production_approved': False}
    write(RUN / 'service_verification.json', receipt)
    print(json.dumps(receipt))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate', action='store_true')
    main(parser.parse_args().candidate)
