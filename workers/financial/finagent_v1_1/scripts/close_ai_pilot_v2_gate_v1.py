"""Close V2 after a failed semantic gate; do not activate or retry generation."""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET

import requests

from finagent_pilot.retrieval import load_selected_config
from finagent_query_ai_v2 import experiment_policy

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/ai_query_v2_pilot_20261102_a'


def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write(path, value):
    with Path(path).open('x', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def main():
    gate, lock, prereg = (read(RUN / name) for name in ('gate_review.json', 'predictions_lock.json', 'preregistration.json'))
    assert gate['gate'] == 'FAIL'
    assert lock['status'] == 'LOCKED_AI_V2_PILOT_GATE_42'
    for filename, key in [('preregistration.json', 'preregistration_sha256'),
                          ('outcomes.jsonl', 'outcomes_sha256'), ('http_trace.jsonl', 'http_trace_sha256')]:
        assert sha(RUN / filename) == gate[key] == lock[key], filename
    assert sha(RUN / 'fresh_cases.jsonl') == prereg['fresh_cases_sha256'] == lock['fresh_cases_sha256']
    assert experiment_policy() == prereg['AI_policy']
    assert all(sha(ROOT / name) == digest for name, digest in prereg['implementation_pins'].items())
    old = read(ROOT / 'runs/pilot_question_clarification_20261102_a/previous_implementation_pins.json')
    assert all(sha(ROOT / name) == digest for name, digest in old.items())
    old_v5 = read(ROOT / 'runs/pilot_question_clarification_20261102_a/locked_hashes.json')['pins']
    old_v5 = {name: digest for name, digest in old_v5.items() if name.startswith(
        ('src/finagent_pilot_clarify/', 'static/pilot_a_v5/', 'configs/pilot_a_clarify.'))}
    assert all(sha(ROOT / name) == digest for name, digest in old_v5.items())
    _, _, scientific = load_selected_config(ROOT)
    outcomes = [json.loads(line) for line in (RUN / 'outcomes.jsonl').read_text(encoding='utf8').splitlines()]
    assert len(outcomes) == len({row['case_id'] for row in outcomes}) == len(gate['records']) == 42
    assert Counter(row['group'] for row in outcomes) == {'regression': 30, 'fresh': 12}
    log = [json.loads(line) for line in (RUN / 'http_trace.jsonl').read_text(encoding='utf8').splitlines()]
    assert len(log) == 56 and all(row['http_status'] == 200 and row['path'] in
        {'/v1/query/interpret', '/v1/query/resolve'} for row in log)
    terminals = [read(path) for path in (RUN / 'provider/records').glob('*/terminal.json')]
    assert len(terminals) == 56 and all(row['api_ok'] for row in terminals)
    assert {row['actual_model_version'] for row in terminals} == {'gemini-3.5-flash-lite'}
    assert sum(bool(event['event'].startswith('BOUND_ANSWER')) for event in
        (read(path) for path in (RUN / 'clarification_journal').glob('event_*.json'))) == 0
    suites = ET.parse(RUN / 'automated_tests.xml').getroot().findall('.//testsuite')
    assert all(int(suite.get('errors', 0)) == int(suite.get('failures', 0)) == 0 for suite in suites)
    tests = sum(int(suite.get('tests', 0)) for suite in suites)
    raw = (RUN / 'frontend_tests.txt').read_bytes()
    node = raw.decode('utf-16') if raw.startswith((b'\xff\xfe', b'\xfe\xff')) else raw.decode('utf8')
    matched = re.search(r'# pass (\d+)', node)
    assert matched and '# fail 0' in node
    assert (RUN / 'index.html').read_text(encoding='utf8').count('<article data-group=') == 42
    assert (RUN / 'gate_review.md').is_file()
    assert not (RUN / 'activation_manifest.json').exists() and not (RUN / 'live_smoke.json').exists()
    for path in ROOT.joinpath('scripts').glob('*ai*pilot*v1.py'):
        compile(path.read_text(encoding='utf8'), str(path), 'exec')
    access = read(ROOT / '.runtime_cache/pilot_a_v1/demo_access.json')
    client = requests.Session()
    client.trust_env = False
    client.headers['Authorization'] = 'Bearer ' + access['api_key']
    base = access['url'].rstrip('/')
    response = client.get(base + '/v1/clarification/status', timeout=10)
    response.raise_for_status()
    assert response.json()['version'] == 'pilot-a-v5-clarify'
    runtime = client.get(base + '/v1/runtime/status', timeout=10)
    runtime.raise_for_status()
    assert runtime.json()['model_state'] == 'READY'
    receipt = {'status': 'AI_V2_STAGED_NOT_ACTIVATED_GATE_FAIL',
        'closed_at': datetime.now(timezone.utc).isoformat(), 'gate': gate['gate'],
        'summary': gate['summary'], 'failed_criteria': gate['blocked_criteria'],
        'cases': 42, 'provider_calls': 56, 'contract_errors': 0, 'provider_errors': 0,
        'python_tests_passed': tests, 'frontend_tests_passed': int(matched.group(1)),
        'new_implementation_pins_unchanged': len(prereg['implementation_pins']),
        'prior_implementation_pins_unchanged': len(old), 'v5_pins_unchanged': len(old_v5),
        'scientific_implementation_pins_checked': len(scientific),
        'live_service_version': response.json()['version'], 'runtime': runtime.json(),
        'AI_v2_service_started': False, 'activation_manifest_created': False,
        'financial_answers_generated': 0, 'retrieval_calls': 0, 'Gold_reads': 0, 'FPT_reads': 0,
        'old_results_modified': False, 'production_approved': False,
        'review': 'AI-assisted gate review; not human financial acceptance',
        'candidate_cycle_closed': True, 'no_post_result_prompt_tuning_or_threshold_relaxation': True}
    write(RUN / 'closeout_manifest.json', receipt)
    paths = [path for path in RUN.rglob('*') if path.is_file()]
    paths += list(ROOT.joinpath('src/finagent_query_ai_v2').glob('*.py'))
    paths += list(ROOT.joinpath('src/finagent_pilot_ai').glob('*.py'))
    paths += list(ROOT.joinpath('static/pilot_a_v6').glob('*'))
    paths += list(ROOT.joinpath('tests').glob('*pilot_ai*'))
    paths += [ROOT / 'tests/test_query_ai_v2.py', ROOT / 'configs/pilot_a_ai.local.json']
    paths += list(ROOT.joinpath('scripts').glob('*ai*pilot*'))
    paths += [ROOT / 'docs/ai_pilot_v2_usage_20261102.md', ROOT / 'docs/ai_query_v2_pilot_results_20261102.md']
    write(RUN / 'locked_hashes.json', {'created_at': receipt['closed_at'], 'self_reference': False,
        'pins': {str(path.relative_to(ROOT)).replace('\\', '/'): sha(path)
                 for path in sorted(set(paths)) if path.is_file()}})
    print(json.dumps({key: receipt[key] for key in ('status', 'gate', 'cases', 'provider_calls',
        'python_tests_passed', 'frontend_tests_passed', 'live_service_version')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
