"""Verify deployed identity and close the bounded internal pilot repair."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import xml.etree.ElementTree as ET
import requests
from finagent_query_confirm_ready import experiment_policy
from finagent_pilot.retrieval import load_selected_config

ROOT=Path(__file__).resolve().parents[1]
RUN=ROOT/'runs/query_confirm_release_20261102_a'

def read(p):
    return json.loads(p.read_text(encoding='utf8'))

def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def write(p,v):
    with p.open('x',encoding='utf8') as f:
        json.dump(v,f,ensure_ascii=False,indent=2);f.write('\n')

def main():
    prereg,lock,gate=[read(RUN/n) for n in ('preregistration.json','predictions_lock.json','gate_review.json')]
    assert gate['gate']=='PASS' and lock['status']=='LOCKED_QUERY_CONFIRM_READY_GATE_10'
    assert sha(RUN/'preregistration.json')==lock['preregistration_sha256']
    for name in ('outcomes','http_trace'):
        assert sha(RUN/(name+'.jsonl'))==lock[name+'_sha256']
    assert experiment_policy()==prereg['policy']
    for group in ('implementation_pins','previous_implementation_pins'):
        assert all(sha(ROOT/p)==h for p,h in prereg[group].items())
    assert sha(ROOT/'configs/pilot_source_manifest.json')==prereg['source_manifest_sha256']
    previous=read(ROOT/'runs/pilot_question_clarification_20261102_a/previous_implementation_pins.json')
    assert all(sha(ROOT/p)==h for p,h in previous.items())
    v5=read(ROOT/'runs/pilot_question_clarification_20261102_a/locked_hashes.json')['pins']
    v5={p:h for p,h in v5.items() if p.startswith(('src/finagent_pilot_clarify/','static/pilot_a_v5/','configs/pilot_a_clarify.'))}
    assert all(sha(ROOT/p)==h for p,h in v5.items())
    _,_,scientific=load_selected_config(ROOT)
    access_path=ROOT/'.runtime_cache/pilot_a_v1/demo_access.json'
    assert sha(access_path)==prereg['credentials_before_sha256']
    access=read(access_path)
    activation,live=read(RUN/'activation_manifest.json'),read(RUN/'live_smoke_completion.json')
    assert live['status']=='PASS_LIVE_AI_CLARIFY_ANSWER_SOURCE_ONCE'
    assert live['clear_question_passes_directly'] and live['choice_resolution_passed'] and live['free_text_resolution_passed']
    assert live['legacy_unconfirmed_answer_route_status']==404 and live['raw_top5_count']==5
    assert live['PDF_page_HTTP_200'] and live['source_is_answer_citation'] and live['duplicate_submission_status']==409
    session=ROOT/activation['service_session']
    registration=read(session/'registration.json')
    assert registration['viewer_version']=='pilot-a-v9-confirm-ready'
    assert all(sha(Path(p))==h for p,h in registration['visual_implementation_pins'].items())
    assert registration['credential_source']=='EXISTING_LOCAL_DEMO_ACCESS_RETAINED'
    assert registration['manifest_sha256']==prereg['source_manifest_sha256']
    assert sha(session/'registration.json')==activation['runtime_registration_sha256']
    suites=ET.parse(RUN/'automated_tests.xml').getroot().findall('.//testsuite')
    assert all(int(s.get('failures',0))==int(s.get('errors',0))==0 for s in suites)
    tests=sum(int(s.get('tests',0)) for s in suites)
    api=read(RUN/'api_test_summary.json')
    assert tests==129 and api['frontend_DOM_passed']==52
    s=requests.Session();s.trust_env=False;s.headers['Authorization']='Bearer '+access['api_key']
    base=access['url'].rstrip('/')
    state=s.get(base+'/v1/ai-interpretation/status',timeout=10);state.raise_for_status()
    runtime=s.get(base+'/v1/runtime/status',timeout=10);runtime.raise_for_status()
    assert state.json()['version']=='pilot-a-v9-confirm-ready' and state.json()['interpreter']=='AI'
    assert runtime.json()['model_state']=='READY' and not runtime.json()['generation_busy']
    audit=[json.loads(x) for x in (session/'source_access.jsonl').read_text(encoding='utf8').splitlines() if x.strip()]
    denied=[x for x in audit if x['event']=='DENIED_FORBIDDEN_RESEARCH_READ']
    assert not denied
    receipt={'status':'PASS_AI_CONFIRMATION_INTERNAL_PILOT_ACTIVATED',
        'closed_at':datetime.now(timezone.utc).isoformat(),'gate':'PASS','live_gate_cases':10,
        'live_gate_provider_requests':15,'offline_raw_proposals_replayed':52,'known_ambiguity_dialogues_preserved':10,
        'python_tests_passed':tests,'DOM_tests_passed':52,'service_version':state.json()['version'],
        'runtime':runtime.json(),'interpreter_default':'AI_WITH_BACKEND_ASSUMPTION_CONFIRMATION',
        'credentials_retained_byte_exact':True,'previous_reviews_path_retained':True,
        'legacy_direct_answer_route_removed':True,'max_selectable_clarification_options':3,
        'service_session':activation['service_session'],'live_smoke_sha256':sha(RUN/'live_smoke_completion.json'),
        'initial_transport_and_PDF_probe_failures_retained':True,
        'registered_runtime_code_pins_checked':len(registration['visual_implementation_pins']),
        'selected_retrieval_pins_checked':len(scientific),'old_implementation_pins_unchanged':len(previous),
        'v5_pins_unchanged':len(v5),'previous_AI_pins_unchanged':len(prereg['previous_implementation_pins']),
        'denied_source_events_at_close':0,'audit_scope':'TARGETED_PYTHON_FILE_EVENTS_NOT_OS_OR_WIRE_AUDIT',
        'retrieval_modified':False,'Gold_reads':0,'FPT_reads':0,'production_approved':False,
        'financial_answer_accuracy_evaluated':False,'human_financial_accepted':False,
        'review':'AI assisted software release review on synthetic DEV questions, not independent generalization.',
        'browser_visual_verified':False,'new_key_required':False,'cycle_closed':True}
    write(RUN/'closeout_manifest.json',receipt)
    files=[p for p in RUN.rglob('*') if p.is_file()]
    files += [ROOT/p for p in prereg['implementation_pins']]
    files += list((ROOT/'tests').glob('*confirm_ready*'))
    files += list((ROOT/'scripts').glob('*query_confirm_ready*v1.py'))
    files += list((ROOT/'scripts').glob('*candidate_a_confirm_ready*'))
    files += [session/'registration.json',session/'warmup_completed.json',
              ROOT/'docs/query_confirmation_ready_usage_20261102.md',ROOT/'docs/query_confirmation_ready_results_20261102.md']
    write(RUN/'locked_hashes.json',{'created_at':receipt['closed_at'],'self_reference':False,
        'mutable_live_service_logs_excluded':True,
        'pins':{p.relative_to(ROOT).as_posix():sha(p) for p in sorted(set(files)) if p.is_file()}})
    print(json.dumps({k:receipt[k] for k in ('status','live_gate_cases','python_tests_passed',
        'DOM_tests_passed','service_version','credentials_retained_byte_exact')}))

if __name__=='__main__':
    main()
