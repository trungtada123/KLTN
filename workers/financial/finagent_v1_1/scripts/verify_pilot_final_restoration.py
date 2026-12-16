"""Check real restored V10, persisted review and source/PDF; no generation."""
import hashlib
import json
import urllib.error
import urllib.request
from run_pilot_final import ROOT, RUN, read, require, sha, stamp, write


def main():
    private = ROOT / '.runtime_cache/pilot_a_v1/demo_access.json'
    access = read(private)
    token = access['api_key']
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
    require(status == 200 and runtime['model_state'] == 'READY' and not runtime['generation_busy'], 'RESTORED_NOT_READY')
    status, raw, _ = request('/v1/ai-interpretation/status')
    actual = json.loads(raw)
    require(status == 200 and actual['version'] == 'pilot-a-v10-dialogue', 'RESTORED_VERSION_NOT_V10')
    require(request('/')[0] == 200, 'RESTORED_UI_FAILED')
    require(request('/v1/documents', authenticated=False)[0] == 401, 'RESTORED_AUTH_FAILED')
    require(sha(private) == read(RUN / 'runtime_ready.json')['credential_file_sha256'], 'ACCESS_FILE_CHANGED')
    rows = [json.loads(line) for line in (RUN / 'live_attempt_001/outcomes.jsonl').read_text(encoding='utf8').splitlines()]
    row = next(row for row in rows if row['case_id'] == 'SRC_E_ACB_01')
    draft = row['answer']['payload']['review']['draft_id']
    status, raw, _ = request('/v1/reviews/' + draft)
    review = json.loads(raw)
    require(status == 200 and review['human_review_status'] == 'PENDING_HUMAN_REVIEW'
            and review['revision'] == row['technical_review']['after_revision'], 'RESTORED_REVIEW_NOT_RETAINED')
    status, raw, _ = request('/v1/source-highlight', {'document_id': 'acb_dev2',
        'draft_id': draft, 'source_id': 'table_cell-2903'})
    source = json.loads(raw)
    require(status == 200 and source['source_id'] == 'table_cell-2903' and source['pdf_page'] == 72,
            'RESTORED_SOURCE_OPEN_FAILED')
    status, png, _ = request('/v1/documents/acb_dev2/pages/72/image')
    require(status == 200 and png.startswith(b'\x89PNG\r\n\x1a\n'), 'RESTORED_SOURCE_PAGE_FAILED')
    status, pdf, headers = request('/v1/documents/acb_dev2/pdf')
    require(status == 200 and pdf.startswith(b'%PDF-') and headers.get_content_type() == 'application/pdf',
            'RESTORED_PDF_FAILED')
    receipt = {'status': 'V10_RESTORED_READY_SOURCE_AND_REVIEW_VERIFIED', 'at': stamp(),
        'url': 'http://127.0.0.1:8788/', 'version': actual['version'], 'runtime': runtime,
        'same_existing_access': True, 'review_retained': True, 'technical_comment_not_human_acceptance': True,
        'source_id': source['source_id'], 'pdf_page': 72, 'source_highlight_http_status': 200,
        'png_sha256': hashlib.sha256(png).hexdigest(), 'pdf_sha256': hashlib.sha256(pdf).hexdigest(),
        'unauthorized_documents_http_status': 401, 'root_http_status': 200,
        'browser_visual_check': 'NOT_MEASURED_BROWSER_ACCESS_HOST_UNAVAILABLE',
        'provider_calls': 0, 'candidate_activated': False, 'production_approved': False}
    write(RUN / 'service_restoration_verification.json', receipt)
    print(json.dumps(receipt))


if __name__ == '__main__':
    main()
