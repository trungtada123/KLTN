"""Kiểm integrity độc lập sau lock, không đổi ranking hoặc annotation."""
import copy
import hashlib
import json
from pathlib import Path
import sys

OWN=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(OWN/'scripts'))
from run_pool_rerank_experiment import load_prepared,validate_permutation,validate_matrix
from run_context_retrieval_experiment_v1 import read,sha,verify_artifacts,write,local


def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode('utf8')).hexdigest()


def main():
    run=OWN/'runs/pool_rerank_witness_20261027_a'
    _,pr,payload=load_prepared(run)
    lock=read(run/'prediction_lock.json')
    assert lock['PREDICTIONS_LOCKED'] and lock['all150_before_Gold_evaluation']
    validate_matrix(lock['predictions'],payload);verify_artifacts(run,lock['artifact_pins'])
    ev=run/'evaluation';el=read(ev/'evaluation_lock.json')
    assert el['source_prediction_lock_sha256']==sha(run/'prediction_lock.json')
    verify_artifacts(ev,el['artifact_pins'])
    datasets=[]
    for ds,data in payload['datasets'].items():
        registry={r['source_unit_id']:r for r in read(local(pr['dataset_configs'][ds]['registry_path']),True)}
        witnesses=0
        def walk(value):
            nonlocal witnesses
            if isinstance(value,dict):
                if 'source_unit_id' in value and 'exact_quote' in value:
                    source=registry[value['source_unit_id']];quote=value['exact_quote']
                    assert quote and quote in source['text']
                    assert value['page']==source['page']
                    if 'quote_start' in value:
                        assert source['text'][value['quote_start']:value['quote_end']]==quote
                    witnesses+=1
                for item in value.values():walk(item)
            elif isinstance(value,list):
                for item in value:walk(item)
        metadata=data['metadata'];cat=copy.deepcopy(metadata);h=cat.pop('catalog_sha256')
        assert digest(cat)==h and metadata['question_independent'] is True
        for item in metadata['candidates'].values():
            c=copy.deepcopy(item);h=c.pop('source_proof_sha256');assert digest(c)==h
            walk(item)
        traces=read(run/f'predictions/{ds}/witness_rerank/full_pool_trace.jsonl',True)
        pred=read(run/f'predictions/{ds}/witness_rerank/raw_top5.jsonl',True)
        control=read(run/f'predictions/{ds}/control/raw_top5.jsonl',True)
        source=read(local(pr['source_run'])/f'predictions/{ds}/control/raw_top5.jsonl',True)
        assert control==source
        assert [r['qa_id'] for r in traces]==[r['qa_id'] for r in pred]==[q['qa_id'] for q in data['questions']]
        order_changed=membership_changed=0
        for q,t,p,a in zip(data['questions'],traces,pred,control):
            original=data['pools'][q['qa_id']];validate_permutation(original,t['ranking'])
            byid={r['chunk_id']:r for r in original}
            assert t['top5_ids']==[r['chunk_id'] for r in t['ranking'][:5]]==[r['chunk_id'] for r in p['results']]
            assert [r['chunk_id'] for r in t['trace']]==[r['chunk_id'] for r in t['ranking']]
            oldids=[r['chunk_id'] for r in a['results']]
            order_changed+=oldids!=t['top5_ids'];membership_changed+=set(oldids)!=set(t['top5_ids'])
            keys=[]
            for rank,r in enumerate(t['trace'],1):
                raw=byid[r['chunk_id']]
                assert r['reranked_rank']==rank and r['frozen_rrf_score']==raw['rrf_score']
                assert r['source_score_delta']==sum(r['components'].values())
                assert r['rerank_score']==raw['rrf_score']+r['source_score_delta']
                assert r['source_metadata']==metadata['candidates'][r['chunk_id']]
                keys.append((-r['rerank_score'],-raw['rrf_score'],raw['_best_rank'],raw['position']))
            assert keys==sorted(keys)
            for hit in p['results']:
                assert hit['content']==data['chunks'][hit['position']]['content']
        cfg=pr['dataset_configs'][ds];assert sha(local(cfg['gold_path']))==cfg['gold_sha256']
        datasets.append({'dataset':ds,'qa_count':len(pred),'exact_pool_permutations':len(pred),
            'catalog_exact_source_witness_spans':witnesses,'control_records_identical_to_saved_source':len(control),
            'top5_order_changed':order_changed,'top5_membership_changed':membership_changed,
            'Gold_hash_unchanged':True,'catalog_and_chunk_hashes_verified':True})
    from finagent_v11.frozen_reference_r5 import verify_frozen_package
    _,pins=verify_frozen_package(OWN.parent);assert pins==pr['frozen_package_pins']
    access=read(run/'access_log.json');assert access['Gold_content_reads']==0 and access['denied_events']==[]
    work=OWN/'runs/pool_rerank_workbench_20261027_a';wm=read(work/'manifest.json')
    assert sha(work/'index.html')==wm['html_sha256']
    browser=read(work/'browser_validation.json');assert browser['status'].startswith('PASS')
    result={'status':'PASS_POOL_RERANK_POSTLOCK_INTEGRITY_NOT_SEMANTIC_ACCEPTANCE',
        'prediction_lock_sha256':sha(run/'prediction_lock.json'),'evaluation_lock_sha256':sha(ev/'evaluation_lock.json'),
        'datasets':datasets,'frozen_package_files_verified':len(pins),'Gold_reads_in_prediction_stage':0,
        'new_embeddings_or_API_calls':0,'FPT_opened':False,'source_quote_validity_is_not_semantic_metadata_accuracy':True,
        'production_promoted':False}
    write(run/'postlock_integrity_verification.json',result)
    print(json.dumps(result,ensure_ascii=False))


if __name__=='__main__':main()
