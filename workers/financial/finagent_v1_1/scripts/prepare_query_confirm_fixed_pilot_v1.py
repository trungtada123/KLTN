"""Freeze a bounded software bug-fix verification; no model calls."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from finagent_query_confirm_fixed import experiment_policy

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/query_confirm_fixed_pilot_20261102_a'
OLD = ROOT / 'runs/ai_query_confirm_pilot_20261102_a'

def read(p):
    return json.loads(p.read_text(encoding='utf8'))

def rows(p):
    return [json.loads(x) for x in p.read_text(encoding='utf8').splitlines() if x.strip()]

def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def write(p, v):
    with p.open('x', encoding='utf8') as f:
        json.dump(v, f, ensure_ascii=False, indent=2)
        f.write('\n')

def main():
    assert sha(RUN / 'fresh_cases.jsonl') == '38011c90d765cc06d4348d0828806317b79782ca95ee9c741f826b3859dc3186'
    old = read(OLD / 'preregistration.json')
    assert all(sha(ROOT / n) == h for n, h in old['implementation_pins'].items())
    assert all(sha(ROOT / n) == h for n, h in old['old_v2_implementation_pins'].items())
    failures = {'confirm_sawaco_flow_02', 'confirm_hpg_flow_10',
                'confirm_acb_followup_08', 'confirm_hpg_ambiguous_11'}
    regression = [x for x in rows(OLD / 'fresh_cases.jsonl') if x['id'] in failures]
    assert len(regression) == 4
    with (RUN / 'regression_cases.jsonl').open('x', encoding='utf8') as f:
        for x in regression:
            f.write(json.dumps(x, ensure_ascii=False) + '\n')
    fresh = rows(RUN / 'fresh_cases.jsonl')
    assert len(fresh) == 6
    with (RUN / 'task_inputs.jsonl').open('x', encoding='utf8') as f:
        for group, cases in [('bug_regression', regression), ('fresh', fresh)]:
            for x in cases:
                task = {'group': group, **{k:x[k] for k in
                    ('id','document_id','question','prior_question','resolution_reply') if k in x}}
                f.write(json.dumps(task, ensure_ascii=False) + '\n')
    (RUN / 'source_contexts.json').write_bytes((OLD / 'source_contexts.json').read_bytes())
    paths = [*ROOT.joinpath('src/finagent_query_confirm_fixed').glob('*.py'),
             *ROOT.joinpath('src/finagent_pilot_confirm_fixed').glob('*.py'),
             *ROOT.joinpath('static/pilot_a_v8').glob('*'),
             ROOT / 'configs/pilot_a_confirm_fixed.local.json']
    pins = {p.relative_to(ROOT).as_posix():sha(p) for p in paths if p.is_file()}
    v = {'status':'PREREGISTERED_QUERY_CONFIRM_FIXED',
        'registered_at':datetime.now(timezone.utc).isoformat(),
        'purpose':'Separate bounded correction of four software guard errors. Original V3 FAIL is retained.',
        'policy':experiment_policy(),
        'provider_policy':read(ROOT / 'configs/pilot_a_confirm_fixed.local.json')['provider_policy'],
        'implementation_pins':pins, 'old_v3_implementation_pins':old['implementation_pins'],
        'old_v2_implementation_pins':old['old_v2_implementation_pins'],
        **{n.replace('.jsonl','').replace('.json','')+'_sha256':sha(RUN / n) for n in
           ['fresh_cases.jsonl','fresh_case_preregistration.json','regression_cases.jsonl','task_inputs.jsonl','source_contexts.json']},
        'live_case_counts':{'bug_regression':4,'code_blind_fresh':6},
        'offline_replay':'Original 37 raw model proposals replayed with same questions, source context and confirmed history; not new inference.',
        'protocol':'One request per stage through isolated API. Fixed authored resolution reply only. No semantic retries, prompt changes, selective reruns, Gold, FPT, retrieval or answers during gate.',
        'gate':{'bug_regression':'All four must have correct complete intent and relevant clarification if ambiguous, then apply explicit reply.',
                'fresh':'All six must have correct complete intent; all ambiguous cases clarify relevant field and apply reply; clear and followup cases must not be blocked.',
                'replay':'Preserve all ten original known ambiguity clarifications and their resolutions; no newly blocked correct controls.',
                'technical':'Offline API/core/guard/DOM tests pass, zero terminal provider/contract failures, old/new pins exact.',
                'release':'Only PASS allows internal pilot switch; retain access credentials and old review history; real clarify-answer-source smoke required. Roll back on operational failure.'},
        'financial_answer_accuracy_evaluated':False,'retriever_modified':False,
        'Gold_reads':0,'FPT_reads':0,'production_approval':False,'further_candidate_limit':0}
    write(RUN / 'preregistration.json', v)
    print(json.dumps({'status':v['status'],'cases':10,'sha256':sha(RUN / 'preregistration.json')}))

if __name__ == '__main__':
    main()
