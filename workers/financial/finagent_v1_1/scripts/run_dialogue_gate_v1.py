"""Targeted real-model/API gate, no financial answer generation."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time
from fastapi.testclient import TestClient
from finagent_pilot.api import ServicePolicy
from finagent_pilot.engine import CandidateAEngine
from finagent_pilot.provider import CandidateAProvider,resolve_secret
from finagent_pilot_dialogue.api import create_app
from finagent_query_dialogue import AIQuestionInterpreterConfirm

ROOT=Path(__file__).resolve().parents[1]
RUN=ROOT/'runs/dialogue_repair_20261103_a'

def read(p): return json.loads(p.read_text(encoding='utf8'))
def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest()
def write(p,v):
    with p.open('x',encoding='utf8') as f: json.dump(v,f,ensure_ascii=False,indent=2);f.write('\n')

def main():
    reg=read(RUN/'preregistration.json')
    assert all(sha(ROOT/p)==h for p,h in reg['implementation_pins'].items())
    config=read(ROOT/'configs/pilot_a_dialogue.local.json')
    provider=CandidateAProvider(resolve_secret(ROOT.parent),RUN/'gate_provider',config['provider_policy'])
    engines={doc:CandidateAEngine(ROOT,doc,source_manifest=ROOT/config['source_manifest'],provider=provider,
                output_directory=RUN/'unused_financial_outputs') for doc in config['documents']}
    access=read(ROOT/'.runtime_cache/pilot_a_v1/demo_access.json')
    credentials={access['api_key']:{'principal_id':'pilot_analyst','tenant_id':'local','roles':['analyst'],
                                  'document_ids':config['documents']}}
    journal=RUN/'gate_journal'
    app=create_app(engines,credentials,policy=ServicePolicy(**config['policy']),interpreter=AIQuestionInterpreterConfirm(provider),
        clarification_journal_path=journal,static_root=ROOT/'static/pilot_a_v10',audit_path=RUN/'gate_api_audit.jsonl')
    records=[]
    trace=(RUN/'gate_http_trace.jsonl').open('x',encoding='utf8')
    def call(client,case,path,body):
        began=time.monotonic()
        try:
            response=client.post(path,json=body)
            row={'case_id':case,'path':path,'body':body,'status':response.status_code,'decision':response.json(),
                 'seconds':time.monotonic()-began}
        except Exception as e:
            row={'case_id':case,'path':path,'body':body,'status':None,'decision':{},'error_type':type(e).__name__,
                 'seconds':time.monotonic()-began}
        trace.write(json.dumps(row,ensure_ascii=False)+'\n');trace.flush()
        records.append(row)
        return row['decision'] if row['status']==200 else {'action':'OPERATIONAL_FAILURE'}
    try:
        with TestClient(app,raise_server_exceptions=False) as c:
            c.headers.update({'Authorization':'Bearer '+access['api_key'],'X-Pilot-Test-Run':'dialogue_targeted_gate_20261103_a'})
            assert c.get('/v1/query/status').json()['version']=='pilot-a-v10-dialogue'
            # Same original user question and desired roles, chosen through the actual new API.
            case='HPG_ACTUAL_LOOP'
            d=call(c,case,'/v1/query/interpret',{'document_id':'hpg_dev3','question':'Nợ của HPG thay đổi thế nào?'})
            replies={'metric':'Tôi muốn nợ dài hạn.', 'primary_period':'Mốc chính là ngày 30/06/2025.',
                     'comparison_period':'Mốc đối chiếu là ngày 30/06/2024.',
                     'comparison_relation':'So với cùng kỳ năm trước, ngày 30/06/2024.',
                     'scope':'Tôi muốn báo cáo riêng của công ty mẹ Hòa Phát.',
                     'other':'Tôi muốn so sánh nợ dài hạn của công ty mẹ HPG tại 30/06/2025 với 30/06/2024.'}
            for turn in range(4):
                if d.get('action')!='CLARIFY': break
                target=d.get('clarification_target','other')
                label_fragments={'metric':'nợ dài hạn','primary_period':'30/06/2025','comparison_period':'30/06/2024',
                                 'comparison_relation':'cùng kỳ năm trước','scope':'riêng'}
                fragment=label_fragments.get(target)
                # Choose a single-role option only. A label containing the main
                # date plus an unwanted comparison is not that date selection.
                option=next((x for x in d.get('options',[]) if target=='metric'
                             and x['label'].casefold().strip()=='nợ dài hạn'),None)
                body={'document_id':'hpg_dev3','session_id':d['session_id'],'expected_revision':d['revision']}
                body.update({'selected_option_id':option['id']} if option else {'free_text':replies.get(target,replies['other'])})
                d=call(c,case,'/v1/query/resolve',body)
            print(case+' => '+str(d.get('action')),flush=True)
            case='ACB_PROFIT_CONTROL'
            d=call(c,case,'/v1/query/interpret',{'document_id':'acb_dev2','question':'Lợi nhuận kỳ này của ACB bao nhiêu?'})
            if d.get('action')=='CLARIFY':
                d=call(c,case,'/v1/query/resolve',{'document_id':'acb_dev2','session_id':d['session_id'],
                    'expected_revision':d['revision'],'free_text':'Tôi muốn tổng lợi nhuận trước thuế riêng sáu tháng đầu năm 2025.'})
            print(case+' => '+str(d.get('action')),flush=True)
            case='SAW_MULTI_METRIC_CONTROL'
            d=call(c,case,'/v1/query/interpret',{'document_id':'sawaco_dev',
                'question':'Cho riêng quý III/2025: doanh thu thuần và doanh thu bán hàng cung cấp dịch vụ trước các khoản giảm trừ của SAWACO, theo báo cáo riêng.'})
            print(case+' => '+str(d.get('action')),flush=True)
            case='SCOPE_UNAVAILABLE_CONTROL'
            d=call(c,case,'/v1/query/interpret',{'document_id':'hpg_dev3',
                'question':'Tôi cần lợi nhuận sau thuế hợp nhất của toàn Tập đoàn Hòa Phát sáu tháng đầu năm 2025, không dùng số riêng công ty mẹ.'})
            print(case+' => '+str(d.get('action')),flush=True)
            case='THREE_TURN_CONTEXT_CONTROL'
            previous=None
            for question in ['Tổng tài sản trên bảng cân đối kế toán riêng của ACB tại 30/06/2025 là bao nhiêu?',
                             'Còn tổng nợ phải trả tại đúng ngày đó?',
                             'Hai chỉ tiêu tài sản và nợ vừa nêu chênh nhau bao nhiêu?']:
                body={'document_id':'acb_dev2','question':question}
                if previous: body['context_session_id']=previous
                d=call(c,case,'/v1/query/interpret',body)
                if d.get('action')!='SEARCH': break
                previous=d['session_id']
            print(case+' => '+str(d.get('action')),flush=True)
    finally:
        trace.close();state=provider.status();write(RUN/'gate_provider_state.json',state);provider.close()
    assert all(sha(ROOT/p)==h for p,h in reg['implementation_pins'].items())
    events=[read(p) for p in journal.glob('event_*.json')]
    assert not any(r['event'].startswith('BOUND_ANSWER') for r in events)
    write(RUN/'gate_predictions_lock.json',{'status':'LOCKED_DIALOGUE_TARGETED_GATE','created_at':datetime.now(timezone.utc).isoformat(),
        'cases':5,'requests':len(records),'http_trace_sha256':sha(RUN/'gate_http_trace.jsonl'),
        'preregistration_sha256':sha(RUN/'preregistration.json'),'provider_state':state,
        'financial_answers_generated':0,'retrieval_calls':0,'Gold_reads':0,'FPT_reads':0,'review_started_before_lock':False})
    print(json.dumps({'status':'LOCKED_DIALOGUE_TARGETED_GATE','cases':5,'requests':len(records)}),flush=True)

if __name__=='__main__': main()
