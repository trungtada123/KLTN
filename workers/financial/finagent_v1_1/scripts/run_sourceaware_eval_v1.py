"""One locked evaluation of the V11 application, on unchanged live retrieval."""
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path
import time
from fastapi.testclient import TestClient
from finagent_pilot_sourceaware.cli import create_runtime

ROOT=Path(__file__).resolve().parents[1]
RUN=ROOT/'runs/v10_quality_revision_20261103_a'

def read(p): return json.loads(p.read_text(encoding='utf8'))
def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest()
def write(p,v):
    with p.open('x',encoding='utf8') as f: json.dump(v,f,ensure_ascii=False,indent=2);f.write('\n')

def main():
    reg=read(RUN/'preregistration.json')
    assert reg['status']=='FROZEN_SOURCEAWARE_SINGLE_CANDIDATE'
    assert not (RUN/'manual_http_trace.jsonl').exists(), 'Do not repeat a started evaluation'
    assert not (RUN/'manual_outcomes.jsonl').exists()
    baseline=ROOT/'runs/dialogue_repair_20261103_a/manual_cases.jsonl'
    variants=RUN/'new_variants.jsonl'
    assert sha(baseline)==reg['manual_cases_sha256'] and sha(variants)==reg['new_variants_sha256']
    assert all(sha(ROOT/p)==h for p,h in reg['implementation_pins'].items())
    cases=[json.loads(s) for path in (baseline,variants) for s in path.read_text(encoding='utf8').splitlines()]
    assert len(cases)==len({c['id'] for c in cases})==36 and sum(len(c['turns']) for c in cases)==43
    a=read(ROOT/'.runtime_cache/pilot_a_v1/demo_access.json')
    app,config,audit,provider=create_runtime(ROOT/'configs/pilot_a_sourceaware.eval.json')
    try:
        with TestClient(app,raise_server_exceptions=False) as client:
            client.headers.update({'Authorization':'Bearer '+a['api_key'],'X-Pilot-Test-Run':'sourceaware_eval_20261103_a'})
            execute(client, reg, cases, provider)
    finally:
        provider.close()
        audit.close()

def execute(client, reg, cases, provider):
    base=''
    status=client.get(base+'/v1/query/status',timeout=10);status.raise_for_status()
    assert status.json()['version']=='pilot-a-v11-sourceaware'
    for attempt in range(90):
        ready=client.get(base+'/v1/runtime/status',timeout=10);ready.raise_for_status()
        state=ready.json()
        assert state['model_state']!='FAILED'
        if state['model_state']=='READY' and not state['generation_busy']: break
        if attempt%6==0: print('Waiting retrieval READY: '+state['model_state'],flush=True)
        time.sleep(5)
    else: raise RuntimeError('Model not READY; no test inference started')
    trace=(RUN/'manual_http_trace.jsonl').open('x',encoding='utf8')
    outcomes=(RUN/'manual_outcomes.jsonl').open('x',encoding='utf8')
    (RUN/'source_pages').mkdir(exist_ok=True)
    count=0;completed=[]
    def call(case_id,turn,path,body,timeout=180):
        nonlocal count
        count+=1;began=time.monotonic()
        try:
            response=client.post(base+path,json=body)
            try: payload=response.json()
            except ValueError: payload={'error':'NON_JSON_RESPONSE'}
            row={'case_id':case_id,'turn':turn,'sequence':count,'path':path,'body':body,
                 'http_status':response.status_code,'payload':payload,'seconds':time.monotonic()-began}
        except Exception as exc:
            row={'case_id':case_id,'turn':turn,'sequence':count,'path':path,'body':body,
                 'http_status':None,'payload':{},'error_type':type(exc).__name__,'seconds':time.monotonic()-began}
        trace.write(json.dumps(row,ensure_ascii=False)+'\n');trace.flush()
        return row
    def valid(row): return row.get('http_status')==200
    try:
        for index,case in enumerate(cases,1):
            began=time.monotonic();prior=None;turn_results=[]
            for turn,task in enumerate(case['turns'],1):
                if turn>1 and prior is None:
                    turn_results.append({'turn':turn,'question':task['question'],'status':'NOT_RUN_NO_CONFIRMED_PRIOR'});continue
                body={'document_id':case['document_id'],'question':task['question']}
                if prior: body['context_session_id']=prior
                initial=call(case['id'],turn,'/v1/query/interpret',body)
                row={'turn':turn,'question':task['question'],'initial':initial}
                decision=initial['payload']
                if valid(initial) and decision.get('action')=='CLARIFY' and task.get('resolution_reply'):
                    resolution=call(case['id'],turn,'/v1/query/resolve',{'document_id':case['document_id'],
                        'session_id':decision['session_id'],'expected_revision':decision['revision'],
                        'free_text':task['resolution_reply']})
                    row['resolution']=resolution;decision=resolution['payload']
                row['final_action']=decision.get('action')
                if decision.get('action')=='SEARCH':
                    answer=call(case['id'],turn,'/v1/query/answer',{'document_id':case['document_id'],
                        'session_id':decision['session_id'],'expected_revision':decision['revision']},timeout=330)
                    row['answer']=answer
                    answer_payload=answer.get('payload',{}).get('result') or {}
                    citations=answer_payload.get('citations') or []
                    draft=(answer.get('payload',{}).get('review') or {}).get('draft_id')
                    if valid(answer) and citations and draft:
                        source=call(case['id'],turn,'/v1/source-highlight',{'document_id':case['document_id'],
                            'draft_id':draft,'source_id':citations[0]['source_id']},timeout=60)
                        row['source_open']=source
                        page=source.get('payload',{}).get('pdf_page') if valid(source) else None
                        if page:
                            began_image=time.monotonic();count+=1
                            route=f"/v1/documents/{case['document_id']}/pages/{page}/image"
                            try:
                                response=client.get(base+route)
                                image={'case_id':case['id'],'turn':turn,'sequence':count,'path':route,
                                    'method':'GET','http_status':response.status_code,'content_type':response.headers.get('content-type'),
                                    'bytes':len(response.content),'seconds':time.monotonic()-began_image}
                                image['PNG_valid']=response.status_code==200 and response.content.startswith(b'\x89PNG\r\n\x1a\n')
                                if image['PNG_valid']:
                                    image_path=RUN/'source_pages'/f"{case['id']}_turn{turn}.png"
                                    with image_path.open('xb') as f:f.write(response.content)
                                    image['sha256']=sha(image_path)
                            except Exception as exc:
                                image={'case_id':case['id'],'turn':turn,'sequence':count,'path':route,'method':'GET',
                                    'http_status':None,'error_type':type(exc).__name__,'PNG_valid':False}
                            row['source_page']=image
                            trace.write(json.dumps(image,ensure_ascii=False)+'\n');trace.flush()
                    # The backend requires an actual completed or still-SEARCH session for followup context.
                    prior=decision['session_id'] if valid(answer) else None
                else: prior=None
                row['status']='RECORDED_ONCE'
                turn_results.append(row)
            result={'case_id':case['id'],'document_id':case['document_id'],'type':case['type'],
                    'turns':turn_results,'elapsed_seconds':time.monotonic()-began,'selective_retry':False}
            outcomes.write(json.dumps(result,ensure_ascii=False)+'\n');outcomes.flush();completed.append(result)
            actions=','.join(str(t.get('final_action',t.get('status'))) for t in turn_results)
            print(f"{index}/36 {case['id']} {case['document_id']} => {actions}",flush=True)
    finally:
        trace.close();outcomes.close()
    assert len(completed)==36
    assert all(sha(ROOT/p)==h for p,h in reg['implementation_pins'].items())
    write(RUN/'manual_predictions_lock.json',{'status':'LOCKED_SOURCEAWARE_43_TURNS',
        'created_at':datetime.now(timezone.utc).isoformat(),'cases':36,'original_question_turns':43,
        'http_requests':count,'manual_cases_sha256':reg['manual_cases_sha256'],
        'new_variants_sha256':reg['new_variants_sha256'],'provider_state':provider.status(),
        'outcomes_sha256':sha(RUN/'manual_outcomes.jsonl'),'http_trace_sha256':sha(RUN/'manual_http_trace.jsonl'),
        'preregistration_sha256':sha(RUN/'preregistration.json'),'runtime_version':status.json()['version'],
        'source':'Actual production application routes in isolated ASGI process with live registered retrieval and provider; no saved answers replayed.',
        'selective_retries':0,'semantic_review_started_before_lock':False,'Gold_reads':0,'FPT_reads':0})
    print(json.dumps({'status':'LOCKED_SOURCEAWARE_43_TURNS','cases':36,'http_requests':count}),flush=True)

if __name__=='__main__': main()
