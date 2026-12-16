"""Record feature verification; never score answers or approve production."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET

import requests

from finagent_pilot.retrieval import load_selected_config

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'runs/pilot_question_clarification_20261102_a'


def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write(path, value):
    with Path(path).open('x', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def main():
    prior = read(OUT / 'previous_implementation_pins.json')
    assert all(sha(ROOT / name) == digest for name, digest in prior.items())
    _, _, scientific_pins = load_selected_config(ROOT)
    suites = ET.parse(OUT / 'automated_tests_final.xml').getroot().findall('.//testsuite')
    assert suites and all(int(suite.get('failures', 0)) == 0 and int(suite.get('errors', 0)) == 0 for suite in suites)
    python_tests = sum(int(suite.get('tests', 0)) for suite in suites)
    node = (OUT / 'frontend_tests.txt').read_text(encoding='utf-16')
    # PowerShell's redirection may use UTF-8 on newer hosts.
    node_pass = re.search(r'# pass (\d+)', node)
    assert node_pass and '# fail 0' in node
    http = read(OUT / 'live_http_validation.json')
    assert http['status'] == 'PASS_LIVE_CLARIFICATION_HTTP_NO_GENERATION'
    source = read(OUT / 'real_source_context_validation.json')
    assert source['status'] == 'PASS_REAL_SOURCE_CONTEXT_NO_INFERENCE'
    answer = read(OUT / 'live_answer_validation.json')
    assert answer['status'] == 'PASS_LIVE_CLARIFIED_ANSWER_STORED_ONCE'
    service = ROOT / 'runs/pilot_a_clarify_service_20261102_a'
    session = sorted((service / 'sessions').iterdir())[-1]
    registration = read(session / 'registration.json')
    assert registration['credential_source'] == 'EXISTING_LOCAL_DEMO_ACCESS_RETAINED'
    warmup = read(session / 'warmup_completed.json')
    assert warmup['state']['model_state'] == 'READY'
    audit = [json.loads(line) for line in (session / 'source_access.jsonl').read_text(encoding='utf8').splitlines()]
    assert not any(row['event'] == 'DENIED_FORBIDDEN_RESEARCH_READ' for row in audit)
    access = read(ROOT / '.runtime_cache/pilot_a_v1/demo_access.json')
    client = requests.Session()
    client.trust_env = False
    client.headers['Authorization'] = 'Bearer ' + access['api_key']
    runtime = client.get(access['url'].rstrip('/') + '/v1/runtime/status', timeout=10).json()
    assert runtime['model_state'] == 'READY' and not runtime['generation_busy']
    event_files = sorted((session / 'clarifications').glob('event_*.json'))
    events = [read(path) for path in event_files]
    assert sum(row['event'] == 'BOUND_ANSWER_SUBMITTED' for row in events) == 1
    assert sum(row['event'] == 'BOUND_ANSWER_COMPLETED' for row in events) == 1
    assert all(row['human_acceptance'] is False and row['semantic_answer_verified'] is False for row in events)
    receipt = {'status': 'PASS_SELECTIVE_CLARIFICATION_PILOT', 'created_at': datetime.now(timezone.utc).isoformat(),
        'version': 'pilot-a-v5-clarify', 'url': 'http://127.0.0.1:8788/',
        'service_session': str(session.relative_to(ROOT)), 'runtime': runtime,
        'python_tests_passed': python_tests, 'frontend_tests_passed': int(node_pass.group(1)),
        'real_source_documents_checked': 3, 'prior_implementation_pins_unchanged': len(prior),
        'scientific_implementation_pins_checked': len(scientific_pins),
        'clarification_uses_provider': False, 'live_answer_smoke_count': 1,
        'draft_id': answer['draft_id'], 'credentials_retained': True,
        'new_answer_accuracy_evaluated': False, 'production_approved': False,
        'FPT_opened': False, 'human_acceptance_created': False,
        'browser_render_verified': False,
        'browser_check_limitation': 'COMPUTER_USE_NATIVE_PIPE_UNAVAILABLE_AFTER_DOCUMENTED_RECOVERY',
        'scope': 'SUPPORTED_AMBIGUITIES_SOURCE_GROUNDED_DETERMINISTIC_V1',
        'feature_note': 'Clear requests proceed; supported ambiguity prompts offer choices or free text. All answers remain review drafts.'}
    write(OUT / 'release_receipt.json', receipt)
    paths = [*sorted((ROOT / 'src/finagent_pilot_clarify').glob('*.py')),
             *sorted((ROOT / 'static/pilot_a_v5').glob('*')),
             *sorted((ROOT / 'tests').glob('*clarif*')),
             *sorted((ROOT / 'scripts').glob('*question_clarification*v1.py')),
             ROOT / 'scripts/start_candidate_a_clarify_pilot.ps1',
             ROOT / 'scripts/stop_candidate_a_clarify_pilot.ps1',
             ROOT / 'scripts/stop_candidate_a_clarify_pilot_v1.py',
             ROOT / 'configs/pilot_a_clarify.local.json',
             ROOT / 'docs/question_clarification_pilot_20261102.md',
             *sorted(OUT.glob('*.json')), *sorted(OUT.glob('*.xml')), *sorted(OUT.glob('*.txt'))]
    write(OUT / 'locked_hashes.json', {'created_at': receipt['created_at'], 'self_reference': False,
        'pins': {str(path.relative_to(ROOT)).replace('\\', '/'): sha(path) for path in paths if path.is_file()}})
    print(json.dumps({key: receipt[key] for key in ('status', 'python_tests_passed', 'frontend_tests_passed',
        'prior_implementation_pins_unchanged', 'live_answer_smoke_count', 'production_approved')}))


if __name__ == '__main__':
    main()
