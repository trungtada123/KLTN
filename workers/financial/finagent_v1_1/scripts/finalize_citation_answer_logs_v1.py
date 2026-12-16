"""Niêm phong bản sao sau producer exit; không sửa lock/outputs gốc hoặc gọi API."""
import argparse
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path
import sys

OWN=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(OWN/'scripts'))
from run_context_retrieval_experiment_v1 import read,write,sha,artifact_pins

EXPECTED_STDOUT={'status':'PASS_300_OUTCOMES_LOCKED_NOT_ANSWER_QUALITY_ACCEPTANCE','qa_count':150,'arm_records':300}
EMPTY_HASH=hashlib.sha256(b'').hexdigest()


def require(ok,message):
    if not ok:raise ValueError('CITATION_LOG_SEAL: '+message)


def verify_source_seal(source):
    source=Path(source).resolve();lock_path=source/'prediction_lock.json';lock=read(lock_path)
    require(lock.get('PREDICTIONS_LOCKED') and lock.get('all300_before_Gold') and lock.get('arm_records')==300
        and lock.get('qa_count')==150 and lock.get('Gold_reads_before_lock')==0,'incomplete source joint lock')
    drift={};core={};actualfiles={p.relative_to(source).as_posix() for p in source.rglob('*') if p.is_file()}
    require(actualfiles==set(lock['artifact_pins'])|{'prediction_lock.json'},'unexpected files after producer lock')
    for rel,expected in lock['artifact_pins'].items():
        path=(source/rel).resolve()
        require(path.is_relative_to(source) and path!=source and not Path(rel).is_absolute() and not (source/rel).is_symlink(),
            'path escape/symlink')
        actual=sha(path)
        if actual==expected:core[rel]=expected;continue
        require(rel=='live.stdout.log' and expected==EMPTY_HASH,'unregistered scientific/log drift: '+rel)
        raw=path.read_bytes();decoded=None
        for encoding in ('utf-8-sig','utf-16'):
            try:decoded=json.loads(raw.decode(encoding));break
            except (ValueError,UnicodeError):continue
        require(decoded==EXPECTED_STDOUT,'stdout not exact single final success JSON')
        drift[rel]={'expected_in_generation_lock':expected,'actual_after_producer_exit':actual,
            'content_classification':'EXACT_FINAL_STATUS_JSON_NO_SCIENTIFIC_RECORDS'}
    require(set(drift)=={'live.stdout.log'},'registered stdout finalization drift required')
    return {'source_run':str(source),'source_prediction_lock_sha256':sha(lock_path),
        'source_generation_created_at':lock.get('created_at'),'volatile_log_drift':drift,
        'all_scientific_artifacts_original_pin_exact':True,'original_core_artifact_pins':core,
        'original_core_pin_map_sha256':hashlib.sha256(json.dumps(core,sort_keys=True).encode('utf8')).hexdigest(),
        'new_API_calls':0,'new_predictions':False,'Gold_opened':False}


def finalize(source,output):
    source=Path(source).resolve();output=Path(output).resolve()
    require(not output.exists(),'append-only sealed output exists')
    proof=verify_source_seal(source);old=read(source/'prediction_lock.json')
    output.mkdir(parents=True)
    for path in sorted(source.rglob('*')):
        require(not path.is_symlink(),'source symlink')
        if not path.is_file():continue
        rel=path.relative_to(source)
        target=output/('generation_prediction_lock.json' if rel.as_posix()=='prediction_lock.json' else rel)
        target.parent.mkdir(parents=True,exist_ok=True)
        with path.open('rb') as src,target.open('xb') as dst:
            for block in iter(lambda:src.read(1024*1024),b''):dst.write(block)
        require(sha(target)==sha(path),'byte copy mismatch')
    require(verify_source_seal(source)==proof,'source mutated during postprocess copy')
    write(output/'generation_origin_manifest.json',{**proof,
        'classification':'POST_GENERATION_VOLATILE_LOG_FINALIZATION_NO_NEW_PREDICTIONS',
        'generation_source_paths_in_receipts_not_rewritten':True,
        'original_generation_lock_preserved':True,'original_lock_drift_not_hidden':True,
        'reason_vi':'Parent shell ghi completion stdout sau generation lock; chỉ log trạng thái thay đổi. Giữ source/lock gốc, pin bản sao ổn định sau process exit trước Gold.'})
    new={k:v for k,v in old.items() if k not in {'artifact_pins','created_at'}}
    new.update(created_at=datetime.now(timezone.utc).isoformat(),
        generation_created_at=old.get('created_at'),generation_prediction_lock_sha256=proof['source_prediction_lock_sha256'],
        generation_origin_manifest_sha256=sha(output/'generation_origin_manifest.json'),
        classification='POST_GENERATION_LOG_FINALIZED_SAME_300_MODEL_OUTCOMES',
        original_generation_artifact_pin_exception=['live.stdout.log'],artifact_pins=artifact_pins(output))
    write(output/'prediction_lock.json',new)
    require(all(sha(output/rel)==h for rel,h in new['artifact_pins'].items()),'final seal drift')
    require(sha(source/'prediction_lock.json')==proof['source_prediction_lock_sha256'],'source lock changed')
    return {'status':'PASS_POST_GENERATION_LOG_FINALIZATION_NOT_ORIGINAL_ALL_ARTIFACT_PIN_PASS',
        'qa_count':150,'arm_records':300,'original_lock_preserved':True,'scientific_core_byte_exact':True,
        'new_API_calls':0,'new_predictions':False,'prediction_lock_sha256':sha(output/'prediction_lock.json')}


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--source',required=True);p.add_argument('--output',required=True)
    p.add_argument('--producer-exit-code',type=int,required=True)
    a=p.parse_args();require(a.producer_exit_code==0,'producer must be verified exited successfully')
    print(finalize(a.source,a.output))
