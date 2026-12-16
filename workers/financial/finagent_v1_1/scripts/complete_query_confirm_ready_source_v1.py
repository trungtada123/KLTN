"""Finish the existing live smoke with the actual no-query PDF API contract.

Retains the failed probe unchanged; no interpretation/answer is regenerated.
"""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import requests

ROOT=Path(__file__).resolve().parents[1]
RUN=ROOT/'runs/query_confirm_release_20261102_a'

def read(p):
    return json.loads(p.read_text(encoding='utf8'))

def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def main():
    original=read(RUN/'live_smoke.json')
    assert original['status']=='FAIL_LIVE_AI_PILOT_SMOKE' and original['error_type']=='AssertionError'
    calls=original['requests']
    def one(route,status=200):
        matches=[r for r in calls if r['route']==route and r['status']==status]
        assert len(matches)==1,(route,len(matches))
        return matches[0]['payload']
    assert all(r['status'] in (200,404,409) for r in calls)
    one('/v1/answer',404)
    answer=one('/v1/query/answer')
    one('/v1/query/answer',409)
    draft=answer['review']['draft_id']
    assert one('/v1/drafts/'+draft)['snapshot']['question']==answer['query_context']['resolved_question']
    assert len(answer['result']['top5'])==5 and answer['result']['citations']
    highlight=one('/v1/source-highlight')
    assert highlight['source_id'] in {c['source_id'] for c in answer['result']['citations']}
    page=highlight['pdf_page']
    geometry=one(f'/v1/documents/acb_dev2/pages/{page}/geometry')
    initial=[r['payload'] for r in calls if r['route']=='/v1/query/interpret']
    resolved=[r['payload'] for r in calls if r['route']=='/v1/query/resolve']
    assert len(initial)==3 and len(resolved)==2
    assert initial[0]['action']=='SEARCH'
    assert all(r['action']=='CLARIFY' and 2<=len(r['options'])<=3 for r in initial[1:])
    assert all(r['action']=='SEARCH' for r in resolved)
    assert resolved[0]['session_id']==initial[1]['session_id']
    assert resolved[1]['session_id']==initial[2]['session_id']
    assert 'vốn góp' in resolved[1]['resolved_question'].casefold()
    assert answer['query_context']['original_question']==initial[1]['original_question']
    assert answer['query_context']['resolved_question']==resolved[0]['resolved_question']
    activation=read(RUN/'activation_manifest.json')
    session=ROOT/activation['service_session']
    events=[read(p) for p in (session/'clarifications').glob('event_*.json')]
    chosen=[r for r in events if r['event']=='USER_CLARIFIED' and r['session_id']==initial[1]['session_id']]
    free=[r for r in events if r['event']=='USER_CLARIFIED' and r['session_id']==initial[2]['session_id']]
    assert len(chosen)==len(free)==1
    assert chosen[0]['selection_origin']=='SERVER_OPTION_SELECTED_BY_USER'
    assert free[0]['selection_origin']=='USER_FREE_TEXT'
    access=read(ROOT/'.runtime_cache/pilot_a_v1/demo_access.json')
    client=requests.Session();client.trust_env=False
    client.headers.update(Authorization='Bearer '+access['api_key'],Connection='close')
    base=access['url'].rstrip('/')
    route=f'/v1/documents/acb_dev2/pages/{page}/image'
    response=client.get(base+route,timeout=60)
    assert response.status_code==200 and response.headers['content-type'].startswith('image/png')
    assert response.content.startswith(b'\x89PNG\r\n\x1a\n')
    image_path=RUN/'live_source_page.png'
    with image_path.open('xb') as f:
        f.write(response.content)
    runtime=client.get(base+'/v1/runtime/status',timeout=10);runtime.raise_for_status()
    assert runtime.json()['model_state']=='READY' and not runtime.json()['generation_busy']
    value={'status':'PASS_LIVE_AI_CLARIFY_ANSWER_SOURCE_ONCE','completed_at':datetime.now(timezone.utc).isoformat(),
        'original_probe_sha256':sha(RUN/'live_smoke.json'),'original_probe_retained':True,
        'probe_correction':'Original probe sent unsupported ?scale=1; actual UI/API use a no-query fixed-scale image route. Only the source GET was corrected; no LLM stage retried.',
        'original_smoke_requests':len(calls),'additional_model_calls':0,'additional_generation_calls':0,
        'source_image_route':route,'PDF_page_HTTP_200':True,'pdf_page':page,'pdf_geometry':geometry,
        'pdf_page_image_sha256':sha(image_path),'draft_id':draft,
        'question':initial[1]['original_question'],'resolved_question':resolved[0]['resolved_question'],
        'source_highlight_resolved':True,'source_is_answer_citation':True,'raw_top5_count':5,
        'clear_question_passes_directly':True,'choice_resolution_passed':True,'free_text_resolution_passed':True,
        'legacy_unconfirmed_answer_route_status':404,'duplicate_submission_status':409,
        'answer_status':answer['result'].get('status'),'runtime':runtime.json(),
        'financial_answer_accuracy_evaluated':False,'human_accepted':False,
        'production_approved':False,'browser_render_verified':False}
    with (RUN/'live_smoke_completion.json').open('x',encoding='utf8') as f:
        json.dump(value,f,ensure_ascii=False,indent=2);f.write('\n')
    print(json.dumps({k:value[k] for k in ('status','clear_question_passes_directly','choice_resolution_passed',
        'free_text_resolution_passed','PDF_page_HTTP_200','additional_model_calls')}))

if __name__=='__main__':
    main()
