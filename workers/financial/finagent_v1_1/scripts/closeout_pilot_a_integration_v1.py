"""Close the integration exercise from durable receipts, without scoring accuracy."""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import statistics
import sys

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'runs/pilot_a_integration_20261102_a'
LIVE = OUT / 'live20_after_cache_fix'

def load(path):
    return json.loads(Path(path).read_text(encoding='utf8'))

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def write(path, value):
    with path.open('x', encoding='utf8') as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write('\n')

def main():
    registration = load(LIVE / 'registration.json')
    for name, digest in registration['code_pins'].items():
        assert sha(name) == digest, 'registered integration code changed'
    records, pins = [], {}
    for question in registration['questions']:
        folder = LIVE / question['qa_id']
        response = load(folder / 'response.json')
        proof = load(folder / 'parity_validation.json')
        assert response['http_status'] == 200 and proof['status'].startswith('PASS_LIVE_API_')
        body, result = response['body'], response['body']['result']
        assert body['requires_human_review'] and not body['production_verified']
        assert result['question'] == question['question']
        assert result['Gold_content_reads'] == 0 and not result['saved_predictions_read']
        assert result['retrieval_trace']['query_embedding_fresh']
        assert body['review']['human_review_status'] == 'PENDING_HUMAN_REVIEW'
        assert result['test_double'] is False
        for name in ('started.json', 'response.json', 'parity_validation.json'):
            path = folder / name
            pins[str(path.relative_to(ROOT))] = sha(path)
        for name in ('request_artifact', 'result_artifact'):
            path = Path(result[name])
            assert path.is_relative_to(ROOT / 'runs/pilot_a_service_20261102_a')
            pins[str(path.relative_to(ROOT))] = sha(path)
        records.append({'qa_id': question['qa_id'], 'document_id': question['document_id'],
            'request_id': body['request_id'], 'status': result['status'],
            'elapsed_seconds': response['elapsed_seconds'], 'citation_count': proof['citation_count'],
            'draft_id': proof['draft_id'], 'parity': 'PASS'})
    assert len(records) == 20 and len({r['request_id'] for r in records}) == 20
    boundary = load(OUT / 'live_boundary_validation.json')
    assert boundary['status'] == 'PASS_LIVE_BOUNDARY_VALIDATION'
    service = ROOT / 'runs/pilot_a_service_20261102_a'
    latest = sorted((service / 'sessions').iterdir())[-1]
    journal = [json.loads(row) for row in (latest / 'source_access.jsonl').read_text(encoding='utf8').splitlines()]
    assert not any(row['event'].startswith('DENIED_') for row in journal)
    provider_session = service / 'provider' / latest.name
    state = load(sorted((provider_session / 'states').glob('state_*.json'))[-1])['state']
    old = load(OUT / 'live20/PILOT_A_001/response.json')
    assert old['http_status'] == 503
    prior_sessions = sorted(path for path in (service / 'provider').iterdir() if path.name < latest.name)
    old_provider_calls = sum(load(sorted((path / 'states').glob('state_*.json'))[-1])['state']['calls_total'] for path in prior_sessions)
    assert old_provider_calls == 0
    for name in ('configs/pilot_a.local.json', 'configs/pilot_source_manifest.json',
            'scripts/start_candidate_a_pilot.ps1', 'scripts/stop_candidate_a_pilot.ps1',
            'scripts/stop_candidate_a_pilot_v1.py', 'scripts/smoke_candidate_a_live20_v2.py',
            'scripts/verify_pilot_a_live_boundaries_v1.py',
            'runs/pilot_a_integration_20261102_a/live_boundary_validation.json'):
        pins[name] = sha(ROOT / name)
    for path in sorted((ROOT / 'static/pilot_a_v1').glob('*')):
        if path.is_file():
            pins[str(path.relative_to(ROOT))] = sha(path)
    statuses = dict(Counter(r['status'] for r in records))
    document_counts = dict(Counter(r['document_id'] for r in records))
    result = {'created_at': datetime.now(timezone.utc).isoformat(),
        'status': 'LIVE_PILOT_API_READY_VISUAL_QA_PENDING', 'mode': 'INTERNAL_REVIEW_PILOT',
        'candidate': 'A', 'url': 'http://127.0.0.1:8788/',
        'integration_questions': 20, 'document_counts': document_counts, 'application_statuses': statuses,
        'logical_answer_requests': 20, 'provider_attempts': state['calls_total'],
        'live_request_parity_pass': 20, 'fresh_query_embeddings': 20,
        'saved_answers_used_as_inference': 0, 'Gold_content_reads_in_inference': 0,
        'source_audit_scope': 'TARGETED_PYTHON_FILE_EVENTS_NOT_OS_OR_WIRE_SANDBOX',
        'source_events_current_session': sum(row['event'] == 'REGISTERED_SOURCE_READ' for row in journal),
        'provider_fatal_status': state.get('fatal_provider_status'),
        'latency_seconds': {'first_cold_request': records[0]['elapsed_seconds'],
            'subsequent_median': statistics.median(r['elapsed_seconds'] for r in records[1:]),
            'subsequent_max': max(r['elapsed_seconds'] for r in records[1:])},
        'functional_tests': {'python': 68, 'frontend_node': 12},
        'visual_QA': {'status': 'BLOCKED_BROWSER_AUTOMATION_HOST_UNAVAILABLE',
            'details': 'Both browser access host and native computer-use pipe unavailable; no visual QA claimed.'},
        'accuracy_measured': False, 'human_acceptance': False, 'production_approved': False,
        'quality_conclusion_unchanged': 'NO_GO_M2_QUALITY', 'FPT_opened': False,
        'initial_failure_retained': {'path': 'runs/pilot_a_integration_20261102_a/live20',
            'http_status': 503, 'provider_POSTs': old_provider_calls,
            'reason': 'Missing offline BGE cache environment at service startup; fixed runtime path only.'},
        'records': records, 'artifact_sha256': pins,
        'hash_design': 'This receipt hashes external integration artifacts only; it does not hash itself or mutate prior frozen artifacts.'}
    write(OUT / 'pilot_integration_receipt.json', result)
    print(json.dumps({k: result[k] for k in ('status', 'integration_questions', 'application_statuses', 'provider_attempts', 'production_approved')}))

if __name__ == '__main__':
    main()
