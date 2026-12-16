"""One live bound-answer smoke; no benchmark evaluation or selective retry."""
from datetime import datetime, timezone
import json
from pathlib import Path
import time

import requests

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'runs/pilot_question_clarification_20261102_a'


def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def main():
    output = OUT / 'live_answer_validation.json'
    assert not output.exists(), 'Retain the original smoke attempt'
    access = read(ROOT / '.runtime_cache/pilot_a_v1/demo_access.json')
    client = requests.Session()
    client.trust_env = False
    client.headers['Authorization'] = 'Bearer ' + access['api_key']
    base = access['url'].rstrip('/')
    runtime = client.get(base + '/v1/runtime/status', timeout=10)
    runtime.raise_for_status()
    assert runtime.json()['model_state'] == 'READY' and not runtime.json()['generation_busy']
    validation = read(OUT / 'live_http_validation.json')
    case = next(row for row in validation['cases'] if row.get('case') == 'click_then_optional_free_text')
    decision = case['resolved']
    body = {key: decision[key] for key in ('document_id', 'session_id')}
    body['expected_revision'] = decision['revision']
    began = time.monotonic()
    response = client.post(base + '/v1/query/answer', json=body, timeout=330)
    report = {'created_at': datetime.now(timezone.utc).isoformat(), 'answer_submissions': 1,
        'status': 'LIVE_ANSWER_OPERATIONAL_FAILURE', 'http_status': response.status_code,
        'elapsed_seconds': time.monotonic() - began, 'selective_retries': 0,
        'Gold_content_reads': 0, 'FPT_content_reads': 0, 'answer_accuracy_evaluated': False,
        'browser_render_verified': False}
    try:
        payload = response.json()
    except ValueError:
        payload = {'parseable_json': False}
    report['payload'] = payload
    if response.status_code == 200:
        context = payload['query_context']
        assert context['original_question'] == case['original']['original_question']
        assert context['resolved_question'] == decision['resolved_question']
        assert context['clarifications']
        draft_id = payload['review']['draft_id']
        draft = client.get(base + '/v1/drafts/' + draft_id, timeout=30)
        draft.raise_for_status()
        snapshot = draft.json()['snapshot']
        assert snapshot['question'] == decision['resolved_question']
        assert snapshot['document_id'] == 'acb_dev2'
        duplicate = client.post(base + '/v1/query/answer', json=body, timeout=10)
        assert duplicate.status_code == 409
        report.update(status='PASS_LIVE_CLARIFIED_ANSWER_STORED_ONCE', draft_id=draft_id,
                      stored_question_exact=True, duplicate_submission_status=409)
        citations = payload['result'].get('citations', [])
        if citations:
            highlight = client.post(base + '/v1/source-highlight', json={
                'document_id': 'acb_dev2', 'draft_id': draft_id, 'source_id': citations[0]['source_id']}, timeout=45)
            highlight.raise_for_status()
            report['source_highlight'] = highlight.json()
            report['source_highlight_resolved'] = True
    with output.open('x', encoding='utf8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    print(json.dumps({key: report[key] for key in ('status', 'http_status', 'answer_submissions', 'elapsed_seconds')}))
    if response.status_code != 200:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
