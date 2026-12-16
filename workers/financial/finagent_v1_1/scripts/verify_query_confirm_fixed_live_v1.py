"""One live AI clarification -> bound answer -> PDF highlight smoke."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time

import requests

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/query_confirm_fixed_pilot_20261102_a'


def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def main():
    assert read(RUN / 'gate_review.json')['gate'] == 'PASS'
    activation = read(RUN / 'activation_manifest.json')
    assert activation['status'] == 'QUERY_CONFIRM_LOCAL_PILOT_ACTIVATED_PENDING_LIVE_SMOKE'
    path = RUN / 'live_smoke.json'
    assert not path.exists(), 'Retain original live smoke'
    access = read(ROOT / '.runtime_cache/pilot_a_v1/demo_access.json')
    client = requests.Session()
    client.trust_env = False
    client.headers['Authorization'] = 'Bearer ' + access['api_key']
    base = access['url'].rstrip('/')
    calls = []

    def call(method, route, body=None, timeout=180, expected=200):
        began = time.monotonic()
        response = client.request(method, base + route, json=body, timeout=timeout)
        value = response.json()
        calls.append({'method': method, 'route': route, 'status': response.status_code,
                      'elapsed_seconds': time.monotonic() - began, 'payload': value})
        assert response.status_code == expected, (route, response.status_code)
        assert response.headers.get('cache-control') == 'no-store'
        return value

    report = {'created_at': datetime.now(timezone.utc).isoformat(), 'status': 'LIVE_SMOKE_INCOMPLETE',
        'purpose': 'AUTOMATED_INTERNAL_PILOT_OPERATIONAL_SMOKE_NOT_USER_FINANCIAL_INTENT_OR_HUMAN_ACCEPTANCE',
        'answer_quality_evaluated': False, 'human_accepted': False, 'production_approved': False,
        'requests': calls, 'semantic_retries': 0}
    try:
        runtime = call('GET', '/v1/runtime/status')
        assert runtime['model_state'] == 'READY' and not runtime['generation_busy']
        assert call('GET', '/v1/ai-interpretation/status')['interpreter'] == 'AI'
        home = client.get(base + '/', timeout=10)
        assert home.status_code == 200 and '/assets/pilot_a_v8/app.js' in home.text
        decision = call('POST', '/v1/query/interpret', {'document_id': 'acb_dev2',
            'question': 'Lợi nhuận kỳ này của ACB bao nhiêu?'})
        assert decision['interpreter_model'] == 'gemini-3.5-flash-lite'
        assert decision['action'] == 'CLARIFY', decision
        assert not decision.get('resolved_question')
        # Test input is explicitly chosen by the automation, never a real user's hidden preference.
        chosen = next((option for option in decision['options'] if 'sau thuế' in option['label'].casefold()), None)
        body = {'document_id': 'acb_dev2', 'session_id': decision['session_id'],
                'expected_revision': decision['revision']}
        body.update({'selected_option_id': chosen['id']} if chosen else
                    {'free_text': 'Tôi muốn lợi nhuận sau thuế sáu tháng đầu năm 2025 theo báo cáo riêng.'})
        resolved = call('POST', '/v1/query/resolve', body)
        assert resolved['action'] == 'SEARCH', resolved
        assert resolved['original_question'] == decision['original_question']
        assert 'sau thuế' in resolved['resolved_question'].casefold()
        answer_body = {'document_id': 'acb_dev2', 'session_id': resolved['session_id'],
                       'expected_revision': resolved['revision']}
        answer = call('POST', '/v1/query/answer', answer_body, timeout=330)
        assert answer['query_context']['resolved_question'] == resolved['resolved_question']
        assert answer['query_context']['original_question'] == decision['original_question']
        draft_id = answer['review']['draft_id']
        saved = call('GET', '/v1/drafts/' + draft_id)
        assert saved['snapshot']['question'] == resolved['resolved_question']
        call('POST', '/v1/query/answer', answer_body, timeout=20, expected=409)
        citations = answer['result'].get('citations', [])
        source_id = citations[0]['source_id'] if citations else next(iter(answer['result']['source_catalog']))
        highlight = call('POST', '/v1/source-highlight', {'document_id': 'acb_dev2',
            'draft_id': draft_id, 'source_id': source_id}, timeout=60)
        assert highlight['source_id'] == source_id
        page = highlight['pdf_page']
        geometry = call('GET', f'/v1/documents/acb_dev2/pages/{page}/geometry', timeout=60)
        image = client.get(base + f'/v1/documents/acb_dev2/pages/{page}/image?scale=1', timeout=60)
        assert image.status_code == 200 and image.headers['content-type'].startswith('image/png')
        assert image.content.startswith(b'\x89PNG\r\n\x1a\n')
        (RUN / 'live_source_page.png').write_bytes(image.content)
        report.update(status='PASS_LIVE_AI_CLARIFY_ANSWER_SOURCE_ONCE', draft_id=draft_id,
            question=decision['original_question'], resolved_question=resolved['resolved_question'],
            selected_option=chosen['label'] if chosen else None, duplicate_submission_status=409,
            source_highlight_resolved=True, source_is_answer_citation=bool(citations),
            answer_status=answer['result'].get('status'))
        report.update(pdf_page=page, pdf_geometry=geometry,
            pdf_page_image_sha256=hashlib.sha256(image.content).hexdigest(),
            browser_render_verified=False, PDF_page_HTTP_200=True)
    except Exception as exc:
        report.update(status='FAIL_LIVE_AI_PILOT_SMOKE', error_type=type(exc).__name__)
        raise
    finally:
        with path.open('x', encoding='utf8') as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
    print(json.dumps({'status': report['status'], 'requests': len(calls), 'source_highlight_resolved': True}, ensure_ascii=False))


if __name__ == '__main__':
    main()
