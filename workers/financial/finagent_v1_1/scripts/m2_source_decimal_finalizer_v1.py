"""M2/B initially registered exact round-robin finalizer, no generation/Gold.

No generation, parsing rule, prompt, receipt or old verifier is changed. V1's
transport verifier assumed lexicographic IDs, which conflicts with M2's pinned
round-robin execution policy. V2 checks that exact policy and all old checks.
"""
import argparse
from datetime import datetime, timezone
import importlib
import json
import math
from pathlib import Path
import sys
from types import FunctionType

OWN = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
for folder in (OWN, OWN / 'scripts', OWN / 'src'):
    sys.path.insert(0, str(folder))
import run_m2_source_decimal_v1 as original

PROTOCOL = OWN / 'docs/m2_source_decimal_generation_protocol_20261101.md'
TRANSPORT_MODULE = OWN / 'scripts/m2_source_decimal_round_robin_verifier_v1.py'
REGISTRATION_RELATIVE = Path('operations/order_verifier_registration_v1.json')
CLASSIFICATION = 'PRE_B_GENERATION_REGISTERED_EXACT_ROUND_ROBIN_VERIFIER'


def require(ok, message):
    if not ok:
        raise ValueError('M2_DECIMAL_ORDER_V1: ' + message)


def pointer(out):
    registration = out / REGISTRATION_RELATIVE
    return {'path': str(Path(__file__).resolve()), 'sha256': original.sha(Path(__file__)),
            'registration_path': str(registration), 'registration_sha256': original.sha(registration)}


def _registered_code_paths():
    return [Path(__file__).resolve(), TRANSPORT_MODULE, Path(original.__file__).resolve(),
            OWN / 'scripts/verify_citation_answer_run_v1.py', PROTOCOL]


def register_operations(output):
    out, pr, data = original.load(output)
    require(not (out / 'prediction_lock.json').exists(), 'operations registration must precede final prediction lock')
    require(not (out / 'evaluation').exists(), 'cannot register after evaluation')
    registration_path = out / REGISTRATION_RELATIVE
    require(not registration_path.exists(), 'preserve existing operations registration')
    require(not list((out / 'epochs').glob('epoch_*/transport/records/*/attempt_*_started.json')), 'B operations checker must be registered before any B POST')
    order = original.read(out / 'execution_order.jsonl', True)
    require(order == original.execution_records(data), 'execution matrix differs from original preregistration')
    require(pr['policy']['execution_order'] == 'ROUND_ROBIN_DATASET_PER_QA_INDEX', 'source order policy differs')
    terminals, checkpoints = {}, {}
    for checkpoint in sorted((out / 'checkpoints').glob('*.json')):
        # A checkpoint is written only after its terminal has been closed/fsynced.
        # Hash only these paired terminals to avoid racing an active terminal write.
        identity = checkpoint.stem
        matching = list((out / 'epochs').glob(f'epoch_*/transport/records/{identity}/terminal.json'))
        require(len(matching) == 1, 'completed checkpoint missing unique durable provider terminal')
        terminals[matching[0].relative_to(out).as_posix()] = original.sha(matching[0])
        checkpoints[checkpoint.relative_to(out).as_posix()] = original.sha(checkpoint)
    record = {'status': 'B_OPS_REGISTERED_BEFORE_ANY_POST',
              'classification': CLASSIFICATION, 'created_at': original.now(),
              'created_before_Gold': True, 'Gold_content_reads': 0, 'FPT_opened': False,
              'original_prediction_registration_lock_sha256': original.sha(out / 'registration_lock.json'),
              'original_preregistration_sha256': original.sha(out / 'preregistration.json'),
              'fixed_record_order_sha256': original.sha(out / 'execution_order.jsonl'),
              'code_pins': {str(p): original.sha(p) for p in _registered_code_paths()},
              'generation_runner_sha256': original.sha(Path(original.__file__)),
              'existing_completed_provider_terminal_pins': terminals,
              'existing_checkpoint_pins': checkpoints,
              'existing_completed_checkpoints': len(checkpoints), 'before_any_B_API_calls': True,
              'old_verifier_result': 'LEGACY_LEXICOGRAPHIC_ORDER_NOT_USED_B_ROUND_ROBIN_PREREGISTERED',
              'request_prompt_model_retry_or_order_changed': False,
              'new_API_calls': 0, 'production_promoted': False}
    original.write(registration_path, record)
    return {'status': record['status'], 'existing_completed_checkpoints': len(checkpoints), 'before_any_B_API_calls': True,
            'operations_registration_path': str(registration_path),
            'operations_registration_sha256': original.sha(registration_path), 'API_calls': 0}


def verify_operations_registration(out):
    path = out / REGISTRATION_RELATIVE
    record = original.read(path)
    require(record.get('status') == 'B_OPS_REGISTERED_BEFORE_ANY_POST'
            and record.get('classification') == CLASSIFICATION
            and record.get('created_before_Gold') is True
            and record.get('Gold_content_reads') == 0 and record.get('FPT_opened') is False,
            'pre-Gold operations registration required')
    paths = _registered_code_paths()
    require(set(record['code_pins']) == {str(p) for p in paths}, 'operations code/protocol pin set differs')
    original.verify_paths(record['code_pins'])
    require(record['generation_runner_sha256'] == original.sha(Path(original.__file__)), 'original runner changed')
    require(record['original_prediction_registration_lock_sha256'] == original.sha(out / 'registration_lock.json')
            and record['original_preregistration_sha256'] == original.sha(out / 'preregistration.json')
            and record['fixed_record_order_sha256'] == original.sha(out / 'execution_order.jsonl'), 'original registration/order changed')
    for group in ('existing_completed_provider_terminal_pins', 'existing_checkpoint_pins'):
        for name, expected in record[group].items():
            target = (out / name).resolve()
            require(target != out and target.is_relative_to(out) and not Path(name).is_absolute(), 'registered artifact path escape')
            require(original.sha(target) == expected, 'pre-existing terminal/checkpoint changed')
    return record


def _registered_epoch_order(out, epoch, expected):
    execution = original.read(out / 'execution_order.jsonl', True)
    global_order = [item['record_id'] for item in execution]
    require(len(global_order) == len(set(global_order)) == 150, '150 unique registered execution records required')
    registration = original.read(epoch / 'epoch_registration.json')
    assigned = registration['record_ids']
    require(isinstance(assigned, list) and len(assigned) == len(set(assigned)) <= 50
            and all(identity in global_order for identity in assigned), 'invalid registered epoch order')
    require(assigned == [identity for identity in global_order if identity in set(assigned)], 'epoch assignment violates round-robin order')
    require(set(expected) <= set(assigned), 'transport has record outside epoch assignment')
    return [identity for identity in assigned if identity in expected]


def _verify_global_transport_order(out, global_order, observed):
    """Check actual chronology across epochs, not only each local prefix.

    A partition can be internally ordered yet globally swapped. The immutable
    request-start timestamps, per-epoch call indices and provider cooldowns
    establish the one registered sequence; epoch registration IDs alone do not.
    """
    require(isinstance(global_order, list) and len(global_order) == len(set(global_order)) == 150,
            '150 unique global execution IDs required')
    epoch_index = {item['folder']: i for i, item in enumerate(observed['epochs'], 1)}
    calls = []
    for path in observed['starts']:
        path = Path(path)
        epoch = path.parents[3]
        require(epoch in epoch_index and epoch.parent == out / 'epochs', 'start outside registered epoch')
        start = original.read(path)
        at = start.get('started_epoch')
        require(type(at) in (int, float) and math.isfinite(at), 'invalid global request time')
        response_path = path.with_name(path.name.replace('_started', '_response'))
        receipt = original.read(response_path) if response_path.exists() else None
        end = (receipt or {}).get('completed_epoch', at)
        cooldown = (receipt or {}).get('cooldown_until_epoch', 0)
        require(type(end) in (int, float) and math.isfinite(end) and end >= at,
                'invalid global response time')
        require(type(cooldown) in (int, float) and math.isfinite(cooldown), 'invalid global provider cooldown')
        require(type(start.get('call_index')) is int and start['call_index'] > 0, 'invalid epoch call index')
        require(start.get('record_id') == path.parent.name, 'global start/record path identity mismatch')
        calls.append({'epoch': epoch_index[epoch], 'record_id': start['record_id'],
                      'call_index': start['call_index'], 'start': at, 'end': end,
                      'cooldown': cooldown})
    require(bool(calls), 'global calls required')
    chronological = sorted(calls, key=lambda x: (x['start'], x['epoch'], x['call_index']))
    require([x['epoch'] for x in chronological] == sorted(x['epoch'] for x in chronological),
            'actual epochs interleave or execute in a swapped global order')
    compressed = []
    for call in chronological:
        if not compressed or compressed[-1] != call['record_id']:
            compressed.append(call['record_id'])
    require(compressed == global_order, 'actual global request order differs from preregistered round-robin')
    prior_end = prior_cooldown = None
    used_epochs = []
    for e in sorted({x['epoch'] for x in chronological}):
        current = [x for x in chronological if x['epoch'] == e]
        first = current[0]['start']
        require([x['call_index'] for x in current] == sorted(x['call_index'] for x in current),
                'actual per-epoch call chronology differs from call indices')
        if prior_end is not None:
            require(first >= prior_end + original.POLICY['epoch_gap_seconds_min'] - 1e-6,
                    'minimum cross-epoch 60-second gap violated')
            require(first >= prior_cooldown - 1e-6, 'provider cooldown violated across epoch boundary')
        prior_end = max(x['end'] for x in current)
        prior_cooldown = max(x['cooldown'] for x in current)
        used_epochs.append(e)
    return {'global_round_robin_order_verified': True, 'global_registered_records': len(compressed),
            'global_call_count': len(chronological), 'actual_epoch_count': len(used_epochs),
            'cross_epoch_gap_and_provider_cooldown_verified': True,
            'minimum_registered_epoch_gap_seconds': original.POLICY['epoch_gap_seconds_min']}


def _strict_state(out, pr, data):
    order = original.read(out / 'execution_order.jsonl', True)
    require(order == original.execution_records(data), 'original registered execution matrix drift')
    observed = original.scan_records(out, data)
    global_proof = _verify_global_transport_order(out, [item['record_id'] for item in order], observed)
    module = importlib.import_module('m2_source_decimal_round_robin_verifier_v1')

    def verify_transport(path, expected, policy):
        path = Path(path).resolve()
        epoch = path.parent
        require(epoch.parent == out / 'epochs' and path.name == 'transport', 'transport path outside epoch')
        registered = _registered_epoch_order(out, epoch, expected)
        return module.verify_transport(path, expected, policy, registered_record_order=registered)

    # Clone only the globals binding. The original function/module and its
    # lexicographic verifier remain unchanged, pinned and report NOT_PASS.
    old = original._verify_state
    environment = dict(old.__globals__)
    environment['verify_transport'] = verify_transport
    verifier = FunctionType(old.__code__, environment, old.__name__, old.__defaults__, old.__closure__)
    verifier.__kwdefaults__ = old.__kwdefaults__
    rows, receipt = verifier(out, pr, data)
    receipt['status'] = 'PASS_M2_B_REGISTERED_ROUND_ROBIN_RUNTIME_AND_SOURCE_DECIMAL_INTEGRITY'
    receipt['classification'] = CLASSIFICATION
    receipt['original_transport_verifier_passed'] = False
    receipt['original_transport_verifier_failure_reason'] = 'LEXICOGRAPHIC_ID_ORDER_CONFLICTS_WITH_PREREGISTERED_ROUND_ROBIN'
    receipt['registered_execution_order_verified'] = True
    receipt['operations_registration_sha256'] = original.sha(out / REGISTRATION_RELATIVE)
    receipt['new_model_or_API_calls_by_finalizer'] = 0
    receipt['global_execution_verification'] = global_proof
    return rows, receipt


def joint_lock(output):
    out, pr, data = original.load(output)
    require(not (out / 'prediction_lock.json').exists(), 'joint lock already exists')
    verify_operations_registration(out)
    rows, integrity = _strict_state(out, pr, data)
    original.write(out / 'runtime_verification.json', integrity)
    original.write(out / 'terminal_outcomes.jsonl', rows, True)
    original.write(out / 'access_log.json', {'Gold_content_reads': 0, 'FPT_opened': False,
          'denied_events': [], 'invocation_logs': {p.relative_to(out).as_posix(): original.sha(p)
              for p in (out / 'access_logs').glob('*.json')},
          'scope': 'PYTHON_ALLOWLIST_NOT_OS_SANDBOX', 'operations_verifier': pointer(out),
          'original_transport_verifier_passed': False})
    original.write(out / 'prediction_lock.json', {'PREDICTIONS_LOCKED': True, 'qa_count': 150,
          'arm_records': 150, 'all150_before_Gold_evaluation': True, 'Gold_content_reads': 0,
          'created_at': original.now(), 'actual_model_version': integrity['actual_model_version'],
          'registration_lock_sha256': original.sha(out / 'registration_lock.json'),
          'source_prepared_lock_sha256': pr['source_prepared_lock_sha256'],
          'operations_verifier': pointer(out), 'original_generation_runner_sha256': original.sha(Path(original.__file__)),
          'original_transport_verifier_passed': False, 'registered_round_robin_verifier_passed': True,
          'artifact_pins': original.artifact_pins(out), 'selective_requery': False})
    return {'status': 'M2_B_150_LOCKED_BY_REGISTERED_ORDER_VERIFIER_NOT_ANSWER_QUALITY_PASS',
            'qa_count': 150, 'prediction_lock_sha256': original.sha(out / 'prediction_lock.json'),
            'original_transport_verifier_passed': False}


def verify_completed(output):
    out, pr, data = original.load(output)
    lock = original.read(out / 'prediction_lock.json')
    require(lock.get('PREDICTIONS_LOCKED') is True and lock.get('qa_count') == lock.get('arm_records') == 150
            and lock.get('Gold_content_reads') == 0 and lock.get('all150_before_Gold_evaluation') is True,
            'full150 joint lock required')
    require(lock.get('operations_verifier') == pointer(out), 'registered operations verifier pointer drift')
    require(lock.get('original_generation_runner_sha256') == original.sha(Path(original.__file__)), 'original generation runner drift')
    require(lock['registration_lock_sha256'] == original.sha(out / 'registration_lock.json')
            and lock['source_prepared_lock_sha256'] == pr['source_prepared_lock_sha256'], 'joint lock chain drift')
    original.verify_artifacts(out, lock['artifact_pins'])
    verify_operations_registration(out)
    rows, integrity = _strict_state(out, pr, data)
    require(original.read(out / 'terminal_outcomes.jsonl', True) == rows, 'terminal/checkpoint application parity drift')
    require(original.read(out / 'runtime_verification.json') == integrity, 'runtime verifier receipt drift')
    return {'status': 'PASS_M2_B_REGISTERED_ORDER_COMPLETED_VERIFICATION', 'pr': pr,
            'data': data, 'prepared': data, 'rows': rows, 'outcomes': rows,
            'lock': lock, 'prediction_lock': lock, 'lock_sha256': original.sha(out / 'prediction_lock.json'),
            'integrity': integrity, 'verification': integrity}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--register-operations', action='store_true')
    action.add_argument('--joint-lock', action='store_true')
    action.add_argument('--verify', action='store_true')
    args = parser.parse_args()
    if args.register_operations:
        result = register_operations(args.output)
    elif args.joint_lock:
        result = joint_lock(args.output)
    else:
        result = verify_completed(args.output)['integrity']
    print(json.dumps(result, ensure_ascii=True))
