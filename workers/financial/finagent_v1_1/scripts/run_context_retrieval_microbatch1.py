"""Runner forward microbatch1; source runner batch8 cũ giữ nguyên byte.

Chỉ AST/source splice đúng một model wrapper, cùng policy mới trước prediction.
Hai nhánh cùng batch1; không historical-exact hoặc ghép partial attempt trước.
"""
import hashlib
from pathlib import Path
import sys

OWN=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(OWN/'scripts'))
from corpus_microbatch1_adapter import CorpusMicrobatch1Adapter

ORIGINAL_RUNNER_SHA256='3c974bd1c96ed2b5b51db15cce3a32d34dec66e52e6d3c0b14de587f300a78c5'
ORIGINAL=OWN/'scripts/run_context_retrieval_experiment_v1.py'
_bytes=ORIGINAL.read_bytes()
if hashlib.sha256(_bytes).hexdigest()!=ORIGINAL_RUNNER_SHA256:
    raise ValueError('MICROBATCH_LINEAGE_DRIFT: original runner hash differs')
_source=_bytes.decode('utf8')
_before="model = load_model(frozen / 'configs/model_revision.json', atomic=False)"
_after="model = wrap_model_for_run(load_model(frozen / 'configs/model_revision.json', atomic=False), output)"
if _source.count(_before)!=1:
    raise ValueError('MICROBATCH_LINEAGE_DRIFT: unique factory wrap site missing')
_namespace={'__file__':str(Path(__file__).resolve()),'__name__':'_verified_microbatch_runtime',
            'ORIGINAL_RUNNER_SHA256':ORIGINAL_RUNNER_SHA256}
exec(compile(_source.replace(_before,_after), 'runtime:context_retrieval_microbatch1', 'exec'),_namespace)
_base_pins=_namespace['implementation_pins']


def implementation_pins():
    pins=_base_pins()
    for path in (Path(__file__).resolve(),OWN/'scripts/corpus_microbatch1_adapter.py',ORIGINAL):
        pins[str(path)]=hashlib.sha256(path.read_bytes()).hexdigest()
    return pins


def wrap_model_for_run(model,output):
    def receipt(row):
        _namespace['write'](Path(output)/'encode_call_receipts'/f"{row['sequence']:04d}_{row['status'].lower()}.json",row)
    return CorpusMicrobatch1Adapter(model,receipt)


_namespace['implementation_pins']=implementation_pins
_namespace['wrap_model_for_run']=wrap_model_for_run
_namespace['POLICY'].update(classification='RUNTIME_CORPUS_MICROBATCH_1_NOT_HISTORICAL_EXACT',
    corpus_batch=1,frozen_corpus_batch_requested=8,query_batch=16,
    runtime_adapter='CORPUS_ENCODE_BATCH8_TO1_QUERY16_UNCHANGED',
    original_runner_sha256=ORIGINAL_RUNNER_SHA256,
    source_splice='ONE_EXACT_MODEL_FACTORY_RETURN_WRAPPED_NO_FROZEN_SOURCE_EDIT',
    historical_exact_runtime=False,
    comparison_with_previous_batch8_attempt='RUNTIME_BATCH_CONFOUND_REPORT_SEPARATELY_NO_OUTPUT_STITCHING',
    restarted_all_datasets_all_arms_fresh=True)
for _key,_value in _namespace.items():
    if not _key.startswith('__') and _key not in {'implementation_pins','wrap_model_for_run'}:
        globals()[_key]=_value

if __name__=='__main__':
    _namespace['main']()
