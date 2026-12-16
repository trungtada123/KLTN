"""Offline integrity gate between rewrite generation and retrieval prediction.

This verifier never constructs a provider or transport, resumes requests, reads
Gold, or changes an outcome. It links the outer resume checkpoint to the durable
one-call journal and independently recomputes the lexical rewrite decision.
"""
from collections import Counter
from datetime import datetime, timezone
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'scripts')]

from citation_transport_v1 import canonical_hash
import query_rewrite_generator_v1 as generator


def require(value, code):
    if not value:
        raise ValueError('REWRITE_GENERATION_INTEGRITY: ' + code)


def _native(value):
    value = str(value).replace('\\', '/')
    if sys.platform != 'win32' and re.match(r'^[A-Za-z]:/', value):
        value = '/mnt/' + value[0].lower() + value[2:]
    elif sys.platform == 'win32' and re.match(r'^/mnt/[a-zA-Z]/', value):
        value = value[5] + ':/' + value[7:]
    path = Path(value)
    return path.resolve() if path.is_absolute() else (ROOT / path).resolve()


def _sha(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def _pairs(items):
    result = {}
    for key, value in items:
        require(key not in result, 'DUPLICATE_JSON_KEY')
        result[key] = value
    return result


class Reader:
    def __init__(self): self.pins = {}

    def hash(self, path):
        path = _native(path)
        name = path.name.casefold()
        require(not name.startswith('qa_gold') and not (
            path.suffix.casefold() == '.pdf' and 'fpt' in name), 'FORBIDDEN_GOLD_OR_FPT_READ')
        require(path.is_file() and not path.is_symlink(), 'INPUT_NOT_REGULAR_FILE')
        before = _sha(path)
        require(str(path) not in self.pins or self.pins[str(path)] == before,
                'INPUT_CHANGED_BETWEEN_READS: ' + str(path))
        self.pins[str(path)] = before
        return before

    def json(self, path):
        path = _native(path)
        before = self.hash(path)
        value = json.loads(path.read_text(encoding='utf-8-sig'), object_pairs_hook=_pairs,
            parse_constant=lambda value: (_ for _ in ()).throw(ValueError('NONFINITE_JSON')))
        require(_sha(path) == before, 'INPUT_CHANGED_DURING_READ')
        return value

    def check(self, path, expected):
        require(self.hash(path) == expected, 'PINNED_ARTIFACT_DRIFT: ' + str(path))

    def recheck(self):
        for name, expected in self.pins.items():
            require(_sha(name) == expected, 'INPUT_CHANGED_DURING_VERIFICATION: ' + name)


def _receipt_envelope(receipt):
    payload = receipt.get('provider_response') if receipt else None
    candidates = payload.get('candidates', []) if isinstance(payload, dict) else []
    candidate = (candidates[0] if isinstance(candidates, list) and len(candidates) == 1
                 and isinstance(candidates[0], dict) else {})
    content = candidate.get('content') or {}
    parts = content.get('parts', []) if isinstance(content, dict) else []
    text = ''.join(part.get('text', '') for part in parts if isinstance(part, dict)
        and isinstance(part.get('text', ''), str) and not part.get('thought')) if isinstance(parts, list) else ''
    return payload, text, candidate.get('finishReason')


def _state_chain(reader, transport, expected_policy):
    state_files = sorted((transport / 'states').glob('state_*.json'))
    require(state_files, 'TRANSPORT_STATE_CHAIN_MISSING')
    previous_hash, previous_state, origin = None, None, None
    for index, path in enumerate(state_files, 1):
        value = reader.json(path)
        require(path.name == f'state_{index:06d}.json' and value['sequence'] == index,
                'STATE_SEQUENCE_INVALID')
        require(value['previous_snapshot_sha256'] == previous_hash, 'STATE_HASH_CHAIN_INVALID')
        require(value['policy_sha256'] == canonical_hash(expected_policy), 'STATE_POLICY_DRIFT')
        state = value['state']
        origin = state['created_epoch'] if origin is None else origin
        require(state['created_epoch'] == origin and state['deadline_epoch'] == origin + expected_policy['max_wall_seconds'],
                'STATE_DEADLINE_DRIFT')
        if previous_state is not None:
            require(state['calls_total'] >= previous_state['calls_total'], 'CALL_COUNTER_REGRESSED')
            require(all(state['terminal_sha256'].get(key) == pin for key, pin
                        in previous_state['terminal_sha256'].items()), 'SEALED_TERMINAL_CHANGED_IN_CHAIN')
        previous_hash, previous_state = reader.hash(path), state
    return previous_state, len(state_files), previous_hash


def verify_generations(output, *, require_full=True):
    """Pure read-only verification; reduced synthetic fixtures use require_full=False.

    The CLI always requires a complete three-document/150-question generation
    lock. This helper's partial result is explicitly not an inference gate PASS.
    """
    out = _native(output)
    reader = Reader()
    registration = reader.json(out / 'preregistration.json')
    prepared = reader.json(out / 'prepared_questions.json')
    prepared_lock = reader.json(out / 'prepared_lock.json')
    require(prepared_lock.get('PREPARED_INPUTS_LOCKED') is True, 'PREPARED_LOCK_REQUIRED')
    for name, expected in prepared_lock['artifact_pins'].items():
        reader.check(out / name, expected)
    for collection in ('input_pins', 'code_pins'):
        for name, expected in registration[collection].items():
            reader.check(name, expected)
    require(registration['policy']['rewriter'] == generator.POLICY, 'REGISTERED_REWRITER_POLICY_DRIFT')
    validator_hash = reader.hash(Path(generator.__file__))
    registered_code = {_native(name): pin for name, pin in registration['code_pins'].items()}
    require(registered_code.get(_native(generator.__file__)) == validator_hash, 'GENERATOR_NOT_REGISTERED')
    require(registered_code.get(_native(Path(__file__).with_name('citation_transport_v1.py')))
            == reader.hash(Path(__file__).with_name('citation_transport_v1.py')), 'TRANSPORT_NOT_REGISTERED')
    expected_rows = []
    for dataset, dataset_value in prepared['datasets'].items():
        require(set(dataset_value) == {'questions', 'document_metadata'}, 'PREPARED_DATASET_SCHEMA_DRIFT')
        seen = set()
        for question in dataset_value['questions']:
            require(set(question) == {'qa_id', 'question'} and question['qa_id'] not in seen,
                    'QUESTION_SCHEMA_OR_DUPLICATE_ID')
            seen.add(question['qa_id'])
            generator.make_request(question['question'], dataset_value['document_metadata'])
            expected_rows.append((dataset, question, dataset_value['document_metadata']))
    expected_count = len(expected_rows)
    require(expected_count == prepared_lock['qa_count'] == registration['policy']['qa_count'], 'DECLARED_QA_COUNT_DIFFERS')
    if require_full:
        require(expected_count == 150 and set(prepared['datasets']) == {'sawaco_dev', 'acb_dev2', 'hpg_dev3'}
                and all(len(value['questions']) == 50 for value in prepared['datasets'].values()), 'FULL150_REQUIRED')
    generation_lock = reader.json(out / 'generation_lock.json')
    require(generation_lock.get('GENERATIONS_LOCKED') is True and generation_lock['qa_count'] == expected_count,
            'GENERATION_LOCK_REQUIRED')
    require(generation_lock['preregistration_sha256'] == reader.hash(out / 'preregistration.json'), 'GENERATION_PREREGISTRATION_DRIFT')
    expected_outer = {f"rewrites/{dataset}/{question['qa_id']}.json" for dataset, question, _ in expected_rows}
    require(set(generation_lock['artifact_pins']) == expected_outer, 'GENERATION_LOCK_OUTER_MEMBERSHIP_DIFFERS')
    require({path.relative_to(out).as_posix() for path in (out / 'rewrites').rglob('*.json')} == expected_outer,
            'OUTER_CHECKPOINT_MEMBERSHIP_DIFFERS')
    for name, expected in generation_lock['artifact_pins'].items():
        reader.check(out / name, expected)

    policy = registration['policy']['rewriter']['transport']
    require(policy['max_attempts'] == 1 and policy['external_discovery_call_reservation'] == 0, 'ONE_ATTEMPT_POLICY_REQUIRED')
    transport = out / 'transport/transport'
    final_state, states_count, final_state_hash = _state_chain(reader, transport, policy)
    require(final_state['fatal_provider_status'] is None, 'PERSISTED_FATAL_PROVIDER_STATUS_NOT_CLEAR')
    record_ids = {dataset + '_' + question['qa_id'] for dataset, question, _ in expected_rows}
    require(set(final_state['terminal_sha256']) == record_ids, 'TERMINAL_SEAL_MEMBERSHIP_DIFFERS')
    require({path.name for path in (transport / 'records').iterdir() if path.is_dir()} == record_ids,
            'TRANSPORT_RECORD_MEMBERSHIP_DIFFERS')
    require({path.stem for path in (out / 'transport/validated').glob('*.json')} == record_ids,
            'VALIDATED_CHECKPOINT_MEMBERSHIP_DIFFERS')
    starts, versions, checks, decisions = [], set(), [], Counter()
    for dataset, question, metadata in expected_rows:
        qa_id = question['qa_id']
        record_id = dataset + '_' + qa_id
        folder = transport / 'records' / record_id
        body = generator.make_request(question['question'], metadata)
        fingerprint = canonical_hash(body)
        intent = reader.json(folder / 'intent.json')
        require(intent['record_id'] == record_id and intent['request_sha256'] == fingerprint
                and intent['policy_sha256'] == canonical_hash(policy) and intent['requested_model'] == generator.MODEL,
                'INTENT_REQUEST_IDENTITY_DRIFT: ' + record_id)
        require(type(intent['input_token_estimate']) is int and intent['input_token_estimate'] > 0, 'INVALID_INPUT_ESTIMATE')
        start_paths = sorted(folder.glob('attempt_*_started.json'))
        response_paths = sorted(folder.glob('attempt_*_response.json'))
        require(len(start_paths) == 1 and start_paths[0].name == 'attempt_01_started.json'
                and len(response_paths) <= 1, 'MORE_THAN_ONE_NETWORK_ATTEMPT: ' + record_id)
        start = reader.json(start_paths[0])
        require(all(start.get(key) == value for key, value in intent.items()) and start['attempt_index'] == 1,
                'START_INTENT_DRIFT: ' + record_id)
        starts.append(start)
        terminal_path = folder / 'terminal.json'
        reader.check(terminal_path, final_state['terminal_sha256'][record_id])
        terminal = reader.json(terminal_path)
        receipt = reader.json(response_paths[0]) if response_paths else None
        if receipt:
            require(response_paths[0].name == 'attempt_01_response.json'
                    and all(receipt.get(key) == value for key, value in start.items()), 'RESPONSE_START_DRIFT')
        payload, text, finish_reason = _receipt_envelope(receipt)
        status = receipt.get('http_status') if receipt else None
        model = receipt.get('actual_model_version') if receipt else None
        if status == 200:
            require(isinstance(model, str) and (model == generator.MODEL or model.startswith(generator.MODEL + '-')),
                    'UNEXPECTED_ACTUAL_MODEL_FAMILY')
            versions.add(model)
            expected_status = 'RESPONSE_RECEIVED' if finish_reason == 'STOP' else 'PROVIDER_INCOMPLETE'
        elif receipt is None:
            expected_status = 'INTERRUPTED_INFLIGHT'
        elif status in (400, 401, 403, 404):
            expected_status = 'FATAL_PROVIDER_ERROR'
        else:
            expected_status = 'API_FAILURE'
        api_ok = expected_status == 'RESPONSE_RECEIVED'
        expected_terminal = {'record_id': record_id, 'request_sha256': fingerprint,
            'input_token_estimate': intent['input_token_estimate'], 'terminal_status': expected_status,
            'api_ok': api_ok, 'operational_error': not api_ok, 'text': text, 'raw_text': text,
            'provider_response': payload, 'actual_model_version': model,
            'usage_metadata': receipt.get('usage_metadata') if receipt else None,
            'finish_reason': finish_reason, 'http_status': status, 'attempts_total': 1,
            'network_result_unknown': expected_status == 'INTERRUPTED_INFLIGHT', 'model_json_parsed': False,
            'transport_empty_text': api_ok and not bool(text)}
        require(all(terminal.get(key) == value for key, value in expected_terminal.items()),
                'TERMINAL_DIFFERS_FROM_RAW_RESPONSE: ' + record_id)
        decision = (generator.validate_reply(question['question'], text, metadata) if api_ok else {
            'status': 'AUX_REJECTED', 'auxiliary_query': None, 'reason_codes': ['OPERATIONAL_' + expected_status],
            'original_question': question['question'], 'original_question_unchanged': True,
            'original_retrieval_allowed': True, 'semantic_preservation_proven': False,
            'validator_version': generator.VERSION})
        decision.update(record_id=record_id, request_sha256=fingerprint, validator_sha256=validator_hash,
            requested_model=generator.MODEL, actual_model_version=model, transport_status=expected_status,
            http_status=status, attempts_total=1, finish_reason=finish_reason,
            usage_metadata=terminal.get('usage_metadata'),
            transport_terminal_path=str(terminal_path), input_token_estimate=intent['input_token_estimate'],
            loaded_checkpoint=False, model_prompt_changed_from_candidate_A=True, research_only=True)
        checkpoint = reader.json(out / 'transport/validated' / (record_id + '.json'))
        require(_native(checkpoint['transport_terminal_path']) == terminal_path.resolve(), 'VALIDATED_TERMINAL_PATH_DRIFT')
        checkpoint['transport_terminal_path'] = str(terminal_path)
        require(checkpoint == decision, 'VALIDATED_DECISION_DIFFERS_FROM_RECOMPUTATION: ' + record_id)
        outer = reader.json(out / 'rewrites' / dataset / (qa_id + '.json'))
        require(set(outer) == {'created_at', 'dataset', 'qa_id', 'question', 'validation'}
                and outer['dataset'] == dataset and outer['qa_id'] == qa_id and outer['question'] == question['question'],
                'OUTER_QUESTION_IDENTITY_DRIFT: ' + record_id)
        observed = dict(outer['validation'])
        require(type(observed.get('loaded_checkpoint')) is bool, 'OUTER_RESUME_MARKER_INVALID')
        observed['loaded_checkpoint'] = False  # Only this non-decision field may differ after a crash/resume.
        require(_native(observed['transport_terminal_path']) == terminal_path.resolve(), 'OUTER_TERMINAL_PATH_DRIFT')
        observed['transport_terminal_path'] = str(terminal_path)
        require(observed == decision, 'OUTER_DECISION_DIFFERS_FROM_VALIDATED_RESPONSE: ' + record_id)
        decisions[decision['status']] += 1
        checks.append({'dataset': dataset, 'qa_id': qa_id, 'record_id': record_id,
            'status': 'INTEGRITY_PASS', 'auxiliary_status': decision['status'],
            'reason_codes': decision['reason_codes'], 'request_sha256': fingerprint,
            'outer_sha256': reader.hash(out / 'rewrites' / dataset / (qa_id + '.json')),
            'terminal_sha256': reader.hash(terminal_path), 'validator_recomputed': True,
            'semantic_preservation_proven': False})
    require(len(versions) <= 1 and final_state['actual_model_version'] == (next(iter(versions)) if versions else None),
            'ACTUAL_MODEL_VERSION_CONFOUND')
    starts.sort(key=lambda row: row['call_index'])
    require([row['call_index'] for row in starts] == list(range(1, expected_count + 1))
            and final_state['calls_total'] == expected_count, 'GLOBAL_NETWORK_CALL_COUNT_OR_SEQUENCE_DIFFERS')
    order = registration.get('dataset_order', list(prepared['datasets']))
    require(set(order) == set(prepared['datasets']) and len(order) == len(set(order)), 'DATASET_ORDER_INVALID')
    require(len({len(prepared['datasets'][name]['questions']) for name in order}) == 1,
            'ROUND_ROBIN_DATASET_SIZES_DIFFER')
    expected_call_order = [dataset + '_' + prepared['datasets'][dataset]['questions'][index]['qa_id']
        for index in range(len(prepared['datasets'][order[0]]['questions'])) for dataset in order]
    require([start['record_id'] for start in starts] == expected_call_order, 'ROUND_ROBIN_CALL_ORDER_DIFFERS')
    for index, start in enumerate(starts):
        if index:
            require(start['started_epoch'] - starts[index - 1]['started_epoch'] >= policy['min_interval_seconds'] - 1e-6,
                    'NETWORK_PACING_POLICY_VIOLATED')
        window = [row for row in starts[:index + 1] if row['started_epoch'] > start['started_epoch'] - 60]
        require(len(window) <= policy['requests_per_60_seconds'], 'NETWORK_RPM_POLICY_VIOLATED')
        require(sum(row['input_token_estimate'] for row in window) <= policy['input_tokens_per_60_seconds'],
                'NETWORK_ESTIMATED_TPM_POLICY_VIOLATED')
    reader.recheck()
    return {'status': 'ALL_150_GENERATION_INTEGRITY_PASS' if require_full else 'REDUCED_FIXTURE_INTEGRITY_PASS_NOT_FULL150_GATE',
        'created_at': datetime.now(timezone.utc).isoformat(), 'qa_count': expected_count,
        'decisions': dict(decisions), 'records': checks, 'observed_input_pins': reader.pins,
        'state_snapshot_count': states_count, 'final_state_sha256': final_state_hash,
        'validator_sha256': validator_hash, 'verifier_sha256': _sha(__file__),
        'verification_implementation_is_additive_post_registration': True,
        'no_preregistration_or_outcome_overwrite': True,
        'semantic_preservation_proven': False, 'new_provider_calls': 0, 'Gold_content_reads': 0, 'FPT_opened': False}


def _write_new(path, value):
    with path.open('x', encoding='utf8', newline='\n') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'runs/query_rewrite_experiment_20261102_a/execution')
    args = parser.parse_args()
    out = _native(args.output)
    require(out.is_relative_to(ROOT / 'runs'), 'WORKSPACE_EXECUTION_DIRECTORY_REQUIRED')
    report_path = out / 'generation_integrity_verification.json'
    lock_path = out / 'generation_integrity_verification_lock.json'
    require(not report_path.exists() and not lock_path.exists(), 'APPEND_ONLY_VERIFICATION_ALREADY_EXISTS')
    report = verify_generations(out)
    _write_new(report_path, report)
    _write_new(lock_path, {'GENERATION_INTEGRITY_VERIFIED': True, 'qa_count': 150,
        'created_at': report['created_at'], 'generation_lock_sha256': _sha(out / 'generation_lock.json'),
        'verifier_sha256': _sha(__file__), 'artifact_pins': {report_path.name: _sha(report_path)},
        'new_provider_calls': 0, 'semantic_preservation_proven': False, 'self_reference': False})
    print(json.dumps({'status': report['status'], 'qa_count': 150, 'decisions': report['decisions'],
                      'new_provider_calls': 0}, ensure_ascii=False))


if __name__ == '__main__':
    main()
