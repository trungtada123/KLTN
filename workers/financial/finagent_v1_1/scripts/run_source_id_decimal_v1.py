"""Two new DEV output contracts on pinned existing retrieval; no Gold inference."""
import argparse
import copy
from datetime import datetime, timezone
import importlib.metadata
import json
import math
import os
from pathlib import Path
import re
import ssl
import sys

OWN = Path(__file__).resolve().parents[1]
PROJECT = OWN.parent
sys.dont_write_bytecode = True
for folder in (OWN, OWN / 'scripts', OWN / 'src'):
    sys.path.insert(0, str(folder))
from run_context_retrieval_experiment_v1 import read, write, sha, local, artifact_pins, verify_artifacts
from citation_transport_v1 import PersistentGeminiTransport, canonical_hash
from run_citation_answer_v1 import GenerationGuard

SOURCE = OWN / 'runs/citation_answer_20261027_sealed'
SOURCE_LOCK = 'a567be5e121920fc883c83c4cc682c986afd8c497a0f9b12246b860896e8427c'
RETRIEVAL_LOCK = '13f89b2a4b5e544ac398a2496da6e438b7a03c7708c89650b7aa396cb5329ee2'
DATASETS = ('sawaco_dev', 'acb_dev2', 'hpg_dev3')
ARMS = ('source_id', 'source_decimal')
POLICY = {
    'classification': 'NEW_SOURCE_ID_AND_DECIMAL_OUTPUT_CONTRACTS_NOT_HISTORICAL',
    'qa_count': 150, 'arm_records': 300, 'arms': list(ARMS), 'retrieval_arm': 'period_only',
    'model': 'gemini-3.5-flash-lite', 'temperature': 0, 'max_output_tokens': 2048,
    'new_retrieval': False, 'Gold_for_routing': False, 'all300_before_new_Gold_evaluation': True,
    'prior_DEV_Gold_exposure': True, 'reference_comparison': 'HISTORICAL_DEV_NOT_SIMULTANEOUS_RANDOMIZED_CONTROL',
    'order': 'ARM_THEN_DATASET_THEN_QA', 'metadata_source': 'ONLY_WITNESSES_PRESENT_IN_EXACT_INPUT',
    'human_review_accepted': False, 'FPT_opened': False, 'service_promoted': False,
}
TRANSPORT_POLICY = {'model': POLICY['model'], 'max_calls': 601, 'external_discovery_call_reservation': 0,
    'max_wall_seconds': 5400, 'min_interval_seconds': 6.5, 'requests_per_60_seconds': 10,
    'input_tokens_per_60_seconds': 180000, 'max_attempts': 2, 'request_timeout_seconds': 120}
NEW_DEPENDENCIES = ('run_source_id_decimal_v1.py', 'source_id_contract_v1.py', 'source_decimal_contract_v1.py',
                    'verify_citation_answer_run_v1.py', 'source_provider_schema_v1.py')


def require(ok, message):
    if not ok:
        raise ValueError('SOURCE_ID_DECIMAL: ' + message)


def now():
    return datetime.now(timezone.utc).isoformat()


def pin_files(paths):
    return {str(Path(p).resolve()): sha(p) for p in paths}


def verify_path_pins(pins):
    require(isinstance(pins, dict) and bool(pins), 'empty pins')
    for path, digest in pins.items():
        require(sha(local(path)) == digest, 'path hash drift: ' + path)


def require_clean_attempt_dir(path):
    require(not Path(path).exists(), 'append-only output exists')


def boundary(path):
    out = local(path)
    require(out.parent == OWN / 'runs' and out.name.startswith('source_id_decimal_suite_'), 'output boundary')
    return out


def matrix_records(data, arm):
    require(arm in ARMS, 'unknown arm')
    prefix = 'a' if arm == ARMS[0] else 'b'
    return [{'record_id': f'{prefix}_{arm}_{i:04d}', 'dataset': ds, 'qa_id': q['qa_id'], 'arm': arm}
            for i, (ds, q) in enumerate(((ds, q) for ds in DATASETS
                for q in data['datasets'][ds]['questions']), 1)]


def validate_matrix(rows, data, arm):
    expected = matrix_records(data, arm)
    require(len(rows) == len(expected) == 150, 'exact150 outcomes required')
    for row, item in zip(rows, expected):
        require(all(row.get(k) == v for k, v in item.items()), 'matrix order/identity drift')


def restrict_state(state, prepared):
    """Do not import even metadata derived from sources outside actual input."""
    unknown = {'status': 'UNRESOLVED', 'value': None,
               'reason': 'SOURCE_CONTEXT_NOT_PROVEN_IN_EXACT_INPUT', 'witnesses': []}
    if not isinstance(state, dict) or not isinstance(state.get('witnesses'), list) or not state['witnesses']:
        return unknown
    for witness in state['witnesses']:
        if not isinstance(witness, dict): return unknown
        identity, quote = witness.get('source_unit_id'), witness.get('exact_quote')
        if not isinstance(quote, str) or not quote.strip(): return unknown
        source = prepared['source_catalog'].get(identity)
        if not isinstance(source, dict) or quote != source.get('text') or source.get('page') != witness.get('page'):
            return unknown
    return copy.deepcopy(state)


def source_contexts(prepared, index, cache=None):
    from source_context_resolver_v1 import resolve_source_context
    cache = {} if cache is None else cache
    states = {}
    for identity, source in prepared['source_catalog'].items():
        if source.get('source_type') != 'table_cell' or not re.fullmatch(r'[+\-−(]?\d[\d.,\s]*\)?\s*%?', source['text'].strip()):
            continue
        candidate = {'candidate_id': identity, 'table_id': source.get('table_id'),
            'row': source.get('row'), 'col': source.get('col'), 'page': source.get('page'),
            'value': source['text'], 'source_document_id': source['source_document_id']}
        if identity not in cache:
            cache[identity] = resolve_source_context(candidate, index)
        resolved = cache[identity]
        states[identity] = {key: restrict_state(value, prepared) for key, value in resolved.items()}
        for value in states[identity].values():
            value['witnesses'] = [{k: w[k] for k in ('kind', 'source_unit_id', 'page', 'exact_quote', 'derivation_rule') if k in w}
                                  for w in value['witnesses']]
    return states


def prepare(output):
    import tiktoken
    from source_id_contract_v1 import build_id_request
    from source_decimal_contract_v1 import build_decimal_request
    from source_context_resolver_v1 import build_context_index
    from source_provider_schema_v1 import provider_schema
    from finagent_v11.frozen_reference_r5 import verify_frozen_package
    out = boundary(output); require_clean_attempt_dir(out)
    require(sha(SOURCE / 'prediction_lock.json') == SOURCE_LOCK, 'old seal drift')
    lock = read(SOURCE / 'prediction_lock.json'); verify_artifacts(SOURCE, lock['artifact_pins'])
    receipt = read(SOURCE / 'postlock_integrity_verification_v1.json')
    require(receipt['prediction_lock_sha256'] == SOURCE_LOCK and
        all(receipt['integrity'].get(k) is True for k in
            ('no_gold_leakage', 'no_hash_drift', 'no_model_confound', 'forged_citations_rejected')), 'source integrity')
    pr = read(SOURCE / 'preregistration.json')
    require(pr['source_prediction_lock_sha256'] == RETRIEVAL_LOCK, 'retrieval lock drift')
    verify_path_pins(pr['input_pins']); verify_path_pins(pr['code_pins'])
    frozen, frozen_pins = verify_frozen_package(PROJECT)
    require(frozen_pins == pr['frozen_package_pins'], 'frozen package drift')
    # Decode only prepared source inputs, not terminal outcomes or review/Gold packets.
    old = read(SOURCE / 'prepared.json')
    encoding = tiktoken.get_encoding('cl100k_base'); datasets = {}; estimates = []
    for ds in DATASETS:
        source = old['datasets'][ds]; cfg = pr['dataset_configs'][ds]
        index = build_context_index(read(local(cfg['tables_path'])), read(local(cfg['registry_path']), True),
                                    read(local(cfg['document_manifest_path'])))
        cases = {}; context_cache = {}
        for q in source['questions']:
            require(set(q) == {'qa_id', 'question'}, 'inference projection fields')
            case = source['cases'][q['qa_id']]; p = copy.deepcopy(case['prepared'])
            p['source_context_states'] = source_contexts(p, index, context_cache)
            bodies = {'source_id': build_id_request(p), 'source_decimal': build_decimal_request(p)}
            for body in bodies.values():
                decoder = body['generationConfig']['responseFormat']['text']
                decoder['schema'] = provider_schema(decoder['schema'])
            require(bodies['source_id']['contents'] == bodies['source_decimal']['contents'] ==
                case['request_bodies']['plain']['contents'], 'input user payload changed')
            tokens = {arm: math.ceil(1.5 * sum(len(encoding.encode(part['text'])) for group in
                [body['systemInstruction'], *body['contents']] for part in group['parts'])) for arm, body in bodies.items()}
            estimates.extend(tokens.values())
            cases[q['qa_id']] = {'question': q['question'], 'prepared': p, 'hits': copy.deepcopy(case['hits']),
                'request_bodies': bodies, 'request_sha256': {a: canonical_hash(b) for a, b in bodies.items()},
                'input_token_estimates': tokens}
        datasets[ds] = {'questions': copy.deepcopy(source['questions']), 'cases': cases,
            'source_document_id': source['source_document_id'], 'pdf': copy.deepcopy(source['pdf'])}
    inputs = dict(pr['input_pins'])
    inputs.update(pin_files([SOURCE / name for name in ('prediction_lock.json', 'prepared.json', 'preregistration.json',
        'prepared_lock.json', 'postlock_integrity_verification_v1.json')]))
    code = dict(pr['code_pins'])
    code.update(pin_files([OWN / 'scripts' / name for name in NEW_DEPENDENCIES]))
    out.mkdir()
    write(out / 'preregistration.json', {'created_at': now(), 'policy': POLICY, 'transport': TRANSPORT_POLICY,
        'source_prediction_lock_sha256': SOURCE_LOCK, 'source_retrieval_lock_sha256': RETRIEVAL_LOCK,
        'input_pins': inputs, 'code_pins': code, 'frozen_package_pins': frozen_pins,
        'dataset_configs': pr['dataset_configs'], 'Gold_content_reads': 0,
        'input_token_estimate_range': [min(estimates), max(estimates)],
        'both_output_contracts_pinned_before_any_new_generation': True,
        'provider_decoder_projection': 'BOUND_KEYWORDS_REMOVED_AFTER_SYNTHETIC_400_200_FULL_APPLICATION_VALIDATOR_UNCHANGED',
        'human_source_policy_applies_to_evaluation_only': 'STRICT_LITERAL_NOTE_SOURCE_WHEN_QUESTION_REQUIRES_IT',
        'prior_model_outcomes_not_in_new_inference_input': True})
    write(out / 'prepared.json', {'datasets': datasets})
    write(out / 'prepare_access_log.json', {'Gold_content_reads': 0, 'new_API_calls': 0,
        'source_run': str(SOURCE), 'old_answers_decoded': False, 'new_retrieval': False,
        'context_witnesses_restricted_to_actual_input': True, 'FPT_opened': False})
    write(out / 'prepared_lock.json', {'PREPARED_INPUTS_LOCKED': True, 'qa_count': 150, 'arm_records': 300,
        'artifact_pins': artifact_pins(out)})
    return {'status': 'PREPARED_BOTH_SOURCE_CONTRACTS_BEFORE_API', 'qa_count': 150, 'arms': list(ARMS),
            'token_estimate_range': [min(estimates), max(estimates)]}


def load(output):
    out = boundary(output); lock = read(out / 'prepared_lock.json')
    require(lock.get('PREPARED_INPUTS_LOCKED') and lock.get('arm_records') == 300, 'prepare lock required')
    verify_artifacts(out, lock['artifact_pins']); pr = read(out / 'preregistration.json')
    require(pr['policy'] == POLICY and pr['transport'] == TRANSPORT_POLICY, 'policy drift')
    verify_path_pins(pr['input_pins']); verify_path_pins(pr['code_pins'])
    for name, digest in pr['frozen_package_pins'].items():
        require(sha(PROJECT / 'finagent_final' / name) == digest, 'frozen drift')
    return out, pr, read(out / 'prepared.json')


def terminal_application(item, case, transport_result):
    row = {**item, 'question': case['question'], 'request_sha256': case['request_sha256'][item['arm']],
        'context_sha256': case['prepared']['context_sha256'], 'transport_result': copy.deepcopy(transport_result),
        'content_semantic_verdict': None, 'human_review_required': True, 'automatic_release_authorized': False}
    if transport_result.get('status') != 'RESPONSE_COMPLETE':
        return {**row, 'status': 'OPERATIONAL_ERROR', 'answer_text': '', 'citations': [],
                'error_type': transport_result.get('error_type', transport_result.get('status'))}
    if item['arm'] == 'source_id':
        from source_id_contract_v1 import parse_id_answer
        parsed = parse_id_answer(transport_result.get('text', ''), case['prepared'])
    else:
        from source_decimal_contract_v1 import parse_decimal_answer
        parsed = parse_decimal_answer(transport_result.get('text', ''), case['prepared'])
    return {**row, **parsed}


def persist_checkpoint(path, value):
    path = Path(path)
    if path.exists():
        saved = read(path); require(saved == value, 'checkpoint differs from immutable provider terminal')
        return saved
    write(path, value)
    return value


def transport_folder(out):
    return Path(out) / 'transport'


def live(output, arm):
    from dotenv import dotenv_values
    from source_decimal_contract_v1 import load_verified_decimal_backend
    out, pr, data = load(output); require(arm in ARMS, 'unknown arm')
    attempt = out / arm
    require(not (attempt / 'prediction_lock.json').exists(), 'arm already locked; no requery')
    # Load exact code and secret before the generation allowlist; no Gold source is decoded.
    load_verified_decimal_backend(); ssl.create_default_context()
    import requests
    secret = os.environ.get('GEMINI_API_KEY') or dotenv_values(PROJECT / 'finagent_final/.env').get('GEMINI_API_KEY')
    require(isinstance(secret, str) and bool(secret.strip()), 'secret missing')
    attempt.mkdir(exist_ok=True)
    allowed = list(pr['input_pins']) + list(pr['code_pins']) + [str(p) for p in out.rglob('*') if p.is_file()]
    guard = GenerationGuard(out, allowed, [c['gold_path'] for c in pr['dataset_configs'].values()])
    session = requests.Session(); session.trust_env = False
    guard.install()
    try:
        transport = PersistentGeminiTransport(secret, transport_folder(out), TRANSPORT_POLICY, guard=guard, session=session)
        rows = []
        for item in matrix_records(data, arm):
            case = data['datasets'][item['dataset']]['cases'][item['qa_id']]
            terminal = transport.load_or_run(case['request_bodies'][arm], item['record_id'], case['input_token_estimates'][arm])
            row = terminal_application(item, case, terminal)
            rows.append(persist_checkpoint(attempt / 'checkpoints' / (item['record_id'] + '.json'), row))
        validate_matrix(rows, data, arm)
        require(guard.gold_reads == 0 and guard.denied == [], 'generation isolation denied events')
        verify_path_pins(pr['input_pins']); verify_path_pins(pr['code_pins'])
        write(attempt / 'terminal_outcomes.jsonl', rows, True)
        write(attempt / 'access_log.json', {'Gold_content_reads': guard.gold_reads, 'denied_events': guard.denied,
            'events': guard.events, 'FPT_opened': False, 'scope': 'PYTHON_ALLOWLIST_NOT_OS_SANDBOX'})
        write(attempt / 'prediction_lock.json', {'PREDICTIONS_LOCKED': True, 'qa_count': 150, 'arm': arm,
            'created_at': now(), 'Gold_content_reads': 0, 'suite_sha256': sha(out / 'prepared_lock.json'),
            'actual_model_version': transport.state['actual_model_version'], 'all_failures_retained': True,
            'selective_rerun': False, 'artifact_pins': artifact_pins(attempt),
            'shared_transport_prefix_pins': artifact_pins(transport_folder(out))})
        return {'status': 'ARM150_LOCKED_NOT_ANSWER_QUALITY_PASS', 'arm': arm, 'qa_count': 150}
    except BaseException as exc:
        write(attempt / 'stops' / ('stop_' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ') + '.json'),
            {'status': 'INCOMPLETE_NOT_QUALITY_PASS', 'error_type': type(exc).__name__,
             'Gold_content_reads': guard.gold_reads, 'denied_events': guard.denied, 'preserved': True})
        raise
    finally:
        guard.active = False; session.close()


def validate_joint_locks(a, b):
    require(a.get('arm') == ARMS[0] and b.get('arm') == ARMS[1], 'joint arm mismatch')
    for lock in (a, b):
        require(lock.get('PREDICTIONS_LOCKED') and lock.get('qa_count') == 150 and
                lock.get('Gold_content_reads') == 0, 'joint needs150 each and noGold')
    require(a.get('suite_sha256') == b.get('suite_sha256') and isinstance(a.get('suite_sha256'), str), 'suite confound')
    require(a.get('actual_model_version') == b.get('actual_model_version') and
            isinstance(a.get('actual_model_version'), str), 'model confound')


def joint_lock(output):
    out, pr, data = load(output)
    require(not (out / 'prediction_lock.json').exists(), 'joint lock exists')
    locks = [read(out / arm / 'prediction_lock.json') for arm in ARMS]
    validate_joint_locks(*locks)
    require(locks[0]['suite_sha256'] == sha(out / 'prepared_lock.json'), 'joint suite anchor drift')
    rows = []; expected_transport = {}
    for arm, lock in zip(ARMS, locks):
        verify_artifacts(out / arm, lock['artifact_pins'])
        verify_artifacts(transport_folder(out), lock['shared_transport_prefix_pins'])
        arm_rows = read(out / arm / 'terminal_outcomes.jsonl', True); validate_matrix(arm_rows, data, arm)
        for item, row in zip(matrix_records(data, arm), arm_rows):
            case = data['datasets'][item['dataset']]['cases'][item['qa_id']]
            terminal = read(transport_folder(out) / 'records' / item['record_id'] / 'terminal.json')
            require(terminal['record_id'] == item['record_id'] and
                terminal['request_sha256'] == case['request_sha256'][arm], 'terminal request identity drift')
            require(row == read(out / arm / 'checkpoints' / (item['record_id'] + '.json')) ==
                    terminal_application(item, case, terminal), 'joint deterministic terminal parity')
            expected_transport[item['record_id']] = {'body': case['request_bodies'][arm],
                'request_sha256': case['request_sha256'][arm],
                'input_token_estimate': case['input_token_estimates'][arm], 'terminal': terminal}
        rows.extend(arm_rows)
    from verify_citation_answer_run_v1 import verify_transport
    transport_receipt = verify_transport(transport_folder(out), expected_transport, TRANSPORT_POLICY)
    write(out / 'transport_verification.json', transport_receipt)
    write(out / 'terminal_outcomes.jsonl', rows, True)
    write(out / 'prediction_lock.json', {'PREDICTIONS_LOCKED': True, 'all300_before_new_Gold_evaluation': True,
        'qa_count': 150, 'arm_records': 300, 'created_at': now(), 'Gold_content_reads': 0,
        'source_prediction_lock_sha256': SOURCE_LOCK, 'new_retrieval': False,
        'actual_model_version': locks[0]['actual_model_version'], 'selective_rerun': False,
        'prepared_lock_sha256': sha(out / 'prepared_lock.json'), 'artifact_pins': artifact_pins(out)})
    return {'status': 'SOURCE_ID_DECIMAL300_LOCKED_NOT_QUALITY_PASS', 'qa_count': 150, 'arm_records': 300}


def main():
    p = argparse.ArgumentParser(description=__doc__); p.add_argument('--output', required=True)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument('--prepare', action='store_true'); g.add_argument('--live', action='store_true')
    g.add_argument('--joint-lock', action='store_true')
    p.add_argument('--arm', choices=(*ARMS, 'all'))
    args = p.parse_args()
    if args.prepare: result = prepare(args.output)
    elif args.joint_lock: result = joint_lock(args.output)
    else:
        require(args.arm is not None, '--live needs --arm')
        if args.arm == 'all':
            results = []
            for arm in ARMS:
                if not (boundary(args.output) / arm / 'prediction_lock.json').exists():
                    results.append(live(args.output, arm))
            result = {'arms': results, 'joint': joint_lock(args.output)}
        else: result = live(args.output, args.arm)
    print(json.dumps(result, ensure_ascii=True))


if __name__ == '__main__':
    main()
