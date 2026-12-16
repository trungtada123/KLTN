"""Check the exact idle pilot and retain pre-switch evidence, no mutation."""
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
    gate=read(RUN/'gate_review.json')
    prereg=read(RUN/'preregistration.json')
    assert gate['gate']=='PASS'
    assert all(sha(ROOT/p)==h for p,h in prereg['implementation_pins'].items())
    access_path=ROOT/'.runtime_cache/pilot_a_v1/demo_access.json'
    assert sha(access_path)==prereg['credentials_before_sha256']
    access=read(access_path)
    s=requests.Session();s.trust_env=False
    s.headers['Authorization']='Bearer '+access['api_key']
    base=access['url'].rstrip('/')
    status=s.get(base+'/v1/clarification/status',timeout=10);status.raise_for_status()
    runtime=s.get(base+'/v1/runtime/status',timeout=10);runtime.raise_for_status()
    assert status.json()['version']=='pilot-a-v5-clarify'
    assert runtime.json()['model_state']=='READY' and not runtime.json()['generation_busy']
    value={'status':'PASS_IDLE_EXACT_V5_BEFORE_SWITCH','created_at':datetime.now(timezone.utc).isoformat(),
        'gate_review_sha256':sha(RUN/'gate_review.json'),'credentials_sha256':sha(access_path),
        'current_service':status.json(),'runtime':runtime.json(),'existing_reviews_path':'runs/pilot_a_service_20261102_a/reviews',
        'new_local_service':'finagent_pilot_confirm_ready','rollback_launcher':'scripts/start_candidate_a_clarify_pilot.ps1'}
    with (RUN/'pre_switch_manifest.json').open('x',encoding='utf8') as f:
        json.dump(value,f,ensure_ascii=False,indent=2);f.write('\n')
    print(json.dumps({'status':value['status'],'generation_busy':False,'credentials_unchanged':True}))

if __name__=='__main__':
    main()
