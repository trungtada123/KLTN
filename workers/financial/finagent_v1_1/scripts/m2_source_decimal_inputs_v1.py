"""M2/B same-input projection, no generation/Gold/secret/test reads.

Only the system contract and provider response schema differ from locked A.
The prepared context, catalog, Top5 text/order and question strings are exact.
"""
import argparse
from copy import deepcopy
import json
import math
from pathlib import Path
import sys

OWN = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
for folder in (OWN, OWN/'scripts', OWN/'src'):
    sys.path.insert(0, str(folder))
from prepare_m2_candidate_inputs_v1 import RegisteredReader, NoNetworkGuard
from run_context_retrieval_experiment_v1 import local, read, write, sha, artifact_pins, verify_artifacts
from citation_transport_v1 import canonical_hash
from source_id_contract_v1 import validate_prepared_input
from source_provider_schema_v1 import provider_schema

SOURCE = OWN/'runs/m2_inputs_20261031_a'
SOURCE_LOCK_SHA = '252109c6913c726bf18df4ffc71b1e8f0cc4ba2294b73c3635f3bde02f52b8a7'
ARM = 'source_decimal'
DATASETS = ('sawaco_dev','acb_dev2','hpg_dev3')
POLICY = {'classification':'M2_B_EXACT_A_INPUT_DECIMAL_CONTRACT_PROJECTION',
    'arm':ARM,'qa_count':150,'temperature':0,'max_output_tokens':2048,
    'only_request_changes':['systemInstruction','generationConfig.responseFormat.text.schema'],
    'source_prepared_payload_catalog_context_Top5_unchanged':True,
    'decimal_contract':'source_decimal_contract_v2','provider_projection':'source_provider_schema_v1',
    'new_retrieval':False,'Gold_content_reads':0,'API_calls':0,'FPT_opened':False,
    'production_promoted':False}

def require(ok,message):
    if not ok:raise ValueError('M2_SOURCE_DECIMAL_INPUTS: '+message)

def boundary(output, new=False):
    out=local(output)
    require(out.parent==OWN/'runs' and out.name.startswith('m2_source_decimal_inputs_'), 'dedicated B input boundary')
    require(not out.is_symlink(), 'symlink B input boundary')
    if new:require(not out.exists(),'preserve existing B input attempt')
    return out

def build_request(prepared):
    from source_decimal_contract_v2 import build_decimal_request
    body=build_decimal_request(prepared)
    decoder=body['generationConfig']['responseFormat']['text']
    decoder['schema']=provider_schema(decoder['schema'])
    return body

def request_without_contract(body):
    result=deepcopy(body)
    result.pop('systemInstruction',None)
    result['generationConfig']['responseFormat']['text'].pop('schema',None)
    return result

def project_case(source, encoding):
    require(set(source['request_bodies'])=={'source_id'},'source must be locked A-only request')
    validate_prepared_input(source['prepared'])
    body=build_request(source['prepared'])
    require(request_without_contract(body)==request_without_contract(source['request_bodies']['source_id']),
        'B changed evidence/user payload or noncontract generation settings')
    estimate=math.ceil(1.5*sum(len(encoding.encode(part['text'])) for group in
        [body['systemInstruction'],*body['contents']] for part in group['parts']))
    case={'question':source['question'],'prepared':deepcopy(source['prepared']),
        'hits':deepcopy(source['hits']),'request_bodies':{ARM:body},
        'request_sha256':{ARM:canonical_hash(body)},'input_token_estimates':{ARM:estimate}}
    require(case['prepared']==source['prepared'] and case['hits']==source['hits'], 'B altered source evidence')
    return case

def records(data):
    require(tuple(data['datasets'])==DATASETS,'dataset order')
    result=[]
    for ds in DATASETS:
        questions=data['datasets'][ds]['questions']
        require(len(questions)==50 and len({q['qa_id'] for q in questions})==50,'50 unique QA per document')
        for q in questions:
            require(set(q)=={'qa_id','question'},'questions-only projection')
            result.append({'record_id':f'b_source_decimal_{len(result)+1:04d}',
                'dataset':ds,'qa_id':q['qa_id'],'arm':ARM})
    return result

def validate_case(item,case):
    require(item['arm']==ARM and set(case['request_bodies'])=={ARM},'B arm only')
    body=case['request_bodies'][ARM]
    require(case['request_sha256'][ARM]==canonical_hash(body),'request body drift')
    require(body==build_request(case['prepared']),'exact registered Decimal request required')
    require(body['generationConfig']['temperature']==0 and body['generationConfig']['maxOutputTokens']==2048,'generation config drift')
    require(type(case['input_token_estimates'][ARM]) is int and 0<case['input_token_estimates'][ARM]<=180000,'input token estimate invalid')
    require(case['prepared']['qa_id']==item['qa_id'] and case['prepared']['original_top5_content_and_order_preserved'],'prepared identity/content drift')
    require(len(case['hits'])==5 and [x['rank'] for x in case['hits']]==[1,2,3,4,5],'Top5 prefix/order')

def prepare(output):
    out=boundary(output,new=True)
    reader=RegisteredReader()
    lock=reader.read(SOURCE/'prepared_lock.json',expected=SOURCE_LOCK_SHA)
    require(lock.get('PREPARED_INPUTS_LOCKED') is True and lock.get('qa_count')==lock.get('arm_records')==150,'complete A input lock')
    # Input metadata only; no A answers, annotations or review packets.
    for relative,expected in lock['artifact_pins'].items():
        target=(SOURCE/relative).resolve()
        require(target.is_relative_to(SOURCE.resolve()) and target!=SOURCE.resolve(),'A artifact path escape')
        reader.pin(target,expected)
    source_pr=reader.read(SOURCE/'preregistration.json')
    for path,expected in source_pr['input_pins'].items():
        reader.pin(path,expected,code_hash_only=True)
    original=reader.read(SOURCE/'prepared.json')
    import tiktoken
    encoding=tiktoken.get_encoding('cl100k_base')
    from source_decimal_contract_v2 import build_decimal_request
    guard=NoNetworkGuard();guard.install()
    try:
        data=deepcopy(original)
        for ds in DATASETS:
            for q in data['datasets'][ds]['questions']:
                source=original['datasets'][ds]['cases'][q['qa_id']]
                data['datasets'][ds]['cases'][q['qa_id']]=project_case(source,encoding)
        matrix=records(data)
        for item in matrix:validate_case(item,data['datasets'][item['dataset']]['cases'][item['qa_id']])
        reader.verify()
        require(not reader.denied and not guard.denied,'preparation isolation violation')
        code={str(OWN/'scripts'/name):sha(OWN/'scripts'/name) for name in
            ('m2_source_decimal_inputs_v1.py','source_decimal_contract_v2.py','source_decimal_contract_v1.py',
             'source_id_contract_v1.py','source_provider_schema_v1.py','prepare_m2_candidate_inputs_v1.py')}
        out.mkdir()
        write(out/'preregistration.json',{'policy':POLICY,'source_input_run':str(SOURCE),
            'source_prepared_lock_sha256':SOURCE_LOCK_SHA,'input_pins':reader.pins,'code_pins':code,
            'dataset_configs':source_pr['dataset_configs'],'frozen_package_pins':source_pr['frozen_package_pins'],
            'prior_DEV_target_exposure':True,'human_output_acceptance':False,'Gold_content_reads':0,'FPT_opened':False})
        write(out/'prepared.json',data)
        write(out/'records.jsonl',matrix,True)
        write(out/'prepare_access_log.json',{'events':reader.events,'denied_paths':reader.denied,
            'denied_network_or_process_events':guard.denied,'Gold_content_reads':0,'API_calls':0,
            'A_answer_or_Gold_decoded':False,'FPT_opened':False,'source_payload_unchanged':True})
        write(out/'prepared_lock.json',{'PREPARED_INPUTS_LOCKED':True,'qa_count':150,'arm_records':150,
            'prepared_arms':[ARM],'artifact_pins':artifact_pins(out),'Gold_content_reads':0,'API_calls':0})
        return {'status':'M2_B_150_INPUTS_PREPARED_NOT_GENERATED','qa_count':150,'API_calls':0,'prepared_lock_sha256':sha(out/'prepared_lock.json')}
    finally:
        guard.active=False

def verify_prepared(output):
    out=boundary(output)
    lock=read(out/'prepared_lock.json')
    require(lock.get('PREPARED_INPUTS_LOCKED') is True and lock.get('qa_count')==lock.get('arm_records')==150
        and lock.get('prepared_arms')==[ARM],'B prepared lock required')
    verify_artifacts(out,lock['artifact_pins'])
    pr=read(out/'preregistration.json')
    require(pr['policy']==POLICY and pr['source_prepared_lock_sha256']==SOURCE_LOCK_SHA
        and local(pr['source_input_run'])==SOURCE.resolve(),'B/A source anchor drift')
    require(sha(SOURCE/'prepared_lock.json')==SOURCE_LOCK_SHA,'original A input lock drift')
    for group in ('input_pins','code_pins'):
        for path,expected in pr[group].items():require(sha(local(path))==expected,'registered source/code drift')
    data=read(out/'prepared.json');source=read(SOURCE/'prepared.json')
    require(read(out/'records.jsonl',True)==records(data),'canonical B matrix drift')
    for ds in DATASETS:
        require(data['datasets'][ds]['questions']==source['datasets'][ds]['questions'],'question order/text drift')
        require({k:v for k,v in data['datasets'][ds].items() if k!='cases'}=={k:v for k,v in source['datasets'][ds].items() if k!='cases'},'document context drift')
        for q in data['datasets'][ds]['questions']:
            c=data['datasets'][ds]['cases'][q['qa_id']];old=source['datasets'][ds]['cases'][q['qa_id']]
            require(c['prepared']==old['prepared'] and c['hits']==old['hits'] and c['question']==old['question'],'prepared source context/catalog/Top5 drift')
            require(request_without_contract(c['request_bodies'][ARM])==request_without_contract(old['request_bodies']['source_id']),'noncontract request drift')
    for item in records(data):validate_case(item,data['datasets'][item['dataset']]['cases'][item['qa_id']])
    return pr,data,sha(out/'prepared_lock.json')

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--output',required=True)
    action=parser.add_mutually_exclusive_group(required=True);action.add_argument('--prepare',action='store_true');action.add_argument('--verify',action='store_true')
    args=parser.parse_args()
    result=prepare(args.output) if args.prepare else {'status':'PASS_M2_B_INPUT_EXACT_PARITY','prepared_lock_sha256':verify_prepared(args.output)[2],'API_calls':0}
    print(json.dumps(result))
