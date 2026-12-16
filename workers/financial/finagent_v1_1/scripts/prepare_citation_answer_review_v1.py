"""Chuẩn bị packet có Gold chỉ sau joint lock đủ 300 outputs."""
import argparse
import copy
from datetime import datetime,timezone
import importlib
from pathlib import Path
import sys

OWN=Path(__file__).resolve().parents[1]
for p in (OWN,OWN/'src',OWN/'scripts'):sys.path.insert(0,str(p))
import run_citation_answer_v1 as runner
from run_context_retrieval_experiment_v1 import read,write,sha,verify_artifacts,artifact_pins,local,adapt_gold_schema


def packet(ds,q,gold,case,answers,canonical_ids,registry):
    runner.require(gold.get('id',gold.get('qa_id'))==q['qa_id'] and gold['question']==q['question'],'Gold/question drift')
    runner.require(set(answers)==set(runner.ARMS),'answer arms missing')
    for arm,a in answers.items():runner.require(a['qa_id']==q['qa_id'] and a['arm']==arm,'answer identity mismatch')
    prepared=case['prepared']
    sources=[copy.deepcopy(registry[cid]) for cid in canonical_ids]
    tables={(s.get('table') or {}).get('table_id') for s in sources}
    context=[copy.deepcopy(s) for s in registry.values() if (s.get('table') or {}).get('table_id') in tables and
        (s.get('table') or {}).get('table_id') is not None]
    # Reviewer source context may include Gold tables but NEVER changes LLM inputs.
    return {'dataset':ds,**q,'gold_record':copy.deepcopy(gold),'is_calculation':bool(gold.get('calculation')),
        'canonical_gold_source_ids':list(canonical_ids),'canonical_gold_sources':sources,
        'gold_table_source_context':context,'source_catalog':copy.deepcopy(prepared['source_catalog']),
        'evidence_payload':copy.deepcopy(prepared['evidence_payload']),'answers':copy.deepcopy(answers),
        'evaluation_only':True,'review_authority':'AI_ASSISTED_PROVISIONAL_NOT_HUMAN_ACCEPTANCE',
        'input_catalog_is_not_model_citation':True}


def integrity_flags(receipt,lock_sha):
    runner.require(receipt.get('status','').startswith('PASS') and receipt.get('prediction_lock_sha256')==lock_sha,
        'postlock integrity receipt belongs to another run')
    keys=('no_gold_leakage','no_hash_drift','no_model_confound','forged_citations_rejected')
    flags=receipt.get('integrity',{})
    runner.require(all(flags.get(k) is True for k in keys),'postlock integrity not verified')
    return {k:True for k in keys}


def prepare(run,output):
    run=Path(run).resolve();output=Path(output).resolve()
    runner.require(not output.exists(),'review output exists')
    # First read contains no Gold: reject incomplete generation before any source target read.
    lock=read(run/'prediction_lock.json')
    runner.require(lock.get('PREDICTIONS_LOCKED') and lock.get('all300_before_Gold') and
        lock.get('arm_records')==300 and lock.get('Gold_reads_before_lock')==0,'complete pre-Gold joint lock required')
    verify_artifacts(run,lock['artifact_pins'])
    integrity=read(run/'postlock_integrity_verification_v1.json')
    flags=integrity_flags(integrity,sha(run/'prediction_lock.json'))
    _,pr,prepared=runner.load(run)
    runner.require(lock['preregistration_sha256']==sha(run/'preregistration.json') and
        lock['prepared_lock_sha256']==sha(run/'prepared_lock.json'),'joint lock chain drift')
    outcomes=read(run/'terminal_outcomes.jsonl',True);runner.validate_matrix(outcomes,prepared)
    access=read(run/'access_log.json');runner.require(access['Gold_content_reads']==0 and access['denied_events']==[],'generation isolation failure')
    from finagent_v11.frozen_reference_r5 import verify_frozen_package,_frozen_imports
    frozen,pins=verify_frozen_package(OWN.parent);runner.require(pins==pr['frozen_package_pins'],'frozen evaluator drift')
    packets=[];index=[];source_access=[]
    byanswer={(a['dataset'],a['qa_id'],a['arm']):a for a in outcomes}
    with _frozen_imports(frozen,pins):
        resolve=importlib.import_module('finagent.evaluation.benchmark').canonical_gold_ids
        for ds,data in prepared['datasets'].items():
            cfg=pr['dataset_configs'][ds];path=local(cfg['gold_path'])
            runner.require(sha(path)==cfg['gold_sha256'],'Gold hash drift')
            gold=read(path,True);adapted=adapt_gold_schema(copy.deepcopy(gold))
            source_access.append({'path':str(path),'sha256':sha(path),'stage':'AFTER_300_JOINT_LOCK','role':'GOLD_EVALUATION_ONLY'})
            registry=read(local(cfg['registry_path']),True);reg={r['source_unit_id']:r for r in registry}
            ids=resolve(adapted,registry)
            runner.require([(g['id'],g['question']) for g in gold]==[(q['qa_id'],q['question']) for q in data['questions']],'Gold/order drift')
            for g,q in zip(gold,data['questions']):
                answers={a:byanswer[ds,q['qa_id'],a] for a in runner.ARMS}
                packets.append(packet(ds,q,g,data['cases'][q['qa_id']],answers,ids[q['qa_id']],reg))
            index.extend({'dataset':ds,**r} for r in registry)
    runner.require(len(packets)==150,'review packet count')
    output.mkdir(parents=True)
    write(output/'packets.jsonl',packets,True);write(output/'source_index.jsonl',index,True)
    write(output/'access_log.json',{'Gold_reads':source_access,'generation_prediction_lock_sha256':sha(run/'prediction_lock.json'),
        'Gold_used_for_inference':False,'generation_joint_lock_verified':True,'model_API_calls':0,'FPT_opened':False})
    write(output/'packet_lock.json',{'PACKETS_LOCKED':True,'qa_count':150,'terminal_count':300,
        'created_at':datetime.now(timezone.utc).isoformat(),'generation_joint_lock_verified':True,
        'integrity':flags,'integrity_receipt_sha256':sha(run/'postlock_integrity_verification_v1.json'),
        'generation_prediction_lock_sha256':sha(run/'prediction_lock.json'),'artifact_pins':artifact_pins(output)})
    return {'status':'REVIEW_PACKETS_READY_AI_ASSISTED_PENDING','qa_count':150,'terminal_count':300,
        'packet_lock_sha256':sha(output/'packet_lock.json')}


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--run',required=True);p.add_argument('--output',required=True)
    a=p.parse_args();print(prepare(a.run,a.output))
