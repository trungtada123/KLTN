"""Xếp lại pool đãkhóa: không encode/retrieve/API mới; Gold chỉ saujointlock."""
import argparse
import copy
from datetime import datetime,timezone
import importlib
import json
import math
from pathlib import Path
import sys

OWN=Path(__file__).resolve().parents[1]
PROJECT=OWN.parent
sys.dont_write_bytecode=True
sys.path.insert(0,str(OWN))
sys.path.insert(0,str(OWN/'src'))
sys.path.insert(0,str(OWN/'scripts'))
from run_context_retrieval_experiment_v1 import (
    local,read,write,sha,artifact_pins,verify_artifacts,validate_questions,reject_annotations,
    RetrievalGuard,adapt_gold_schema,metric_summary,METRICS,
)

SOURCE=OWN/'runs/context_retrieval_microbatch1_20261027_b'
SOURCE_LOCK_SHA='f7ae5c79999d45e52d069ee3e1434c0a5097950a17d3cdffd8a6a35a12d81b47'
DATASETS=('sawaco_dev','acb_dev2','hpg_dev3')
ARMS=('control','witness_rerank')
POLICY={'classification':'RECORDED_POOL_REUSE_NEW_RANKING_NOT_FRESH_EMBEDDINGS',
    'source_arm':'control','dense_depth':20,'bm25_depth':20,'pool':'DENSE20_UNION_BM2520',
    'pool_maximum':40,'raw_top_k':5,'original_rrf_k':60,'new_embeddings':False,
    'new_corpus_search':False,'new_API_calls':0,'selector_calculation_Gemini_executed':False,
    'reranker_version':'source_witness_pool_reranker_v1','source_content_returned':'ORIGINAL_CANONICAL_C1',
    'no_per_qa_fallback_or_gold_filter':True,'FPT_opened':False,
    'quality_gate':'ACB_COMPLETE5_GAIN_NO_COMPLETE5_OR_RECALL5_REGRESSION_ANY_DATASET',
    'automatic_release_authorized':False}


def require(ok,message):
    if not ok:raise ValueError('POOL_RERANK: '+message)


def fuse(dense,bm25):
    fusion={}
    for kind,rows in (('dense',dense),('bm25',bm25)):
        for item in rows:
            pos=item['position']
            if pos not in fusion:
                fusion[pos]={'position':pos,'chunk_id':item['chunk_id'],'rrf_score':0.,
                    'dense_rank':None,'bm25_rank':None,'dense_score':None,'bm25_score':None}
            row=fusion[pos]
            require(row['chunk_id']==item['chunk_id'],'same position different chunk IDs')
            row['rrf_score']+=1/(60+item['rank'])
            row[kind+'_rank']=item['rank'];row[kind+'_score']=item['score']
    for row in fusion.values():row['_best_rank']=min(x for x in (row['dense_rank'],row['bm25_rank']) if x is not None)
    return sorted(fusion.values(),key=lambda r:(-r['rrf_score'],r['_best_rank'],r['position']))


def validate_saved_pool(dense,bm25,rrf,chunks):
    for rows in (dense,bm25):
        require(len(rows)==20 and [r['rank'] for r in rows]==list(range(1,21)),'exact Top20 ranks required')
        require(len({r['position'] for r in rows})==20,'duplicate Top20 positions')
        for r in rows:
            require(type(r['position']) is int and 0<=r['position']<len(chunks),'position outside canonical corpus')
            require(chunks[r['position']]['chunk_id']==r['chunk_id'] and math.isfinite(r['score']),'Top20 identity/score drift')
    expected=fuse(dense,bm25)
    require(rrf==expected,'union RRF membership/order/score drift')
    return expected


def validate_permutation(pool,ranking):
    original={r['chunk_id']:r for r in pool}
    require(len(original)==len(pool) and len(ranking)==len(pool),'pool/ranking size or duplicates')
    ids=[r.get('chunk_id') for r in ranking]
    require(len(set(ids))==len(ids) and set(ids)==set(original),'candidate must be exact pool permutation')
    require(all(r==original[r['chunk_id']] for r in ranking),'candidate changed original scores/content fields')


def checked_rerank(reranker,question,pool,metadata):
    original=copy.deepcopy(pool)
    result=reranker(question,pool=pool,metadata=metadata)
    require(pool==original,'reranker mutated original pool')
    validate_permutation(original,result['ranking'])
    return result


def project_top5(question,ranking,chunks):
    rows=[]
    for rank,r in enumerate(ranking[:5],1):
        c=chunks[r['position']]
        require(c['chunk_id']==r['chunk_id'],'canonical result identity mismatch')
        rows.append({'rank':rank,'score':r['rrf_score'],'score_type':'original_rrf_retained_with_new_order',
            'position':r['position'],'chunk_id':r['chunk_id'],'source_type':c['source_type'],
            'page':c['page'],'table_id':c.get('table_id') or c.get('block_id'),
            'row':c.get('row'),'dense_rank':r['dense_rank'],'bm25_rank':r['bm25_rank'],
            'dense_score':r['dense_score'],'bm25_score':r['bm25_score'],'content':c['content']})
    require(len(rows)==5,'Top5 size')
    return {**question,'retriever':'SOURCE_WITNESS_POOL_RERANK','search_latency_ms':None,'results':rows}


def validate_matrix(matrix,payload):
    expected={(d,a) for d in payload['datasets'] for a in ARMS}
    keys=[(r['dataset'],r['arm']) for r in matrix]
    require(len(keys)==len(set(keys))==len(expected) and set(keys)==expected,'joint dataset/arm matrix')
    for r in matrix:
        ids=[q['qa_id'] for q in payload['datasets'][r['dataset']]['questions']]
        require(r['qa_count']==50 and r['qa_ids']==ids,'joint QA order/count')


def gate(reports):
    by={(r['dataset'],r['arm']):r for r in reports}
    delta={d:{m:by[d,'witness_rerank']['overall'][m]-by[d,'control']['overall'][m]
        for m in ('CompleteCoverage@5','EvidenceRecall@5')} for d in DATASETS}
    passed=delta['acb_dev2']['CompleteCoverage@5']>0 and all(v>=-1e-12 for x in delta.values() for v in x.values())
    return {'status':'PASS_CANONICAL_POOL_RERANK_RESEARCH_GATE' if passed else 'FAIL_CANONICAL_POOL_RERANK_RESEARCH_GATE',
        'deltas':delta,'criterion':POLICY['quality_gate'],'answer_accuracy_measured':False,'semantic_support_accepted':False,'production_promoted':False}


def boundary(path):
    p=local(path)
    require(p.parent==OWN/'runs' and p.name.startswith('pool_rerank_'),'append-only output boundary')
    return p


def code_pins():
    # All local source modules: source catalog imports are pin-covered too.
    paths=list((OWN/'src').rglob('*.py'))+list((OWN/'scripts').glob('*.py'))
    return {str(p):sha(p) for p in paths}


def verify_paths(values):
    for name,expected in values.items():require(sha(local(name))==expected,'source/code drift '+name)


def now():return datetime.now(timezone.utc).isoformat()


def prepare(output):
    from finagent_v11.frozen_reference_r5 import verify_frozen_package
    from source_witness_pool_reranker_v1 import build_pool_metadata
    output=boundary(output);require(not output.exists(),'attempt exists')
    source_lock=SOURCE/'prediction_lock.json';require(sha(source_lock)==SOURCE_LOCK_SHA,'source joint lock drift')
    lock=read(source_lock);require(lock['PREDICTIONS_LOCKED'] and lock['all_datasets_all_arms_before_gold'],'source joint lock invalid')
    verify_artifacts(SOURCE,lock['artifact_pins'])
    pr=read(SOURCE/'preregistration.json');source_payload=read(SOURCE/'prepared.json')['datasets']
    frozen,frozen_pins=verify_frozen_package(PROJECT)
    inputs={str(SOURCE/rel):h for rel,h in lock['artifact_pins'].items()}
    inputs[str(source_lock)]=SOURCE_LOCK_SHA
    # No Gold bytes: target paths/hash metadata copied from accepted source prereg.
    inputs.update(pr['input_pins']);verify_paths(pr['input_pins'])
    payload={}
    for ds in DATASETS:
        data=source_payload[ds];cfg=pr['dataset_configs'][ds]
        chunks=data['original_chunks'];questions=data['questions'];validate_questions(questions)
        registry=read(local(cfg['registry_path']),True);tables=read(local(cfg['tables_path']));manifest=read(local(cfg['document_manifest_path']))
        reject_annotations((chunks,questions,registry))
        pools={};byfile={name:read(SOURCE/f'predictions/{ds}/control/{name}.jsonl',True)
            for name in ('dense_top20','bm25_top20','rrf_rankings','raw_top5')}
        qids=[q['qa_id'] for q in questions]
        require(all([r['qa_id'] for r in rows]==qids for rows in byfile.values()),'source QA/order differs')
        for i,qid in enumerate(qids):
            pool=validate_saved_pool(byfile['dense_top20'][i]['results'],byfile['bm25_top20'][i]['results'],byfile['rrf_rankings'][i]['results'],chunks)
            require([r['chunk_id'] for r in pool[:5]]==[r['chunk_id'] for r in byfile['raw_top5'][i]['results']],'source Top5 is not pool prefix')
            pools[qid]=pool
        metadata=build_pool_metadata(chunks,tables=tables,source_registry=registry,document_manifest=manifest)
        payload[ds]={'questions':questions,'chunks':chunks,'pools':pools,'metadata':metadata,
            'control':byfile['raw_top5'],'context_proofs':data['context_proofs'],'source_document_id':data['source_document_id']}
    own=code_pins()
    output.mkdir()
    write(output/'preregistration.json',{'created_at':now(),'policy':POLICY,'source_run':str(SOURCE),'source_prediction_lock_sha256':SOURCE_LOCK_SHA,
        'input_pins':inputs,'code_pins':own,'frozen_package_pins':frozen_pins,'frozen_manifest_sha256':sha(frozen/'FINAL_PIPELINE_MANIFEST.json'),
        'dataset_configs':pr['dataset_configs'],'Gold_content_reads':0,'FPT_opened':False,
        'prior_DEV_Gold_exposure':True,'reranker_implementation_agent_Gold_blind':True,
        'ceiling_oracle_not_in_prediction_inputs':True})
    write(output/'prepared.json',{'datasets':payload})
    write(output/'prepare_access_log.json',{'scope':'SOURCE_LOCK_HASH_VERIFICATION_AND_INFERENCE_SOURCES_ONLY',
        'paths':list(inputs),'Gold_content_reads':0,'new_model_calls':0,'source_outputs_reused':True})
    write(output/'prepared_lock.json',{'PREPARED_INPUTS_LOCKED':True,'qa_count':150,'created_at':now(),'artifact_pins':artifact_pins(output)})
    return {'status':'PREPARED_SAVED_POOL_LOCKED_NOT_RETRIEVAL_QUALITY_PASS','qa_count':150}


def load_prepared(output):
    output=boundary(output);lock=read(output/'prepared_lock.json');require(lock['PREPARED_INPUTS_LOCKED'],'prepared lockmissing')
    verify_artifacts(output,lock['artifact_pins']);pr=read(output/'preregistration.json')
    require(pr['policy']==POLICY and sha(SOURCE/'prediction_lock.json')==pr['source_prediction_lock_sha256'],'policy/source lock drift')
    verify_paths(pr['input_pins']);verify_paths(pr['code_pins'])
    return output,pr,read(output/'prepared.json')


def predict(output):
    from source_witness_pool_reranker_v1 import rerank_pool
    output,pr,payload=load_prepared(output)
    require(not(output/'prediction_started.json').exists(),'predict already attempted')
    write(output/'prediction_started.json',{'created_at':now(),'prepared_lock_sha256':sha(output/'prepared_lock.json'),'new_embeddings':False})
    allowed=list(pr['input_pins'])+list(pr['code_pins'])+[str(p) for p in output.iterdir() if p.is_file()]
    golds=[local(c['gold_path']) for c in pr['dataset_configs'].values()]
    guard=RetrievalGuard(PROJECT,output,allowed,golds);guard.install()
    matrix=[]
    try:
        for ds,data in payload['datasets'].items():
            candidate=[];traces=[]
            for q in data['questions']:
                pool=data['pools'][q['qa_id']]
                r=checked_rerank(rerank_pool,q['question'],pool,data['metadata'])
                ranking=r['ranking']
                candidate.append(project_top5(q,ranking,data['chunks']))
                traces.append({'qa_id':q['qa_id'],'question':q['question'],'pool_size':len(pool),
                    'ranking':ranking,'trace':r.get('trace'),'top5_ids':r.get('top5_ids')})
            for arm,rows in (('control',data['control']),('witness_rerank',candidate)):
                root=output/'predictions'/ds/arm
                write(root/'raw_top5.jsonl',rows,True)
                if arm=='witness_rerank':write(root/'full_pool_trace.jsonl',traces,True)
                write(root/'checkpoint_lock.json',{'PREDICTIONS_LOCKED':True,'qa_count':50,'artifact_pins':artifact_pins(root)})
                matrix.append({'dataset':ds,'arm':arm,'qa_count':50,'qa_ids':[q['qa_id'] for q in data['questions']],
                    'path':(root/'raw_top5.jsonl').relative_to(output).as_posix(),'sha256':sha(root/'raw_top5.jsonl')})
        validate_matrix(matrix,payload)
        require(guard.gold_content_reads==0 and guard.denied==[],'prediction isolation denied')
        verify_paths(pr['code_pins']);verify_paths(pr['input_pins'])
        write(output/'access_log.json',{'reads_and_writes':guard.events,'Gold_content_reads':guard.gold_content_reads,'denied_events':guard.denied,
            'scope':'PYTHON_AUDIT_ALLOWLIST_NOT_OS_SANDBOX','embeddings_or_API_calls':0,'FPT_opened':False})
        write(output/'prediction_lock.json',{'PREDICTIONS_LOCKED':True,'all150_before_Gold_evaluation':True,'created_at':now(),
            'qa_count':150,'arm_records':300,'predictions':matrix,'Gold_reads_before_lock':0,
            'preregistration_sha256':sha(output/'preregistration.json'),'prepared_lock_sha256':sha(output/'prepared_lock.json'),
            'artifact_pins':artifact_pins(output),'classification':POLICY['classification']})
    except BaseException as e:
        write(output/'failure.json',{'status':'BLOCKED_POOL_RERANK','error_type':type(e).__name__,'error':str(e),
            'Gold_content_reads':guard.gold_content_reads,'denied_events':guard.denied,'completed_arms':matrix})
        raise
    return {'status':'PASS_POOL_RERANK_PREDICTIONS_LOCKED_NOT_QUALITY_ACCEPTANCE','qa_count':150,'arm_records':300}


def evaluate(output):
    from finagent_v11.frozen_reference_r5 import verify_frozen_package,_frozen_imports
    output,pr,payload=load_prepared(output);lock=read(output/'prediction_lock.json')
    require(lock['PREDICTIONS_LOCKED'] and lock['all150_before_Gold_evaluation'] and lock['Gold_reads_before_lock']==0,'joint prediction lock required')
    require(lock['prepared_lock_sha256']==sha(output/'prepared_lock.json') and lock['preregistration_sha256']==sha(output/'preregistration.json'),'joint lock chain drift')
    verify_artifacts(output,lock['artifact_pins']);validate_matrix(lock['predictions'],payload)
    require(not(output/'evaluation').exists(),'evaluation exists')
    frozen,pins=verify_frozen_package(PROJECT);require(pins==pr['frozen_package_pins'],'frozen evaluator drift')
    details=[];reports=[];paired=[];reads=[]
    with _frozen_imports(frozen,pins):
        gt=importlib.import_module('finagent.evaluation.gold_targets').make_gold_targets
        ev=importlib.import_module('finagent.evaluation.raw').evaluate_question
        canonical=importlib.import_module('finagent.evaluation.benchmark').canonical_gold_ids
        for ds,data in payload['datasets'].items():
            cfg=pr['dataset_configs'][ds];path=local(cfg['gold_path'])
            require(sha(path)==cfg['gold_sha256'],'Gold target drift')
            gold=adapt_gold_schema(read(path,True));reads.append({'path':str(path),'sha256':sha(path),'after_joint_lock':True})
            require([(r['id'],r['question']) for r in gold]==[(q['qa_id'],q['question']) for q in data['questions']],'target/question drift')
            tables=read(local(cfg['tables_path']));tables=tables['tables'] if isinstance(tables,dict) else tables
            canonical(gold,read(local(cfg['registry_path']),True));targets={x['qa_id']:x for x in gt(gold,tables)}
            index={}
            for arm in ARMS:
                rows=read(output/f'predictions/{ds}/{arm}/raw_top5.jsonl',True)
                evaluated=[ev(arm,targets[r['qa_id']],r) for r in rows];index[arm]={r['qa_id']:r for r in evaluated}
                details.extend({'dataset':ds,'arm':arm,**r} for r in evaluated)
                reports.append({'dataset':ds,'arm':arm,'qa_count':50,'canonical_complete5_count':sum(r['CompleteCoverage@5']==1 for r in evaluated),
                    'overall':metric_summary(evaluated),'by_category':[{'category':c,'qa_count':len(group),'overall':metric_summary(group)}
                     for c in sorted({r['category'] for r in evaluated}) for group in [[r for r in evaluated if r['category']==c]]]})
            for q in data['questions']:
                a=index['control'][q['qa_id']];b=index['witness_rerank'][q['qa_id']]
                paired.append({'dataset':ds,**q,'category':a['category'],'control_complete5':bool(a['CompleteCoverage@5']),
                    'rerank_complete5':bool(b['CompleteCoverage@5']),'change':'GAIN' if b['CompleteCoverage@5']>a['CompleteCoverage@5'] else 'LOSS' if b['CompleteCoverage@5']<a['CompleteCoverage@5'] else 'UNCHANGED'})
    dest=output/'evaluation';dest.mkdir()
    write(dest/'per_question.jsonl',details,True);write(dest/'paired_changes.jsonl',paired,True)
    result={'status':'SAVED_POOL_RERANK_EVALUATED_NOT_NEW_ANSWER_ACCURACY','reports':reports,'gate':gate(reports),'Gold_reads':reads,
        'new_API_calls':0,'FPT_opened':False,'HPG_human_review_pending':True,'semantic_support_all150':None}
    write(dest/'summary.json',result)
    write(dest/'evaluation_lock.json',{'source_prediction_lock_sha256':sha(output/'prediction_lock.json'),'artifact_pins':artifact_pins(dest)})
    return result


def main():
    if hasattr(sys.stdout,'reconfigure'):sys.stdout.reconfigure(encoding='utf8')
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',required=True)
    g=p.add_mutually_exclusive_group(required=True)
    for mode in ('prepare','predict','evaluate'):g.add_argument('--'+mode,action='store_true')
    a=p.parse_args();result=prepare(a.output) if a.prepare else predict(a.output) if a.predict else evaluate(a.output)
    print(json.dumps(result,ensure_ascii=True))


if __name__=='__main__':main()
