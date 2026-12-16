"""Close the diagnostic without changing or restarting the pilot."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/question_understanding_30_20261102_a'


def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write(path, value):
    with Path(path).open('x', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def main():
    protocol, lock = read(RUN / 'execution_protocol.json'), read(RUN / 'predictions_lock.json')
    assert sha(RUN / 'cases.jsonl') == lock['cases_sha256'] == protocol['cases_sha256']
    assert sha(RUN / 'preregistration.json') == lock['preregistration_sha256'] == protocol['preregistration_sha256']
    assert sha(RUN / 'outcomes.jsonl') == lock['outcomes_sha256']
    assert sha(RUN / 'http_requests.jsonl') == lock['http_log_sha256']
    assert all(sha(ROOT / name) == expected for name, expected in protocol['implementation_pins'].items())
    previous = read(ROOT / 'runs/pilot_question_clarification_20261102_a/previous_implementation_pins.json')
    assert all(sha(ROOT / name) == expected for name, expected in previous.items())
    review = read(RUN / 'independent_review.json')
    assert review['summary']['total_cases'] == 30 and review['locked_artifacts']['all_four_lock_hashes_match']
    summary = read(RUN / 'evaluation_independent_v1/summary.json')
    assert summary['verdicts'] == {'PASS': 14, 'FAIL': 15, 'BLOCKED_SETUP': 1}
    requests_log = [json.loads(line) for line in (RUN / 'http_requests.jsonl').read_text(encoding='utf8').splitlines()]
    assert len(requests_log) == 35 and all(row['path'] == '/v1/query/interpret' and row['http_status'] == 200 for row in requests_log)
    assert sum('<article data-doc=' in line for line in (RUN / 'index.html').read_text(encoding='utf8').splitlines()) == 30
    for script in ROOT.joinpath('scripts').glob('*question_understanding_30_v1.py'):
        compile(script.read_text(encoding='utf8'), str(script), 'exec')
    access = read(ROOT / '.runtime_cache/pilot_a_v1/demo_access.json')
    client = requests.Session()
    client.trust_env = False
    client.headers['Authorization'] = 'Bearer ' + access['api_key']
    base = access['url'].rstrip('/')
    status = client.get(base + '/v1/clarification/status', timeout=10)
    status.raise_for_status()
    assert status.json()['version'] == 'pilot-a-v5-clarify'
    runtime = client.get(base + '/v1/runtime/status', timeout=10)
    runtime.raise_for_status()
    assert runtime.json()['model_state'] == 'READY'
    receipt = {'status': 'DIAGNOSTIC_COMPLETED_KEEP_PILOT_NO_AI_CHANGE',
        'closed_at': datetime.now(timezone.utc).isoformat(), 'cases': 30,
        'current_requests': 29, 'prior_requests': 6, 'total_http_requests': 35,
        'runtime_errors': 0, 'action_counts': {'clear_search': '12/12', 'ambiguous_clarify': '3/12',
            'followup_context_complete': '0/6', 'followup_blocked_at_prior': 1},
        'strict_evaluator_verdicts': summary['verdicts'],
        'latent_period_bug_locations': 3, 'latent_period_bug_is_financial_answer_error': False,
        'Gemini_calls': 0, 'retrieval_calls': 0, 'financial_answers_generated': 0,
        'Gold_content_reads': 0, 'FPT_content_reads': 0, 'pilot_modified': False,
        'original_implementation_pins_unchanged': len(previous),
        'clarification_implementation_pins_unchanged': len(protocol['implementation_pins']),
        'pilot_status': status.json(), 'runtime': runtime.json(),
        'human_accepted': False, 'production_approved': False,
        'decision': 'KEEP_CURRENT_PILOT; FIX_PERIOD_AND_CONTEXT_IN_SEPARATE_REVISION; NO_UNCONDITIONAL_LLM_STEP',
        'limits': ['30 newly authored synthetic profit/period/conversation cases, not representative user logs.',
                   'AI-assisted diagnostics; no financial answer accuracy, retrieval coverage or AI-versus-rules benefit measured.']}
    write(RUN / 'closeout_manifest.json', receipt)
    artifacts = [path for path in RUN.rglob('*') if path.is_file()]
    artifacts += list(ROOT.joinpath('scripts').glob('*question_understanding_30_v1.py'))
    artifacts.append(ROOT / 'docs/question_understanding_30_results_20261102.md')
    write(RUN / 'locked_hashes.json', {'created_at': receipt['closed_at'], 'self_reference': False,
        'pins': {str(path.relative_to(ROOT)).replace('\\', '/'): sha(path) for path in sorted(artifacts)}})
    print(json.dumps({key: receipt[key] for key in ('status', 'cases', 'total_http_requests', 'Gemini_calls',
        'pilot_modified', 'original_implementation_pins_unchanged', 'clarification_implementation_pins_unchanged')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
