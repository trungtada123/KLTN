"""Gold-free provenance gate for 187 retained + one OPS closure +112 new records.

The original run remains incomplete. No generation, retries or semantic judging.
Only explicitly invoked builders write new exclusive-create derived artifacts.
"""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
FROZEN_ROOT = ROOT.parent / 'finagent_final'
sys.dont_write_bytecode = True
for p in (ROOT, ROOT/'scripts', ROOT/'src'):
    if str(p) not in sys.path: sys.path.insert(0,str(p))
CLASSIFICATION = 'OPS_ONLY_PREREGISTERED_CONTINUATION_NOT_ORIGINAL_RUNTIME_PASS'
VIEW_CLASSIFICATION = 'DERIVED_READONLY_PARENT_TRANSPORT_VIEW'
ORPHAN_CLASSIFICATION = 'NEW_OPS_CLOSURE_FROM_PRESERVED_PARENT_TIMEOUT_NO_POST'
DATASETS = ('sawaco_dev','acb_dev2','hpg_dev3')
ARMS = ('source_id','source_decimal')
PARENT_SEAL_CLASSIFICATION = 'ORIGINAL_INCOMPLETE_PARENT_ALL_ARTIFACTS_SEAL'
EXPECTED_PARENT_SEAL_SHA256 = '35fd6ee22e0bc97e1ece7c11b03f87e2e76689153ecc9269b48f1e12c48c1c35'
EXPECTED_PARENT_PREPARED_SHA256 = '2a01593a15921887ebceb9180b19ffdfb3aba6d1e305d01dfdf9f7713cb46d0b'
EXPECTED_PARENT_A_LOCK_SHA256 = 'b74e44db0664d0f366b9da39397f40a852cc88d6c7ad12086e603af736680ffc'


def require(ok,message):
    if not ok: raise ValueError('SOURCE_CONTRACT_COMPOSITE: '+message)


def sha(path): return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def fingerprint(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,
        separators=(',',':'),allow_nan=False).encode('utf8')).hexdigest()


def same(left,right): return fingerprint(left)==fingerprint(right)


def _pairs(items):
    out={}
    for k,v in items:
        require(k not in out,'duplicate JSON key');out[k]=v
    return out


def _json(raw):
    return json.loads(raw.decode('utf-8-sig'),object_pairs_hook=_pairs,
        parse_constant=lambda v:require(False,'nonfinite JSON'))


class Reader:
    def __init__(self): self.reads=[]
    def raw(self,path,role='HASH_ONLY'):
        p=Path(path).resolve();raw=p.read_bytes()
        self.reads.append({'path':str(p),'sha256':hashlib.sha256(raw).hexdigest(),
            'role':role,'decoded':False});return raw
    def read(self,path,role='METADATA',lines=False):
        p=Path(path).resolve()
        require(not p.name.casefold().startswith('qa_gold') and not any('fpt' in x.casefold() for x in p.parts),
            'Gold/FPT decode prohibited')
        raw=self.raw(p,role);self.reads[-1]['decoded']=True
        return [_json(x.encode('utf8')) for x in raw.decode('utf-8-sig').splitlines() if x.strip()] if lines else _json(raw)


def _local(path):
    from run_context_retrieval_experiment_v1 import local
    return local(path)


def pins(folder):
    root=Path(folder).resolve()
    return {p.relative_to(root).as_posix():sha(p) for p in sorted(root.rglob('*')) if p.is_file()}


def verify_pins(reader,folder,values,*,exact=False,excluded=()):
    root=Path(folder).resolve();require(isinstance(values,dict) and bool(values),'artifact pins missing')
    for rel,digest in values.items():
        require(isinstance(rel,str) and not Path(rel).is_absolute(),'artifact path')
        p=(root/rel).resolve()
        require(p!=root and p.is_relative_to(root) and not (root/rel).is_symlink(),'artifact path escape/alias')
        require(isinstance(digest,str) and len(digest)==64 and p.is_file()
            and hashlib.sha256(reader.raw(p)).hexdigest()==digest,'artifact hash drift: '+rel)
    if exact:
        require(set(pins(root))-set(excluded)==set(values),'all-file seal membership drift')


def _path_pins(reader,values):
    require(isinstance(values,dict) and bool(values),'external code/input pins missing')
    for name,digest in values.items():
        p=_local(name);require(p.is_file() and hashlib.sha256(reader.raw(p)).hexdigest()==digest,'external pin drift: '+str(name))


def partition_ids():
    a=[f'a_source_id_{i:04d}' for i in range(1,151)]
    b=[f'b_source_decimal_{i:04d}' for i in range(1,151)]
    return a+b[:37],b[37],b[38:]


def validate_registration(pr):
    retained,orphan,pending=partition_ids()
    require(pr.get('retained_record_ids')==retained and pr.get('orphan_record_id')==orphan
        and pr.get('pending_record_ids')==pending,'fixed retained/orphan/never-started partition required')
    require(type(pr.get('parent_calls')) is int and pr['parent_calls']==242
        and pr.get('global_max_calls')==601,'global call policy drift')
    epoch=pr.get('registration_epoch')
    require(type(epoch) in (int,float) and math.isfinite(epoch) and epoch>0
        and pr.get('outer_deadline_epoch')==epoch+7200,'fresh registration plus7200 outer deadline required')


def view_partition(transport_pins):
    orphan=partition_ids()[1]
    expected={f'records/{orphan}/{n}' for n in ('intent.json','attempt_01_started.json','attempt_01_response.json')}
    expected|={'states/state_000589.json','states/state_000590.json'}
    excluded={k:v for k,v in transport_pins.items() if k.startswith('records/'+orphan+'/')
        or k in {'states/state_000589.json','states/state_000590.json'}}
    require(set(excluded)==expected,'only declared orphan files and last two states may be excluded')
    return {k:v for k,v in transport_pins.items() if k not in excluded},excluded


def validate_orphan_receipt(start,receipt,deadline):
    require(isinstance(start,dict) and isinstance(receipt,dict),'orphan metadata objects')
    require(start.get('record_id')==partition_ids()[1] and start.get('attempt_index')==1
        and start.get('call_index')==242 and type(start.get('started_epoch')) in (int,float)
        and start['started_epoch']<deadline,'original orphan start/call/deadline drift')
    require(all(receipt.get(k)==v for k,v in start.items()) and receipt.get('http_status') is None
        and receipt.get('error_type')=='Timeout' and receipt.get('provider_response') is None
        and not receipt.get('explicit_daily_quota_ids') and type(receipt.get('completed_epoch')) in (int,float)
        and math.isfinite(receipt['completed_epoch']) and receipt['completed_epoch']>=deadline
        and receipt['completed_epoch']>=start['started_epoch'],'orphan must retain original late Timeout without answer')


def validate_orphan_admission(start,cutoff,state589,state590,policy,*,prefix=None):
    epoch=start['started_epoch'];estimate=start['input_token_estimate']
    require(type(estimate) is int and 0<estimate<=policy['input_tokens_per_60_seconds'],'orphan token estimate')
    require(epoch>=cutoff['last_start_epoch']+policy['min_interval_seconds']-1e-6
        and epoch>=cutoff.get('cooldown_until_epoch',0),'orphan pacing/cooldown violated')
    rolling=cutoff.get('rolling');require(isinstance(rolling,list),'parent rolling admission metadata missing')
    for row in rolling:
        require(isinstance(row,dict) and set(row)=={'call_index','started_epoch','reserved_input_tokens'}
            and type(row['call_index']) is int and 1<=row['call_index']<=241
            and type(row['reserved_input_tokens']) is int and row['reserved_input_tokens']>=0
            and type(row['started_epoch']) in (int,float) and math.isfinite(row['started_epoch']),'parent rolling metadata malformed')
    original_window=[r for r in rolling if r['started_epoch']>epoch-60]
    window=original_window if prefix is None else [r for r in prefix if r['started_epoch']>epoch-60]
    require(len(window)+1<=policy['requests_per_60_seconds'] and
        sum(r['reserved_input_tokens'] for r in window)+estimate<=policy['input_tokens_per_60_seconds'],
        'orphan rolling RPM/token admission exceeded')
    new={'call_index':242,'started_epoch':epoch,'reserved_input_tokens':estimate}
    require(same(state589.get('rolling'),original_window+[new]) and state589.get('calls_total')==242
        and state590.get('calls_total')==242 and state589.get('actual_model_version')==cutoff.get('actual_model_version')
        and state590.get('actual_model_version')==cutoff.get('actual_model_version'),'orphan original journal transition drift')
    require(isinstance(state590.get('rolling'),list) and new in state590['rolling']
        and all(any(same(row,old) for old in original_window+[new]) for row in state590['rolling']),
        'orphan receipt rolling transition drift')


def validate_segment_bounds(pr,parent_last,summary,first_start):
    require(type(summary.get('generation_calls')) is int and summary['generation_calls']>=0
        and summary['generation_calls']+242<=601,'combined call cap exceeded')
    require(summary['created_epoch']>=pr['registration_epoch']
        and summary['deadline_epoch']<=pr['outer_deadline_epoch']
        and 0<summary['deadline_epoch']-summary['created_epoch']<=5400,'new segment deadline bound exceeded')
    require(first_start>=parent_last['last_start_epoch']+60,'cross-segment60second gap required')


def _matrix(data):
    from run_source_id_decimal_v1 import matrix_records
    require(set(data.get('datasets',{}))==set(DATASETS),'original dataset matrix')
    for ds in DATASETS:
        q=data['datasets'][ds]['questions'];require(len(q)==50 and all(set(x)=={'qa_id','question'} for x in q),'original50 question projection')
    rows=[r for arm in ARMS for r in matrix_records(data,arm)]
    require(len(rows)==300 and len({r['record_id'] for r in rows})==300,'original300 matrix')
    return rows


def _case(data,item): return data['datasets'][item['dataset']]['cases'][item['qa_id']]


def _project_case(case):
    return {'question':case['question'],'prepared':deepcopy(case['prepared']),
        **{name:{'source_decimal':deepcopy(case[name]['source_decimal'])} for name in
           ('request_bodies','request_sha256','input_token_estimates')}}


def _parent_journal(reader,parent,seal,old_policy):
    files=sorted((parent/'transport/states').glob('state_*.json'))
    require(len(files)==590,'exact original590 state chain required')
    prior=None;states=[];last_seals={}
    for index,p in enumerate(files,1):
        row=reader.read(p,'PARENT_JOURNAL_METADATA');state=row['state']
        require(p.name==f'state_{index:06d}.json' and row.get('schema_version')==1 and row.get('sequence')==index
            and row.get('previous_snapshot_sha256')==prior and row.get('policy_sha256')==fingerprint(old_policy),'parent journal chain drift')
        require(state['created_epoch']==seal['parent_created_epoch']
            and state['deadline_epoch']==seal['parent_original_deadline_epoch']
            and state['deadline_epoch']-state['created_epoch']==5400,'original5400 deadline changed')
        require(all(state['terminal_sha256'].get(k)==v for k,v in last_seals.items()),'parent terminal seal changed')
        require(type(state['calls_total']) is int and 0<=state['calls_total']<=242,'parent calls drift')
        if states:require(state['calls_total']>=states[-1]['calls_total'],'parent calls decrease')
        last_seals=state['terminal_sha256'];states.append(state);prior=sha(p)
    cutoff,last=states[587],states[-1]
    require(cutoff['calls_total']==241 and last['calls_total']==242 and states[588]['calls_total']==242
        and cutoff['terminal_sha256']==last['terminal_sha256'] and len(last['terminal_sha256'])==187
        and set(last['terminal_sha256'])==set(partition_ids()[0]),'parent cutoff/orphan call transition drift')
    require(last.get('fatal_provider_status') is None and isinstance(last.get('actual_model_version'),str)
        and bool(last['actual_model_version']),'parent fatal/model metadata')
    return cutoff,last,prior,states[588]


def verify_parent_registration(pr,*,reader=None):
    """Gold-free preparation gate. Does not decode any retained answer/checkpoint."""
    reader=reader or Reader();validate_registration(pr)
    parent=_local(pr['parent_suite']);seal_path=_local(pr['parent_seal_path'])
    require(parent.is_dir() and not (parent/'prediction_lock.json').exists(),'original parent must remain incomplete')
    require(sha(seal_path)==pr['parent_seal_sha256']==EXPECTED_PARENT_SEAL_SHA256,'authoritative parent seal SHA drift')
    seal=reader.read(seal_path,'PARENT_ALL_FILE_SEAL')
    require(seal.get('classification')==PARENT_SEAL_CLASSIFICATION and _local(seal['parent_suite'])==parent
        and seal.get('status')=='INCOMPLETE_NO_NEW_EVALUATION' and seal.get('processes_closed') is True
        and seal.get('parent_original_runtime_pass_claimed') is False,'genuine closed incomplete parent required')
    retained,orphan,pending=partition_ids()
    require(seal.get('completed_record_ids')==retained and seal.get('orphan_record_ids')==[orphan]
        and seal.get('never_posted_record_ids')==pending and seal.get('parent_calls_total')==242,'parent fixed partition drift')
    verify_pins(reader,parent,seal['artifact_pins'],exact=True)
    exit_meta=seal['supervisor_exit_receipt'];require(sha(_local(exit_meta['path']))==exit_meta['sha256'],'closed supervisor hash drift')
    exit_record=reader.read(_local(exit_meta['path']),'CLOSED_PARENT_EXIT')
    require(type(exit_record.get('returncode')) is int and exit_record['returncode']!=0
        and exit_record.get('joint_lock_exists') is False and exit_record.get('Gold_content_reads')==0
        and exit_record.get('preexisting_provider_terminals_byte_exact') is True,'parent supervisor must be failed/closed/preserved')
    stops=[reader.read(p,'PARENT_STOP_METADATA') for p in sorted((parent/'source_decimal/stops').glob('*.json'))]
    require(any(x.get('error_type')=='BudgetStop' and x.get('preserved') is True and x.get('Gold_content_reads')==0 for x in stops),'genuine parent BudgetStop required')
    for filename,key in (('prepared_lock.json','parent_prepared_lock_sha256'),('preregistration.json','parent_preregistration_sha256'),
                         ('source_id/prediction_lock.json','parent_source_id_arm_lock_sha256')):
        require(sha(parent/filename)==seal[key],'parent anchor drift')
    require(pr.get('parent_prepared_lock_sha256')==seal['parent_prepared_lock_sha256']
        ==EXPECTED_PARENT_PREPARED_SHA256 and pr.get('parent_a_lock_sha256')==seal['parent_source_id_arm_lock_sha256']
        ==EXPECTED_PARENT_A_LOCK_SHA256,'registered parent anchors drift')
    oldpr=reader.read(parent/'preregistration.json','ORIGINAL_NON_GOLD_PREREGISTRATION')
    from run_source_id_decimal_v1 import POLICY,TRANSPORT_POLICY
    require(oldpr.get('policy')==POLICY and oldpr.get('transport')==TRANSPORT_POLICY and oldpr.get('Gold_content_reads')==0,'original policy drift')
    require(isinstance(oldpr.get('code_pins'),dict) and len(oldpr['code_pins'])==149,'original149 code pins required')
    _path_pins(reader,oldpr['code_pins']);_path_pins(reader,oldpr['input_pins'])
    mandatory=('run_source_id_decimal_v1.py','citation_transport_v1.py','verify_citation_answer_run_v1.py',
        'source_id_contract_v1.py','source_decimal_contract_v1.py')
    require({_local(k) for k in oldpr['code_pins']}.issuperset({Path(__file__).resolve().with_name(n) for n in mandatory}),'exact original executing code missing')
    require(len(oldpr.get('frozen_package_pins',{}))==95,'frozen95 pins required')
    verify_pins(reader,FROZEN_ROOT,oldpr['frozen_package_pins'])
    plock=reader.read(parent/'prepared_lock.json','ORIGINAL_PREPARED_LOCK')
    require(plock.get('PREPARED_INPUTS_LOCKED') is True and plock.get('qa_count')==150 and plock.get('arm_records')==300,'original prepared matrix')
    verify_pins(reader,parent,plock['artifact_pins'])
    cutoff,last,lastsha,state589=_parent_journal(reader,parent,seal,TRANSPORT_POLICY)
    require(set(p.name for p in (parent/'transport/records').iterdir())==set(retained+[orphan]),'parent record set differs fromfixedpartition')
    t_pins={k[len('transport/'):]:v for k,v in seal['artifact_pins'].items() if k.startswith('transport/')}
    included,excluded=view_partition(t_pins)
    orphan_dir=parent/'transport/records'/orphan
    intent=reader.read(orphan_dir/'intent.json','ORPHAN_INTENT_METADATA')
    start=reader.read(orphan_dir/'attempt_01_started.json','ORPHAN_START_METADATA')
    receipt=reader.read(orphan_dir/'attempt_01_response.json','ORPHAN_TIMEOUT_NO_ANSWER_METADATA')
    validate_orphan_receipt(start,receipt,seal['parent_original_deadline_epoch'])
    validate_orphan_admission(start,cutoff,state589,last,TRANSPORT_POLICY)
    require(all(start.get(k)==v for k,v in intent.items()) and last['last_start_epoch']==start['started_epoch']
        and last['terminal_sha256']==cutoff['terminal_sha256'],'orphan intent/journal link drift')
    data=reader.read(parent/'prepared.json','ORIGINAL_FACTUAL_PREPARED_INPUT')
    matrix=_matrix(data);byid={r['record_id']:r for r in matrix};case=_case(data,byid[orphan])
    expected={'record_id':orphan,'request_sha256':case['request_sha256']['source_decimal'],
        'input_token_estimate':case['input_token_estimates']['source_decimal'],
        'policy_sha256':fingerprint(TRANSPORT_POLICY),'requested_model':TRANSPORT_POLICY['model']}
    require(intent==expected and fingerprint(case['request_bodies']['source_decimal'])==expected['request_sha256'],'orphan original request drift')
    require(all(not any(x.startswith(f'transport/records/{rid}/') for x in seal['artifact_pins']) for rid in pending),'never-started pending record had parent I/O')
    return {'parent':parent,'seal':seal,'seal_path':seal_path,'seal_sha256':pr['parent_seal_sha256'],
        'prepared':data,'matrix':matrix,'original_preregistration':oldpr,'cutoff_state':cutoff,'last_state':last,
        'last_state_sha256':lastsha,'orphan_start':start,'orphan_receipt':receipt,
        'state589':state589,
        'included_transport_pins':included,'excluded_transport_pins':excluded,'read_log':reader.reads}


def _write(path,value,*,raw=False,lines=False):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('xb') as f:
        blob=value if raw else (''.join(json.dumps(x,ensure_ascii=False,allow_nan=False)+'\n' for x in value) if lines
            else json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False)+'\n').encode('utf8')
        f.write(blob)


def create_parent_transport_view(context,output):
    """Copy exact sealed bytes into a NEW derived view; never rewrite state."""
    output=Path(output).resolve()
    require(not output.exists() and not output.is_relative_to(context['parent']),'derived view already exists/overlaps parent')
    output.mkdir(parents=True)
    parent=context['parent']
    for relative,digest in context['included_transport_pins'].items():
        source=parent/'transport'/relative;require(sha(source)==digest,'parent changed during view copy')
        _write(output/relative,source.read_bytes(),raw=True)
    return {'classification':VIEW_CLASSIFICATION,'parent_seal_sha256':context['seal_sha256'],
        'included_transport_pins':context['included_transport_pins'],
        'excluded_original_transport_pins':context['excluded_transport_pins'],
        'original_state_files_modified':False,'view_last_state':'state_000588.json','view_calls':241,'view_terminals':187}


def verify_parent_transport_view(reader,context,view,manifest):
    require(manifest.get('classification')==VIEW_CLASSIFICATION and manifest.get('parent_seal_sha256')==context['seal_sha256']
        and manifest.get('included_transport_pins')==context['included_transport_pins']
        and manifest.get('excluded_original_transport_pins')==context['excluded_transport_pins']
        and manifest.get('original_state_files_modified') is False,'derived view declaration drift')
    verify_pins(reader,view,context['included_transport_pins'],exact=True)


def orphan_closure(context,*,created_at):
    require(isinstance(created_at,str) and bool(created_at),'new OPS closure timestamp required')
    epoch=datetime.fromisoformat(created_at).timestamp()
    require(epoch>=context['orphan_receipt']['completed_epoch'],'OPS closure must not be backdated')
    rid=partition_ids()[1];item=next(x for x in context['matrix'] if x['record_id']==rid)
    case=_case(context['prepared'],item)
    derived={'record_id':rid,'request_sha256':case['request_sha256']['source_decimal'],
        'status':'API_FAILURE','terminal_status':'NEW_OPS_CLOSED_PARENT_TIMEOUT_NO_RETRY',
        'text':'','raw_text':'','provider_response':None,'actual_model_version':None,'http_status':None,
        'attempts_total':1,'error_type':'PARENT_TIMEOUT_AT_EXHAUSTED_ORIGINAL_DEADLINE',
        'classification':ORPHAN_CLASSIFICATION,'derived_at':created_at,
        'original_response_sha256':sha(context['parent']/'transport/records'/rid/'attempt_01_response.json'),
        'new_POST_performed':False,'historical_terminal_claimed':False}
    from run_source_id_decimal_v1 import terminal_application
    return terminal_application(item,case,derived)


def _parent_rows(reader,context,view):
    from run_source_id_decimal_v1 import terminal_application,TRANSPORT_POLICY
    from verify_citation_answer_run_v1 import verify_transport
    rows={};expected={};parent=context['parent']
    arm_a=reader.read(parent/'source_id/prediction_lock.json','PARENT_ARM_A_LOCK')
    require(arm_a.get('PREDICTIONS_LOCKED') is True and arm_a.get('qa_count')==150 and arm_a.get('arm')=='source_id'
        and arm_a.get('Gold_content_reads')==0 and arm_a.get('all_failures_retained') is True
        and arm_a.get('selective_rerun') is False and arm_a.get('actual_model_version')==context['last_state']['actual_model_version'],'parent arm A lock drift')
    verify_pins(reader,parent/'source_id',arm_a['artifact_pins'])
    for item in context['matrix'][:187]:
        rid=item['record_id'];case=_case(context['prepared'],item)
        row=reader.read(parent/item['arm']/'checkpoints'/(rid+'.json'),'SEALED_ORIGINAL_ACTUAL_ROW')
        terminal=reader.read(parent/'transport/records'/rid/'terminal.json','SEALED_ORIGINAL_PROVIDER_TERMINAL')
        require(same(row,terminal_application(item,case,terminal)),'original checkpoint/application parity drift')
        rows[rid]=row;expected[rid]={'body':case['request_bodies'][item['arm']],
            'request_sha256':case['request_sha256'][item['arm']],
            'input_token_estimate':case['input_token_estimates'][item['arm']],'terminal':terminal}
    require(same(reader.read(parent/'source_id/terminal_outcomes.jsonl','SEALED_A_OUTCOMES',True),list(rows.values())[:150]),'original A aggregate parity drift')
    access=reader.read(parent/'source_id/access_log.json','PARENT_FINAL_A_ACCESS')
    require(type(access.get('Gold_content_reads')) is int and access['Gold_content_reads']==0
        and access.get('denied_events')==[] and access.get('FPT_opened') is False,'parent final A source isolation failed')
    from collections import Counter
    require(Counter(r['status'] for r in rows.values())=={'ANSWER_DRAFT':159,'ABSTAIN':11,'OPERATIONAL_ERROR':17},'original187 status/error/abstention preservation drift')
    summary=verify_transport(view,expected,TRANSPORT_POLICY)
    require(summary['generation_calls']==241 and summary['terminal_count']==187
        and summary['actual_model_version']==context['last_state']['actual_model_version'],'parent view transport count/model drift')
    prefix=[]
    for p in sorted((view/'records').glob('*/attempt_*_started.json')):
        start=reader.read(p,'VERIFIED_PREFIX_START_METADATA');response=p.with_name(p.name.replace('_started','_response'))
        receipt=reader.read(response,'VERIFIED_PREFIX_RECEIPT_FOR_TOKEN_ADMISSION') if response.exists() else {}
        actual=(receipt.get('usage_metadata') or {}).get('promptTokenCount',0)
        prefix.append({'call_index':start['call_index'],'started_epoch':start['started_epoch'],
            'reserved_input_tokens':max(start['input_token_estimate'],actual)})
    validate_orphan_admission(context['orphan_start'],context['cutoff_state'],context['state589'],context['last_state'],TRANSPORT_POLICY,prefix=prefix)
    return rows,summary


def _continuation_gate(reader,suite):
    lock=reader.read(suite/'continuation_lock.json','CONTINUATION112_CHEAP_LOCK_GATE')
    require(lock.get('CONTINUATION_LOCKED') is True and lock.get('record_count')==112
        and lock.get('Gold_content_reads')==0 and lock.get('all_failures_retained') is True
        and lock.get('selective_rerun') is False,'complete112 continuation lock required')
    verify_pins(reader,suite,lock['artifact_pins'],exact=True,excluded={'continuation_lock.json'})
    require(lock.get('prepared_lock_sha256')==sha(suite/'prepared_lock.json'),'continuation prepared lock anchor drift')
    plock=reader.read(suite/'prepared_lock.json','CONTINUATION_PREPARED_LOCK')
    require(plock.get('PREPARED_INPUTS_LOCKED') is True,'continuation prepared lock required')
    verify_pins(reader,suite,plock['artifact_pins'])
    pr=reader.read(suite/'preregistration.json','CONTINUATION_PREREGISTRATION');validate_registration(pr)
    _path_pins(reader,pr['code_pins']);_path_pins(reader,pr['additional_code_pins']);_path_pins(reader,pr['input_pins'])
    _path_pins(reader,pr['ops_code_pins'])
    required_ops={'run_source_contract_continuation_v1.py','verify_source_contract_composite_v1.py',
        'review_source_contract_composite_v1.py','build_source_contract_composite_workbench_v1.py'}
    require({_local(k).name for k in pr['ops_code_pins']}==required_ops
        and all(_local(k)==Path(__file__).resolve().with_name(_local(k).name) for k in pr['ops_code_pins']),
        'all four exact preregistered OPS code pins required')
    return lock,pr


def _new_rows(reader,suite,lock,pr,context):
    from run_source_id_decimal_v1 import TRANSPORT_POLICY,terminal_application
    from verify_citation_answer_run_v1 import verify_transport
    require(pr['code_pins']==context['original_preregistration']['code_pins']
        and pr.get('frozen_package_pins')==context['original_preregistration']['frozen_package_pins'],'original algorithm/frozen pin confound')
    policy=pr['transport'];require(set(policy)==set(TRANSPORT_POLICY),'segment transport fields drift')
    require(all(policy[k]==v for k,v in TRANSPORT_POLICY.items() if k not in {'max_calls','max_wall_seconds'})
        and policy['max_calls']==359 and type(policy['max_wall_seconds']) in (int,float)
        and 0<policy['max_wall_seconds']<=5400,'segment policy drift')
    prepared=reader.read(suite/'prepared.json','NEW112_PREPARED_FACTUAL_INPUT')
    records=prepared.get('records');require(isinstance(records,list) and len(records)==112,'pending112 prepared matrix')
    items=[x for x in context['matrix'] if x['record_id'] in set(partition_ids()[2])]
    rows=reader.read(suite/'terminal_outcomes.jsonl','NEW112_TERMINAL_OUTCOMES',True)
    require(len(rows)==112,'new112 outcomes required');expected={};out={}
    for record,item,row in zip(records,items,rows):
        require(set(record)=={'record_id','dataset','qa_id','arm','case'} and all(record.get(k)==v for k,v in item.items())
            and same(record['case'],_project_case(_case(context['prepared'],item))),'new request must be exact never-started original case')
        rid=item['record_id'];case=_case(context['prepared'],item)
        require(same(row,reader.read(suite/'checkpoints'/(rid+'.json'),'NEW112_CHECKPOINT')),'new checkpoint parity drift')
        terminal=reader.read(suite/'transport/records'/rid/'terminal.json','NEW112_PROVIDER_TERMINAL')
        require(same(row,terminal_application(item,case,terminal)),'new terminal/application parity drift')
        out[rid]=row;expected[rid]={'body':case['request_bodies']['source_decimal'],
            'request_sha256':case['request_sha256']['source_decimal'],
            'input_token_estimate':case['input_token_estimates']['source_decimal'],'terminal':terminal}
    summary=verify_transport(suite/'transport',expected,policy)
    require(summary['actual_model_version'] in (None,context['last_state']['actual_model_version'])
        and same(summary['actual_model_version'],lock.get('actual_model_version')),'segment actual model confound')
    starts=[reader.read(p,'NEW_REQUEST_START_METADATA') for p in (suite/'transport/records').glob('*/attempt_*_started.json')]
    validate_segment_bounds(pr,context['last_state'],summary,min(x['started_epoch'] for x in starts))
    access=reader.read(suite/'access_log.json','CONTINUATION_NO_GOLD_ACCESS')
    require(access.get('Gold_content_reads')==0 and access.get('denied_events')==[] and access.get('FPT_opened') is False,'continuation source isolation failed')
    origin=reader.read(suite/'segment_execution_origin.json','ACTUAL_NEW_JOURNAL_ORIGIN')
    require(origin.get('journal_created_epoch')==summary['created_epoch'] and origin.get('journal_deadline_epoch')==summary['deadline_epoch']
        and origin.get('registration_epoch')==pr['registration_epoch'] and origin.get('outer_deadline_epoch')==pr['outer_deadline_epoch']
        and origin.get('first_state_sha256')==sha(suite/'transport/states/state_000001.json')
        and origin.get('transport_policy_sha256')==fingerprint(policy),'actual new journal origin drift')
    return out,summary


def _composite_lock_gate(reader,suite):
    lock=reader.read(Path(suite)/'prediction_lock.json','COMPOSITE_CHEAP_LOCK_GATE')
    require(lock.get('classification')==CLASSIFICATION and lock.get('PREDICTIONS_LOCKED') is True
        and lock.get('all300_before_new_Gold_evaluation') is True and lock.get('qa_count')==150
        and lock.get('arm_records')==300 and lock.get('Gold_content_reads')==0
        and lock.get('selective_rerun') is False and lock.get('original_runtime_pass') is False,'complete labelled composite300 gate required')
    verify_pins(reader,suite,lock['artifact_pins'],exact=True,excluded={'prediction_lock.json'})
    return lock


def verify_stop_history(reader,parent,continuation):
    records=[];known_cache=Path(__file__).resolve().parent/'__pycache__/source_id_contract_v1.cpython-310.pyc'
    paths=[('parent',p) for arm in ARMS for p in sorted((parent/arm/'stops').glob('*.json'))]
    paths += [('continuation',p) for p in sorted((continuation/'stops').glob('*.json'))]
    for segment,path in paths:
        record=reader.read(path,'ALL_PROCESS_STOP_HISTORY_METADATA')
        require(type(record.get('Gold_content_reads')) is int and record['Gold_content_reads']==0,'historical process Gold read blocks composite')
        denied=record.get('denied_events');require(isinstance(denied,list),'historical denied-event metadata missing')
        if denied:
            require(segment=='parent' and path.parent.parent.name=='source_id' and record.get('error_type')=='RuntimeError'
                and len(denied)==1 and set(denied[0])=={'path','writing'}
                and _local(denied[0]['path'])==known_cache and denied[0]['writing'] is False,
                'unexpected historical or continuation denial blocks composite')
        records.append({'segment':segment,'path':str(path),'record':record})
    return {'historical_stops':records,'historical_denied_event_count':sum(len(r['record']['denied_events']) for r in records),
        'final_process_clean_log_is_not_claim_of_zero_all_time_denial_events':True,
        'unexpected_denials_block_composite':True,'historical_failures_preserved':True}


def _assemble(reader,continuation,view,view_manifest,closure):
    cl,pr=_continuation_gate(reader,continuation);context=verify_parent_registration(pr,reader=reader)
    history=verify_stop_history(reader,context['parent'],continuation)
    verify_parent_transport_view(reader,context,view,view_manifest)
    old,old_transport=_parent_rows(reader,context,view)
    require(isinstance(closure,dict) and closure.get('classification')==ORPHAN_CLASSIFICATION,'explicit new OPS closure required')
    orphan=orphan_closure(context,created_at=closure['created_at'])
    require(same(closure.get('row'),orphan) and closure.get('parent_seal_sha256')==context['seal_sha256']
        and datetime.fromisoformat(closure['created_at']).timestamp()>=pr['registration_epoch'],'orphan derived application parity/timestamp drift')
    new,new_transport=_new_rows(reader,continuation,cl,pr,context)
    rowmap={**old,partition_ids()[1]:orphan,**new}
    ordered=[rowmap[x['record_id']] for x in context['matrix']]
    origins={}
    for item in context['matrix']:
        rid=item['record_id'];segment='parent' if rid in old else 'orphan_closure' if rid==partition_ids()[1] else 'continuation'
        source=context['parent']/item['arm']/'checkpoints'/(rid+'.json') if segment=='parent' else continuation/'checkpoints'/(rid+'.json') if segment=='continuation' else Path('orphan_closure.json')
        origins[rid]={'segment':segment,'source_path':str(source)}
    verification={'classification':CLASSIFICATION,'parent_status':'INCOMPLETE_NO_NEW_EVALUATION','original_runtime_pass':False,
        'parent_records':187,'orphan_records':1,'continuation_records':112,'parent_calls':242,
        'logical_outcome_count':300,'durable_provider_terminal_count':299,'orphan_closure_records':1,
        'global_calls':242+new_transport['generation_calls'],'global_max_calls':601,
        'parent_created_epoch':context['last_state']['created_epoch'],'parent_original_deadline_epoch':context['last_state']['deadline_epoch'],
        'parent_original_wall_seconds':5400,'registration_epoch':pr['registration_epoch'],'outer_deadline_epoch':pr['outer_deadline_epoch'],
        'continuation_created_epoch':new_transport['created_epoch'],'continuation_deadline_epoch':new_transport['deadline_epoch'],
        'combined_actual_model_version':context['last_state']['actual_model_version'],
        'continuation_observed_model_version':new_transport['actual_model_version'],
        'continuation_model_observed':new_transport['actual_model_version'] is not None,
        'continuation_terminals_without_observed_model':sum(not isinstance(r.get('transport_result',{}).get('actual_model_version'),str) for r in new.values()),
        'parent_transport_verification':old_transport,'continuation_transport_verification':new_transport,
        'Gold_content_reads':0,'semantic_answer_verified':False,'human_review_required':True,'automatic_release_authorized':False,
        'ops_code_pins':pr['ops_code_pins'],'runtime_execution_history':history,
        'answer_application_replayed_for_integrity':True}
    return context,ordered,origins,verification


def seal_composite(continuation,output):
    """Create a NEW derived view, OPS closure and original-order300 lock after112."""
    continuation=Path(continuation).resolve();output=Path(output).resolve()
    require(not output.exists() and output.parent==(ROOT/'runs').resolve()
        and output.name.startswith('source_contract_composite_'),'append-only composite output boundary')
    reader=Reader();_,pr=_continuation_gate(reader,continuation);context=verify_parent_registration(pr,reader=reader)
    output.mkdir(parents=True)
    manifest=create_parent_transport_view(context,output/'parent_transport_view')
    closure={'classification':ORPHAN_CLASSIFICATION,'created_at':datetime.now(timezone.utc).isoformat(),
        'parent_seal_sha256':context['seal_sha256']}
    closure['row']=orphan_closure(context,created_at=closure['created_at'])
    context,rows,origins,verification=_assemble(reader,continuation,output/'parent_transport_view',manifest,closure)
    config={'continuation_suite':str(continuation),'continuation_lock_sha256':sha(continuation/'continuation_lock.json')}
    for filename,value in (('composite_sources.json',config),('parent_transport_view.json',manifest),
        ('orphan_closure.json',closure),('origin_ledger.json',origins),('composite_verification.json',verification)):
        _write(output/filename,value)
    _write(output/'terminal_outcomes.jsonl',rows,lines=True)
    _write(output/'access_log.json',{'reads':reader.reads,'Gold_content_reads':0,'new_API_calls':0})
    lock={'classification':CLASSIFICATION,'PREDICTIONS_LOCKED':True,'all300_before_new_Gold_evaluation':True,
        'qa_count':150,'arm_records':300,'Gold_content_reads':0,'selective_rerun':False,'original_runtime_pass':False,
        'logical_outcome_count':300,'durable_provider_terminal_count':299,'orphan_closure_records':1,
        'actual_model_version':verification['combined_actual_model_version'],
        'parent_seal_sha256':context['seal_sha256'],'artifact_pins':pins(output)}
    _write(output/'prediction_lock.json',lock)
    return {'suite':str(output),'prediction_lock_sha256':sha(output/'prediction_lock.json'),'classification':CLASSIFICATION}


def verify_composite(suite):
    """Return original prepared input +300 exact rows only after all provenance gates."""
    suite=Path(suite).resolve();reader=Reader();lock=_composite_lock_gate(reader,suite)
    cfg=reader.read(suite/'composite_sources.json','PINNED_COMPOSITE_SOURCES');continuation=_local(cfg['continuation_suite'])
    require(sha(continuation/'continuation_lock.json')==cfg['continuation_lock_sha256'],'continuation lock SHA drift')
    manifest=reader.read(suite/'parent_transport_view.json','DERIVED_VIEW_DECLARATION')
    closure=reader.read(suite/'orphan_closure.json','NEW_OPS_CLOSURE_DECLARATION')
    context,rows,origins,verification=_assemble(reader,continuation,suite/'parent_transport_view',manifest,closure)
    require(same(reader.read(suite/'terminal_outcomes.jsonl','EXACT_ORIGINAL_ORDER300_ROWS',True),rows)
        and same(reader.read(suite/'origin_ledger.json','ORIGIN_LEDGER_SEPARATE_FROM_ANSWERS'),origins)
        and same(reader.read(suite/'composite_verification.json','COMPOSITE_RUNTIME_VERIFICATION'),verification),'composite derived artifacts drift')
    require(lock['parent_seal_sha256']==context['seal_sha256']
        and lock.get('actual_model_version')==verification['combined_actual_model_version'],'composite anchors/model drift')
    return {'prepared':context['prepared'],'rows':rows,'lock':lock,'lock_sha256':sha(suite/'prediction_lock.json'),
        'origin_ledger':origins,'origins':origins,'verification':verification,'ops_code_pins':verification['ops_code_pins'],
        'runtime_execution_history':verification['runtime_execution_history'],
        'read_log':reader.reads}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--suite',required=True)
    parser.add_argument('--seal-output');args=parser.parse_args()
    result=seal_composite(args.suite,args.seal_output) if args.seal_output else verify_composite(args.suite)
    print(json.dumps({k:v for k,v in result.items() if k not in {'prepared','rows','read_log','origin_ledger','origins'}},ensure_ascii=True))
