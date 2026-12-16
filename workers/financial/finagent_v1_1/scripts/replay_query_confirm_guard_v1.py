"""Guard-only replay of frozen V2 proposals, not new model predictions."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from finagent_query_confirm.guard import guard_proposal

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/ai_query_confirm_pilot_20261102_a'
OLD = ROOT / 'runs/ai_query_v2_pilot_20261102_a'


def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def rows(path):
    return [json.loads(line) for line in Path(path).read_text(encoding='utf8').splitlines() if line.strip()]


def main():
    lock = read(OLD / 'predictions_lock.json')
    assert hashlib.sha256((OLD / 'outcomes.jsonl').read_bytes()).hexdigest() == lock['outcomes_sha256']
    cases = rows(ROOT / 'runs/ai_query_interpreter_20261102_a/cases.jsonl') + rows(OLD / 'fresh_cases.jsonl')
    cases = {case['id']: case for case in cases}
    contexts = read(OLD / 'source_contexts_v2.json')
    review = read(OLD / 'gate_review.json')
    failures = {row['case_id'] for row in review['records'] if not row['complete_intent_correct']}
    records = []
    for outcome in rows(OLD / 'outcomes.jsonl'):
        identity, doc = outcome['case_id'], outcome['document_id']
        case, history = cases[identity], []
        prior = outcome['stages'].get('prior')
        if prior and (prior['decision'] or {}).get('action') == 'SEARCH':
            history = [{'kind': 'confirmed_intent', 'document_id': doc, 'confirmed': True,
                'original_question': case['prior_question'],
                'resolved_question': prior['decision']['resolved_question'], 'facts': prior['server_facts']}]
        stage = outcome['stages']['initial']
        decision, facts = stage['decision'], stage['server_facts']
        proposal = {'action': decision['action'], 'original_question': case['question'],
            'resolved_question': decision.get('resolved_question'), 'prompt': decision.get('prompt', ''),
            'options': [dict(option, value=option['label']) for option in decision.get('options', [])],
            'missing_fields': [], 'facts': deepcopy(facts),
            'ai_interpretation': {'intent': {'metrics': facts['metric'].get('value') or [],
                'periods': facts['period'].get('value') or [], 'scope': facts['scope'].get('value') or 'unknown'}}}
        result = guard_proposal(proposal, case['question'], contexts[doc], history=history)
        records.append({'case_id': identity, 'document_id': doc, 'type': case['type'],
            'original_action': decision['action'], 'guarded_action': result['action'],
            'known_failed_case': identity in failures, 'result': result,
            'previously_correct_clear_or_followup': identity not in failures and case['type'] in {'clear', 'followup'},
            'newly_blocked': identity not in failures and case['type'] in {'clear', 'followup'} and result['action'] != 'SEARCH'})
    report = {'status': 'OFFLINE_GUARD_REPLAY_NOT_NEW_MODEL_GENERATION',
        'created_at': datetime.now(timezone.utc).isoformat(), 'cases': len(records),
        'known_misses_now_clarify': sum(row['known_failed_case'] and row['guarded_action'] == 'CLARIFY' for row in records),
        'known_misses': len(failures), 'newly_blocked_correct_controls': sum(row['newly_blocked'] for row in records),
        'provider_calls': 0, 'retrieval_calls': 0, 'Gold_reads': 0, 'FPT_reads': 0,
        'records': records}
    with (RUN / 'offline_guard_replay.json').open('x', encoding='utf8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    print(json.dumps({key: report[key] for key in ('status', 'cases', 'known_misses_now_clarify',
        'known_misses', 'newly_blocked_correct_controls')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
