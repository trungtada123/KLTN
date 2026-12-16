"""Materialize fixed Candidate A Top5 for locked interpreter queries."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time

import requests

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/ai_query_interpreter_20261102_a'


def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write(path, value):
    with Path(path).open('x', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def main():
    lock = read(RUN / 'intent_predictions_lock.json')
    assert lock['status'] == 'LOCKED_AI_RULES_INTENT_30X2'
    assert sha(RUN / 'intent_outcomes.jsonl') == lock['outcomes_sha256']
    prereg = read(RUN / 'experiment_preregistration.json')
    assert sha(RUN / 'experiment_preregistration.json') == lock['preregistration_sha256']
    assert sha(RUN / 'cases.jsonl') == prereg['cases_sha256']
    outcomes = [json.loads(line) for line in (RUN / 'intent_outcomes.jsonl').read_text(encoding='utf8').splitlines()]
    cases = [json.loads(line) for line in (RUN / 'cases.jsonl').read_text(encoding='utf8').splitlines()]
    queue = []
    for outcome in outcomes:
        stages = outcome['stages']
        for stage in ('initial', 'resolve'):
            current = stages.get(stage) or {}
            decision = current.get('decision') or {}
            if decision.get('action') == 'SEARCH' and not current.get('operational_error') and not current.get('validation_error'):
                queue.append({'case_id': outcome['case_id'], 'document_id': outcome['document_id'],
                    'arm': outcome['arm'], 'stage': 'resolved' if stage == 'resolve' else 'initial',
                    'query': decision['resolved_question']})
    for case in cases:
        query = case.get('reference_query_after_reply') if case['expected_action'] == 'CLARIFY' else case.get('reference_query')
        assert isinstance(query, str) and query.strip(), case['id']
        queue.append({'case_id': case['id'], 'document_id': case['document_id'], 'arm': 'reference',
                      'stage': 'reference', 'query': query})
    access = read(ROOT / '.runtime_cache/pilot_a_v1/demo_access.json')
    client = requests.Session()
    client.trust_env = False
    client.headers['Authorization'] = 'Bearer ' + access['api_key']
    base = access['url'].rstrip('/')
    runtime = client.get(base + '/v1/runtime/status', timeout=10)
    runtime.raise_for_status()
    assert runtime.json()['model_state'] == 'READY'
    write(RUN / 'retrieval_queue.json', {'created_at': datetime.now(timezone.utc).isoformat(),
        'intent_predictions_lock_sha256': sha(RUN / 'intent_predictions_lock.json'),
        'requests': queue, 'top_k': 5, 'query_cache_used': False, 'retriever_changed': False})
    last, records = 0.0, []
    with (RUN / 'retrieval_outcomes.jsonl').open('x', encoding='utf8') as stream:
        for index, item in enumerate(queue, 1):
            time.sleep(max(0, 2.3 - (time.monotonic() - last)))
            began = time.monotonic()
            try:
                response = client.post(base + '/v1/search', json={'document_id': item['document_id'],
                    'query': item['query'], 'max_results': 5}, timeout=310)
                envelope = response.json()
                value = envelope.get('result', {}) if response.status_code == 200 else envelope
                if response.status_code == 200:
                    assert value['question'] == item['query'] and value['document_id'] == item['document_id']
                    assert len(value['results']) == 5
                record = {**item, 'http_status': response.status_code,
                    'results': value.get('results', []), 'retrieval_trace': value.get('retrieval_trace'),
                    'elapsed_seconds': time.monotonic() - began,
                    'operational_error': None if response.status_code == 200 else 'HTTP_' + str(response.status_code),
                    'error_detail': value.get('detail'), 'financial_answer_generated': False}
            except (requests.RequestException, ValueError) as exc:
                record = {**item, 'http_status': None, 'results': [], 'elapsed_seconds': time.monotonic() - began,
                    'operational_error': type(exc).__name__, 'financial_answer_generated': False}
            last = time.monotonic()
            stream.write(json.dumps(record, ensure_ascii=False) + '\n')
            stream.flush()
            records.append(record)
            print(f"{index}/{len(queue)} {item['arm']} {item['case_id']} {item['stage']} => {record['http_status']}", flush=True)
    assert all(sha(ROOT / name) == digest for name, digest in prereg['implementation_pins'].items())
    write(RUN / 'predictions_lock.json', {
        'status': 'LOCKED_AI_RULES_INTENT_RETRIEVAL', 'created_at': datetime.now(timezone.utc).isoformat(),
        'records': 60, 'retrieval_records': len(records), 'cases_sha256': prereg['cases_sha256'],
        'experiment_preregistration_sha256': sha(RUN / 'experiment_preregistration.json'),
        'intent_outcomes_sha256': sha(RUN / 'intent_outcomes.jsonl'),
        'retrieval_outcomes_sha256': sha(RUN / 'retrieval_outcomes.jsonl'),
        'implementation_unchanged': True, 'retriever_changed': False,
        'retrieval_top_k': 5, 'answer_generation_calls': 0, 'Gold_reads': 0, 'FPT_reads': 0,
        'evaluation_started_before_lock': False})
    print(json.dumps({'status': 'LOCKED_AI_RULES_INTENT_RETRIEVAL', 'retrieval_records': len(records)}), flush=True)


if __name__ == '__main__':
    main()
