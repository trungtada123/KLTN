"""Chốt addendum kết quả; không thay source, ranking hoặc expected hash."""
import csv
from datetime import datetime,timezone
from pathlib import Path
import sys

OWN=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(OWN/'scripts'))
from run_pool_rerank_experiment import load_prepared
from run_context_retrieval_experiment_v1 import read,write,sha,artifact_pins,verify_artifacts,local


def main():
    run=OWN/'runs/pool_rerank_witness_20261027_a'
    audit=OWN/'runs/pool_ceiling_audit_20261027_a'
    work=OWN/'runs/pool_rerank_workbench_20261027_a'
    out=OWN/'runs/pool_rerank_closeout_20261027_b'
    assert not out.exists()
    _,pr,payload=load_prepared(run)
    for root,name in ((run,'prediction_lock.json'),(run/'evaluation','evaluation_lock.json'),
                      (run,'manual_loss_review_lock.json'),(audit,'audit_lock.json')):
        verify_artifacts(root,read(root/name)['artifact_pins'])
    result=read(run/'evaluation/summary.json')
    paired=read(run/'evaluation/paired_changes.jsonl',True)
    oracle={(r['dataset'],r['qa_id']):r for r in read(audit/'per_question.jsonl',True)}
    assert len(oracle)==len(paired)==150
    for ds,cfg in pr['dataset_configs'].items():assert sha(local(cfg['gold_path']))==cfg['gold_sha256']
    browser=read(work/'browser_validation.json');assert browser['status'].startswith('PASS')
    assert sha(work/'index.html')==read(work/'manifest.json')['html_sha256']
    out.mkdir()
    columns=['dataset','qa_id','question','pool_classification','minimum_pool_chunks_for_complete',
             'control_complete5','rerank_complete5','change']
    with (out/'query_pool_rerank_summary.csv').open('x',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=columns);writer.writeheader()
        for row in paired:
            o=oracle[row['dataset'],row['qa_id']]
            writer.writerow({**{k:row[k] for k in columns if k in row},
                'pool_classification':o['classification'],
                'minimum_pool_chunks_for_complete':o['exact_at_most5_set_cover']['minimum_complete_chunks']})
    write(out/'decision.json',{'status':result['gate']['status'],
        'candidate':'source_witness_pool_reranker_v1','qa_count':150,'arm_records':300,
        'control_complete5':118,'candidate_complete5':129,'gains':14,'losses':3,
        'initial_top5_canonical_omissions':32,'oracle_rescuable_within5':29,'pool_canonical_missing':3,
        'actual_rescued_initial_omissions':14,'candidate_research_retained':True,
        'active_answer_path':'UNCHANGED_CONTROL_RAW_PLUS_CONTEXT',
        'production_promoted':False,'new_answer_accuracy':None,
        'source_quote_validity_does_not_prove_metadata_semantics':True,
        'HPG_human_review_pending':True,'FPT_opened':False,
        'Gold_reads_in_prediction_stage':0,'new_API_calls':0,'new_embeddings':False,
        'reason_vi':'Canonical coverage tăng nhưng có ba regression, ACB Top1 chưa tăng; giữ candidate nghiên cứu, chưa thay đường trả lời.'})
    paths=[]
    for folder in (run,audit,work):paths.extend(p for p in folder.rglob('*') if p.is_file())
    paths.extend(OWN/'docs'/name for name in ('raw_pool_ceiling_audit_20261027.md',
        'source_witness_pool_rerank_protocol_20261027.md','source_witness_pool_reranker_v1.md',
        'source_witness_pool_rerank_results_20261027.md','pool_rerank_execution_checkpoint_20261027.md'))
    paths.extend(OWN/'scripts'/name for name in ('audit_raw_pool_ceiling.py','source_witness_pool_reranker_v1.py',
        'run_pool_rerank_experiment.py','build_pool_rerank_workbench.py','verify_pool_rerank_closeout.py',
        'closeout_pool_rerank_experiment.py'))
    paths.extend(OWN/'tests'/name for name in ('test_audit_raw_pool_ceiling.py','test_source_witness_pool_reranker_v1.py',
        'test_pool_rerank_experiment.py','test_pool_rerank_workbench.py'))
    paths.extend(OWN/'runs'/name for name in ('pool_rerank_final_tests_20261027.xml',
        'pool_rerank_final_tests_20261027.stdout.log','pool_rerank_final_tests_20261027.stderr.log'))
    assert all(p.is_file() for p in paths)
    pins={p.relative_to(OWN).as_posix():sha(p) for p in paths}
    write(out/'closeout_manifest.json',{'created_at':datetime.now(timezone.utc).isoformat(),
        'classification':'APPEND_ONLY_RESEARCH_CLOSEOUT_NOT_PRODUCTION_FREEZE',
        'external_artifact_pins_relative_to_project':pins,'local_artifact_pins':artifact_pins(out),
        'hash_design':'Manifest pin các file khác, không tự hash; không sửa immutable artifact cũ.'})
    for rel,h in pins.items():assert sha(OWN/rel)==h
    verify_artifacts(out,read(out/'closeout_manifest.json')['local_artifact_pins'])
    print({'status':'PASS_POOL_RERANK_CLOSEOUT','artifacts_verified':len(pins),
        'manifest_sha256':sha(out/'closeout_manifest.json'),'production_promoted':False})


if __name__=='__main__':main()
