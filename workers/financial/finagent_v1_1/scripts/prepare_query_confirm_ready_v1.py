"""Preregister final pilot repair verification before fresh requests."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from finagent_query_confirm_ready import experiment_policy

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/query_confirm_release_20261102_a'
OLD = ROOT / 'runs/query_confirm_fixed_pilot_20261102_a'

def read(p):
    return json.loads(p.read_text(encoding='utf8'))

def rows(p):
    return [json.loads(x) for x in p.read_text(encoding='utf8').splitlines() if x.strip()]

def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def write(p,v):
    with p.open('x',encoding='utf8') as f:
        json.dump(v,f,ensure_ascii=False,indent=2);f.write('\n')

def main():
    assert sha(RUN/'fresh_cases.jsonl') == '7ef50ff81b35e8227cf9664b29bd9bd65a47a4a0437b1e5812f07776f072285f'
    old = read(OLD/'preregistration.json')
    upstream = {**old['implementation_pins'],**old['old_v3_implementation_pins'],**old['old_v2_implementation_pins']}
    assert all(sha(ROOT/p)==h for p,h in upstream.items())
    replay = read(RUN/'locked_proposal_replay.json')
    assert replay['status']=='PASS_EXACT_REPLAY_NOT_NEW_INFERENCE'
    assert replay['requests_reconstructed']==52 and replay['four_software_bugs_corrected_in_both_rounds']
    for name in ('regression_cases.jsonl','source_contexts.json'):
        with (RUN/name).open('xb') as f:
            f.write((OLD/name).read_bytes())
    regression,fresh = rows(RUN/'regression_cases.jsonl'),rows(RUN/'fresh_cases.jsonl')
    assert len(regression)==4 and len(fresh)==6
    with (RUN/'task_inputs.jsonl').open('x',encoding='utf8') as f:
        for group,cases in [('bug_regression',regression),('fresh',fresh)]:
            for r in cases:
                task={'group':group,**{k:r[k] for k in ('id','document_id','question','prior_question','resolution_reply') if k in r}}
                f.write(json.dumps(task,ensure_ascii=False)+'\n')
    paths=[*ROOT.joinpath('src/finagent_query_confirm_ready').glob('*.py'),
           *ROOT.joinpath('src/finagent_pilot_confirm_ready').glob('*.py'),
           *ROOT.joinpath('static/pilot_a_v9').glob('*'),ROOT/'configs/pilot_a_confirm_ready.local.json']
    pins={p.relative_to(ROOT).as_posix():sha(p) for p in paths if p.is_file()}
    credentials=ROOT/'.runtime_cache/pilot_a_v1/demo_access.json'
    v={'status':'PREREGISTERED_PILOT_RELEASE_REPAIR','registered_at':datetime.now(timezone.utc).isoformat(),
       'purpose':'New user-authorized repair-to-activation cycle; prior FAIL artifacts stay unchanged.',
       'policy':experiment_policy(),'provider_policy':read(ROOT/'configs/pilot_a_confirm_ready.local.json')['provider_policy'],
       'implementation_pins':pins,'previous_implementation_pins':upstream,
       'credentials_before_sha256':sha(credentials),'source_manifest_sha256':sha(ROOT/'configs/pilot_source_manifest.json'),
       **{name.replace('.jsonl','').replace('.json','')+'_sha256':sha(RUN/name) for name in
          ('fresh_cases.jsonl','fresh_case_preregistration.json','regression_cases.jsonl','source_contexts.json','task_inputs.jsonl','locked_proposal_replay.json')},
       'live_case_counts':{'bug_regression':4,'new_synthetic_variants':6},
       'fresh_case_limitations':'Source-only file access, context-aware author with inherited history; not fully blinded or held-out generalization.',
       'protocol':'One request per stage, one predetermined user reply when needed; lock all10 before review. No semantic retry, prompt/model/retrieval changes or selective reruns.',
       'gate':{'intent':'All10 cases correct; every ambiguous initial turn asks relevant missing field and fixed reply produces correct SEARCH; clear/followup no extra clarification.',
               'replay':'All52 exact raw-request reconstructions; old10 ambiguity dialogues retained; all4 software errors corrected, no previously correct SEARCH newly blocked.',
               'options':'No more than3 suggestions at any clarification; no fabricated alternatives or automatic selection; free text remains available.',
               'technical':'API/core/guard/CLI/DOM checks pass; direct legacy generation route absent; same-document history/ACL/one-shot submission; exact source/implementation/credential pins.',
               'release':'Only PASS: switch exact idle local pilot, preserve credentials/history, verify live clarify/choice/free-text/query/answer/source/PDF and ready runtime; rollback on failure.'},
       'retriever_modified':False,'financial_answer_accuracy_evaluated':False,'human_accepted':False,
       'Gold_reads':0,'FPT_reads':0,'production_approved':False}
    write(RUN/'preregistration.json',v)
    print(json.dumps({'status':v['status'],'cases':10,'sha256':sha(RUN/'preregistration.json')}))

if __name__=='__main__':
    main()
