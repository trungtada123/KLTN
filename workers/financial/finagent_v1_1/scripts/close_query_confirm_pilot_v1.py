"""Close the controlled internal-pilot revision with truthful activation state."""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET

import requests

from finagent_pilot.retrieval import load_selected_config
from finagent_query_confirm import experiment_policy

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/ai_query_confirm_pilot_20261102_a'


def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write(path, value):
    with path.open('x', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def main():
    gate, lock, prereg = (read(RUN / name) for name in ('gate_review.json', 'predictions_lock.json', 'preregistration.json'))
    assert gate['gate'] in {'PASS', 'FAIL'} and lock['status'] == 'LOCKED_QUERY_CONFIRM_GATE_22'
    assert sha(RUN / 'preregistration.json') == lock['preregistration_sha256']
    assert sha(RUN / 'outcomes.jsonl') == lock['outcomes_sha256']
    assert sha(RUN / 'http_trace.jsonl') == lock['http_trace_sha256']
    assert sha(RUN / 'fresh_cases.jsonl') == prereg['fresh_cases_sha256']
    assert experiment_policy() == prereg['policy']
    assert all(sha(ROOT / name) == value for name, value in prereg['implementation_pins'].items())
    assert all(sha(ROOT / name) == value for name, value in prereg['old_v2_implementation_pins'].items())
    old = read(ROOT / 'runs/pilot_question_clarification_20261102_a/previous_implementation_pins.json')
    assert all(sha(ROOT / name) == value for name, value in old.items())
    old_v5 = read(ROOT / 'runs/pilot_question_clarification_20261102_a/locked_hashes.json')['pins']
    old_v5 = {key: value for key, value in old_v5.items() if key.startswith(
        ('src/finagent_pilot_clarify/', 'static/pilot_a_v5/', 'configs/pilot_a_clarify.'))}
    assert all(sha(ROOT / name) == value for name, value in old_v5.items())
    _, _, scientific = load_selected_config(ROOT)
    outcomes = [json.loads(line) for line in (RUN / 'outcomes.jsonl').read_text(encoding='utf8').splitlines()]
    assert len(outcomes) == len({row['case_id'] for row in outcomes}) == 22
    assert Counter(row['group'] for row in outcomes) == {'regression': 10, 'fresh': 12}
    offline = read(RUN / 'offline_guard_replay.json')
    assert offline['known_misses_now_clarify'] == 10 and offline['newly_blocked_correct_controls'] == 0
    suites = ET.parse(RUN / 'automated_tests.xml').getroot().findall('.//testsuite')
    assert all(int(suite.get('failures', 0)) == int(suite.get('errors', 0)) == 0 for suite in suites)
    tests = sum(int(suite.get('tests', 0)) for suite in suites)
    raw = (RUN / 'frontend_tests.txt').read_bytes()
    node = raw.decode('utf-16') if raw.startswith((b'\xff\xfe', b'\xfe\xff')) else raw.decode('utf8')
    match = re.search(r'# pass (\d+)', node)
    assert match and '# fail 0' in node
    terminals = [read(path) for path in (RUN / 'provider/records').glob('*/terminal.json')]
    provider_calls = list((RUN / 'provider/records').glob('*/attempt_*_started.json'))
    assert all(row.get('api_ok') for row in terminals) if gate['gate'] == 'PASS' else True
    assert (RUN / 'index.html').read_text(encoding='utf8').count('<article data-group=') == 22
    assert (RUN / 'gate_review.md').is_file()
    access = read(ROOT / '.runtime_cache/pilot_a_v1/demo_access.json')
    client = requests.Session()
    client.trust_env = False
    client.headers['Authorization'] = 'Bearer ' + access['api_key']
    base = access['url'].rstrip('/')
    response = client.get(base + '/v1/clarification/status', timeout=10)
    response.raise_for_status()
    runtime = client.get(base + '/v1/runtime/status', timeout=10)
    runtime.raise_for_status()
    assert runtime.json()['model_state'] == 'READY'
    live = None
    if gate['gate'] == 'PASS':
        assert response.json()['version'] == 'pilot-a-v7-confirm'
        activation, live = read(RUN / 'activation_manifest.json'), read(RUN / 'live_smoke.json')
        assert activation['status'] == 'QUERY_CONFIRM_LOCAL_PILOT_ACTIVATED_PENDING_LIVE_SMOKE'
        assert live['status'] == 'PASS_LIVE_AI_CLARIFY_ANSWER_SOURCE_ONCE'
    else:
        assert response.json()['version'] == 'pilot-a-v5-clarify'
        assert not (RUN / 'activation_manifest.json').exists()
    receipt = {'status': 'PASS_QUERY_CONFIRM_INTERNAL_PILOT' if live else 'QUERY_CONFIRM_STAGED_GATE_FAIL_KEEP_V5',
        'closed_at': datetime.now(timezone.utc).isoformat(), 'gate': gate['gate'],
        'cases': 22, 'offline_guard_replay_cases': 42,
        'offline_replay_claim': 'Frozen V2 proposals, not new model generations or accuracy.',
        'provider_requests': len(terminals), 'provider_http_attempts': len(provider_calls),
        'tests_python_passed': tests, 'tests_DOM_passed': int(match.group(1)),
        'new_pins_unchanged': len(prereg['implementation_pins']),
        'old_v2_pins_unchanged': len(prereg['old_v2_implementation_pins']),
        'old_implementation_pins_unchanged': len(old), 'old_v5_pins_unchanged': len(old_v5),
        'scientific_pins_checked': len(scientific),
        'live_service_version': response.json()['version'], 'runtime': runtime.json(),
        'live_answer_smoke': bool(live), 'live_source_PDF_page_HTTP_200': bool(live and live.get('PDF_page_HTTP_200')),
        'financial_answer_accuracy_evaluated': False, 'Gold_reads': 0, 'FPT_reads': 0,
        'retriever_modified': False, 'production_approved': False, 'human_financial_acceptance': False,
        'browser_render_verified': False, 'new_key_required': False,
        'candidate_cycle_closed': True, 'no_post_result_prompt_or_threshold_changes': True}
    write(RUN / 'closeout_manifest.json', receipt)
    files = [path for path in RUN.rglob('*') if path.is_file()]
    for directory in ('src/finagent_query_confirm', 'src/finagent_pilot_confirm', 'static/pilot_a_v7'):
        files.extend(path for path in (ROOT / directory).glob('*') if path.is_file())
    files.extend(ROOT.joinpath('tests').glob('*confirm*'))
    files.extend(ROOT.joinpath('scripts').glob('*query_confirm*v1.py'))
    files.extend(ROOT.joinpath('scripts').glob('*candidate_a_confirm*'))
    files.extend([ROOT / 'configs/pilot_a_confirm.local.json', ROOT / 'docs/query_confirmation_pilot_usage_20261102.md',
                  ROOT / 'docs/query_confirmation_pilot_results_20261102.md'])
    write(RUN / 'locked_hashes.json', {'created_at': receipt['closed_at'], 'self_reference': False,
        'pins': {str(path.relative_to(ROOT)).replace('\\', '/'): sha(path)
                 for path in sorted(set(files)) if path.is_file()}})
    print(json.dumps({key: receipt[key] for key in ('status', 'gate', 'cases', 'tests_python_passed',
        'tests_DOM_passed', 'live_service_version', 'live_answer_smoke')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
