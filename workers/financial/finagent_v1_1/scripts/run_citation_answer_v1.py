"""Hai nhánh trả lời mới trên retrieval đã chốt; checkpoint trước Gold."""
import argparse
import copy
from datetime import datetime,timezone
import json
import math
import os
from pathlib import Path
import re
import ssl
import sys

OWN=Path(__file__).resolve().parents[1];PROJECT=OWN.parent
sys.dont_write_bytecode=True
for path in (OWN,OWN/'src',OWN/'scripts'):sys.path.insert(0,str(path))
import run_pool_metadata_revision_v2 as retrieval
from run_context_retrieval_experiment_v1 import local,read,write,sha,artifact_pins,verify_artifacts
from citation_contract_v1 import prepare_citation_input,validate_citation_response,PLAIN_RESPONSE_SCHEMA

SOURCE=OWN/'runs/pool_metadata_revision_20261027_a'
SOURCE_SHA='13f89b2a4b5e544ac398a2496da6e438b7a03c7708c89650b7aa396cb5329ee2'
CANDIDATE=OWN/'runs/pool_metadata_revision_closeout_20261027_a'
ARMS=('plain','citation_only');DATASETS=retrieval.DATASETS
TRANSPORT_POLICY={'model':'gemini-3.5-flash-lite','max_calls':601,'external_discovery_call_reservation':1,'max_wall_seconds':5400,
    'min_interval_seconds':6.5,'requests_per_60_seconds':10,'input_tokens_per_60_seconds':180000,
    'max_attempts':2,'request_timeout_seconds':120}
POLICY={'classification':'NEW_PAIRED_RAW_CONTEXT_CITATION_ONLY_NOT_HISTORICAL_PROMPT',
    'qa_count':150,'arm_records':300,'arms':list(ARMS),'retrieval_arm':'period_only',
    'model':TRANSPORT_POLICY['model'],'temperature':0,'max_output_tokens':2048,
    'same_evidence_and_source_index_both_arms':True,'new_retrieval':False,'Decimal_inference':False,
    'new_model_fallback':False,'json_repair':False,'selective_rerun':False,
    'resume':'ONLY_UNSTARTED_OR_PENDING_REGISTERED_RETRY_COMPLETED_OUTCOMES_IMMUTABLE',
    'order':'DATASET_THEN_QA_THEN_PLAIN_CITATION_INTERLEAVED',
    'input_token_estimate':'CEIL_1.5_CL100K_BODY_TEXT_NOT_PROVIDER_EXACT',
    'content_evaluation':'AI_ASSISTED_PROVISIONAL_SEPARATE_FROM_CITATION_STRUCTURAL_VALIDITY',
    'transport':TRANSPORT_POLICY,'all300_lock_before_Gold':True,'FPT_opened':False,
    'production_promoted':False}
PDF_PATHS={'sawaco_dev':PROJECT/'landingai_parser/input/SAWACO_Baocaotaichinh_Q3_2025_Congtyme.pdf',
    'acb_dev2':PROJECT/'heldout_acb_2025_h1/input/ACB_2025_Q2_6T_Soatxet_Congtyme.pdf',
    'hpg_dev3':Path('D:/HPG_2025_Q2_6T_Soatxet_Congtyme.pdf')}


def require(ok,message):
    if not ok:raise ValueError('CITATION_ANSWER: '+message)


def now():return datetime.now(timezone.utc).isoformat()


def boundary(path):
    out=local(path);require(out.parent==OWN/'runs' and out.name.startswith('citation_answer_'),'append-only boundary')
    return out


def body_for(prepared,arm):
    require(arm in ARMS,'unknown arm')
    return {'systemInstruction':{'parts':[{'text':prepared['plain_system_prompt'] if arm=='plain' else prepared['system_prompt']}]},
        'contents':[{'role':'user','parts':[{'text':prepared['user_prompt']}]}],
        'generationConfig':{'temperature':0,'maxOutputTokens':2048,
            'responseFormat':{'text':{'mimeType':'APPLICATION_JSON',
                'schema':copy.deepcopy(prepared['plain_response_schema'] if arm=='plain' else prepared['response_schema'])}}}}


def matrix_records(data):
    return [{'record_id':f'{i:04d}','dataset':ds,'qa_id':q['qa_id'],'arm':arm}
        for i,(ds,q,arm) in enumerate(((ds,q,a) for ds in DATASETS
            for q in data[ds]['questions'] for a in ARMS),1)]


def validate_matrix(rows,prepared):
    expected=matrix_records(prepared['datasets'])
    require(len(rows)==len(expected)==300,'300 terminal outputs required')
    for row,item in zip(rows,expected):
        require(all(row.get(k)==v for k,v in item.items()),'matrix QA/arm order drift')


def plain_response(text):
    def unique(pairs):
        d={}
        for k,v in pairs:
            if k in d:raise ValueError('duplicate key')
            d[k]=v
        return d
    try:
        value=json.loads(text,object_pairs_hook=unique,
            parse_constant=lambda x:(_ for _ in ()).throw(ValueError('nonfinite')))
        if not isinstance(value,dict) or set(value)!={'answer_text'} or not isinstance(value['answer_text'],str) or len(value['answer_text'])>12000:
            raise ValueError('schema')
        return {'valid':True,'parsed_response':value,'errors':[]}
    except (ValueError,TypeError,RecursionError):return {'valid':False,'parsed_response':None,'errors':[{'code':'INVALID_PLAIN_JSON_OR_SCHEMA'}]}


def prepare(output):
    import tiktoken
    out=boundary(output);require(not out.exists(),'attempt exists')
    require(sha(SOURCE/'prediction_lock.json')==SOURCE_SHA,'source retrieval drift')
    _,oldpr,old=retrieval.load(SOURCE);source_lock=read(SOURCE/'prediction_lock.json')
    verify_artifacts(SOURCE,source_lock['artifact_pins'])
    candidate_lock=read(CANDIDATE/'retrieval_candidate_lock.json')
    require(candidate_lock['selected_arm']=='period_only' and candidate_lock['prediction_lock_sha256']==SOURCE_SHA,'selected candidate mismatch')
    require(candidate_lock['config_sha256']==sha(CANDIDATE/'retrieval_candidate_config.json'),'candidate config drift')
    config=read(CANDIDATE/'retrieval_candidate_config.json')
    for name,h in config['source_code_sha256_relative_to_project'].items():require(sha(OWN/name)==h,'candidate code drift '+name)
    inputs={str(SOURCE/r):h for r,h in source_lock['artifact_pins'].items()}
    inputs[str(SOURCE/'prediction_lock.json')]=SOURCE_SHA
    inputs.update(oldpr['input_pins'])
    for name in ('retrieval_candidate_lock.json','retrieval_candidate_config.json'):inputs[str(CANDIDATE/name)]=sha(CANDIDATE/name)
    encoding=tiktoken.get_encoding('cl100k_base');data={};estimates=[]
    for ds,source in old['datasets'].items():
        cfg=oldpr['dataset_configs'][ds];registry=read(local(cfg['registry_path']),True);manifest=read(local(cfg['document_manifest_path']))
        pdf=PDF_PATHS[ds];require(pdf.is_file() and sha(pdf)==manifest['pdf']['sha256'],'canonical PDF hash/alias drift '+ds)
        inputs[str(pdf)]=manifest['pdf']['sha256']
        rows=read(SOURCE/f'predictions/{ds}/period_only/raw_top5.jsonl',True)
        require([(r['qa_id'],r['question']) for r in rows]==[(q['qa_id'],q['question']) for q in source['questions']],'source questions/order mismatch')
        cases={}
        for q,hits in zip(source['questions'],rows):
            case=prepare_citation_input(q,hits['results'],source['context_proofs'],registry,manifest)
            require(case['plain_user_prompt']==case['user_prompt'] and case['original_top5_content_and_order_preserved'],'paired input differs')
            bodies={a:body_for(case,a) for a in ARMS}
            require(bodies['plain']['contents']==bodies['citation_only']['contents'],'paired evidence bytes differ')
            token_estimate={a:math.ceil(1.5*sum(len(encoding.encode(part['text'])) for group in
                [bodies[a]['systemInstruction'],*bodies[a]['contents']] for part in group['parts'])) for a in ARMS}
            estimates.extend(token_estimate.values())
            cases[q['qa_id']]={'prepared':case,'hits':hits['results'],'request_bodies':bodies,
                'request_sha256':{a:retrieval.fingerprint(b) for a,b in bodies.items()},'input_token_estimates':token_estimate}
        data[ds]={'questions':source['questions'],'source_document_id':source['source_document_id'],'cases':cases,
            'pdf':{'document_id':source['source_document_id'],'sha256':manifest['pdf']['sha256'],'path':str(pdf),'authorized':True}}
    require(len(matrix_records(data))==300,'prepared matrix')
    own=retrieval.previous.code_pins()
    for name,h in inputs.items():require(sha(local(name))==h,'input drift '+name)
    out.mkdir()
    write(out/'preregistration.json',{'created_at':now(),'policy':POLICY,'input_pins':inputs,'code_pins':own,
        'dataset_configs':oldpr['dataset_configs'],'frozen_package_pins':oldpr['frozen_package_pins'],
        'source_prediction_lock_sha256':SOURCE_SHA,'candidate_config_sha256':sha(CANDIDATE/'retrieval_candidate_config.json'),
        'prior_DEV_Gold_exposure':True,'implementation_agents_Gold_blind':True,
        'Gold_content_reads':0,'input_token_estimate_range':[min(estimates),max(estimates)],
        'actual_tokenizer_estimate_not_provider_count':True})
    write(out/'prepared.json',{'datasets':data,'classification':POLICY['classification']})
    write(out/'prepare_access_log.json',{'source_paths':list(inputs),'Gold_content_reads':0,'generation_calls':0,
        'scope':'CANONICAL_SOURCE_AND_LOCKED_RETRIEVAL_ONLY','PDF_hashes_verified':True})
    write(out/'prepared_lock.json',{'PREPARED_INPUTS_LOCKED':True,'qa_count':150,'arm_records':300,'artifact_pins':artifact_pins(out)})
    return {'status':'PREPARED_CITATION_PAIRED_INPUTS','qa_count':150,'arm_records':300,
        'input_token_estimate_range':[min(estimates),max(estimates)],'generation_calls':0}


def load(output):
    out=boundary(output);lock=read(out/'prepared_lock.json');require(lock['PREPARED_INPUTS_LOCKED'],'prepare lock required')
    verify_artifacts(out,lock['artifact_pins']);pr=read(out/'preregistration.json')
    require(pr['policy']==POLICY,'policy drift');retrieval.previous.verify_paths(pr['input_pins']);retrieval.previous.verify_paths(pr['code_pins'])
    return out,pr,read(out/'prepared.json')


class GenerationGuard:
    def __init__(self,out,allowed,golds):
        self.out=out;self.allowed={local(p) for p in allowed};self.golds={local(p) for p in golds}
        self.active_http=False;self.active=True;self.events=[];self.denied=[];self.gold_reads=0
    def check(self,path,writing=False):
        if isinstance(path,int):return
        p=Path(os.fsdecode(path)).resolve();parts=[x.casefold() for x in p.parts]
        isgold=p in self.golds or p.name.startswith('qa_gold')
        forbidden=isgold or p.name=='.env' or any('fpt' in x for x in parts) or 'evaluation' in parts
        library=p.is_relative_to(Path(sys.base_prefix)) or p.is_relative_to(Path(sys.prefix))
        permitted=not forbidden and (p.is_relative_to(self.out) if writing else p in self.allowed or p.is_relative_to(self.out) or library)
        if not permitted:
            self.gold_reads+=int(isgold and not writing);self.denied.append({'path':str(p),'writing':writing})
            raise RuntimeError('GENERATION_READ_WRITE_BOUNDARY_DENIED')
        self.events.append({'path':str(p),'writing':writing})
    def install(self):
        def audit(event,args):
            if not self.active:return
            if event=='open' and args and not isinstance(args[0],int):
                mode=str(args[1] or '');flags=args[2] if len(args)>2 else 0
                self.check(args[0],any(x in mode for x in 'wax+') or bool(flags&(os.O_WRONLY|os.O_RDWR|os.O_CREAT)))
            elif event=='os.mkdir':self.check(args[0],True)
            elif event in {'subprocess.Popen','os.system','os.remove','os.rename','os.rmdir','os.link','os.symlink'}:
                self.denied.append({'event':event});raise RuntimeError('GENERATION_PROCESS_MUTATION_DENIED')
            elif event in {'socket.connect','socket.getaddrinfo','socket.sendto','socket.sendmsg'} and not self.active_http:
                self.denied.append({'event':event});raise RuntimeError('GENERATION_NETWORK_BOUNDARY_DENIED')
        sys.addaudithook(audit)


def terminal_application(item,case,transport_result):
    text=transport_result.get('text','');status=transport_result.get('status')
    row={**item,'question':case['prepared']['evidence_payload']['question'],
        'request_sha256':case['request_sha256'][item['arm']],'context_sha256':case['prepared']['context_sha256'],
        'transport_status':status,'transport_result':transport_result,'answer_text':'',
        'citation_validation':None,'content_semantic_verdict':None,'human_review_required':True}
    if status not in {'RESPONSE_COMPLETE','SUCCESS','OK'}:
        row.update(status='OPERATIONAL_ERROR',error_type=transport_result.get('error_type',status));return row
    if item['arm']=='citation_only':
        validation=validate_citation_response(text,case['prepared']);row['citation_validation']=validation
        parsed=validation['parsed_response']
        if isinstance(parsed,dict) and isinstance(parsed.get('answer_text'),str):row['answer_text']=parsed['answer_text']
        row['status']='ABSTAIN' if validation['status']=='VALID_ABSTENTION' else 'ANSWER_DRAFT' if validation['valid'] else 'CITATION_INVALID_DRAFT'
        row['citations']=parsed.get('citations',[]) if isinstance(parsed,dict) else []
    else:
        validation=plain_response(text);row['plain_validation']=validation
        if validation['valid']:
            row['answer_text']=validation['parsed_response']['answer_text'];row['status']='ANSWER_DRAFT' if row['answer_text'].strip() else 'EMPTY_RESPONSE'
        else:row['status']='PARSE_FAILURE'
    return row


def live(output):
    from citation_transport_v1 import PersistentGeminiTransport
    from dotenv import dotenv_values
    out,pr,prepared=load(output)
    require(not(out/'prediction_lock.json').exists(),'joint outcomes already locked')
    secret=os.environ.get('GEMINI_API_KEY') or dotenv_values(PROJECT/'finagent_final/.env').get('GEMINI_API_KEY')
    require(isinstance(secret,str) and bool(secret.strip()),'API secret missing')
    ssl.create_default_context()
    allowed=list(pr['input_pins'])+list(pr['code_pins'])+[str(p) for p in out.rglob('*') if p.is_file()]
    guard=GenerationGuard(out,allowed,[c['gold_path'] for c in pr['dataset_configs'].values()]);guard.install()
    rows=[];fatal=None
    try:
        transport=PersistentGeminiTransport(secret,out/'transport',TRANSPORT_POLICY,guard=guard)
        for item in matrix_records(prepared['datasets']):
            case=prepared['datasets'][item['dataset']]['cases'][item['qa_id']]
            checkpoint=out/'checkpoints'/(item['record_id']+'.json')
            if checkpoint.exists():
                row=read(checkpoint)
                require(all(row.get(k)==v for k,v in item.items()) and row['request_sha256']==case['request_sha256'][item['arm']],
                    'completed checkpoint identity drift')
                saved=transport.load_or_run(case['request_bodies'][item['arm']],item['record_id'],case['input_token_estimates'][item['arm']])
                require(row==terminal_application(item,case,saved),'completed checkpoint differs from immutable provider terminal')
            else:
                result=transport.load_or_run(case['request_bodies'][item['arm']],item['record_id'],case['input_token_estimates'][item['arm']])
                row=terminal_application(item,case,result);write(checkpoint,row)
            rows.append(row)
        validate_matrix(rows,prepared)
        require(guard.gold_reads==0 and guard.denied==[],'isolation denied events')
        retrieval.previous.verify_paths(pr['input_pins']);retrieval.previous.verify_paths(pr['code_pins'])
        write(out/'terminal_outcomes.jsonl',rows,True)
        write(out/'access_log.json',{'Gold_content_reads':guard.gold_reads,'denied_events':guard.denied,'events':guard.events,
            'FPT_opened':False,'scope':'PYTHON_GENERATION_ALLOWLIST_NOT_OS_SANDBOX'})
        write(out/'prediction_lock.json',{'PREDICTIONS_LOCKED':True,'all300_before_Gold':True,'qa_count':150,'arm_records':300,
            'created_at':now(),'Gold_reads_before_lock':0,'preregistration_sha256':sha(out/'preregistration.json'),
            'prepared_lock_sha256':sha(out/'prepared_lock.json'),'artifact_pins':artifact_pins(out),
            'all_terminal_errors_retained':True,'selective_rerun':False,'new_retrieval':False})
        return {'status':'PASS_300_OUTCOMES_LOCKED_NOT_ANSWER_QUALITY_ACCEPTANCE','qa_count':150,'arm_records':300}
    except BaseException as exc:
        fatal=type(exc).__name__
        fail=out/'stops'/('stop_'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')+'.json')
        write(fail,{'status':'INCOMPLETE_CITATION_MATRIX_NOT_QUALITY_PASS','error_type':fatal,
            'completed_application_records':len(rows),'Gold_content_reads':guard.gold_reads,'denied_events':guard.denied,
            'completed_outcomes_preserved':True,'resume_requires_same_hashes_and_policy':True})
        raise
    finally:guard.active=False


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',required=True)
    group=p.add_mutually_exclusive_group(required=True);group.add_argument('--prepare',action='store_true');group.add_argument('--live',action='store_true')
    a=p.parse_args();print(json.dumps(prepare(a.output) if a.prepare else live(a.output),ensure_ascii=True))


if __name__=='__main__':main()
