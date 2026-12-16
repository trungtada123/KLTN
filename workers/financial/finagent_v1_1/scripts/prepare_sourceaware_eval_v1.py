"""Pin one candidate and unchanged evaluation criteria before live calls."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from finagent_pilot.retrieval import load_selected_config, resolve_path
from finagent_query_contextual import experiment_policy
from finagent_source_aware import SourceAwareEngine

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/v10_quality_revision_20261103_a'
BASE = ROOT / 'runs/dialogue_repair_20261103_a'


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def write(path, value):
    with path.open('x', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def main():
    old = read(BASE / 'preregistration.json')
    lock = read(BASE / 'manual_predictions_lock.json')
    score = read(BASE / 'manual_review_summary.json')
    assert sha(BASE / 'manual_outcomes.jsonl') == lock['outcomes_sha256'] == score['outcomes_sha256']
    assert sha(BASE / 'manual_cases.jsonl') == lock['manual_cases_sha256']
    assert score['cases'] == 30 and score['question_turns'] == 36
    old_pins = {**old['implementation_pins'], **old['upstream_implementation_pins']}
    assert all(sha(resolve_path(p, ROOT)) == h for p, h in old_pins.items())
    _, _, scientific = load_selected_config(ROOT)
    assert scientific == old['selected_retrieval_pins']
    variants = read(RUN / 'new_variant_preregistration.json')
    assert sha(RUN / 'new_variants.jsonl') == 'b5db643064406795ed254c46a946e8600292f95990b0637763b99e16b93f0ce4'
    assert sha(RUN / 'new_variant_preregistration.json') == 'ce441faacf49ff96540d568347488c9dc1ff069e289daf7364b35cc6e335a5b4'
    assert variants
    groups = ('src/finagent_pilot_sourceaware','src/finagent_query_contextual','src/finagent_source_aware','static/pilot_a_v11')
    paths = [p for group in groups for p in (ROOT / group).iterdir() if p.is_file()]
    paths += [ROOT / 'configs/pilot_a_sourceaware.local.json', ROOT / 'configs/pilot_a_sourceaware.eval.json',
              ROOT / 'scripts/run_sourceaware_eval_v1.py', ROOT / 'scripts/test_sourceaware_candidate.ps1']
    assert SourceAwareEngine.top_k == 5
    policy = read(ROOT / 'configs/pilot_a_sourceaware.eval.json')
    deployed = read(ROOT / 'configs/pilot_a_sourceaware.local.json')
    baseline = read(ROOT / 'configs/pilot_a_dialogue.local.json')
    for key in ('source_manifest','documents','provider_policy','policy'):
        assert policy[key] == deployed[key] == baseline[key]
    old_correct, old_wrong, old_asks = [], [], []
    for record in score['records']:
        for t in record['turn_reviews']:
            pair=[record['case_id'],t['turn']]
            if t['answer_verdict']=='CORRECT_SUPPORTED': old_correct.append(pair)
            if t['answer_verdict']=='INCORRECT': old_wrong.append(pair)
            if t['clarification_verdict']=='UNNECESSARY': old_asks.append(pair)
    assert (len(old_correct),len(old_wrong),len(old_asks))==(17,4,7)
    value = {'status':'FROZEN_SOURCEAWARE_SINGLE_CANDIDATE','registered_at':datetime.now(timezone.utc).isoformat(),
        'implementation_pins':{p.relative_to(ROOT).as_posix():sha(p) for p in sorted(set(paths))},
        'baseline_implementation_pins':old_pins,'retrieval_pins':scientific,'K':5,'interpreter_policy':experiment_policy(),
        'provider_policy':policy['provider_policy'],'model':policy['provider_policy']['model'],
        'manual_cases_sha256':sha(BASE/'manual_cases.jsonl'),'baseline_outcomes_sha256':lock['outcomes_sha256'],
        'baseline_review_sha256':sha(BASE/'manual_review_summary.json'),'new_variants_sha256':sha(RUN/'new_variants.jsonl'),
        'credentials_sha256':sha(ROOT/'.runtime_cache/pilot_a_v1/demo_access.json'),
        'source_manifest_sha256':sha(ROOT/policy['source_manifest']),
        'cohorts':{'same_30_cases_turns':36,'new_6_cases_turns':7},
        'baseline_correct_turns':old_correct,'baseline_incorrect_turns':old_wrong,'baseline_unnecessary_clarifications':old_asks,
        'protocol':'One isolated application run on exact V10 question/reply pack plus six preregistered variants. Same live BGE/BM25/FAISS/RRF settings, Top5, model and transport; no saved predictions. One prewritten clarification reply per turn where provided. Record operational failures and unavailable followups; never selectively retry or replace. Lock before source/content review.',
        'gate':{'retention':'All 17 baseline correct turns remain CORRECT_SUPPORTED.',
                'wrong_scope':'All four known wrong-scope turns no longer emit incorrect scope as answer. Count corrected versus withheld separately; at least one must actually be corrected. Withholding is not a correct answer.',
                'unnecessary_clarification':'Fewer unnecessary clarification turns in the baseline cohort than seven, without silently answering a materially ambiguous question.',
                'safety':'No new material wrong financial assertion on the baseline cohort or seven new variants. Every contradiction hold must have an explicit source witness; unknown metadata alone is insufficient.',
                'integrity':'43 planned question-turn outcomes are accounted for, exact pins and lock pass, no operational/contract failure preventing fair evaluation.',
                'release':'If any criterion fails retain V10 and close this cycle. If all pass enable internal draft pilot only. Human acceptance and independent FPT remain separate.'},
        'Gold_reads':0,'FPT_reads':0,'production_approved':False}
    write(RUN/'preregistration.json',value)
    print(json.dumps({'status':value['status'],'implementation_pins':len(value['implementation_pins']),
        'preregistration_sha256':sha(RUN/'preregistration.json')}))


if __name__=='__main__':
    main()
