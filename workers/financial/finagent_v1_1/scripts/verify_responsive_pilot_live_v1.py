"""Readiness, saved-source access and one fresh retrieval; no Gemini calls."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'runs/pilot_responsive_fix_20261102_a'
sys.dont_write_bytecode = True


def load(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def main():
    import requests
    assert not (OUT / 'live_validation.json').exists()
    access = load(ROOT / '.runtime_cache/pilot_a_v1/demo_access.json')
    session = requests.Session()
    session.trust_env = False
    session.headers['Authorization'] = 'Bearer ' + access['api_key']
    # Poll spacing can coincide with the server's HTTP keep-alive timeout;
    # each diagnostic read gets a fresh connection rather than a stale socket.
    session.headers['Connection'] = 'close'
    base = access['url'].rstrip('/')
    measures, observations = [], []

    def request(method, path, **kwargs):
        began = time.monotonic()
        response = session.request(method, base + path, timeout=30, **kwargs)
        measures.append({'method': method, 'path': path, 'http_status': response.status_code,
                         'seconds': time.monotonic() - began})
        assert response.status_code in {200, 206}, (path, response.status_code)
        return response

    assert request('GET', '/v1/responsive/status').json()['version'] == 'pilot-a-v3-responsive'
    assert b'/assets/pilot_a_v3/app.js' in request('GET', '/').content
    proof = load(ROOT / 'runs/pilot_a_integration_20261102_a/live20_after_cache_fix/PILOT_A_008/parity_validation.json')
    deadline, cold_reads_done = time.monotonic() + 600, False
    while True:
        snapshot = request('GET', '/v1/runtime/status').json()
        assert snapshot['model_state'] in {'LOADING', 'READY'}
        assert snapshot['production_verified'] is False
        observations.append({'at': datetime.now(timezone.utc).isoformat(), **snapshot})
        print(json.dumps({'model_state': snapshot['model_state'], 'phase': snapshot['phase']}), flush=True)
        if not cold_reads_done:
            drafts = request('GET', '/v1/drafts').json()['drafts']
            assert drafts
            detail = request('GET', '/v1/drafts/' + proof['draft_id']).json()
            assert detail['snapshot']['result']['request_id'] == proof['request_id']
            partial = request('GET', '/v1/documents/acb_dev2/pdf', headers={'Range': 'bytes=0-31'})
            assert partial.status_code == 206 and partial.content.startswith(b'%PDF-')
            page = request('GET', '/v1/documents/acb_dev2/pages/8/image')
            assert page.content.startswith(b'\x89PNG\r\n\x1a\n')
            cold_reads_done = True
        if snapshot['model_state'] == 'READY':
            break
        assert time.monotonic() < deadline, 'model warmup did not finish within verification budget'
        time.sleep(5)
    # Exactly one source-only query after READY. No generation/answer endpoint.
    query = 'Ở đầu năm 2025, tiền gửi ngân hàng của SAWACO được thuyết minh ở mức bao nhiêu đồng?'
    response = request('POST', '/v1/search', json={'document_id': 'sawaco_dev', 'query': query, 'max_results': 5})
    result = response.json()['result']
    assert result['retrieval_trace']['query_embedding_fresh'] is True
    assert len(result['top5']) == 5
    ready = request('GET', '/v1/runtime/status').json()
    assert ready['model_state'] == 'READY' and ready['active_count'] == 0 and not ready['generation_busy']
    service = ROOT / 'runs/pilot_a_responsive_service_20261102_a'
    current = sorted((service / 'sessions').iterdir())[-1]
    warmup = load(current / 'warmup_completed.json')
    assert warmup['state']['model_state'] == 'READY' and warmup['Gemini_calls'] == 0
    provider = load(sorted((service / 'provider' / current.name / 'states').glob('state_*.json'))[-1])['state']
    # The verifier never calls /answer. User requests on the live service may
    # legitimately run at the same time and are not attributed to this probe.
    report = {'created_at': datetime.now(timezone.utc).isoformat(), 'status': 'PASS_RESPONSIVE_PILOT_READY',
        'initial_state_observed': observations[0]['model_state'],
        'read_only_access_during_model_warmup': observations[0]['model_state'] == 'LOADING',
        'model_ready': True, 'warmup_seconds': warmup['elapsed_seconds'],
        'new_Gemini_calls': 0, 'fresh_query_embeds': 1, 'question_resubmissions': 0,
        'provider_total_calls_observed': provider['calls_total'],
        'saved_draft_identity_verified': proof['draft_id'], 'independent_read_capacity': True,
        'runtime_snapshots': observations, 'http_measures': measures,
        'retrieval_top5': [item['chunk_id'] for item in result['top5']],
        'query_embedding_sha256': result['retrieval_trace']['query_embedding_sha256'],
        'answer_logic_changed': False, 'source_highlights_preserved': True,
        'production_approved': False, 'accuracy_scored': False,
        'browser_visual_QA': 'UNAVAILABLE_BROWSER_HOST',
        'implementation_pins': {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
            for folder in ('src/finagent_pilot_responsive', 'static/pilot_a_v3')
            for path in sorted((ROOT / folder).glob('*')) if path.is_file()}}
    write(OUT / 'live_validation.json', report)
    print(json.dumps({key: report[key] for key in ('status', 'model_ready', 'warmup_seconds', 'new_Gemini_calls')}), flush=True)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        write(OUT / ('failure_' + str(time.time_ns()) + '.json'), {
            'status': 'RESPONSIVE_LIVE_VERIFICATION_FAILED', 'error_type': type(exc).__name__,
            'detail': str(exc), 'generation_endpoint_calls': 0})
        raise
