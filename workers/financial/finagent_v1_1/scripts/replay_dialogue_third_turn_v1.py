"""Revalidate a frozen proposal with its actual prior facts; no new inference."""
from datetime import datetime,timezone
import hashlib,json
from pathlib import Path
from finagent_query_dialogue.core import validate_reply
ROOT=Path(__file__).resolve().parents[1];RUN=ROOT/'runs/dialogue_repair_20261103_a';OLD=RUN/'attempts/gate_001'
def read(p):return json.loads(p.read_text(encoding='utf8'))
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def main():
    trace=[json.loads(x) for x in (OLD/'gate_http_trace.jsonl').read_text(encoding='utf8').splitlines()]
    stages=[x for x in trace if x['case_id']=='THREE_TURN_CONTEXT_CONTROL']
    assert len(stages)==3
    events=[read(p) for p in (OLD/'gate_journal').glob('event_*.json')]
    history=[]
    for stage in stages[:2]:
        decision=stage['decision']
        event=next(x for x in events if x['event']=='QUESTION_SEARCH' and x['session_id']==decision['session_id'])
        history.append({'kind':'confirmed_intent','document_id':'acb_dev2','confirmed':True,
            'original_question':decision['original_question'],'resolved_question':decision['resolved_question'],
            'facts':event['facts'],'slots':event['facts']})
    receipts=sorted([(read(p/'attempt_01_started.json')['call_index'],p) for p in (OLD/'gate_provider/records').iterdir() if p.is_dir()])
    directory=receipts[-1][1]
    terminal=read(directory/'terminal.json')
    context=read(ROOT/'runs/query_confirm_release_20261102_a/source_contexts.json')['acb_dev2']
    result=validate_reply(terminal['text'],stages[2]['body']['question'],context,history)
    assert result['action']=='SEARCH',result
    assert len(result['facts']['metric']['value'])==2
    assert result['facts']['period']['value'][0]['end']=='2025-06-30'
    value={'status':'PASS_CACHED_THIRD_TURN_REVALIDATION','created_at':datetime.now(timezone.utc).isoformat(),
        'original_trace_sha256':sha(OLD/'gate_http_trace.jsonl'),'terminal_sha256':sha(directory/'terminal.json'),
        'claim':'Same frozen raw proposal and prior server facts through corrected guard; not new inference or exact request replay.',
        'model_calls':0,'retrieval_calls':0,'Gold_reads':0,'FPT_reads':0,'result':result}
    with (RUN/'third_turn_cached_replay.json').open('x',encoding='utf8') as f:json.dump(value,f,ensure_ascii=False,indent=2);f.write('\n')
    print(json.dumps({'status':value['status'],'metrics':result['facts']['metric']['value'],'action':result['action']},ensure_ascii=False))
if __name__=='__main__':main()
