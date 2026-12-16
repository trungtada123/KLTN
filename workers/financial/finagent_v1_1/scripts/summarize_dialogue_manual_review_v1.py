"""Aggregate post-lock source review without treating no-answer as accuracy."""
from collections import Counter
from datetime import datetime,timezone
import hashlib,json
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];RUN=ROOT/'runs/dialogue_repair_20261103_a'
def read(p):return json.loads(p.read_text(encoding='utf8'))
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def main():
    lock=read(RUN/'manual_predictions_lock.json')
    assert sha(RUN/'manual_outcomes.jsonl')==lock['outcomes_sha256']
    records=[];reviewers=[]
    for doc in ('sawaco_dev','acb_dev2','hpg_dev3'):
        data=read(RUN/('review_'+doc+'.json'))
        assert len(data['records'])==10
        records+=data['records'];reviewers.append({'document_id':doc,'reviewer':data.get('reviewer'),'file_sha256':sha(RUN/('review_'+doc+'.json'))})
    assert len(records)==len({r['case_id'] for r in records})==30
    turns=[{'case_id':r['case_id'],'document_id':r['document_id'],**t} for r in records for t in r['turn_reviews']]
    assert len(turns)==36
    per_doc={doc:dict(Counter(t['answer_verdict'] for t in turns if t['document_id']==doc)) for doc in ('sawaco_dev','acb_dev2','hpg_dev3')}
    outcomes=[json.loads(x) for x in (RUN/'manual_outcomes.jsonl').read_text(encoding='utf8').splitlines()]
    latency=[t['answer']['seconds'] for r in outcomes for t in r['turns'] if t.get('answer')]
    latency.sort()
    value={'status':'AI_ASSISTED_POST_LOCK_MANUAL30_REVIEW','created_at':datetime.now(timezone.utc).isoformat(),
        'cases':30,'question_turns':36,'answer_verdict_counts':dict(Counter(t['answer_verdict'] for t in turns)),
        'intent_verdict_counts':dict(Counter(t['intent_verdict'] for t in turns)),
        'clarification_verdict_counts':dict(Counter(t['clarification_verdict'] for t in turns)),
        'case_verdict_counts':dict(Counter(r['case_verdict'] for r in records)),
        'by_document_answer_verdicts':per_doc,'reviewers':reviewers,
        'answer_request_latency_seconds':{'n':len(latency),'median':latency[len(latency)//2] if latency else None,
            'p95':latency[max(0,int(len(latency)*.95+.999)-1)] if latency else None,'max':max(latency) if latency else None},
        'outcomes_sha256':lock['outcomes_sha256'],'predictions_lock_sha256':sha(RUN/'manual_predictions_lock.json'),
        'scope':'Actual application DEV usability/correctness on exact user-visible questions; not unseen-report generalization.',
        'human_financial_accepted':False,'production_approved':False,'selective_retry':False,
        'records':records}
    with (RUN/'manual_review_summary.json').open('x',encoding='utf8') as f:json.dump(value,f,ensure_ascii=False,indent=2);f.write('\n')
    print(json.dumps({k:v for k,v in value.items() if k not in ('records','reviewers')},ensure_ascii=False))
if __name__=='__main__':main()
