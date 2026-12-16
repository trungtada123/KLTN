"""Kiểm nguồn/hashes/hoán vị và ablation isolation sau joint lock."""
import copy
from pathlib import Path
import sys

OWN=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(OWN/'scripts'))
import run_pool_metadata_revision_v2 as runner
from run_context_retrieval_experiment_v1 import read,write,sha,verify_artifacts,local
from source_witness_pool_reranker_v1 import _hash,POLICY


def without(value,keys):return {k:v for k,v in value.items() if k not in keys}


def verify(run):
    run=Path(run).resolve();_,pr,payload=runner.load(run);lock=read(run/'prediction_lock.json')
    assert lock['all150_all5_arms_before_Gold'] and lock['arm_records']==750 and lock['Gold_reads_before_lock']==0
    runner.validate_matrix(lock['predictions'],payload);verify_artifacts(run,lock['artifact_pins'])
    root=run/'evaluation';el=read(root/'evaluation_lock.json')
    assert el['source_prediction_lock_sha256']==sha(run/'prediction_lock.json');verify_artifacts(root,el['artifact_pins'])
    reports=[]
    for ds,data in payload['datasets'].items():
        cfg=pr['dataset_configs'][ds];registry={s['source_unit_id']:s for s in read(local(cfg['registry_path']),True)}
        source_checks=0;blank_structural_headers=0
        def walk(value):
            nonlocal source_checks,blank_structural_headers
            if isinstance(value,dict):
                if 'source_unit_id' in value and 'exact_quote' in value:
                    s=registry[value['source_unit_id']];q=value['exact_quote']
                    assert isinstance(q,str) and q in s['text'] and value['page']==s['page']
                    if q=='':
                        assert s['text']=='' and value.get('kind')=='CANONICAL_COLUMN_ROLE_HEADER'
                        blank_structural_headers+=1
                    if 'quote_start' in value:assert s['text'][value['quote_start']:value['quote_end']]==q
                    source_checks+=bool(q)
                for v in value.values():walk(v)
            elif isinstance(value,list):
                for v in value:walk(v)
        for arm,cat in data['catalogs'].items():
            assert cat['policy']==POLICY and _hash(without(cat,{'catalog_sha256'}))==cat['catalog_sha256']
            for cid,item in cat['candidates'].items():
                assert _hash(without(item,{'source_proof_sha256'}))==item['source_proof_sha256']
                walk(item)
                base=data['catalogs']['witness_v1']['candidates'][cid]
                if arm=='period_only':
                    skip={'period','numeric_source_ids','period_revision_proof','source_proof_sha256'}
                    assert without(item,skip)==without(base,skip)
                if arm=='axis_only':
                    assert without(item,{'row_column_axes','source_proof_sha256'})==without(base,{'source_proof_sha256'})
                if arm=='combined':
                    period=data['catalogs']['period_only']['candidates'][cid]
                    assert without(item,{'row_column_axes','source_proof_sha256'})==without(period,{'source_proof_sha256'})
        for arm in runner.ARMS:
            rows=read(run/f'predictions/{ds}/{arm}/raw_top5.jsonl',True)
            assert [(p['qa_id'],p['question']) for p in rows]==[(q['qa_id'],q['question']) for q in data['questions']]
            if arm in ('control','witness_v1'):assert rows==data[arm]
            if arm=='control':continue
            traces=read(run/f'predictions/{ds}/{arm}/full_pool_trace.jsonl',True)
            assert [t['qa_id'] for t in traces]==[p['qa_id'] for p in rows]
            for p,t in zip(rows,traces):
                assert p['qa_id']==t['qa_id'];original=data['pools'][p['qa_id']]
                runner.previous.validate_permutation(original,t['ranking'])
                assert len(t['trace'])==len(original)
                assert [r['chunk_id'] for r in t['trace']]==[r['chunk_id'] for r in t['ranking']]
                assert t['top5_ids']==[r['chunk_id'] for r in t['ranking'][:5]]==[r['chunk_id'] for r in p['results']]
                keys=[];byid={r['chunk_id']:r for r in original}
                for rank,tr in enumerate(t['trace'],1):
                    old=byid[tr['chunk_id']]
                    assert tr['reranked_rank']==rank and tr['frozen_rrf_score']==old['rrf_score']
                    assert tr['source_metadata']==data['catalogs'][arm]['candidates'][tr['chunk_id']]
                    assert tr['source_score_delta']==sum(tr['components'].values())
                    assert tr['rerank_score']==old['rrf_score']+tr['source_score_delta']
                    keys.append((-tr['rerank_score'],-old['rrf_score'],old['_best_rank'],old['position']))
                assert keys==sorted(keys)
                for hit in p['results']:
                    assert hit['content']==data['chunks'][hit['position']]['content']
        assert sha(local(cfg['gold_path']))==cfg['gold_sha256']
        reports.append({'dataset':ds,'qa_count':50,'arms':5,'replayed_control_and_v1_exact':100,
            'new_arm_pool_permutations':150,'nonempty_source_witness_span_checks':source_checks,'blank_canonical_role_headers_not_counted_as_evidence':blank_structural_headers,
            'catalog_hashes_verified':4,'period_only_axis_only_combined_field_isolation':True,'Gold_hash_unchanged':True})
    from finagent_v11.frozen_reference_r5 import verify_frozen_package
    _,pins=verify_frozen_package(OWN.parent);assert pins==pr['frozen_package_pins']
    access=read(run/'access_log.json');assert access['Gold_content_reads']==0 and access['denied_events']==[]
    result={'status':'PASS_POOL_METADATA_REVISION_INTEGRITY_NOT_SEMANTIC_ACCEPTANCE','datasets':reports,
        'prediction_lock_sha256':sha(run/'prediction_lock.json'),'frozen_files_verified':len(pins),
        'Gold_reads_in_prediction_stage':0,'new_API_calls':0,'FPT_opened':False,'production_promoted':False,
        'source_spans_are_not_a_guarantee_of_semantic_correctness':True,
        'checker_revision':'V3_EMPTY_CANONICAL_ROLE_HEADERS_ARE_STRUCTURAL_NOT_POSITIVE_EVIDENCE',
        'v2_checker_preserved_unchanged':True}
    write(run/'postlock_integrity_verification_v3.json',result)
    return result


if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser();p.add_argument('--run',required=True);a=p.parse_args();print(verify(a.run))
