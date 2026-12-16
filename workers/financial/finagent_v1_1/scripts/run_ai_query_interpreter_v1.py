"""Run isolated AI interpretation versus the unchanged live clarification API."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time

import requests

from finagent_pilot.provider import CandidateAProvider, resolve_secret
from finagent_query_ai_lab import AIQuestionInterpreter

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/ai_query_interpreter_20261102_a'
PREREG_SHA = 'fb7b7f088de74aa639f3b116a90bb36e6483fc4cc683cd370cbc1a2c9ea495b5'


def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write(path, value):
    with Path(path).open('x', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def main():
    assert sha(RUN / 'experiment_preregistration.json') == PREREG_SHA
    prereg = read(RUN / 'experiment_preregistration.json')
    assert sha(RUN / 'task_inputs.jsonl') == prereg['task_inputs_sha256']
    assert sha(RUN / 'source_contexts.json') == prereg['source_contexts_sha256']
    assert all(sha(ROOT / name) == digest for name, digest in prereg['implementation_pins'].items())
    inputs = [json.loads(line) for line in (RUN / 'task_inputs.jsonl').read_text(encoding='utf8').splitlines()]
    assert len(inputs) == 30 and all(set(item) <= {'id', 'document_id', 'question', 'prior_question', 'resolution_reply'} for item in inputs)
    contexts = {row['document_id']: row for row in read(RUN / 'source_contexts.json')}
    access = read(ROOT / '.runtime_cache/pilot_a_v1/demo_access.json')
    client = requests.Session()
    client.trust_env = False
    client.headers['Authorization'] = 'Bearer ' + access['api_key']
    base = access['url'].rstrip('/')
    status = client.get(base + '/v1/clarification/status', timeout=10)
    status.raise_for_status()
    assert status.json()['version'] == 'pilot-a-v5-clarify'
    previous = read(ROOT / 'runs/pilot_question_clarification_20261102_a/release_receipt.json')
    journal = ROOT / previous['service_session'] / 'clarifications'
    provider = CandidateAProvider(resolve_secret(ROOT.parent), RUN / 'provider', prereg['provider_policy'])
    ai = AIQuestionInterpreter(provider)
    http_log = (RUN / 'rules_http.jsonl').open('x', encoding='utf8')
    stream = (RUN / 'intent_outcomes.jsonl').open('x', encoding='utf8')
    last_http, records = 0.0, []

    def get_facts(decision):
        if not isinstance(decision, dict) or not decision.get('session_id'):
            return None
        for path in journal.glob('event_*.json'):
            value = read(path)
            if (value['session_id'] == decision['session_id'] and value['revision'] == decision['revision']
                    and value['event'] in {'QUESTION_SEARCH', 'QUESTION_CLARIFY'}):
                return value.get('facts')
        return None

    def rules_call(path, body):
        nonlocal last_http
        time.sleep(max(0, 2.3 - (time.monotonic() - last_http)))
        began = time.monotonic()
        try:
            response = client.post(base + path, json=body, timeout=35)
            value = response.json()
            record = {'decision': value, 'http_status': response.status_code,
                'operational_error': None if response.status_code == 200 else 'HTTP_' + str(response.status_code),
                'validation_error': None, 'server_facts': get_facts(value),
                'elapsed_seconds': time.monotonic() - began}
        except (requests.RequestException, ValueError) as exc:
            record = {'decision': None, 'http_status': None, 'operational_error': type(exc).__name__,
                'validation_error': None, 'server_facts': None, 'elapsed_seconds': time.monotonic() - began}
        last_http = time.monotonic()
        http_log.write(json.dumps({'path': path, 'body': body, **record}, ensure_ascii=False) + '\n')
        http_log.flush()
        return record

    def ai_call(item, question, history, stage):
        began = time.monotonic()
        decision = ai(question, contexts[item['document_id']], history,
                      record_id=item['id'] + '_' + stage)
        return {'decision': decision, 'http_status': 200 if decision['status'] != 'OPERATIONAL_FAILURE' else None,
            'server_facts': None, 'elapsed_seconds': time.monotonic() - began,
            'operational_error': decision.get('error_type', 'PROVIDER_FAILURE') if decision['status'] == 'OPERATIONAL_FAILURE' else None,
            'validation_error': decision.get('reason_code') if decision['status'] == 'MODEL_OUTPUT_REJECTED' else None}

    def is_search(stage):
        return bool(stage and isinstance(stage.get('decision'), dict) and stage['decision'].get('action') == 'SEARCH'
                    and not stage.get('operational_error') and not stage.get('validation_error'))

    try:
        for item_index, item in enumerate(inputs, 1):
            doc = item['document_id']
            for arm in ('rules', 'ai'):
                began, stages, history, setup_error = time.monotonic(), {}, [], None
                if item.get('prior_question'):
                    prior = (rules_call('/v1/query/interpret', {'document_id': doc, 'question': item['prior_question']})
                             if arm == 'rules' else ai_call(item, item['prior_question'], [], 'prior'))
                    stages['prior'] = prior
                    if not is_search(prior):
                        setup_error = 'PRIOR_NOT_SEARCH'
                    else:
                        decision = prior['decision']
                        confirmed = {'kind': 'confirmed_intent', 'confirmed': True, 'document_id': doc,
                            'original_question': item['prior_question'], 'resolved_question': decision['resolved_question']}
                        confirmed.update({'intent': decision['intent']} if arm == 'ai' else {'facts': prior['server_facts']})
                        history.append(confirmed)
                if not setup_error:
                    if arm == 'rules':
                        body = {'document_id': doc, 'question': item['question']}
                        if stages.get('prior'):
                            body['context_session_id'] = stages['prior']['decision']['session_id']
                        initial = rules_call('/v1/query/interpret', body)
                    else:
                        initial = ai_call(item, item['question'], history, 'initial')
                    stages['initial'] = initial
                    decision = initial['decision'] or {}
                    if decision.get('action') == 'CLARIFY' and item.get('resolution_reply'):
                        if arm == 'rules':
                            resolved = rules_call('/v1/query/resolve', {'document_id': doc,
                                'session_id': decision['session_id'], 'expected_revision': decision['revision'],
                                'free_text': item['resolution_reply']})
                        else:
                            clarify_history = history + [{'kind': 'user_clarification', 'confirmed': True,
                                'document_id': doc, 'value': item['resolution_reply']}]
                            resolved = ai_call(item, item['question'], clarify_history, 'resolved')
                        stages['resolve'] = resolved
                final_stage = stages.get('resolve', stages.get('initial'))
                record = {'case_id': item['id'], 'document_id': doc, 'arm': arm,
                    'question': item['question'], 'stages': stages, 'setup_error': setup_error,
                    'final': (final_stage or {}).get('decision'), 'wall_seconds': time.monotonic() - began,
                    'answer_generated': False, 'expected_fields_seen_by_model': False}
                records.append(record)
                stream.write(json.dumps(record, ensure_ascii=False) + '\n')
                stream.flush()
                action = (record['final'] or {}).get('action') or (record['final'] or {}).get('status') or setup_error
                print(f"{item_index}/30 {arm} {item['id']} => {action}", flush=True)
    finally:
        provider_state = provider.status()
        write(RUN / 'provider_final_state.json', provider_state)
        provider.close()
        stream.close()
        http_log.close()
        client.close()
    assert len(records) == 60 and all(sha(ROOT / name) == digest for name, digest in prereg['implementation_pins'].items())
    write(RUN / 'intent_predictions_lock.json', {
        'status': 'LOCKED_AI_RULES_INTENT_30X2', 'created_at': datetime.now(timezone.utc).isoformat(),
        'records': 60, 'cases_sha256': prereg['cases_sha256'],
        'preregistration_sha256': PREREG_SHA, 'case_preregistration_sha256': prereg['case_preregistration_sha256'],
        'outcomes_path': str((RUN / 'intent_outcomes.jsonl').relative_to(ROOT)),
        'outcomes_sha256': sha(RUN / 'intent_outcomes.jsonl'), 'provider_state': provider_state,
        'rules_http_sha256': sha(RUN / 'rules_http.jsonl'), 'implementation_unchanged': True,
        'retrieval_executed': False, 'financial_answers_generated': 0, 'Gold_reads': 0, 'FPT_reads': 0})
    print(json.dumps({'status': 'LOCKED_AI_RULES_INTENT_30X2', 'records': 60,
                      'provider_calls': provider_state.get('calls_total')}), flush=True)


if __name__ == '__main__':
    main()
