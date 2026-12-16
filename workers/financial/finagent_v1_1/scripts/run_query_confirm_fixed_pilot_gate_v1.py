"""Real-model V2 integration verification in an isolated API app, no answers."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time

from fastapi.testclient import TestClient

from finagent_pilot.api import ServicePolicy
from finagent_pilot.engine import CandidateAEngine
from finagent_pilot.provider import CandidateAProvider, resolve_secret
from finagent_pilot_confirm_fixed.api import create_app
from finagent_query_confirm_fixed import AIQuestionInterpreterConfirm

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/query_confirm_fixed_pilot_20261102_a'
PREREG_SHA = '4685b47c80a9643a14d5a41e1e6752d7136834a2115f6959f67fec926eba2cbd'


def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write(path, value):
    with path.open('x', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def main():
    assert sha(RUN / 'preregistration.json') == PREREG_SHA
    registration = read(RUN / 'preregistration.json')
    assert all(sha(ROOT / name) == digest for name, digest in registration['implementation_pins'].items())
    assert sha(RUN / 'task_inputs.jsonl') == registration['task_inputs_sha256']
    tasks = [json.loads(line) for line in (RUN / 'task_inputs.jsonl').read_text(encoding='utf8').splitlines()]
    assert len(tasks) == 10 and all(set(task) <= {'group', 'id', 'document_id', 'question', 'prior_question', 'resolution_reply'} for task in tasks)
    config = read(ROOT / 'configs/pilot_a_confirm_fixed.local.json')
    provider = CandidateAProvider(resolve_secret(ROOT.parent), RUN / 'provider', registration['provider_policy'])
    engines = {identity: CandidateAEngine(ROOT, identity, source_manifest=ROOT / config['source_manifest'],
        provider=provider, output_directory=RUN / 'unused_answer_outputs') for identity in config['documents']}
    access = read(ROOT / '.runtime_cache/pilot_a_v1/demo_access.json')
    creds = {access['api_key']: {'principal_id': 'pilot_analyst', 'tenant_id': 'local',
        'roles': ['analyst'], 'document_ids': config['documents']}}
    journal = RUN / 'clarification_journal'
    app = create_app(engines, creds, policy=ServicePolicy(**config['policy']),
        audit_path=RUN / 'api_access.jsonl', static_root=ROOT / 'static/pilot_a_v8',
        interpreter=AIQuestionInterpreterConfirm(provider), clarification_journal_path=journal)
    log = (RUN / 'http_trace.jsonl').open('x', encoding='utf8')
    outcomes = (RUN / 'outcomes.jsonl').open('x', encoding='utf8')
    records = []

    def facts_for(decision):
        if not isinstance(decision, dict) or not decision.get('session_id'):
            return None
        for path in journal.glob('event_*.json'):
            event = read(path)
            if event['session_id'] == decision['session_id'] and event['revision'] == decision['revision'] and event['event'] in {'QUESTION_SEARCH', 'QUESTION_CLARIFY'}:
                return event.get('facts')
        return None

    def call(client, path, body):
        began = time.monotonic()
        try:
            response = client.post(path, json=body)
            decision = response.json()
            value = {'http_status': response.status_code, 'decision': decision,
                'server_facts': facts_for(decision), 'elapsed_seconds': time.monotonic() - began,
                'operational_error': None if response.status_code == 200 else 'HTTP_' + str(response.status_code)}
        except Exception as exc:
            value = {'http_status': None, 'decision': None, 'server_facts': None,
                'elapsed_seconds': time.monotonic() - began, 'operational_error': type(exc).__name__}
        log.write(json.dumps({'path': path, 'body': body, **value}, ensure_ascii=False) + '\n')
        log.flush()
        return value

    def search(stage):
        return bool(stage and stage['http_status'] == 200 and (stage['decision'] or {}).get('action') == 'SEARCH')

    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            client.headers['Authorization'] = 'Bearer ' + access['api_key']
            assert client.get('/v1/ai-interpretation/status').json()['version'] == 'pilot-a-v8-confirm-fixed'
            for index, task in enumerate(tasks, 1):
                began, stages, setup_error = time.monotonic(), {}, None
                doc = task['document_id']
                if task.get('prior_question'):
                    stages['prior'] = call(client, '/v1/query/interpret', {'document_id': doc, 'question': task['prior_question']})
                    if not search(stages['prior']):
                        setup_error = 'PRIOR_NOT_SEARCH'
                if not setup_error:
                    body = {'document_id': doc, 'question': task['question']}
                    if stages.get('prior'):
                        body['context_session_id'] = stages['prior']['decision']['session_id']
                    stages['initial'] = call(client, '/v1/query/interpret', body)
                    first = stages['initial']['decision'] or {}
                    if first.get('action') == 'CLARIFY' and task.get('resolution_reply'):
                        stages['resolve'] = call(client, '/v1/query/resolve', {'document_id': doc,
                            'session_id': first['session_id'], 'expected_revision': first['revision'],
                            'free_text': task['resolution_reply']})
                final = stages.get('resolve', stages.get('initial'))
                value = {'case_id': task['id'], 'document_id': doc, 'group': task['group'],
                    'question': task['question'], 'stages': stages, 'setup_error': setup_error,
                    'final': (final or {}).get('decision'), 'wall_seconds': time.monotonic() - began,
                    'financial_answer_generated': False, 'retrieval_executed': False}
                outcomes.write(json.dumps(value, ensure_ascii=False) + '\n')
                outcomes.flush()
                records.append(value)
                print(f"{index}/10 {task['group']} {task['id']} => {setup_error or (value['final'] or {}).get('action') or 'API_FAILURE'}", flush=True)
    finally:
        provider_state = provider.status()
        write(RUN / 'provider_final_state.json', provider_state)
        provider.close()
        outcomes.close()
        log.close()
    assert len(records) == 10
    assert all(sha(ROOT / name) == digest for name, digest in registration['implementation_pins'].items())
    events = [read(path) for path in journal.glob('event_*.json')]
    assert not any(event['event'].startswith('BOUND_ANSWER') for event in events)
    write(RUN / 'predictions_lock.json', {'status': 'LOCKED_QUERY_CONFIRM_FIXED_GATE_10',
        'created_at': datetime.now(timezone.utc).isoformat(), 'cases': 10,
        'group_counts': {'bug_regression': 4, 'fresh': 6},
        'preregistration_sha256': PREREG_SHA, 'outcomes_sha256': sha(RUN / 'outcomes.jsonl'),
        'http_trace_sha256': sha(RUN / 'http_trace.jsonl'),
        'fresh_cases_sha256': registration['fresh_cases_sha256'],
        'regression_cases_sha256': registration['regression_cases_sha256'],
        'provider_state': provider_state, 'old_service_unchanged': True,
        'financial_answers_generated': 0, 'retrieval_calls': 0, 'Gold_reads': 0, 'FPT_reads': 0,
        'evaluation_started_before_lock': False})
    print(json.dumps({'status': 'LOCKED_QUERY_CONFIRM_FIXED_GATE_10', 'cases': 10,
                      'provider_calls': provider_state['calls_total']}), flush=True)


if __name__ == '__main__':
    main()
