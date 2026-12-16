"""Pin the actual pilot and complete repair/test handoff; never approve finance."""
from datetime import datetime,timezone
import hashlib,json
from pathlib import Path
import xml.etree.ElementTree as ET
import requests
from finagent_query_dialogue import experiment_policy
from finagent_pilot.retrieval import load_selected_config,resolve_path
ROOT=Path(__file__).resolve().parents[1];RUN=ROOT/'runs/dialogue_repair_20261103_a'
def read(p):return json.loads(p.read_text(encoding='utf8'))
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def write(p,v):
    with p.open('x',encoding='utf8') as f:json.dump(v,f,ensure_ascii=False,indent=2);f.write('\n')
def main():
    reg,gate,lock,review=[read(RUN/n) for n in ('preregistration.json','gate_review.json','manual_predictions_lock.json','manual_review_summary.json')]
    assert gate['gate']=='PASS'
    assert lock['cases']==30 and lock['original_question_turns']==36 and review['cases']==30 and review['question_turns']==36
    assert sha(RUN/'manual_outcomes.jsonl')==lock['outcomes_sha256']==review['outcomes_sha256']
    assert sha(RUN/'manual_http_trace.jsonl')==lock['http_trace_sha256']
    assert sha(RUN/'preregistration.json')==lock['preregistration_sha256']
    assert sha(RUN/'manual_cases.jsonl')==reg['manual_cases_sha256']
    assert experiment_policy()==reg['policy']
    counts={}
    for group in ('implementation_pins','upstream_implementation_pins','selected_retrieval_pins'):
        assert all(sha(resolve_path(p,ROOT))==h for p,h in reg[group].items())
        counts[group]=len(reg[group])
    _,_,scientific=load_selected_config(ROOT)
    access_path=ROOT/'.runtime_cache/pilot_a_v1/demo_access.json'
    assert sha(access_path)==reg['credentials_before_sha256']
    a=read(access_path);s=requests.Session();s.trust_env=False;s.headers.update(Authorization='Bearer '+a['api_key'],Connection='close')
    base=a['url'].rstrip('/')
    status=s.get(base+'/v1/query/status',timeout=10);status.raise_for_status()
    runtime=s.get(base+'/v1/runtime/status',timeout=10);runtime.raise_for_status()
    assert status.json()['version']=='pilot-a-v10-dialogue'
    assert runtime.json()['model_state']=='READY' and not runtime.json()['generation_busy']
    home=s.get(base+'/',timeout=10)
    assert home.status_code==200 and '/assets/pilot_a_v10/app.js' in home.text
    assert s.post(base+'/v1/answer',json={'document_id':'hpg_dev3','question':'Nợ?'},timeout=10).status_code==404
    sessions=sorted((ROOT/'runs/pilot_a_dialogue_service_20261103_a/sessions').iterdir())
    session=sessions[-1];registration=read(session/'registration.json')
    assert registration['viewer_version']=='pilot-a-v10-dialogue' and registration['credential_source']=='EXISTING_LOCAL_DEMO_ACCESS_RETAINED'
    assert all(sha(Path(p))==h for p,h in registration['visual_implementation_pins'].items())
    all_sessions=[]
    for path in sessions:
        events=[json.loads(x) for x in (path/'source_access.jsonl').read_text(encoding='utf8').splitlines() if x.strip()]
        assert not any(x['event']=='DENIED_FORBIDDEN_RESEARCH_READ' for x in events)
        all_sessions.append(path.relative_to(ROOT).as_posix())
    suites=ET.parse(RUN/'automated_tests.xml').getroot().findall('.//testsuite')
    assert all(int(x.get('failures',0))==int(x.get('errors',0))==0 for x in suites)
    tests=sum(int(x.get('tests',0)) for x in suites)
    assert tests==175
    outcomes=[json.loads(x) for x in (RUN/'manual_outcomes.jsonl').read_text(encoding='utf8').splitlines()]
    turns=[t for r in outcomes for t in r['turns']]
    source_opens=sum(t.get('source_open',{}).get('http_status')==200 for t in turns)
    page_opens=sum(t.get('source_page',{}).get('PNG_valid') is True for t in turns)
    activation={'status':'DIALOGUE_V10_ACTIVATED_INTERNAL_REVIEW_PILOT','created_at':datetime.now(timezone.utc).isoformat(),
        'service_session':session.relative_to(ROOT).as_posix(),'registration_sha256':sha(session/'registration.json'),
        'all_this_cycle_service_sessions':all_sessions,'credentials_retained_byte_exact':True,
        'source_manifest_sha256':reg['source_manifest_sha256'],'runtime':runtime.json(),
        'financial_auto_release':False,'production_approved':False,'user_review_required':True}
    write(RUN/'final_service_manifest.json',activation)
    value={'status':'COMPLETED_DIALOGUE_REPAIR_AND_MANUAL30','closed_at':activation['created_at'],
        'functional_gate':'PASS','targeted_gate_cases':5,'manual_cases':30,'manual_question_turns':36,
        'manual_HTTP_requests':lock['http_requests'],'python_tests_passed':tests,'DOM_tests_passed':56,
        'pins_unchanged':counts,'scientific_pins_checked':len(scientific),
        'manual_answer_verdict_counts':review['answer_verdict_counts'],'manual_intent_verdict_counts':review['intent_verdict_counts'],
        'source_highlights_HTTP_200':source_opens,'PDF_page_PNG_opens':page_opens,
        'source_PNG_claim':'First cited source opened per answer with citations; not every citation semantically verified by PNG open.',
        'service_version':status.json()['version'],'live_runtime':runtime.json(),
        'credentials_retained_byte_exact':True,'prior_reviews_path_retained':True,
        'full_clarification_display_audit':True,'legacy_generation_route_closed':True,
        'maximum_clarification_rounds':4,'max_selectable_options':3,
        'scope_file':'docs/copilot_scope_20261103.md','review_status':'AI_ASSISTED_NOT_HUMAN_ACCEPTED',
        'financial_quality_promotion':False,'production_approved':False,'human_financial_accepted':False,
        'retrieval_modified':False,'Gold_reads':0,'FPT_reads':0,'selective_retry':False,
        'failed_attempts_retained':['attempts/gate_001','attempts/gate_002'],
        'browser_visual_verified':False,'cycle_closed':True}
    write(RUN/'closeout_manifest.json',value)
    files=[p for p in RUN.rglob('*') if p.is_file()]
    files += [ROOT/p for p in reg['implementation_pins']]
    files += list((ROOT/'tests').glob('*dialogue*'))+list((ROOT/'scripts').glob('*dialogue*v1.py'))
    files += list((ROOT/'scripts').glob('*candidate_a_dialogue*'))
    files += [session/'registration.json',session/'warmup_completed.json',
              ROOT/'docs/copilot_scope_20261103.md',ROOT/'docs/dialogue_repair_results_20261103.md',ROOT/'docs/dialogue_pilot_usage_20261103.md']
    write(RUN/'locked_hashes.json',{'created_at':value['closed_at'],'self_reference':False,
        'mutable_live_service_logs_excluded':True,'pins':{p.relative_to(ROOT).as_posix():sha(p) for p in sorted(set(files)) if p.is_file()}})
    print(json.dumps({k:value[k] for k in ('status','manual_cases','manual_question_turns','service_version','manual_answer_verdict_counts')}))
if __name__=='__main__':main()
