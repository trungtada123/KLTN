"""Pin research candidate theo selection đã khóa; không promote service."""
from datetime import datetime,timezone
from pathlib import Path
import csv
import sys

OWN=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(OWN/'scripts'))
import run_pool_metadata_revision_v2 as runner
from run_context_retrieval_experiment_v1 import read,write,sha,verify_artifacts,artifact_pins,local


def closeout():
    run=OWN/'runs/pool_metadata_revision_20261027_a';work=OWN/'runs/pool_metadata_workbench_20261027_a'
    out=OWN/'runs/pool_metadata_revision_closeout_20261027_a'
    assert not out.exists()
    _,pr,payload=runner.load(run);lock=read(run/'prediction_lock.json')
    runner.validate_matrix(lock['predictions'],payload)
    assert lock['all150_all5_arms_before_Gold'] and lock['arm_records']==750 and lock['Gold_reads_before_lock']==0
    for folder,name in ((run,'prediction_lock.json'),(run/'evaluation','evaluation_lock.json'),
                        (run,'period_source_review_lock.json'),(run,'manual_axis_interaction_review_lock.json')):
        verify_artifacts(folder,read(folder/name)['artifact_pins'])
    result=read(run/'evaluation/summary.json');decision=result['gate']
    assert runner.select_candidate(result['reports'])==decision
    selected=decision['selected_research_arm']
    integrity=read(run/'postlock_integrity_verification_v3.json');assert integrity['status'].startswith('PASS')
    assert read(work/'browser_validation.json')['status'].startswith('PASS')
    assert sha(work/'index.html')==read(work/'manifest.json')['html_sha256']
    for cfg in pr['dataset_configs'].values():assert sha(local(cfg['gold_path']))==cfg['gold_sha256']
    docs=['pool_metadata_revision_protocol_20261027.md','source_witness_period_catalog_v2.md',
          'source_witness_axis_reranker_v2.md','pool_metadata_revision_review_20261027.md',
          'pool_metadata_revision_postlock_review_20261027.md','pool_metadata_revision_results_20261027.md',
          'pool_metadata_revision_execution_checkpoint_20261027.md']
    scripts=['run_pool_metadata_revision_v2.py','source_witness_period_catalog_v2.py','source_witness_axis_reranker_v2.py',
             'verify_pool_metadata_revision_v2.py','verify_pool_metadata_revision_integrity_v3.py',
             'build_pool_metadata_revision_workbench.py','closeout_pool_metadata_revision_v2.py']
    tests=['test_pool_metadata_revision_v2.py','test_pool_metadata_revision_workbench.py',
           'test_source_witness_period_catalog_v2.py','test_source_witness_axis_reranker_v2.py']
    paths=[p for folder in (run,work) for p in folder.rglob('*') if p.is_file()]
    paths+=[OWN/'docs'/name for name in docs]+[OWN/'scripts'/name for name in scripts]+[OWN/'tests'/name for name in tests]
    paths+=[OWN/'runs'/name for name in ('pool_metadata_revision_final_tests_20261027.xml',
        'pool_metadata_revision_final_tests_20261027.stdout.log','pool_metadata_revision_final_tests_20261027.stderr.log')]
    assert all(p.is_file() for p in paths)
    external_pins={p.relative_to(OWN).as_posix():sha(p) for p in paths}
    out.mkdir()
    config=None
    if selected:
        # Selection is whole-dataset-independent: exactly one policy for all docs.
        functions={'period_only':{'catalog':'source_witness_period_catalog_v2.build_period_metadata',
                    'reranker':'source_witness_pool_reranker_v1.rerank_pool'},
                   'axis_only':{'catalog':'source_witness_axis_reranker_v2.build_axis_metadata',
                    'reranker':'source_witness_axis_reranker_v2.rerank_axis_pool'},
                   'combined':{'catalog':'build_period_metadata_then_build_axis_metadata',
                    'reranker':'source_witness_axis_reranker_v2.rerank_axis_pool'}}
        config={'candidate_id':'finagent_v11_raw_retrieval_period_v2_20261027','selected_arm':selected,
            'classification':'RESEARCH_RETRIEVAL_CANDIDATE_FOR_CITATION_ANSWER_VALIDATION',
            'functions':functions[selected],'weights':pr['weights'],
            'raw_upstream':{'corpus':'ORIGINAL_CANONICAL_C1','dense_model':'BAAI/bge-m3',
                'embedding_format':'NORMALIZED_FLOAT32','dense_index':'FAISS_INNER_PRODUCT',
                'dense_top_k':20,'bm25_top_k':20,'rrf_k':60,'pool_maximum':40,'final_top_k':5,
                'implementation_authority':'FROZEN_RAW_IMPLEMENTATION_AND_ACCEPTED_SAVED_POOL_LINEAGE'},
            'context_policy':'EXISTING_SOURCE_CONTEXT_AFTER_TOP5_NOT_INDEX_PREFIX',
            'read_contract':{'questions_fields':['qa_id','question'],
                'source_inputs':['canonical_C1','tables_reconstructed','source_registry','document_manifest'],
                'Gold_or_evaluation_as_inference_input':False},
            'same_configuration_all_documents':True,'company_or_QA_overrides':False,
            'new_live_embedding_run_in_this_experiment':False,
            'source_prediction_lock_sha256':runner.SOURCE_SHA,
            'source_code_sha256_relative_to_project':{local(p).relative_to(OWN).as_posix():h for p,h in pr['code_pins'].items()},
            'limitations':['DEV_SELECTION_NOT_GENERALIZATION_PROOF','HPG_HUMAN_REVIEW_PENDING',
                'INHERITED_HPG047_CANONICAL_LOSS_VS_CONTROL','NEW_ANSWER_ACCURACY_NOT_MEASURED'],
            'production_promoted':False,'active_answer_path':'UNCHANGED_CONTROL_RAW_PLUS_CONTEXT'}
        write(out/'retrieval_candidate_config.json',config)
        write(out/'retrieval_candidate_lock.json',{'status':'RESEARCH_RETRIEVAL_CANDIDATE_LOCKED_NOT_PRODUCTION',
            'created_at':datetime.now(timezone.utc).isoformat(),'candidate_id':config['candidate_id'],'selected_arm':selected,
            'config_sha256':sha(out/'retrieval_candidate_config.json'),'prediction_lock_sha256':sha(run/'prediction_lock.json'),
            'evaluation_lock_sha256':sha(run/'evaluation/evaluation_lock.json'),'quality_gate':decision,
            'Gold_inputs':False,'new_answer_accuracy':None,'FPT_opened':False,'production_promoted':False})
    write(out/'decision.json',{'status':decision['status'],'selected_research_arm':selected,'qa_count':150,'arm_records':750,
        'matrix':[{'dataset':r['dataset'],'arm':r['arm'],'Complete5':r['canonical_complete5_count']} for r in result['reports']],
        'new_API_calls':0,'new_embeddings':False,'Gold_reads_in_prediction_stage':0,'FPT_opened':False,
        'active_answer_path':'UNCHANGED_CONTROL_RAW_PLUS_CONTEXT','production_promoted':False,
        'stop_reason_vi':'Đã chốt một cấu hình chung theo protocol; dừng sửa ranking trong attempt, bước sau là citation/answer validation.'})
    paired=read(run/'evaluation/paired_changes.jsonl',True)
    fields=['dataset','arm','reference_arm','qa_id','question','reference_complete5','candidate_complete5','change']
    with (out/'paired_query_summary.csv').open('x',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader();writer.writerows({k:r[k] for k in fields} for r in paired)
    write(out/'closeout_manifest.json',{'created_at':datetime.now(timezone.utc).isoformat(),
        'classification':'APPEND_ONLY_RESEARCH_CLOSEOUT_NOT_PRODUCTION_RELEASE',
        'external_artifact_pins_relative_to_project':external_pins,'local_artifact_pins':artifact_pins(out),
        'hash_design':'Manifest hash các file khác; candidate lock pin config, registry này pin lock; không self-reference.',
        'Gold_hashes_after_stage':{ds:cfg['gold_sha256'] for ds,cfg in pr['dataset_configs'].items()}})
    for rel,h in external_pins.items():assert sha(OWN/rel)==h
    verify_artifacts(out,read(out/'closeout_manifest.json')['local_artifact_pins'])
    return {'status':'PASS_POOL_METADATA_REVISION_CLOSEOUT','selected_arm':selected,
        'pinned_external_artifacts':len(external_pins),'manifest_sha256':sha(out/'closeout_manifest.json'),
        'production_promoted':False}


if __name__=='__main__':print(closeout())
