"""Run pinned clarification diagnostics; never retrieve or generate answers."""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time

import requests

from finagent_pilot_clarify.understanding import interpret_question

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'runs/question_understanding_30_20261102_a'
EXPECTED_CASES = '0871e9dc64449336176f1ffd98c4072ff13b597c1aa56ed71bf581453d865875'
EXPECTED_PREREG = 'cb38bfbb898b9ce5ea318ac8e73b4e397d665e00ec0046c6a8379d6fd76b5ebf'


def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_new(path, value):
    with Path(path).open('x', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def main():
    assert sha(OUT / 'cases.jsonl') == EXPECTED_CASES
    assert sha(OUT / 'preregistration.json') == EXPECTED_PREREG
    cases = [json.loads(line) for line in (OUT / 'cases.jsonl').read_text(encoding='utf8').splitlines() if line.strip()]
    assert len(cases) == len({case['id'] for case in cases}) == 30
    assert Counter(case['type'] for case in cases) == {'clear': 12, 'ambiguous': 12, 'followup': 6}
    contexts = {row['document_id']: row for row in read(OUT / 'contexts_only.json')}
    previous = read(ROOT / 'runs/pilot_question_clarification_20261102_a/release_receipt.json')
    pinned = read(ROOT / 'runs/pilot_question_clarification_20261102_a/locked_hashes.json')['pins']
    code_pins = {name: digest for name, digest in pinned.items() if name.startswith(
        ('src/finagent_pilot_clarify/', 'static/pilot_a_v5/', 'configs/pilot_a_clarify.'))}
    assert all(sha(ROOT / name) == digest for name, digest in code_pins.items())
    source_context_sha = sha(OUT / 'contexts_only.json')
    access = read(ROOT / '.runtime_cache/pilot_a_v1/demo_access.json')
    base = access['url'].rstrip('/')
    client = requests.Session()
    client.trust_env = False
    client.headers.update({'Authorization': 'Bearer ' + access['api_key']})
    status = client.get(base + '/v1/clarification/status', timeout=10)
    status.raise_for_status()
    assert status.json()['version'] == 'pilot-a-v5-clarify'
    write_new(OUT / 'execution_protocol.json', {
        'registered_at': datetime.now(timezone.utc).isoformat(), 'cases_sha256': EXPECTED_CASES,
        'preregistration_sha256': EXPECTED_PREREG, 'contexts_sha256': source_context_sha,
        'implementation_pins': code_pins, 'service_session': previous['service_session'],
        'method': 'LIVE_HTTP_INTERPRET_PLUS_ACTUAL_SERVER_JOURNAL_AND_PURE_LOCAL_TRACE',
        'allowed_http_paths': ['/v1/clarification/status', '/v1/query/interpret'],
        'min_request_interval_seconds': 3.2, 'request_timeout_seconds': 30, 'automatic_retries': 0,
        'prior_setup_failure': 'RETAIN_PRIOR_DECISION_AND_MARK_FOLLOWUP_BLOCKED_DO_NOT_FABRICATE_HISTORY',
        'clarification_stage_only': True, 'retrieval_executed': False, 'Gemini_calls': 0,
        'no_pilot_modifications': True, 'financial_answer_accuracy_evaluated': False,
        'additional_followup_diagnostic': 'Lost prior intent is reported separately from contradictory intent; all remain in denominator.'})

    journal = ROOT / previous['service_session'] / 'clarifications'
    log = (OUT / 'http_requests.jsonl').open('x', encoding='utf8')
    outcomes = (OUT / 'outcomes.jsonl').open('x', encoding='utf8')
    last_request = 0.0
    http_count, saved = 0, []

    def call(body):
        nonlocal last_request, http_count
        time.sleep(max(0.0, 3.2 - (time.monotonic() - last_request)))
        began = time.monotonic()
        http_count += 1
        try:
            response = client.post(base + '/v1/query/interpret', json=body, timeout=30)
            try:
                value = response.json()
            except ValueError:
                value = {'unparseable_json': True}
            record = {'http_status': response.status_code, 'decision': value,
                      'elapsed_seconds': time.monotonic() - began,
                      'request_id': response.headers.get('x-request-id'), 'operational_error': None}
            if response.status_code != 200:
                record['operational_error'] = 'HTTP_' + str(response.status_code)
        except requests.RequestException as exc:
            record = {'http_status': None, 'decision': None, 'elapsed_seconds': time.monotonic() - began,
                      'request_id': None, 'operational_error': type(exc).__name__}
        last_request = time.monotonic()
        log.write(json.dumps({'request_number': http_count, 'path': '/v1/query/interpret', 'body': body,
                              **record}, ensure_ascii=False) + '\n')
        log.flush()
        return record

    def get_facts(decision):
        if not isinstance(decision, dict) or not decision.get('session_id'):
            return None
        for path in journal.glob('event_*.json'):
            row = read(path)
            if (row['session_id'] == decision['session_id'] and row['revision'] == decision['revision']
                    and row['event'] in {'QUESTION_SEARCH', 'QUESTION_CLARIFY'}):
                return row.get('facts')
        return None

    try:
        for i, case in enumerate(cases, 1):
            doc, question = case['document_id'], case['question']
            prior, history, setup_error = None, [], None
            if case.get('prior_question'):
                prior = call({'document_id': doc, 'question': case['prior_question']})
                prior['server_facts'] = get_facts(prior['decision'])
                prior['local_trace'] = interpret_question(case['prior_question'], contexts[doc])
                if prior['operational_error']:
                    setup_error = 'PRIOR_HTTP_FAILURE'
                elif prior['decision'].get('action') != 'SEARCH':
                    setup_error = 'PRIOR_NOT_SEARCH'
                else:
                    history = [{'kind': 'confirmed_intent', 'document_id': doc, 'confirmed': True,
                        'original_question': case['prior_question'],
                        'resolved_question': prior['decision']['resolved_question'],
                        'facts': prior['server_facts'], 'slots': prior['server_facts']}]
            if setup_error:
                record = {'http_status': None, 'decision': None, 'elapsed_seconds': 0,
                          'request_id': None, 'operational_error': None,
                          'local_trace': None, 'server_facts': None, 'parity': None}
            else:
                body = {'document_id': doc, 'question': question}
                if prior:
                    body['context_session_id'] = prior['decision']['session_id']
                record = call(body)
                trace = interpret_question(question, contexts[doc], history=history)
                server_facts = get_facts(record['decision'])
                record.update(local_trace=trace, server_facts=server_facts,
                    parity={'action': (record['decision'] or {}).get('action') == trace['action'],
                            'facts': server_facts == trace['facts']})
            record.update(case_id=case['id'], document_id=doc, type=case['type'], question=question,
                          prior=prior, setup_error=setup_error, answer_submitted=False)
            outcomes.write(json.dumps(record, ensure_ascii=False) + '\n')
            outcomes.flush()
            saved.append(record)
            print(f"{i}/30 {case['id']} => {setup_error or record['operational_error'] or record['decision']['action']}", flush=True)
    finally:
        log.close()
        outcomes.close()
    assert len(saved) == 30
    assert sha(OUT / 'cases.jsonl') == EXPECTED_CASES and sha(OUT / 'contexts_only.json') == source_context_sha
    assert all(sha(ROOT / name) == digest for name, digest in code_pins.items())
    session_ids = {decision['session_id'] for row in saved for decision in
                   [row.get('decision'), (row.get('prior') or {}).get('decision')]
                   if isinstance(decision, dict) and decision.get('session_id')}
    own_events = [read(path) for path in journal.glob('event_*.json')]
    own_events = [event for event in own_events if event['session_id'] in session_ids]
    assert not any(event['event'].startswith('BOUND_ANSWER') for event in own_events)
    write_new(OUT / 'predictions_lock.json', {
        'status': 'LOCKED_QUESTION_UNDERSTANDING_30', 'created_at': datetime.now(timezone.utc).isoformat(),
        'cases_sha256': EXPECTED_CASES, 'preregistration_sha256': EXPECTED_PREREG,
        'outcomes_path': str((OUT / 'outcomes.jsonl').relative_to(ROOT)),
        'outcomes_sha256': sha(OUT / 'outcomes.jsonl'), 'records': len(saved),
        'http_requests': http_count, 'http_log_sha256': sha(OUT / 'http_requests.jsonl'),
        'implementation_pins_unchanged': True, 'our_bound_answer_events': 0,
        'retrieval_calls': 0, 'Gemini_calls': 0, 'Gold_content_reads': 0, 'FPT_content_reads': 0,
        'evaluation_started_before_lock': False})
    print(json.dumps({'status': 'LOCKED_QUESTION_UNDERSTANDING_30', 'records': len(saved),
                      'http_requests': http_count, 'Gemini_calls': 0}), flush=True)


if __name__ == '__main__':
    main()
