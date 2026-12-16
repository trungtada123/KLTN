"""Transport citation-only có journal bền, quota/deadline và resume không requery.

Không chọn model, không đọc source/Gold/secret file và không parse JSON của model.
Caller cung cấp secret, body đã pin và estimate đầu vào đã đăng ký.
"""
from copy import deepcopy
from datetime import timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import time


DEFAULT_POLICY={
    'model':'gemini-3.5-flash-lite','max_calls':601,'external_discovery_call_reservation':1,
    'max_wall_seconds':5400,'min_interval_seconds':6.5,'requests_per_60_seconds':10,
    'input_tokens_per_60_seconds':180000,'max_attempts':2,'request_timeout_seconds':120,
}


class BudgetStop(RuntimeError):
    """Chưa terminal: có thể resume cùng attempt nếu deadline/budget còn hợp lệ."""


class FatalProviderError(RuntimeError):
    """Auth/permission/contract/model failure cần dừng, không retry/fallback."""


class FatalModelConfound(FatalProviderError):
    pass


def canonical_hash(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,
        separators=(',',':'),allow_nan=False).encode('utf8')).hexdigest()


def _write_new(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('x',encoding='utf8',newline='\n') as f:
        json.dump(value,f,ensure_ascii=False,sort_keys=True,indent=2,allow_nan=False)
        f.write('\n');f.flush();os.fsync(f.fileno())


def _read(path):return json.loads(Path(path).read_text(encoding='utf8'))


def _sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _duration(value):
    try:
        if isinstance(value,dict):value=float(value.get('seconds',0))+float(value.get('nanos',0))/1e9
        elif isinstance(value,str) and value.endswith('s'):value=float(value[:-1])
        else:return None
        return float(value) if math.isfinite(float(value)) and float(value)>=0 else None
    except (ValueError,TypeError,OverflowError):return None


def retry_delay(headers,payload,now):
    delay=0.0
    headers={str(k).lower():v for k,v in headers.items()}
    raw=headers.get('retry-after')
    if raw is not None:
        try:
            value=float(raw)
            if math.isfinite(value):delay=max(delay,value)
        except (ValueError,TypeError):
            try:
                date=parsedate_to_datetime(str(raw))
                if date.tzinfo is None:date=date.replace(tzinfo=timezone.utc)
                delay=max(delay,date.timestamp()-now)
            except (ValueError,TypeError,OverflowError):pass
    error=payload.get('error',{}) if isinstance(payload,dict) else {}
    details=error.get('details',[]) if isinstance(error,dict) else []
    daily=[]
    for item in details if isinstance(details,list) else []:
        if not isinstance(item,dict):continue
        if str(item.get('@type','')).endswith('google.rpc.RetryInfo'):
            value=_duration(item.get('retryDelay'))
            if value is not None:delay=max(delay,value)
        if str(item.get('@type','')).endswith('google.rpc.QuotaFailure'):
            for violation in item.get('violations',[]) if isinstance(item.get('violations'),list) else []:
                quota=violation.get('quotaId') if isinstance(violation,dict) else None
                if isinstance(quota,str) and re.search(r'per[-_]?day|daily',quota,re.I):daily.append(quota)
    return max(0.0,delay),sorted(set(daily))


class PersistentGeminiTransport:
    """Single-writer serial transport; snapshots/record files are exclusive-create.

    Deadline là wall-clock từ snapshot đầu, bao gồm thời gian nghỉ giữa resume.
    calls_total là số calls bảo lưu, gồm discovery reservation; in-flight unknown
    được giữ là failure chứ không giả đã có HTTP response.
    """
    def __init__(self,api_key,output,policy=None,guard=None,*,session=None,clock=None,sleep=None):
        if not isinstance(api_key,str) or not api_key.strip():raise ValueError('GEMINI_SECRET_MISSING')
        self.key=api_key.strip();self.output=Path(output).resolve();self.guard=guard
        self.policy={**DEFAULT_POLICY,**(policy or {})}
        p=self.policy
        if not re.fullmatch(r'gemini-[A-Za-z0-9_.-]+',str(p['model'])):raise ValueError('model must be pinned')
        for key,upper in (('max_calls',601),('requests_per_60_seconds',10),('input_tokens_per_60_seconds',180000),('max_attempts',2)):
            if type(p[key]) is not int or not 1<=p[key]<=upper:raise ValueError('invalid policy '+key)
        if type(p['external_discovery_call_reservation']) is not int or not 0<=p['external_discovery_call_reservation']<p['max_calls']:
            raise ValueError('invalid discovery reservation')
        for key,upper in (('max_wall_seconds',5400),('request_timeout_seconds',120),('min_interval_seconds',60)):
            if type(p[key]) not in (int,float) or not math.isfinite(p[key]) or not 0<p[key]<=upper:
                raise ValueError('invalid policy '+key)
        self.clock=clock or time.time;self.sleep=sleep or time.sleep
        if session is None:
            import requests
            session=requests.Session()
        self.session=session
        self.session.trust_env=False
        self.output.mkdir(parents=True,exist_ok=True)
        self.states=self.output/'states';self.records=self.output/'records'
        self.states.mkdir(exist_ok=True);self.records.mkdir(exist_ok=True)
        self.policy_hash=canonical_hash(self.policy);self.sequence=0;self.previous_snapshot=None
        snapshots=sorted(self.states.glob('state_*.json'))
        prior=None;origin=None
        for i,path in enumerate(snapshots,1):
            row=_read(path)
            if path.name!=f'state_{i:06d}.json' or row['sequence']!=i or row['previous_snapshot_sha256']!=prior:
                raise ValueError('transport state chain drift')
            if row['policy_sha256']!=self.policy_hash:raise ValueError('transport policy drift across resume')
            current=row['state']
            if origin is None:origin=current['created_epoch']
            if current['created_epoch']!=origin or current['deadline_epoch']!=origin+p['max_wall_seconds']:
                raise ValueError('persisted deadline/creation drift')
            self.state=row['state'];prior=_sha(path);self.sequence=i
        self.previous_snapshot=prior
        if not snapshots:
            now=self._now()
            self.state={'created_epoch':now,'deadline_epoch':now+p['max_wall_seconds'],
                'calls_total':p['external_discovery_call_reservation'],'cooldown_until_epoch':0,
                'last_start_epoch':None,'actual_model_version':None,'rolling':[],'fatal_provider_status':None,
                'terminal_sha256':{}}
            self._snapshot()
        self._reconcile_receipts()

    def _now(self):
        result=float(self.clock())
        if not math.isfinite(result):raise ValueError('nonfinite clock')
        return result

    def _redact(self,value):
        if isinstance(value,str):return value.replace(self.key,'[REDACTED_SECRET]')
        if isinstance(value,list):return [self._redact(v) for v in value]
        if isinstance(value,dict):return {str(k).replace(self.key,'[REDACTED_SECRET]'):self._redact(v) for k,v in value.items()}
        return value

    def _snapshot(self):
        self.sequence+=1
        path=self.states/f'state_{self.sequence:06d}.json'
        _write_new(path,{'schema_version':1,'sequence':self.sequence,'previous_snapshot_sha256':self.previous_snapshot,
            'policy_sha256':self.policy_hash,'state':self.state})
        self.previous_snapshot=_sha(path)

    def _reconcile_receipts(self):
        before=deepcopy(self.state);starts=[];versions=[]
        for path in self.records.glob('*/attempt_*_started.json'):
            row=_read(path);response=path.with_name(path.name.replace('_started','_response'))
            item={'call_index':row['call_index'],'started_epoch':row['started_epoch'],
                'reserved_input_tokens':row['input_token_estimate']}
            if response.exists():
                r=_read(response);usage=r.get('usage_metadata') or {}
                actual=usage.get('promptTokenCount')
                if type(actual) is int and actual>=0:item['reserved_input_tokens']=max(item['reserved_input_tokens'],actual)
                self.state['cooldown_until_epoch']=max(self.state['cooldown_until_epoch'],r.get('cooldown_until_epoch',0))
                if r.get('http_status') in (400,401,403,404):self.state['fatal_provider_status']=r['http_status']
                if r.get('explicit_daily_quota_ids'):self.state['fatal_provider_status']='EXPLICIT_DAILY_QUOTA'
                if r.get('http_status')==200 and r.get('actual_model_version'):versions.append((row['call_index'],r['actual_model_version']))
            starts.append(item)
        starts.sort(key=lambda x:x['call_index'])
        base=self.policy['external_discovery_call_reservation']
        if [x['call_index'] for x in starts]!=list(range(base+1,base+len(starts)+1)):
            raise ValueError('transport call receipt sequence drift')
        observed=base+len(starts)
        if self.state['calls_total']>observed:raise ValueError('state has calls without durable start receipt')
        self.state['calls_total']=observed
        if starts:self.state['last_start_epoch']=max(x['started_epoch'] for x in starts)
        self.state['rolling']=[x for x in starts if x['started_epoch']>self._now()-60]
        versions.sort()
        if versions:
            first=versions[0][1]
            if any(v!=first for _,v in versions) or self.state['actual_model_version'] not in (None,first):
                raise FatalModelConfound('actual model versions differ in persisted receipts')
            self.state['actual_model_version']=first
        if self.state!=before:self._snapshot()

    def _wait_until(self,until):
        if until>=self.state['deadline_epoch']:raise BudgetStop('COOLDOWN_OR_PACING_EXCEEDS_PERSISTED_DEADLINE')
        while self._now()<until:
            self.sleep(min(30.0,until-self._now()))
            if self._now()>=self.state['deadline_epoch']:raise BudgetStop('PERSISTED_DEADLINE_EXHAUSTED')

    def _admit(self,estimate):
        p=self.policy
        if estimate>p['input_tokens_per_60_seconds']:raise BudgetStop('SINGLE_REQUEST_ESTIMATE_EXCEEDS_TPM_POLICY')
        if self.state['fatal_provider_status'] is not None:raise FatalProviderError('PERSISTED_FATAL_PROVIDER_STATUS')
        while True:
            now=self._now()
            if now>=self.state['deadline_epoch']:raise BudgetStop('PERSISTED_DEADLINE_EXHAUSTED')
            if self.state['calls_total']>=p['max_calls']:raise BudgetStop('GLOBAL_HTTP_CALL_CAP_EXHAUSTED')
            rolling=[x for x in self.state['rolling'] if x['started_epoch']>now-60]
            self.state['rolling']=rolling
            last=self.state['last_start_epoch']
            until=max(now,self.state['cooldown_until_epoch'],last+p['min_interval_seconds'] if last is not None else now)
            if len(rolling)>=p['requests_per_60_seconds']:until=max(until,min(x['started_epoch'] for x in rolling)+60)
            if sum(x['reserved_input_tokens'] for x in rolling)+estimate>p['input_tokens_per_60_seconds']:
                until=max(until,min(x['started_epoch'] for x in rolling)+60)
            if until>now:self._wait_until(until);continue
            return now

    def _record_path(self,record_id):
        if not isinstance(record_id,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,159}',record_id):
            raise ValueError('unsafe record ID')
        result=self.records/record_id
        if result.is_symlink() or result.resolve().parent!=self.records:raise ValueError('record path escape')
        return result

    def _terminal_value(self,folder,intent,*,status,receipt=None,error_type=None,error_message=None,completed_epoch=None):
        attempts=len(list(folder.glob('attempt_*_started.json')))
        receipt=receipt or {}
        payload=receipt.get('provider_response')
        candidates=payload.get('candidates',[]) if isinstance(payload,dict) else []
        candidate=candidates[0] if isinstance(candidates,list) and len(candidates)==1 and isinstance(candidates[0],dict) else {}
        content=candidate.get('content') or {};parts=content.get('parts',[]) if isinstance(content,dict) else []
        text=''.join(part.get('text','') for part in parts if isinstance(part,dict) and isinstance(part.get('text',''),str) and not part.get('thought')) if isinstance(parts,list) else ''
        result={'record_id':intent['record_id'],'request_sha256':intent['request_sha256'],
            'input_token_estimate':intent['input_token_estimate'],'terminal_status':status,
            'status':'RESPONSE_COMPLETE' if status=='RESPONSE_RECEIVED' else status,'text':text,
            'api_ok':status=='RESPONSE_RECEIVED','operational_error':status!='RESPONSE_RECEIVED',
            'raw_text':text,'provider_response':payload,'actual_model_version':receipt.get('actual_model_version'),
            'usage_metadata':receipt.get('usage_metadata'),'finish_reason':candidate.get('finishReason'),
            'http_status':receipt.get('http_status'),'attempts_total':attempts,'error_type':error_type,
            'error_message':self._redact(error_message),'completed_epoch':self._now() if completed_epoch is None else completed_epoch,
            'network_result_unknown':status=='INTERRUPTED_INFLIGHT','model_json_parsed':False,
            'transport_empty_text':status=='RESPONSE_RECEIVED' and not bool(text)}
        return self._redact(result)

    def _terminal(self,folder,intent,**kwargs):
        result=self._terminal_value(folder,intent,**kwargs)
        _write_new(folder/'terminal.json',result)
        self.state['terminal_sha256'][intent['record_id']]=_sha(folder/'terminal.json')
        self._snapshot()
        return result

    def _load_terminal(self,folder,intent):
        path=folder/'terminal.json';result=_read(path)
        if result['request_sha256']!=intent['request_sha256']:raise ValueError('terminal request drift')
        pin=self.state['terminal_sha256'].get(intent['record_id'])
        if pin is not None:
            if _sha(path)!=pin:raise ValueError('completed terminal hash drift')
            return result
        # Crash gap: terminal was durable but its state hash was not yet durable.
        # Reconstruct every field from the last raw receipt; never requery.
        starts=sorted(folder.glob('attempt_*_started.json'))
        if not starts:raise ValueError('unsealed terminal without durable request start')
        response=starts[-1].with_name(starts[-1].name.replace('_started','_response'))
        if response.exists():
            receipt=_read(response);http=receipt.get('http_status')
            if http==200:
                version=receipt.get('actual_model_version');payload=receipt.get('provider_response')
                candidates=payload.get('candidates') if isinstance(payload,dict) else None
                valid=isinstance(candidates,list) and len(candidates)==1 and isinstance(candidates[0],dict)
                if not isinstance(version,str) or not version.strip() or self.state['actual_model_version'] not in (None,version):
                    status='MODEL_CONFOUND';error='FatalModelConfound';message=None
                elif valid and candidates[0].get('finishReason')=='STOP':status='RESPONSE_RECEIVED';error=None;message=None
                else:status='PROVIDER_INCOMPLETE';error='IncompleteProviderEnvelope';message=None
            elif http in (400,401,403,404):status='FATAL_PROVIDER_ERROR';error='FatalProviderError';message='HTTP '+str(http)
            elif receipt.get('explicit_daily_quota_ids'):status='API_FAILURE';error='ExplicitDailyQuota';message=None
            else:
                transient=http==429 or isinstance(http,int) and http>=500 or receipt.get('error_type') in ('Timeout','ConnectionError')
                if transient and receipt['attempt_index']<self.policy['max_attempts']:
                    raise ValueError('unsealed premature terminal contradicts registered retries')
                status='API_FAILURE';error=receipt.get('error_type') or 'HTTPFailure';message='HTTP '+str(http)
        else:
            receipt=None;status='INTERRUPTED_INFLIGHT';error='InterruptedRuntime'
            message='Durable start exists without response; not requeried'
        expected=self._terminal_value(folder,intent,status=status,receipt=receipt,error_type=error,
            error_message=message,completed_epoch=result.get('completed_epoch'))
        if result!=expected:raise ValueError('unsealed terminal differs from durable raw response')
        self.state['terminal_sha256'][intent['record_id']]=_sha(path);self._snapshot()
        return result

    def _finish_receipt(self,folder,intent,receipt):
        status=receipt.get('http_status');error=receipt.get('error_type')
        if status==200:
            version=receipt.get('actual_model_version')
            if not isinstance(version,str) or not version.strip() or self.state['actual_model_version'] not in (None,version):
                self.state['fatal_provider_status']='MODEL_CONFOUND';self._snapshot()
                self._terminal(folder,intent,status='MODEL_CONFOUND',receipt=receipt,error_type='FatalModelConfound')
                raise FatalModelConfound('actual model missing or different from first successful response')
            if self.state['actual_model_version'] is None:self.state['actual_model_version']=version;self._snapshot()
            payload=receipt.get('provider_response');candidates=payload.get('candidates') if isinstance(payload,dict) else None
            valid=isinstance(candidates,list) and len(candidates)==1 and isinstance(candidates[0],dict)
            candidate=candidates[0] if valid else {}
            complete=valid and candidate.get('finishReason')=='STOP'
            result=self._terminal(folder,intent,status='RESPONSE_RECEIVED' if complete else 'PROVIDER_INCOMPLETE',
                receipt=receipt,error_type=None if complete else 'IncompleteProviderEnvelope')
            return result
        if status in (400,401,403,404):
            self.state['fatal_provider_status']=status;self._snapshot()
            self._terminal(folder,intent,status='FATAL_PROVIDER_ERROR',receipt=receipt,error_type='FatalProviderError',error_message='HTTP '+str(status))
            raise FatalProviderError('HTTP '+str(status)+'; stop without model/key fallback')
        if receipt.get('explicit_daily_quota_ids'):
            self.state['fatal_provider_status']='EXPLICIT_DAILY_QUOTA';self._snapshot()
            self._terminal(folder,intent,status='API_FAILURE',receipt=receipt,error_type='ExplicitDailyQuota')
            raise FatalProviderError('explicit daily quota; no key rotation')
        transient=status==429 or isinstance(status,int) and status>=500 or error in ('Timeout','ConnectionError')
        if transient and receipt['attempt_index']<self.policy['max_attempts']:return None
        return self._terminal(folder,intent,status='API_FAILURE',receipt=receipt,error_type=error or 'HTTPFailure',error_message='HTTP '+str(status))

    def load_or_run(self,body,record_id,input_token_estimate):
        if type(input_token_estimate) is not int or input_token_estimate<=0:raise ValueError('positive integer token estimate required')
        if not isinstance(body,dict) or 'contents' not in body or 'generationConfig' not in body:raise ValueError('provider body required')
        fingerprint=canonical_hash(body);folder=self._record_path(record_id)
        intent={'record_id':record_id,'request_sha256':fingerprint,'input_token_estimate':input_token_estimate,
            'policy_sha256':self.policy_hash,'requested_model':self.policy['model']}
        if (folder/'intent.json').exists():
            if _read(folder/'intent.json')!=intent:raise ValueError('immutable record request/estimate drift')
        else:_write_new(folder/'intent.json',intent)
        if (folder/'terminal.json').exists():
            return self._load_terminal(folder,intent)
        if record_id in self.state['terminal_sha256']:raise ValueError('sealed terminal file missing')
        import requests
        url='https://generativelanguage.googleapis.com/v1beta/models/'+self.policy['model']+':generateContent'
        for attempt in range(1,self.policy['max_attempts']+1):
            started_path=folder/f'attempt_{attempt:02d}_started.json'
            response_path=folder/f'attempt_{attempt:02d}_response.json'
            if response_path.exists():
                receipt=_read(response_path);result=self._finish_receipt(folder,intent,receipt)
                if result is not None:return result
                continue
            if started_path.exists():
                return self._terminal(folder,intent,status='INTERRUPTED_INFLIGHT',error_type='InterruptedRuntime',
                    error_message='Durable start exists without response; not requeried')
            started=self._admit(input_token_estimate)
            call_index=self.state['calls_total']+1
            start={**intent,'attempt_index':attempt,'call_index':call_index,'started_epoch':started}
            _write_new(started_path,start)
            self.state['calls_total']=call_index;self.state['last_start_epoch']=started
            self.state['rolling'].append({'call_index':call_index,'started_epoch':started,'reserved_input_tokens':input_token_estimate})
            self._snapshot()
            receipt={**start,'http_status':None,'provider_response':None,'actual_model_version':None,
                'usage_metadata':None,'error_type':None,'cooldown_until_epoch':0,'explicit_daily_quota_ids':[]}
            previous_http=getattr(self.guard,'active_http',False) if self.guard is not None else False
            if self.guard is not None:self.guard.active_http=True
            try:
                remaining=self.state['deadline_epoch']-self._now()
                response=self.session.post(url,headers={'x-goog-api-key':self.key,'Content-Type':'application/json'},
                    json=body,timeout=min(self.policy['request_timeout_seconds'],max(.001,remaining)),allow_redirects=False)
                if type(response.status_code) is not int or not 100<=response.status_code<=599:
                    raise requests.RequestException('InvalidProviderStatus')
                receipt['http_status']=response.status_code
                try:payload=response.json()
                except (ValueError,TypeError):payload=None;receipt['error_type']='InvalidProviderJSON';receipt['response_text']=self._redact(getattr(response,'text',''))
                receipt['provider_response']=self._redact(payload)
                if isinstance(payload,dict):
                    receipt['actual_model_version']=self._redact(payload.get('modelVersion'))
                    receipt['usage_metadata']=self._redact(payload.get('usageMetadata'))
                delay,daily=retry_delay(getattr(response,'headers',{}),payload,self._now())
                receipt['explicit_daily_quota_ids']=daily
                if response.status_code==429 or response.status_code>=500:
                    delay=max(delay,2**(attempt-1))
                    receipt['cooldown_until_epoch']=self._now()+delay
            except requests.Timeout as error:
                receipt.update(error_type='Timeout',error_message=self._redact(str(error)),cooldown_until_epoch=self._now()+2**(attempt-1))
            except requests.ConnectionError as error:
                receipt.update(error_type='ConnectionError',error_message=self._redact(str(error)),cooldown_until_epoch=self._now()+2**(attempt-1))
            except requests.RequestException as error:
                receipt.update(error_type=type(error).__name__,error_message=self._redact(str(error)))
            finally:
                if self.guard is not None:self.guard.active_http=previous_http
                receipt['completed_epoch']=self._now()
                _write_new(response_path,self._redact(receipt))
            try:self._reconcile_receipts()
            except FatalModelConfound:
                # Preserve the current confounded output before stopping the run.
                return self._finish_receipt(folder,intent,receipt)
            result=self._finish_receipt(folder,intent,receipt)
            if result is not None:return result
        raise RuntimeError('attempt state exhausted without terminal')

    def generate(self,body,record_id,input_token_estimate):
        return self.load_or_run(body,record_id,input_token_estimate)

    def snapshot(self):return deepcopy(self.state)

    def close(self):self.session.close()
