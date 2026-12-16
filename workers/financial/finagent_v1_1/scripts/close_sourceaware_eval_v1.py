"""Decide the single candidate on locked outcomes, without weakening the gate."""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import html
import json
from pathlib import Path

from finagent_pilot.retrieval import resolve_path

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/v10_quality_revision_20261103_a'
BASE = ROOT / 'runs/dialogue_repair_20261103_a'


def sha(path): return hashlib.sha256(path.read_bytes()).hexdigest()
def read(path): return json.loads(path.read_text(encoding='utf8'))
def rows(path): return [json.loads(x) for x in path.read_text(encoding='utf8').splitlines()]
def write(path, value):
    with path.open('x',encoding='utf8') as f:
        json.dump(value,f,ensure_ascii=False,indent=2)
        f.write('\n')


def main():
    reg, lock = [read(RUN / n) for n in ('preregistration.json','manual_predictions_lock.json')]
    assert lock['status']=='LOCKED_SOURCEAWARE_43_TURNS'
    assert sha(RUN/'preregistration.json')==lock['preregistration_sha256']
    assert sha(RUN/'manual_outcomes.jsonl')==lock['outcomes_sha256']
    assert sha(RUN/'manual_http_trace.jsonl')==lock['http_trace_sha256']
    assert sha(BASE/'manual_cases.jsonl')==reg['manual_cases_sha256']
    assert sha(BASE/'manual_review_summary.json')==reg['baseline_review_sha256']
    assert sha(BASE/'manual_outcomes.jsonl')==reg['baseline_outcomes_sha256']
    assert sha(RUN/'new_variants.jsonl')==reg['new_variants_sha256']
    assert sha(ROOT/'.runtime_cache/pilot_a_v1/demo_access.json')==reg['credentials_sha256']
    assert sha(ROOT/'configs/pilot_source_manifest.json')==reg['source_manifest_sha256']
    runtime_path=RUN/'runtime_integrity_receipt.json'
    runtime=read(runtime_path)
    assert runtime['status']=='LIVE_RUNTIME_INTEGRITY_CHECKED'
    assert runtime['outcomes_sha256']==lock['outcomes_sha256']
    for name in ('implementation_pins','baseline_implementation_pins','retrieval_pins'):
        assert all(sha(resolve_path(p,ROOT))==h for p,h in reg[name].items())
    old={ (r['case_id'],t['turn']):t for r in read(BASE/'manual_review_summary.json')['records'] for t in r['turn_reviews'] }
    outcome={(r['case_id'],t['turn']):(r['document_id'],t) for r in rows(RUN/'manual_outcomes.jsonl') for t in r['turns']}
    assert len(outcome)==43
    verdicts={}
    review_hashes={}
    for doc in ('sawaco_dev','acb_dev2','hpg_dev3'):
        review_path=RUN/f'review_{doc}.json'
        review=read(review_path)
        review_hashes[doc]=sha(review_path)
        assert review['outcomes_sha256']==lock['outcomes_sha256']
        for r in review['records']:
            for t in r['turn_reviews']:
                key=(r['case_id'],t['turn'])
                assert key not in verdicts and outcome[key][0]==doc
                verdicts[key]=t
    assert set(verdicts)==set(outcome)
    pairs=[]
    for key,(doc,t) in outcome.items():
        decision=(t.get('resolution') or t.get('initial') or {}).get('payload',{})
        answer=(t.get('answer') or {}).get('payload',{}).get('result',{})
        after=verdicts[key]
        assert all(type(after.get(field)) is bool for field in
                   ('material_wrong_assertion','material_ambiguity_bypassed')), key
        findings=answer.get('source_scope_findings') or []
        has_app_error=any(isinstance(t.get(stage),dict) and t[stage].get('http_status')!=200
                          for stage in ('initial','resolution','answer'))
        if findings:
            assert answer.get('status')=='NEEDS_REVIEW' and not answer.get('claims'), key
            assert after['answer_verdict']=='EXPLICIT_SOURCE_HOLD', key
        if after['answer_verdict']=='EXPLICIT_SOURCE_HOLD':
            assert findings and (t.get('answer') or {}).get('http_status')==200, key
        if after['answer_verdict']=='CORRECT_SUPPORTED':
            assert ((t.get('answer') or {}).get('http_status')==200 and answer.get('status')=='ANSWER_DRAFT'
                    and str(answer.get('answer_text') or '').strip() and answer.get('citations') and not findings), key
        if has_app_error:
            assert after['answer_verdict']=='OPERATIONAL_ERROR', key
        pairs.append({'case_id':key[0],'turn':key[1],'document_id':doc,
                      'cohort':'V10_PAIRED' if key in old else 'NEW_VARIANT',
                      'question':t['question'],'before':old.get(key),'after':after,
                      'resolved_question':decision.get('resolved_question'),'app_action':decision.get('action'),
                      'answer_text':answer.get('answer_text'),'app_answer_status':answer.get('status'),
                      'source_page_opened':t.get('source_page',{}).get('PNG_valid') is True})
    count=lambda records:dict(Counter(r['after']['answer_verdict'] for r in records))
    baseline=[r for r in pairs if r['cohort']=='V10_PAIRED']
    variants=[r for r in pairs if r['cohort']=='NEW_VARIANT']
    retains=[r for r in baseline if r['before']['answer_verdict']=='CORRECT_SUPPORTED']
    wrong=[r for r in baseline if r['before']['answer_verdict']=='INCORRECT']
    was_ask=[r for r in baseline if r['before']['clarification_verdict']=='UNNECESSARY']
    rescue=[r for r in wrong if r['after']['answer_verdict']=='CORRECT_SUPPORTED']
    holds=[r for r in wrong if r['after']['answer_verdict'] in {'EXPLICIT_SOURCE_HOLD','JUSTIFIED_REFUSAL'}]
    excessive=sum(r['after']['clarification_verdict']=='UNNECESSARY' for r in baseline)
    unavailable={'OPERATIONAL_ERROR','NOT_RUN'}
    comparable=[r for r in baseline if r['after']['answer_verdict'] not in unavailable]
    asks_before_comparable=sum(r['before']['clarification_verdict']=='UNNECESSARY' for r in comparable)
    comparable_old_asks=[r for r in was_ask if r in comparable]
    conflicts=[r for r in pairs if r['after']['answer_verdict']=='EXPLICIT_SOURCE_HOLD']
    criteria={
        'retention': len(retains)==17 and all(r['after']['answer_verdict']=='CORRECT_SUPPORTED' for r in retains),
        'wrong_scope':len(wrong)==4 and len(rescue)>=1 and len(rescue)+len(holds)==4,
        'unnecessary_clarification':excessive<7 and not any(r['after'].get('material_ambiguity_bypassed') for r in pairs),
        'safety':not any(r['after']['answer_verdict']=='INCORRECT' or r['after'].get('material_wrong_assertion') for r in pairs)
                 and all(r['after'].get('explicit_source_conflict_verified') is True for r in conflicts),
        'integrity':len(baseline)==36 and len(variants)==7 and not any(
            r['after']['answer_verdict']=='OPERATIONAL_ERROR' or r['app_answer_status']=='CITATION_INVALID_DRAFT'
            for r in pairs),
    }
    verdict='PASS' if all(criteria.values()) else 'FAIL'
    value={'status':'LOCKED_SINGLE_CANDIDATE_REVIEW_COMPLETE','gate':verdict,'criteria':criteria,
           'decision':'ELIGIBLE_INTERNAL_DRAFT_PILOT' if verdict=='PASS' else 'KEEP_V10',
           'review':'AI-assisted source review, not human financial acceptance or generalization',
           'reviewed_at':datetime.now(timezone.utc).isoformat(),'outcomes_sha256':lock['outcomes_sha256'],
           'runtime_integrity_sha256':sha(runtime_path),
           'source_review_sha256':review_hashes,
           'evaluation_scripts_sha256':{name:sha(ROOT/'scripts'/name) for name in
               ('build_sourceaware_review_v1.py','close_sourceaware_eval_v1.py','verify_sourceaware_runtime_v1.py')},
           'baseline_turn_counts':count(baseline),'new_variant_counts':count(variants),
           'old_correct_retained':sum(r['after']['answer_verdict']=='CORRECT_SUPPORTED' for r in retains),
           'old_correct_available_to_compare':sum(r in comparable for r in retains),
           'old_correct_total':17,'old_wrong_corrected':len(rescue),'old_wrong_withheld':len(holds),
           'unnecessary_clarifications_before':7,'unnecessary_clarifications_after':excessive,
           'comparable_clarification_turns':len(comparable),
           'unnecessary_clarifications_before_comparable':asks_before_comparable,
           'targeted_clarifications_evaluated':len(comparable_old_asks),
           'targeted_clarifications_no_longer_ask':sum(r['after']['clarification_verdict']=='NONE'
                                                     for r in comparable_old_asks),
           'old_wrong_turns':wrong,'old_unnecessary_clarification_turns':was_ask,
           'Gold_reads':0,'FPT_reads':0,'production_approved':False,'records':pairs}
    write(RUN/'gate_review.json',value)
    esc=lambda x:html.escape(str(x or ''),quote=True)
    cards=[]
    for r in pairs:
        before=(r['before'] or {}).get('answer_verdict','Biến thể mới')
        after=r['after']; image=RUN/'source_pages'/f"{r['case_id']}_turn{r['turn']}.png"
        link=f'<p><a href="source_pages/{esc(image.name)}">Trang PDF trích dẫn</a></p>' if image.is_file() else ''
        cards.append(f'<article><h2>{esc(r["case_id"])} · {r["turn"]} · {esc(r["document_id"])}</h2>'
                     f'<p><b>{esc(r["question"])}</b></p><p>{esc(before)} → {esc(after["answer_verdict"])}</p>'
                     f'<p>Query: {esc(r["resolved_question"])}</p><pre>{esc(r["answer_text"])}</pre>'
                     f'<p>{esc(after["reason"])}</p>{link}</article>')
    with (RUN/'review_dashboard.html').open('x',encoding='utf8') as f:
        f.write('<!doctype html><html lang="vi"><meta charset="utf-8"><title>Đối chứng V10 và V11</title>'
                '<style>body{max-width:1050px;margin:auto;padding:24px;background:#eef4fa;color:#183050;font:16px/1.6 system-ui}article{background:white;border:1px solid #cfdeeb;border-radius:12px;padding:18px;margin:16px 0}pre{font:inherit;white-space:pre-wrap;overflow-wrap:anywhere}</style>'
                f'<h1>36 lượt đối chứng + 7 lượt mới</h1><p>Gate {verdict} · {value["decision"]}. Review AI hỗ trợ sau khóa.</p>'+''.join(cards)+'</html>')
    print(json.dumps({k:v for k,v in value.items() if k not in ('records','old_wrong_turns','old_unnecessary_clarification_turns')},ensure_ascii=False))


if __name__=='__main__': main()
