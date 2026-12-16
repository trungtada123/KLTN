"""Replay locked raw V3 proposals through V3.1; no new model predictions."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from finagent_query_confirm_fixed import core
from finagent_query_confirm import core as old_core

ROOT = Path(__file__).resolve().parents[1]
OLD = ROOT / 'runs/ai_query_confirm_pilot_20261102_a'
RUN = ROOT / 'runs/query_confirm_fixed_pilot_20261102_a'


def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def rows(path):
    return [json.loads(line) for line in Path(path).read_text(encoding='utf8').splitlines() if line.strip()]


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    lock = read(OLD / 'predictions_lock.json')
    assert sha(OLD / 'outcomes.jsonl') == lock['outcomes_sha256']
    assert sha(OLD / 'http_trace.jsonl') == lock['http_trace_sha256']
    contexts = read(OLD / 'source_contexts.json')
    trace, outcomes = rows(OLD / 'http_trace.jsonl'), rows(OLD / 'outcomes.jsonl')
    identities = {}
    for outcome in outcomes:
        for stage, value in outcome['stages'].items():
            decision = value.get('decision') or {}
            identities[(decision.get('session_id'), decision.get('revision'))] = (outcome['case_id'], stage, outcome['group'])
    provider = []
    for directory in (OLD / 'provider/records').iterdir():
        if directory.is_dir():
            start = read(directory / 'attempt_01_started.json')
            terminal = read(directory / 'terminal.json')
            assert terminal['api_ok'] and terminal['http_status'] == 200
            provider.append((start['call_index'], directory, start, terminal))
    provider.sort(key=lambda item: item[0])
    assert len(provider) == len(trace) == 37
    assert [item[0] for item in provider] == list(range(1, 38))
    sessions, records = {}, []
    for http, (call_index, directory, start, terminal) in zip(trace, provider):
        assert http['http_status'] == 200
        body, decision = http['body'], http['decision']
        doc = body['document_id']
        if http['path'].endswith('/interpret'):
            question, history = body['question'], []
            if body.get('context_session_id'):
                prior = sessions[body['context_session_id']]
                history = [{'kind': 'confirmed_intent', 'document_id': doc, 'confirmed': True,
                    'original_question': prior['question'], 'resolved_question': prior['decision']['resolved_question'],
                    'facts': deepcopy(prior['facts']), 'slots': deepcopy(prior['facts'])}]
            session = {'question': question, 'history': history}
            sessions[decision['session_id']] = session
        else:
            assert http['path'].endswith('/resolve') and body.get('free_text')
            session = sessions[body['session_id']]
            question = session['question']
            session['history'].append({'kind': 'user_clarification', 'value': body['free_text'],
                'confirmed': True, 'document_id': doc, 'origin': 'USER_FREE_TEXT'})
            history = session['history']
        # Exact reconstruction verifies both receipt-to-HTTP ordering and history.
        request = core.make_request(question, contexts[doc], history)
        encoded = json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf8')
        request_match = hashlib.sha256(encoded).hexdigest() == start['request_sha256']
        assert request_match, ('REQUEST_RECONSTRUCTION_DRIFT', call_index)
        result = core.validate_reply(terminal['text'], question, contexts[doc], history)
        old_result = old_core.validate_reply(terminal['text'], question, contexts[doc], history)
        assert old_result['action'] == decision['action']
        assert old_result.get('resolved_question') == decision.get('resolved_question')
        assert old_result['facts'] == http['server_facts']
        identity, stage, group = identities[(decision['session_id'], decision['revision'])]
        records.append({'case_id': identity, 'stage': stage, 'group': group, 'call_index': call_index,
            'document_id': doc, 'request_sha256_match': request_match,
            'provider_record_id': start['record_id'], 'raw_terminal_sha256': sha(directory / 'terminal.json'),
            'original_action': decision['action'], 'fixed_action': result['action'], 'fixed_result': result})
        # Preserve original server facts/history: replay is not an alternate dialogue.
        # Original core restores insertion order inside the JSON-encoded user
        # packet (journal persistence alphabetizes object keys). Values equal
        # the actual journal facts; request receipt proves exact reconstruction.
        session.update(decision=decision, facts=old_result['facts'])
    by_case = {}
    for record in records:
        by_case.setdefault(record['case_id'], {})[record['stage']] = record
    regressions = [stages for stages in by_case.values() if stages['initial']['group'] == 'regression']
    regression_pass = sum(stages['initial']['fixed_action'] == 'CLARIFY' and stages.get('resolve', {}).get('fixed_action') == 'SEARCH' for stages in regressions)
    corrected = {
        'confirm_sawaco_flow_02': by_case['confirm_sawaco_flow_02']['initial']['fixed_action'] == 'SEARCH',
        'confirm_hpg_flow_10': by_case['confirm_hpg_flow_10']['initial']['fixed_action'] == 'SEARCH',
        'confirm_acb_followup_08': by_case['confirm_acb_followup_08']['initial']['fixed_action'] == 'SEARCH',
        'confirm_hpg_ambiguous_11': by_case['confirm_hpg_ambiguous_11']['initial']['fixed_action'] == 'CLARIFY',
    }
    old_review = read(OLD / 'gate_review.json')
    correct_ids = {item['case_id'] for item in old_review['records'] if item.get('complete_intent_correct')}
    lost = [record['case_id'] for record in records if record['case_id'] in correct_ids
            and record['stage'] in {'initial', 'prior', 'resolve'}
            and record['original_action'] == 'SEARCH' and record['fixed_action'] != 'SEARCH']
    report = {'status': 'LOCKED_PROPOSAL_REPLAY_NOT_NEW_INFERENCE', 'created_at': datetime.now(timezone.utc).isoformat(),
        'original_outcomes_sha256': lock['outcomes_sha256'], 'original_http_trace_sha256': lock['http_trace_sha256'],
        'implementation_pins': {str(path.relative_to(ROOT)).replace('\\', '/'): sha(path)
            for path in sorted((ROOT / 'src/finagent_query_confirm_fixed').glob('*.py'))},
        'cases': len(by_case), 'raw_proposals': len(records), 'exact_request_reconstructions': sum(item['request_sha256_match'] for item in records),
        'known_regression_initial_clarify_and_reply_search': regression_pass, 'known_regression_cases': len(regressions),
        'four_bug_regressions_corrected': corrected, 'previously_correct_search_newly_blocked': lost,
        'all_required_behavior_passed': regression_pass == 10 and all(corrected.values()) and not lost,
        'history_policy': 'Original server-confirmed history and free-text clarifications reconstructed exactly; no alternate-dialogue facts.',
        'limitations': ['Reuses previous model proposals, not new model inference.',
            'The newly clarified generic-receivable case has no original resolution proposal; requires a new live dialogue.',
            'Behavior checks do not establish financial answer accuracy.'],
        'provider_calls': 0, 'retrieval_calls': 0, 'Gold_reads': 0, 'FPT_reads': 0, 'records': records}
    destination = RUN / 'locked_proposal_replay.json'
    with destination.open('x', encoding='utf8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    print(json.dumps({key: report[key] for key in ('status', 'cases', 'raw_proposals', 'exact_request_reconstructions',
        'known_regression_initial_clarify_and_reply_search', 'four_bug_regressions_corrected',
        'previously_correct_search_newly_blocked', 'all_required_behavior_passed')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
