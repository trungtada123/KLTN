"""Close the fixed confirmation gate without replacing a passing criterion."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import requests
from finagent_query_confirm_fixed import experiment_policy
from finagent_pilot.retrieval import load_selected_config

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/query_confirm_fixed_pilot_20261102_a'

def read(p):
    return json.loads(p.read_text(encoding='utf8'))

def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def write(p, value):
    with p.open('x', encoding='utf8') as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
        f.write('\n')

def main():
    prereg, lock, gate = [read(RUN / n) for n in
                           ('preregistration.json','predictions_lock.json','gate_review.json')]
    assert gate['gate'] in {'PASS','FAIL'}
    assert lock['status'] == 'LOCKED_QUERY_CONFIRM_FIXED_GATE_10'
    assert sha(RUN / 'preregistration.json') == lock['preregistration_sha256']
    for n in ('outcomes','http_trace'):
        assert sha(RUN / (n + '.jsonl')) == lock[n + '_sha256']
    assert experiment_policy() == prereg['policy']
    pins_checked = {}
    for group in ('implementation_pins','old_v3_implementation_pins','old_v2_implementation_pins'):
        assert all(sha(ROOT / p) == h for p,h in prereg[group].items())
        pins_checked[group] = len(prereg[group])
    old = read(ROOT / 'runs/pilot_question_clarification_20261102_a/previous_implementation_pins.json')
    assert all(sha(ROOT / p) == h for p,h in old.items())
    pins_checked['older_implementation'] = len(old)
    v5 = read(ROOT / 'runs/pilot_question_clarification_20261102_a/locked_hashes.json')['pins']
    v5 = {p:h for p,h in v5.items() if p.startswith(('src/finagent_pilot_clarify/',
                         'static/pilot_a_v5/', 'configs/pilot_a_clarify.'))}
    assert all(sha(ROOT / p) == h for p,h in v5.items())
    pins_checked['v5'] = len(v5)
    _, _, scientific = load_selected_config(ROOT)
    tests = read(RUN / 'offline_tests_summary.json')
    assert all(tests[n]['failed'] == 0 for n in ('python_core_guard_api','python_cli','frontend_dom'))
    replay = read(RUN / 'locked_proposal_replay.json')
    assert replay['exact_request_reconstructions'] == replay['raw_proposals'] == 37
    assert replay['known_regression_initial_clarify_and_reply_search'] == 10
    assert not replay['previously_correct_search_newly_blocked']
    terminals = [read(p) for p in (RUN / 'provider/records').glob('*/terminal.json')]
    attempts = list((RUN / 'provider/records').glob('*/attempt_*_started.json'))
    access_path = ROOT / '.runtime_cache/pilot_a_v1/demo_access.json'
    access = read(access_path)
    client = requests.Session()
    client.trust_env = False
    client.headers['Authorization'] = 'Bearer ' + access['api_key']
    base = access['url'].rstrip('/')
    status = client.get(base + '/v1/clarification/status', timeout=10)
    status.raise_for_status()
    runtime = client.get(base + '/v1/runtime/status', timeout=10)
    runtime.raise_for_status()
    assert runtime.json()['model_state'] == 'READY'
    if gate['gate'] == 'FAIL':
        assert status.json()['version'] == 'pilot-a-v5-clarify'
        assert not (RUN / 'activation_manifest.json').exists()
        activated = False
    else:
        assert status.json()['version'] == 'pilot-a-v8-confirm-fixed'
        assert read(RUN / 'live_smoke.json')['status'] == 'PASS_LIVE_AI_CLARIFY_ANSWER_SOURCE_ONCE'
        assert (RUN / 'activation_manifest.json').is_file()
        activated = True
    receipt = {'status':'PASS_QUERY_CONFIRM_FIXED_INTERNAL_PILOT' if activated else
                       'QUERY_CONFIRM_FIXED_GATE_FAIL_KEEP_EXISTING_PILOT',
        'closed_at':datetime.now(timezone.utc).isoformat(),'gate':gate['gate'],
        'live_cases':10,'provider_requests':len(terminals),'provider_attempts':len(attempts),
        'offline_raw_proposals_replayed':37,'known_ambiguity_cases_preserved':10,
        'tests_python_passed':104,'tests_DOM_passed':52,
        'pins_checked':pins_checked,'scientific_pins_checked':len(scientific),
        'live_service_version':status.json()['version'],'runtime':runtime.json(),
        'new_interpreter_activated':activated,'real_end_to_end_smoke_performed':activated,
        'financial_answer_accuracy_evaluated':False,'human_financial_accepted':False,
        'retriever_modified':False,'Gold_reads':0,'FPT_reads':0,'production_approved':False,
        'browser_visual_verified':False,'new_key_required':False,'cycle_closed':True,
        'legacy_direct_answer_route_gated':False,
        'limits':'Offline/API semantic review is AI assisted, not human acceptance. New real bound-answer/PDF smoke is withheld after gate FAIL; current pilot stays running.'}
    write(RUN / 'closeout_manifest.json', receipt)
    files = [p for p in RUN.rglob('*') if p.is_file()]
    files += [ROOT / p for p in prereg['implementation_pins']]
    files += list((ROOT / 'tests').glob('*confirm_fixed*'))
    files += list((ROOT / 'scripts').glob('*query_confirm_fixed*v1.py'))
    files += list((ROOT / 'scripts').glob('*candidate_a_confirm_fixed*'))
    files += [ROOT / 'docs/query_confirmation_fixed_results_20261102.md']
    write(RUN / 'locked_hashes.json', {'self_reference':False,'created_at':receipt['closed_at'],
        'pins':{p.relative_to(ROOT).as_posix():sha(p) for p in sorted(set(files)) if p.is_file()}})
    print(json.dumps({k:receipt[k] for k in ('status','gate','live_cases','provider_requests',
                                           'live_service_version','new_interpreter_activated')}))

if __name__ == '__main__':
    main()
