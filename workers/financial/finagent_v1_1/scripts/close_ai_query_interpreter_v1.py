"""Close the one-candidate research attempt, preserving the running pilot."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import xml.etree.ElementTree as ET

import requests

from evaluate_ai_query_interpreter_v1 import evaluate
from finagent_pilot.retrieval import load_selected_config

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
    prereg, lock = read(RUN / 'experiment_preregistration.json'), read(RUN / 'predictions_lock.json')
    assert sha(RUN / 'cases.jsonl') == prereg['cases_sha256'] == lock['cases_sha256']
    assert sha(RUN / 'intent_outcomes.jsonl') == lock['intent_outcomes_sha256']
    assert sha(RUN / 'retrieval_outcomes.jsonl') == lock['retrieval_outcomes_sha256']
    assert all(sha(ROOT / name) == value for name, value in prereg['implementation_pins'].items())
    previous = read(ROOT / 'runs/pilot_question_clarification_20261102_a/previous_implementation_pins.json')
    assert all(sha(ROOT / name) == value for name, value in previous.items())
    _, _, scientific = load_selected_config(ROOT)
    recomputed, verdicts = evaluate(RUN)
    saved = read(RUN / 'independent_evaluation_v1/summary.json')
    for item in (recomputed, saved):
        item.pop('evaluated_at_utc', None)
    assert recomputed == saved, 'Stored evaluation must match the final scoring implementation'
    review = read(RUN / 'independent_semantic_review.json')
    paired = read(RUN / 'paired_top5_source_review.json')
    assert len(verdicts) == 60
    suites = ET.parse(RUN / 'component_tests.xml').getroot().findall('.//testsuite')
    assert suites and all(int(suite.get('failures', 0)) == int(suite.get('errors', 0)) == 0 for suite in suites)
    tests = sum(int(suite.get('tests', 0)) for suite in suites)
    terminals = [read(path) for path in (RUN / 'provider/records').glob('*/terminal.json')]
    assert len(terminals) == 41 and all(row['api_ok'] for row in terminals)
    responses = [read(path) for path in (RUN / 'provider/records').glob('*/attempt_*_response.json')]
    assert len(responses) == 42 and sum(row['http_status'] == 200 for row in responses) == 41
    retrieval = [json.loads(line) for line in (RUN / 'retrieval_outcomes.jsonl').read_text(encoding='utf8').splitlines()]
    assert len(retrieval) == 74 and all(row['http_status'] == 200 for row in retrieval)
    assert (RUN / 'index.html').read_text(encoding='utf8').count('<article data-doc=') == 30
    for path in ROOT.joinpath('scripts').glob('*ai_query*v1.py'):
        compile(path.read_text(encoding='utf8'), str(path), 'exec')
    access = read(ROOT / '.runtime_cache/pilot_a_v1/demo_access.json')
    client = requests.Session()
    client.trust_env = False
    client.headers['Authorization'] = 'Bearer ' + access['api_key']
    base = access['url'].rstrip('/')
    runtime = client.get(base + '/v1/runtime/status', timeout=10)
    runtime.raise_for_status()
    assert runtime.json()['model_state'] == 'READY'
    status = client.get(base + '/v1/clarification/status', timeout=10)
    status.raise_for_status()
    assert status.json()['version'] == 'pilot-a-v5-clarify'
    receipt = {'status': 'RESEARCH_COMPLETE_NO_GO_AI_PRIMARY_V1_KEEP_PILOT',
        'closed_at': datetime.now(timezone.utc).isoformat(), 'cases': 30, 'intent_records': 60,
        'retrieval_records': 74, 'retrieval_preflight_probe_calls': 1, 'total_search_calls': 75,
        'provider_requests': 41, 'provider_http_attempts': 42, 'provider_terminal_successes': 41,
        'requested_and_actual_model': 'gemini-3.5-flash-lite',
        'component_tests_passed': tests, 'contract_rejected_stages': 14,
        'original_implementation_pins_unchanged': len(previous),
        'experiment_implementation_pins_unchanged': len(prereg['implementation_pins']),
        'scientific_implementation_pins_checked': len(scientific),
        'independent_review_present': True, 'paired_source_review_present': bool(paired),
        'rubric_adjudication': 'Auto rules14 vs independent13 because one unchanged clear query has incorrect latent period metadata; both retained.',
        'reference_metric_caveat': 'Author label/header table containment is not Gold evidence recall, full sufficiency or financial answer accuracy.',
        'financial_answers_generated': 0, 'Gold_reads': 0, 'FPT_reads': 0,
        'pilot_modified': False, 'pilot_runtime': runtime.json(), 'human_accepted': False,
        'production_approved': False, 'key_rotation': False,
        'selection': 'KEEP_CURRENT_PILOT; AI_SEMANTIC_DIRECTION_USEFUL_BUT_THIS_ADAPTER_NOT_SELECTED'}
    write(RUN / 'closeout_manifest.json', receipt)
    artifacts = [path for path in RUN.rglob('*') if path.is_file()]
    artifacts += list(ROOT.joinpath('src/finagent_query_ai_lab').glob('*.py'))
    artifacts += [ROOT / 'tests/test_query_ai_lab.py']
    artifacts += list(ROOT.joinpath('scripts').glob('*ai_query*v1.py'))
    artifacts += [ROOT / 'docs/ai_query_interpreter_research_20261102.md',
                  ROOT / 'docs/ai_query_interpreter_results_20261102.md']
    write(RUN / 'locked_hashes.json', {'created_at': receipt['closed_at'], 'self_reference': False,
        'pins': {str(path.relative_to(ROOT)).replace('\\', '/'): sha(path) for path in sorted(set(artifacts))}})
    print(json.dumps({key: receipt[key] for key in ('status', 'cases', 'intent_records', 'retrieval_records',
        'component_tests_passed', 'pilot_modified', 'production_approved')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
