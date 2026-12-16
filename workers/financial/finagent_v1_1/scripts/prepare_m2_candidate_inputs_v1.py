"""Chuẩn bị 150 input M2/A từ winner M1, tuyệt đối không gọi model/API.

Tái dựng Top5/context/catalog bằng helper đã kiểm chứng. Đây chỉ là khóa input,
không tạo prediction, không dùng Gold, không chuẩn bị contract B chưa được chốt.
"""
import argparse
import copy
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys

OWN = Path(__file__).resolve().parents[1]
PROJECT = OWN.parent
sys.dont_write_bytecode = True
for folder in (OWN, OWN / 'scripts', OWN / 'src'):
    sys.path.insert(0, str(folder))
from citation_contract_v1 import prepare_citation_input
from source_id_contract_v1 import build_id_request, validate_prepared_input
from source_provider_schema_v1 import provider_schema
from source_context_resolver_v1 import build_context_index
from run_source_id_decimal_v1 import source_contexts
from run_context_retrieval_experiment_v1 import validate_questions, reject_annotations, write, artifact_pins

DATASETS = ('sawaco_dev', 'acb_dev2', 'hpg_dev3')
ARM = 'source_id'
CONTEXT_SOURCE = OWN / 'runs/pool_metadata_revision_20261027_a'
CONTEXT_LOCK_SHA = '13f89b2a4b5e544ac398a2496da6e438b7a03c7708c89650b7aa396cb5329ee2'
POLICY = {'classification': 'M2_INPUT_PREPARATION_ONLY_NOT_PREDICTION',
          'qa_count': 150, 'arm_records_prepared': 150, 'prepared_arms': [ARM],
          'model_requested_for_later_generation': 'gemini-3.5-flash-lite',
          'temperature': 0, 'max_output_tokens': 2048,
          'catalog_policy': 'REBUILD_FROM_SELECTED_M1_TOP5_AND_ACTUAL_SOURCE_CONTEXT',
          'metadata_policy': 'SOURCE_WITNESSES_MUST_EXIST_IN_EXACT_INPUT',
          'API_calls': 0, 'model_instances_created': 0, 'new_retrieval': False,
          'source_id_validation_reused': True, 'candidate_B_prepared': False,
          'human_quality_thresholds_approved': False, 'human_output_acceptance': False,
          'HPG_human_review_pending': True, 'FPT_opened': False, 'production_promoted': False}


def require(ok, message):
    if not ok:
        raise ValueError('M2_INPUT_PREPARER: ' + message)


def now():
    return datetime.now(timezone.utc).isoformat()


def local(value):
    text = str(value).replace('\\', '/')
    if os.name == 'nt' and re.match(r'^/mnt/[A-Za-z]/', text):
        text = text[5] + ':/' + text[7:]
    path = Path(text)
    if path.is_absolute():
        return path.resolve()
    if text.startswith('finagent_v1_1/'):
        return (PROJECT / path).resolve()
    return (OWN / path).resolve()


def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for part in iter(lambda: stream.read(1 << 20), b''):
            h.update(part)
    return h.hexdigest()


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode('utf8')).hexdigest()


def boundary(value):
    out = local(value)
    require(out.parent == OWN / 'runs' and out.name.startswith('m2_inputs_'), 'dedicated output boundary required')
    require(not out.exists(), 'preserve existing attempt; output already exists')
    return out


def forbidden(path):
    p = local(path)
    return (p.name.casefold().startswith('qa_gold') or p.name.casefold() == '.env'
            or 'fpt' in str(p).casefold() or 'evaluation' in {part.casefold() for part in p.parts}
            or 'diagnosis' in {part.casefold() for part in p.parts})


class RegisteredReader:
    """Explicit content/hash-read log, not an OS filesystem sandbox."""
    def __init__(self):
        self.events, self.denied = [], []
        self.pins = {}
        self.code_hash_only = set()

    def check(self, value, *, code_hash_only=False):
        path = local(value)
        frozen_code = (code_hash_only and (path.suffix == '.py'
                       or path.name in {'README.md', 'source_lineage.json'})
                       and path.is_relative_to(PROJECT / 'finagent_final/src/finagent/evaluation')
                       and not path.name.casefold().startswith('qa_gold'))
        if forbidden(path) and not frozen_code:
            self.denied.append(str(path))
            raise PermissionError('FORBIDDEN_SOURCE_GOLD_SECRET_TEST_OR_DIAGNOSTIC_READ')
        return path

    def pin(self, value, expected=None, *, code_hash_only=False):
        path = self.check(value, code_hash_only=code_hash_only)
        actual = sha(path)
        require(expected is None or actual == expected, 'input hash drift: ' + str(path))
        if str(path) in self.pins:
            require(self.pins[str(path)] == actual, 'input changed during preparation')
        self.pins[str(path)] = actual
        if code_hash_only:
            self.code_hash_only.add(str(path))
        self.events.append({'path': str(path), 'access': 'CODE_SHA256_ONLY' if code_hash_only else 'SHA256_ONLY', 'sha256': actual})
        return path

    def read(self, value, *, expected=None, jsonl=False):
        path = self.pin(value, expected)
        raw = path.read_bytes()
        require(hashlib.sha256(raw).hexdigest() == self.pins[str(path)], 'read-to-pin content drift')
        self.events.append({'path': str(path), 'access': 'JSONL_DECODE' if jsonl else 'JSON_DECODE',
                            'sha256': self.pins[str(path)]})
        text = raw.decode('utf-8-sig')
        return [json.loads(line) for line in text.splitlines() if line.strip()] if jsonl else json.loads(text)

    def verify(self):
        for name, expected in self.pins.items():
            self.pin(name, expected, code_hash_only=name in self.code_hash_only)


class NoNetworkGuard:
    """Deny all network/process execution while preparing input; no API secret."""
    def __init__(self):
        self.active = False
        self.denied = []

    def observe(self, event, args):
        if self.active and (event.startswith('socket.') or event in {'subprocess.Popen', 'os.system'}):
            self.denied.append(event)
            raise PermissionError('M2_PREPARATION_NETWORK_OR_SUBPROCESS_FORBIDDEN')

    def install(self):
        sys.addaudithook(self.observe)
        self.active = True


def validate_decision(value):
    require(isinstance(value, dict) and value.get('status') == 'M1_RETRIEVAL_LOCKED_FOR_M2', 'locked M1 decision required')
    for key in ('selected_run', 'selected_arm', 'source_prediction_lock_sha256',
                'selected_candidate_config_path', 'selected_candidate_config_sha256'):
        require(isinstance(value.get(key), str) and value[key], 'missing M1 field: ' + key)
    require(bool(re.fullmatch('[a-f0-9]{64}', value['source_prediction_lock_sha256']))
            and bool(re.fullmatch('[a-f0-9]{64}', value['selected_candidate_config_sha256'])), 'invalid M1 hash')
    require(value.get('FPT_opened') is False and value.get('production_promoted') is False, 'M1 scope or release drift')
    require(re.fullmatch(r'[A-Za-z0-9_]+', value['selected_arm']) is not None, 'invalid selected arm')


def build_case(question, retrieval_row, *, context_proofs, registry, manifest, index, cache, encoding):
    """Pure rebuilding; old answer/prepared cases are never inputs."""
    require(set(question) == {'qa_id', 'question'}, 'questions-only projection required')
    require(retrieval_row.get('qa_id') == question['qa_id']
            and retrieval_row.get('question') == question['question'], 'retrieval QA or wording drift')
    reject_annotations((question, retrieval_row, context_proofs, registry, manifest))
    hits = retrieval_row['results']
    prepared = prepare_citation_input(question, hits, context_proofs, registry, manifest)
    prepared['source_context_states'] = source_contexts(prepared, index, cache)
    validate_prepared_input(prepared)
    body = build_id_request(prepared)
    body['generationConfig']['responseFormat']['text']['schema'] = provider_schema(
        body['generationConfig']['responseFormat']['text']['schema'])
    require(body['contents'] == [{'role': 'user', 'parts': [{'text': prepared['user_prompt']}]}], 'user input changed')
    estimate = math.ceil(1.5 * sum(len(encoding.encode(part['text']))
        for group in [body['systemInstruction'], *body['contents']] for part in group['parts']))
    require(prepared['original_top5_content_and_order_preserved'], 'Top5 preservation required')
    return {'question': question['question'], 'prepared': prepared, 'hits': copy.deepcopy(hits),
            'request_bodies': {ARM: body}, 'request_sha256': {ARM: fingerprint(body)},
            'input_token_estimates': {ARM: estimate}}


def prepare(m1_decision, output):
    out = boundary(output)  # Reject re-entry before reading any source/token cache.
    reader = RegisteredReader()
    decision_path = local(m1_decision)
    decision_lock = reader.read(decision_path.with_name('m1_decision_lock.json'))
    decision = reader.read(decision_path, expected=decision_lock['m1_decision_sha256'])
    validate_decision(decision)
    run = local(decision['selected_run'])
    require(run.parent == OWN / 'runs', 'selected source run outside version workspace')
    lock = reader.read(run / 'prediction_lock.json', expected=decision['source_prediction_lock_sha256'])
    require(lock.get('PREDICTIONS_LOCKED') is True and lock.get('qa_count') == 150
            and lock.get('Gold_reads_before_lock') == 0, 'valid selected retrieval joint lock required')
    pr = reader.read(run / 'preregistration.json', expected=lock['preregistration_sha256'])
    prep_lock = reader.read(run / 'prepared_lock.json', expected=lock['prepared_lock_sha256'])
    require(prep_lock.get('PREPARED_INPUTS_LOCKED') and prep_lock.get('qa_count') == 150, 'retrieval prepared lock')
    config = reader.read(decision['selected_candidate_config_path'], expected=decision['selected_candidate_config_sha256'])
    require(config.get('selected_arm') == decision['selected_arm'], 'selected config/arm mismatch')
    # Verify expected scientific/code hashes, no decoding of previous answers.
    for group in (lock['artifact_pins'], prep_lock['artifact_pins']):
        for rel, expected in group.items():
            path = (run / rel).resolve()
            require(path != run and path.is_relative_to(run) and not Path(rel).is_absolute(), 'artifact path escape')
            reader.pin(path, expected)
    for group in (pr['input_pins'], pr['code_pins']):
        for name, expected in group.items():
            reader.pin(name, expected)
    for name, expected in pr['frozen_package_pins'].items():
        reader.pin(PROJECT / 'finagent_final' / name, expected, code_hash_only=True)
    context_lock = reader.read(CONTEXT_SOURCE / 'prediction_lock.json', expected=CONTEXT_LOCK_SHA)
    context_path = CONTEXT_SOURCE / 'prepared.json'
    reader.pin(context_path, context_lock['artifact_pins']['prepared.json'])
    # Snapshot selected new code before decoding/rebuilding the actual source payload.
    reader.pin(Path(__file__))
    for name in ('citation_contract_v1.py', 'source_id_contract_v1.py', 'source_provider_schema_v1.py',
                 'source_context_resolver_v1.py', 'run_source_id_decimal_v1.py'):
        reader.pin(OWN / 'scripts' / name)
    out.mkdir()
    write(out / 'input_registration.json', {'created_at': now(), 'policy': POLICY,
        'm1_decision_sha256': reader.pins[str(decision_path)],
        'registered_pins_before_case_rebuild': dict(reader.pins)})
    net = NoNetworkGuard()
    net.install()
    try:
        import tiktoken
        encoding = tiktoken.get_encoding('cl100k_base')  # Cached local tokenizer only; sockets are denied.
        source = reader.read(run / 'prepared.json', expected=reader.pins[str(run / 'prepared.json')])
        context_payload = reader.read(context_path, expected=reader.pins[str(context_path)])
        require(tuple(source['datasets']) == DATASETS, 'dataset count/order drift')
        datasets, matrix, summaries = {}, [], []
        estimates = []
        for ds in DATASETS:
            data, cfg = source['datasets'][ds], pr['dataset_configs'][ds]
            validate_questions(data['questions'])
            context_data = context_payload['datasets'][ds]
            require(context_data['chunks'] == data['chunks']
                    and context_data['source_document_id'] == data['source_document_id'], 'canonical context lineage drift')
            path = run / f'predictions/{ds}/{decision["selected_arm"]}/raw_top5.jsonl'
            relative = path.relative_to(run).as_posix()
            rows = reader.read(path, expected=lock['artifact_pins'][relative], jsonl=True)
            require([(q['qa_id'], q['question']) for q in data['questions']]
                    == [(r['qa_id'], r['question']) for r in rows], 'retrieval source QA/order drift')
            registry = reader.read(cfg['registry_path'], expected=reader.pins[str(local(cfg['registry_path']))], jsonl=True)
            manifest = reader.read(cfg['document_manifest_path'], expected=reader.pins[str(local(cfg['document_manifest_path']))])
            tables = reader.read(cfg['tables_path'], expected=reader.pins[str(local(cfg['tables_path']))])
            index = build_context_index(tables, registry, manifest)
            require(index['source_document_id'] == data['source_document_id'], 'document source identity drift')
            cases, cache = {}, {}
            for question, row in zip(data['questions'], rows):
                case = build_case(question, row, context_proofs=context_data['context_proofs'],
                    registry=registry, manifest=manifest, index=index, cache=cache, encoding=encoding)
                qid = question['qa_id']
                cases[qid] = case
                estimates.append(case['input_token_estimates'][ARM])
                matrix.append({'record_id': f'a_source_id_{len(matrix)+1:04d}', 'dataset': ds,
                               'qa_id': qid, 'arm': ARM})
            datasets[ds] = {'questions': copy.deepcopy(data['questions']), 'source_document_id': data['source_document_id'],
                            'cases': cases, 'pdf': copy.deepcopy(manifest.get('pdf') or {})}
            summaries.append({'dataset': ds, 'qa_count': len(cases),
                'top5_items_preserved': sum(len(c['hits']) for c in cases.values()),
                'input_source_catalog_count': sum(len(c['prepared']['source_catalog']) for c in cases.values()),
                'context_states': sum(len(c['prepared']['source_context_states']) for c in cases.values())})
        require(len(matrix) == 150 and len({(r['dataset'], r['qa_id']) for r in matrix}) == 150, '150 unique prepared records required')
        reader.verify()
        require(not reader.denied and not net.denied, 'preparation access violation')
        write(out / 'preregistration.json', {'created_at': now(), 'policy': POLICY,
            'input_pins': dict(reader.pins), 'm1_decision_path': str(decision_path),
            'm1_decision_sha256': reader.pins[str(decision_path)], 'source_retrieval_run': str(run),
            'source_retrieval_arm': decision['selected_arm'],
            'source_prediction_lock_sha256': decision['source_prediction_lock_sha256'],
            'frozen_package_pins': pr['frozen_package_pins'], 'dataset_configs': pr['dataset_configs'],
            'input_token_estimate_range': [min(estimates), max(estimates)],
            'actual_tokenizer_estimate_not_provider_count': True,
            'input_preparation_only_generation_protocol_not_started': True})
        write(out / 'prepared.json', {'datasets': datasets})
        write(out / 'records.jsonl', matrix, True)
        write(out / 'prepare_access_log.json', {'events': reader.events, 'denied_paths': reader.denied,
            'denied_network_or_process_events': net.denied, 'Gold_content_reads': 0, 'API_calls': 0,
            'secret_file_reads': 0, 'FPT_opened': False,
            'scope': 'EXPLICIT_REGISTERED_READ_LOG_PLUS_NETWORK_AUDIT_NOT_OS_SANDBOX'})
        write(out / 'preparation_verification.json', {'status': 'PASS_150_SOURCE_ID_INPUTS_PREPARED_NOT_PREDICTIONS',
            'datasets': summaries, 'qa_count': 150, 'top5_items': 750,
            'catalog_rebuilt_for_selected_Top5': True, 'old_answer_or_old_case_prepared_used': False,
            'candidate_B_prepared': False, 'Gold_content_reads': 0, 'API_calls': 0,
            'human_quality_thresholds_approved': False, 'human_output_acceptance': False,
            'HPG_human_review_pending': True, 'production_promoted': False})
        write(out / 'prepared_lock.json', {'PREPARED_INPUTS_LOCKED': True, 'qa_count': 150,
            'arm_records': 150, 'prepared_arms': [ARM], 'created_at': now(),
            'artifact_pins': artifact_pins(out), 'Gold_content_reads': 0, 'API_calls': 0})
        return {'status': 'PASS_150_SOURCE_ID_INPUTS_PREPARED_NOT_PREDICTIONS', 'qa_count': 150,
                'API_calls': 0, 'output': str(out), 'prepared_lock_sha256': sha(out / 'prepared_lock.json')}
    except BaseException as error:
        write(out / 'prepare_failure.json', {'status': 'BLOCKED_M2_INPUT_PREPARATION',
            'error_type': type(error).__name__, 'error': str(error), 'API_calls': 0,
            'events': reader.events, 'denied_paths': reader.denied,
            'denied_network_or_process_events': net.denied, 'preserve_attempt': True})
        raise
    finally:
        net.active = False


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--m1-decision', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.m1_decision, args.output), ensure_ascii=True))
