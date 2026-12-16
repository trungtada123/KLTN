"""Ablation cột kỳ/dòng–cột trên pool đã khóa; không encode hoặc gọi API."""
import argparse
import copy
from datetime import datetime,timezone
import importlib
import json
from pathlib import Path
import sys
import time

OWN=Path(__file__).resolve().parents[1]
PROJECT=OWN.parent
sys.dont_write_bytecode=True
for folder in (OWN,OWN/'src',OWN/'scripts'):sys.path.insert(0,str(folder))
import run_pool_rerank_experiment as previous
from run_context_retrieval_experiment_v1 import (local,read,write,sha,artifact_pins,verify_artifacts,
    RetrievalGuard,adapt_gold_schema,metric_summary,validate_questions,reject_annotations)

SOURCE=OWN/'runs/pool_rerank_witness_20261027_a'
SOURCE_SHA='e0b999dca36790e7a14f18b773497663ed9e7e29b07f9a288667dc23ab3f3ed1'
DATASETS=previous.DATASETS
ARMS=('control','witness_v1','period_only','axis_only','combined')
NEW_ARMS=ARMS[2:]
POLICY={'classification':'SAVED_POOL_METADATA_REVISION_ABLATION_NOT_FRESH_RETRIEVAL',
    'arms':list(ARMS),'raw_top_k':5,'dense_top_k':20,'bm25_top_k':20,'rrf_k':60,'pool_maximum':40,
    'weights':'EXACT_V1_POLICY_UNCHANGED','new_embeddings':False,'new_API_calls':0,
    'primary_reference':'witness_v1','gate':'ACB_COMPLETE5_STRICT_GAIN_AND_COMPLETE5_RECALL5_NONDECREASE_ALL3_VS_V1',
    'selection':'PASSING_ARMS_DESC_ACB_COMPLETE5_TOTAL_COMPLETE5_ACB_RECALL5_THEN_PERIOD_AXIS_COMBINED',
    'no_per_QA_mix':True,'no_after_score_policy_changes':True,'answer_accuracy_measured':False,
    'FPT_opened':False,'automatic_service_promotion':False}


def require(ok,message):
    if not ok:raise ValueError('POOL_METADATA_REVISION: '+message)


def now():return datetime.now(timezone.utc).isoformat()


def boundary(path):
    p=local(path);require(p.parent==OWN/'runs' and p.name.startswith('pool_metadata_revision_'),'append-only boundary')
    return p


def fingerprint(value):
    import hashlib
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode('utf8')).hexdigest()


def checked_call(function,question,pool,metadata):
    original=copy.deepcopy(pool);before=fingerprint(metadata)
    result=function(question,pool=pool,metadata=metadata)
    require(pool==original,'reranker mutated original pool')
    require(fingerprint(metadata)==before,'reranker mutated source metadata')
    previous.validate_permutation(original,result['ranking'])
    require(result['top5_ids']==[r['chunk_id'] for r in result['ranking'][:5]],'Top5 prefix drift')
    return result


def validate_matrix(matrix,payload):
    wanted={(d,a) for d in DATASETS for a in ARMS}
    keys=[(r['dataset'],r['arm']) for r in matrix]
    require(len(keys)==len(wanted) and set(keys)==wanted,'joint 15-arm matrix required')
    for r in matrix:
        require(r['qa_count']==50 and r['qa_ids']==[q['qa_id'] for q in payload['datasets'][r['dataset']]['questions']],
            'QA count/order differs')


def select_candidate(reports):
    by={(r['dataset'],r['arm']):r for r in reports};gates=[]
    for arm in NEW_ARMS:
        delta={ds:{m:by[ds,arm]['overall'][m]-by[ds,'witness_v1']['overall'][m]
            for m in ('CompleteCoverage@5','EvidenceRecall@5')} for ds in DATASETS}
        passed=delta['acb_dev2']['CompleteCoverage@5']>1e-12 and all(x>=-1e-12 for d in delta.values() for x in d.values())
        gates.append({'arm':arm,'passed':passed,'deltas_vs_v1':delta})
    eligible=[r['arm'] for r in gates if r['passed']]
    preference={'period_only':0,'axis_only':1,'combined':2}
    def key(arm):return (-by['acb_dev2',arm]['canonical_complete5_count'],
        -sum(by[ds,arm]['canonical_complete5_count'] for ds in DATASETS),
        -by['acb_dev2',arm]['overall']['EvidenceRecall@5'],preference[arm])
    selected=sorted(eligible,key=key)[0] if eligible else None
    return {'status':'PASS_POOL_METADATA_RESEARCH_GATE' if selected else 'FAIL_POOL_METADATA_RESEARCH_GATE',
        'gates':gates,'selected_research_arm':selected,'rule':POLICY['selection'],
        'answer_accuracy_measured':False,'production_promoted':False,
        'active_answer_path':'UNCHANGED_CONTROL_RAW_PLUS_CONTEXT'}


def prepare(output):
    from source_witness_period_catalog_v2 import build_period_metadata
    from source_witness_axis_reranker_v2 import build_axis_metadata
    from source_witness_pool_reranker_v1 import POLICY as weights
    out=boundary(output);require(not out.exists(),'attempt exists')
    require(sha(SOURCE/'prediction_lock.json')==SOURCE_SHA,'prior source lock drift')
    _,source_pr,source_payload=previous.load_prepared(SOURCE)
    oldlock=read(SOURCE/'prediction_lock.json');verify_artifacts(SOURCE,oldlock['artifact_pins'])
    require(oldlock['all150_before_Gold_evaluation'] and oldlock['Gold_reads_before_lock']==0,'invalid source lock')
    pins={str(SOURCE/rel):h for rel,h in oldlock['artifact_pins'].items()}
    pins[str(SOURCE/'prediction_lock.json')]=SOURCE_SHA
    pins.update(source_pr['input_pins']);previous.verify_paths(pins)
    payload={}
    for ds,data in source_payload['datasets'].items():
        cfg=source_pr['dataset_configs'][ds];chunks=data['chunks'];questions=data['questions']
        validate_questions(questions)
        tables=read(local(cfg['tables_path']));registry=read(local(cfg['registry_path']),True)
        manifest=read(local(cfg['document_manifest_path']))
        reject_annotations((chunks,questions,registry))
        args={'tables':tables,'source_registry':registry,'document_manifest':manifest}
        period=build_period_metadata(chunks,**args)
        axis=build_axis_metadata(chunks,**args,base_metadata=copy.deepcopy(data['metadata']))
        combined=build_axis_metadata(chunks,**args,base_metadata=copy.deepcopy(period))
        catalogs={'witness_v1':data['metadata'],'period_only':period,'axis_only':axis,'combined':combined}
        require(all(c['policy']==weights for c in catalogs.values()),'weights drift')
        v1=read(SOURCE/f'predictions/{ds}/witness_rerank/raw_top5.jsonl',True)
        require([r['qa_id'] for r in v1]==[q['qa_id'] for q in questions],'reference order')
        payload[ds]={'questions':questions,'chunks':chunks,'pools':data['pools'],'catalogs':catalogs,
            'control':data['control'],'witness_v1':v1,'context_proofs':data['context_proofs'],
            'source_document_id':data['source_document_id']}
    out.mkdir()
    write(out/'preregistration.json',{'created_at':now(),'policy':POLICY,'weights':weights,'source_lock_sha256':SOURCE_SHA,
        'input_pins':pins,'code_pins':previous.code_pins(),'dataset_configs':source_pr['dataset_configs'],
        'frozen_package_pins':source_pr['frozen_package_pins'],'prior_DEV_Gold_exposure':True,
        'implementation_agents_Gold_blind':True,'Gold_content_reads':0,'FPT_opened':False,
        'source_and_catalog_inputs_exclude_oracle_evaluation':True})
    write(out/'prepared.json',{'datasets':payload})
    write(out/'prepare_access_log.json',{'source_paths':list(pins),'Gold_content_reads':0,'new_model_API_calls':0,
        'scope':'SOURCE_AND_INFERENCE_ARTIFACTS_ONLY','catalogs_question_independent':True})
    write(out/'prepared_lock.json',{'PREPARED_INPUTS_LOCKED':True,'qa_count':150,'artifact_pins':artifact_pins(out),'created_at':now()})
    return {'status':'PREPARED_POOL_METADATA_REVISION','qa_count':150,'arms':list(ARMS)}


def load(output):
    out=boundary(output);lock=read(out/'prepared_lock.json');require(lock['PREPARED_INPUTS_LOCKED'],'prepare lock')
    verify_artifacts(out,lock['artifact_pins']);pr=read(out/'preregistration.json')
    require(pr['policy']==POLICY and sha(SOURCE/'prediction_lock.json')==SOURCE_SHA,'policy/source drift')
    previous.verify_paths(pr['input_pins']);previous.verify_paths(pr['code_pins'])
    return out,pr,read(out/'prepared.json')


def predict(output):
    from source_witness_pool_reranker_v1 import rerank_pool,POLICY as weights
    from source_witness_axis_reranker_v2 import rerank_axis_pool
    out,pr,payload=load(output);require(not(out/'prediction_started.json').exists(),'already attempted')
    write(out/'prediction_started.json',{'created_at':now(),'classification':POLICY['classification']})
    allowed=list(pr['input_pins'])+list(pr['code_pins'])+[str(p) for p in out.iterdir() if p.is_file()]
    guard=RetrievalGuard(PROJECT,out,allowed,[local(c['gold_path']) for c in pr['dataset_configs'].values()]);guard.install()
    matrix=[];runtime=[]
    try:
        for ds,data in payload['datasets'].items():
            for arm in ARMS:
                started=time.monotonic();rows=[];traces=[]
                for i,q in enumerate(data['questions']):
                    if arm=='control':rows.append(data['control'][i]);continue
                    result=checked_call(rerank_axis_pool if arm in ('axis_only','combined') else rerank_pool,
                        q['question'],data['pools'][q['qa_id']],data['catalogs'][arm])
                    require(result['policy']==weights,'runtime weights drift')
                    projected=previous.project_top5(q,result['ranking'],data['chunks'])
                    if arm=='witness_v1':
                        require(projected==data['witness_v1'][i],'v1 reference replay drift')
                        rows.append(data['witness_v1'][i])
                    else:rows.append(projected)
                    traces.append({'qa_id':q['qa_id'],'question':q['question'],'ranking':result['ranking'],
                        'trace':result['trace'],'top5_ids':result['top5_ids'],'query_features':result.get('query_features'),
                        'catalog_sha256':data['catalogs'][arm]['catalog_sha256']})
                root=out/'predictions'/ds/arm
                write(root/'raw_top5.jsonl',rows,True)
                if traces:write(root/'full_pool_trace.jsonl',traces,True)
                write(root/'checkpoint_lock.json',{'PREDICTIONS_LOCKED':True,'qa_count':50,'artifact_pins':artifact_pins(root)})
                matrix.append({'dataset':ds,'arm':arm,'qa_count':50,'qa_ids':[q['qa_id'] for q in data['questions']],
                    'path':(root/'raw_top5.jsonl').relative_to(out).as_posix(),'sha256':sha(root/'raw_top5.jsonl')})
                runtime.append({'dataset':ds,'arm':arm,'elapsed_seconds':time.monotonic()-started,'qa_count':50})
        validate_matrix(matrix,payload)
        require(guard.gold_content_reads==0 and guard.denied==[],'inference isolation')
        previous.verify_paths(pr['code_pins']);previous.verify_paths(pr['input_pins'])
        write(out/'runtime.json',{'arms':runtime,'new_embeddings':False,'new_API_calls':0})
        write(out/'access_log.json',{'reads_and_writes':guard.events,'Gold_content_reads':guard.gold_content_reads,
            'denied_events':guard.denied,'new_API_calls':0,'FPT_opened':False,'scope':'PYTHON_AUDIT_ALLOWLIST_NOT_OS_SANDBOX'})
        write(out/'prediction_lock.json',{'PREDICTIONS_LOCKED':True,'all150_all5_arms_before_Gold':True,'created_at':now(),
            'qa_count':150,'arm_records':750,'predictions':matrix,'Gold_reads_before_lock':0,
            'preregistration_sha256':sha(out/'preregistration.json'),'prepared_lock_sha256':sha(out/'prepared_lock.json'),
            'artifact_pins':artifact_pins(out)})
    except BaseException as e:
        write(out/'failure.json',{'status':'BLOCKED_POOL_METADATA_REVISION','error_type':type(e).__name__,'error':str(e),
            'completed_arms':matrix,'Gold_content_reads':guard.gold_content_reads,'denied_events':guard.denied})
        raise
    return {'status':'PASS_750_PREDICTIONS_LOCKED_NOT_QUALITY_ACCEPTANCE','qa_count':150,'arm_records':750}


def evaluate(output):
    from finagent_v11.frozen_reference_r5 import verify_frozen_package,_frozen_imports
    out,pr,payload=load(output);lock=read(out/'prediction_lock.json')
    require(lock['PREDICTIONS_LOCKED'] and lock['all150_all5_arms_before_Gold'] and lock['Gold_reads_before_lock']==0,'joint lock beforeGold')
    require(lock['preregistration_sha256']==sha(out/'preregistration.json') and lock['prepared_lock_sha256']==sha(out/'prepared_lock.json'),'lock chain')
    verify_artifacts(out,lock['artifact_pins']);validate_matrix(lock['predictions'],payload)
    require(not(out/'evaluation').exists(),'evaluation exists')
    frozen,pins=verify_frozen_package(PROJECT);require(pins==pr['frozen_package_pins'],'frozen evaluator drift')
    reports=[];details=[];paired=[];reads=[]
    with _frozen_imports(frozen,pins):
        gt=importlib.import_module('finagent.evaluation.gold_targets').make_gold_targets
        ev=importlib.import_module('finagent.evaluation.raw').evaluate_question
        canonical=importlib.import_module('finagent.evaluation.benchmark').canonical_gold_ids
        for ds,data in payload['datasets'].items():
            cfg=pr['dataset_configs'][ds];path=local(cfg['gold_path']);require(sha(path)==cfg['gold_sha256'],'Gold drift')
            gold=adapt_gold_schema(read(path,True));reads.append({'path':str(path),'sha256':sha(path),'after_joint_lock':True})
            require([(g['id'],g['question']) for g in gold]==[(q['qa_id'],q['question']) for q in data['questions']],'question/target drift')
            tables=read(local(cfg['tables_path']));tables=tables['tables'] if isinstance(tables,dict) else tables
            canonical(gold,read(local(cfg['registry_path']),True));targets={r['qa_id']:r for r in gt(gold,tables)}
            index={}
            for arm in ARMS:
                predictions=read(out/f'predictions/{ds}/{arm}/raw_top5.jsonl',True)
                scored=[ev(arm,targets[p['qa_id']],p) for p in predictions]
                index[arm]={r['qa_id']:r for r in scored}
                details.extend({'dataset':ds,'arm':arm,**r} for r in scored)
                reports.append({'dataset':ds,'arm':arm,'qa_count':50,'canonical_complete5_count':sum(r['CompleteCoverage@5']==1 for r in scored),
                    'overall':metric_summary(scored)})
            for arm in NEW_ARMS:
                for ref in ('control','witness_v1'):
                    for q in data['questions']:
                        a=index[ref][q['qa_id']];b=index[arm][q['qa_id']]
                        paired.append({'dataset':ds,'arm':arm,'reference_arm':ref,**q,'category':a['category'],
                            'reference_complete5':bool(a['CompleteCoverage@5']),'candidate_complete5':bool(b['CompleteCoverage@5']),
                            'change':'GAIN' if b['CompleteCoverage@5']>a['CompleteCoverage@5'] else 'LOSS' if b['CompleteCoverage@5']<a['CompleteCoverage@5'] else 'UNCHANGED'})
    dest=out/'evaluation';dest.mkdir()
    write(dest/'per_question.jsonl',details,True);write(dest/'paired_changes.jsonl',paired,True)
    result={'status':'POOL_METADATA_REVISION_EVALUATED_NOT_ANSWER_ACCURACY','reports':reports,'gate':select_candidate(reports),
        'Gold_reads_after_joint_lock':reads,'HPG_human_review_pending':True,'semantic_support_all150':None,
        'new_API_calls':0,'FPT_opened':False}
    write(dest/'summary.json',result)
    write(dest/'evaluation_lock.json',{'source_prediction_lock_sha256':sha(out/'prediction_lock.json'),'artifact_pins':artifact_pins(dest)})
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',required=True)
    group=p.add_mutually_exclusive_group(required=True)
    for name in ('prepare','predict','evaluate'):group.add_argument('--'+name,action='store_true')
    a=p.parse_args();r=prepare(a.output) if a.prepare else predict(a.output) if a.predict else evaluate(a.output)
    print(json.dumps(r,ensure_ascii=True))


if __name__=='__main__':main()
