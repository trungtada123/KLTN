"""M2/A: immutable 150 inputs, source-ID contract, durable bounded API epochs.

No retrieval, Decimal, model fallback, semantic retry, Gold or FPT access.
An epoch can continue after interruption; completed records are never POSTed again.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import ssl
import sys
import time

OWN = Path(__file__).resolve().parents[1]
PROJECT = OWN.parent
sys.dont_write_bytecode = True
for folder in (OWN, OWN / 'scripts', OWN / 'src'):
    sys.path.insert(0, str(folder))

from citation_transport_v1 import (PersistentGeminiTransport, BudgetStop,
    FatalProviderError, FatalModelConfound, canonical_hash)
from run_citation_answer_v1 import GenerationGuard
from run_source_id_decimal_v1 import terminal_application
from run_context_retrieval_experiment_v1 import read, write, sha, artifact_pins, verify_artifacts, local
from verify_citation_answer_run_v1 import verify_transport

INPUT = OWN / 'runs/m2_inputs_20261031_a'
INPUT_LOCK_SHA = '252109c6913c726bf18df4ffc71b1e8f0cc4ba2294b73c3635f3bde02f52b8a7'
PROTOCOL = OWN / 'docs/m2_source_id_generation_protocol_20261031.md'
DATASETS = ('sawaco_dev', 'acb_dev2', 'hpg_dev3')
TRANSPORT = {'model': 'gemini-3.5-flash-lite', 'max_calls': 100,
    'external_discovery_call_reservation': 0, 'max_wall_seconds': 5400,
    'min_interval_seconds': 6.5, 'requests_per_60_seconds': 10,
    'input_tokens_per_60_seconds': 180000, 'max_attempts': 2, 'request_timeout_seconds': 120}
POLICY = {'classification': 'M2_A_SOURCE_ID_LIVE_WITH_PREREGISTERED_TRANSPORT_EPOCHS',
    'qa_count': 150, 'arm_records': 150, 'arm': 'source_id', 'transport': TRANSPORT,
    'epoch_max_logical_records': 50, 'global_http_call_cap': 300,
    'epoch_gap_seconds_min': 60, 'execution_order': 'ROUND_ROBIN_DATASET_PER_QA_INDEX',
    'report_order': 'CANONICAL_INPUT_RECORDS_DATASET_THEN_QA',
    'epoch_rollover': 'FULLY_TERMINAL_OR_EXPIRED_WITH_ONLY_NEVER_POSTED_REMAINDER',
    'retain_all_errors_and_abstentions': True, 'selective_requery': False,
    'model_fallback': False, 'key_rotation': False, 'Gold_in_inference': False,
    'new_retrieval': False, 'FPT_opened': False, 'production_promoted': False}
DEPENDENCIES = ('run_m2_source_id_v1.py', 'citation_transport_v1.py',
    'run_citation_answer_v1.py', 'run_source_id_decimal_v1.py', 'source_id_contract_v1.py',
    'source_provider_schema_v1.py', 'verify_citation_answer_run_v1.py',
    'run_context_retrieval_experiment_v1.py', 'source_decimal_contract_v1.py',
    'run_pool_metadata_revision_v2.py', 'run_pool_rerank_experiment.py', 'citation_contract_v1.py')


def require(condition, message):
    if not condition:
        raise ValueError('M2_SOURCE_ID: ' + message)


def now():
    return datetime.now(timezone.utc).isoformat()


def boundary(output):
    out = local(output)
    require(out.parent == OWN / 'runs' and out.name.startswith('m2_source_id_'), 'dedicated output boundary')
    return out


def verify_paths(pins):
    for name, expected in pins.items():
        require(sha(local(name)) == expected, 'registered input/code drift: ' + str(name))


def canonical_records(data):
    result = []
    require(tuple(data['datasets']) == DATASETS, 'dataset order/count')
    for ds in DATASETS:
        qs = data['datasets'][ds]['questions']
        require(len(qs) == 50 and len({q['qa_id'] for q in qs}) == 50, '50 unique question IDs')
        for q in qs:
            require(set(q) == {'qa_id', 'question'}, 'questions-only projection')
            result.append({'record_id': f'a_source_id_{len(result)+1:04d}',
                           'dataset': ds, 'qa_id': q['qa_id'], 'arm': 'source_id'})
    return result


def execution_records(data):
    rows = canonical_records(data)
    by = {(r['dataset'], r['qa_id']): r for r in rows}
    return [by[ds, data['datasets'][ds]['questions'][i]['qa_id']]
            for i in range(50) for ds in DATASETS]


def case_for(data, item):
    return data['datasets'][item['dataset']]['cases'][item['qa_id']]


def validate_case(item, case):
    body = case['request_bodies']['source_id']
    require(case['request_sha256']['source_id'] == canonical_hash(body), 'request body drift')
    require(body['generationConfig']['temperature'] == 0
            and body['generationConfig']['maxOutputTokens'] == 2048, 'generation config drift')
    require(type(case['input_token_estimates']['source_id']) is int
            and 0 < case['input_token_estimates']['source_id'] <= 180000, 'input token estimate invalid')
    p = case['prepared']
    require(p['qa_id'] == item['qa_id']
            and p['original_top5_content_and_order_preserved'], 'prepared identity/content drift')
    require(len(case['hits']) == 5 and [x['rank'] for x in case['hits']] == [1, 2, 3, 4, 5], 'Top5 prefix')


def register(output):
    out = boundary(output)
    require(not out.exists(), 'preserve existing attempt')
    require(sha(INPUT / 'prepared_lock.json') == INPUT_LOCK_SHA, 'M2 input lock drift')
    lock = read(INPUT / 'prepared_lock.json')
    require(lock['PREPARED_INPUTS_LOCKED'] and lock['qa_count'] == lock['arm_records'] == 150, 'full150 prepared required')
    verify_artifacts(INPUT, lock['artifact_pins'])
    source_pr = read(INPUT / 'preregistration.json')
    verify_paths(source_pr['input_pins'])
    data = read(INPUT / 'prepared.json')
    rows = canonical_records(data)
    require(read(INPUT / 'records.jsonl', True) == rows, 'prepared canonical matrix differs')
    for item in rows:
        validate_case(item, case_for(data, item))
    code = {str(OWN / 'scripts' / name): sha(OWN / 'scripts' / name) for name in DEPENDENCIES}
    code[str(PROTOCOL)] = sha(PROTOCOL)
    inputs = dict(source_pr['input_pins'])
    inputs.update({str(INPUT / name): value for name, value in lock['artifact_pins'].items()})
    inputs[str(INPUT / 'prepared_lock.json')] = INPUT_LOCK_SHA
    out.mkdir()
    write(out / 'preregistration.json', {'created_at': now(), 'policy': POLICY,
          'source_input_run': str(INPUT), 'source_prepared_lock_sha256': INPUT_LOCK_SHA,
          'source_input_lock_sha256': INPUT_LOCK_SHA,
          'input_pins': inputs, 'code_pins': code, 'protocol_sha256': sha(PROTOCOL),
          'dataset_configs': source_pr['dataset_configs'],
          'frozen_package_pins': source_pr['frozen_package_pins'],
          'prior_DEV_target_exposure': True, 'human_quality_thresholds_approved': False,
          'human_output_acceptance': False, 'HPG_human_review_pending': True,
          'Gold_content_reads': 0, 'FPT_opened': False})
    write(out / 'execution_order.jsonl', execution_records(data), True)
    write(out / 'registration_lock.json', {'REGISTERED': True, 'qa_count': 150,
          'artifact_pins': artifact_pins(out), 'created_at': now()})
    return {'status': 'M2_A_REGISTERED_NOT_PREDICTED', 'qa_count': 150,
            'registration_lock_sha256': sha(out / 'registration_lock.json'), 'API_calls': 0}


def load(output):
    out = boundary(output)
    lock = read(out / 'registration_lock.json')
    require(lock['REGISTERED'] and lock['qa_count'] == 150, 'registration required')
    verify_artifacts(out, lock['artifact_pins'])
    pr = read(out / 'preregistration.json')
    require(pr['policy'] == POLICY and pr['protocol_sha256'] == sha(PROTOCOL), 'registered policy drift')
    require(pr['source_input_run'] == str(INPUT) and pr['source_prepared_lock_sha256'] == INPUT_LOCK_SHA
            and sha(INPUT / 'prepared_lock.json') == INPUT_LOCK_SHA, 'input registration drift')
    verify_paths(pr['input_pins'])
    verify_paths(pr['code_pins'])
    return out, pr, read(INPUT / 'prepared.json')


def preflight(output):
    out, pr, data = load(output)
    for item in canonical_records(data):
        validate_case(item, case_for(data, item))
    require(read(out / 'execution_order.jsonl', True) == execution_records(data), 'execution order drift')
    return {'status': 'PASS_M2_A_PREFLIGHT_NOT_PREDICTIONS', 'qa_count': 150,
            'global_http_call_cap': 300, 'epoch_max_records': 50, 'Gold_content_reads': 0, 'API_calls': 0}


def epoch_infos(out):
    root = out / 'epochs'
    folders = sorted(p for p in root.glob('epoch_*') if p.is_dir()) if root.exists() else []
    require([p.name for p in folders] == [f'epoch_{i:03d}' for i in range(1, len(folders)+1)], 'epoch sequence drift')
    result = []
    for folder in folders:
        meta = read(folder / 'epoch_registration.json')
        require(meta['epoch_index'] == len(result)+1 and len(meta['record_ids']) <= 50
                and meta['transport_policy'] == TRANSPORT, 'epoch registration differs')
        states = sorted((folder / 'transport/states').glob('state_*.json'))
        state = read(states[-1])['state'] if states else None
        result.append({'folder': folder, 'registration': meta, 'state': state})
    return result


def scan_records(out, data):
    allowed = {r['record_id']: r for r in canonical_records(data)}
    owners, terminals, starts, versions = {}, {}, [], set()
    last_end, cooldown, fatal = 0., 0., None
    infos = epoch_infos(out)
    for e in infos:
        folder, meta, state = e['folder'], e['registration'], e['state']
        if state:
            fatal = fatal or state.get('fatal_provider_status')
            cooldown = max(cooldown, state.get('cooldown_until_epoch', 0))
        for record in (folder / 'transport/records').glob('*'):
            require(record.is_dir() and record.name in allowed and record.name in meta['record_ids'], 'unregistered epoch record')
            begin = sorted(record.glob('attempt_*_started.json'))
            if begin:
                require(record.name not in owners, 'record POSTed in more than one epoch')
                owners[record.name] = folder
            for start in begin:
                row = read(start)
                require(row['record_id'] == record.name and row['requested_model'] == TRANSPORT['model'], 'start identity/model drift')
                starts.append(start)
                last_end = max(last_end, row['started_epoch'])
                response = start.with_name(start.name.replace('_started', '_response'))
                if response.exists():
                    receipt = read(response)
                    last_end = max(last_end, receipt['completed_epoch'])
                    cooldown = max(cooldown, receipt.get('cooldown_until_epoch', 0))
                    if receipt.get('actual_model_version'):
                        versions.add(receipt['actual_model_version'])
                    if receipt.get('http_status') in (400, 401, 403, 404):
                        fatal = receipt['http_status']
                    if receipt.get('explicit_daily_quota_ids'):
                        fatal = 'EXPLICIT_DAILY_QUOTA'
            terminal = record / 'terminal.json'
            if terminal.exists():
                require(begin and record.name not in terminals, 'terminal missing start or duplicated')
                item, case = allowed[record.name], case_for(data, allowed[record.name])
                saved = read(terminal)
                require(saved['record_id'] == record.name
                        and saved['request_sha256'] == case['request_sha256']['source_id'], 'terminal request drift')
                terminals[record.name] = {'path': terminal, 'value': saved, 'item': item}
    require(len(starts) <= POLICY['global_http_call_cap'], 'global HTTP call cap exceeded')
    return {'epochs': infos, 'owners': owners, 'terminals': terminals, 'starts': starts,
            'versions': versions, 'last_end': last_end, 'cooldown': cooldown, 'fatal': fatal}


def choose_epoch(out, data, observed, clock=time.time):
    """No new epoch while any posted request lacks a durable terminal."""
    execution = read(out / 'execution_order.jsonl', True)
    remaining = [x['record_id'] for x in execution if x['record_id'] not in observed['terminals']]
    if not remaining:
        return None
    require(not observed['fatal'], 'persisted fatal provider status; no new epoch/key/model fallback')
    require(len(observed['versions']) <= 1, 'actual model version confound across epochs')
    epochs = observed['epochs']
    if epochs:
        last = epochs[-1]
        state = last['state']
        assigned = last['registration']['record_ids']
        incomplete = [r for r in assigned if r not in observed['terminals']]
        if incomplete and (not state or clock() < state['deadline_epoch']):
            return last['folder']
        pending_posted = [r for r in incomplete if r in observed['owners']]
        require(not pending_posted, 'expired epoch has posted nonterminal/retry; explicit operations review required')
        # A completed epoch, or expiry with only NEVER_POSTED assignments, may roll.
    require(len(observed['starts']) < POLICY['global_http_call_cap'], 'global HTTP call cap exhausted')
    folder = out / 'epochs' / f'epoch_{len(epochs)+1:03d}'
    write(folder / 'epoch_registration.json', {'epoch_index': len(epochs)+1, 'created_at': now(),
          'record_ids': remaining[:50], 'transport_policy': TRANSPORT,
          'registration_lock_sha256': sha(out / 'registration_lock.json'),
          'minimum_next_start_epoch': max(observed['last_end']+60 if epochs else 0, observed['cooldown']),
          'prior_epochs_http_calls': len(observed['starts']),
          'prior_actual_model_version': next(iter(observed['versions']), None),
          'only_never_posted_records_moved_from_expired_epoch': True})
    return folder


def save_checkpoint(out, item, case, terminal):
    row = terminal_application(item, case, terminal)
    path = out / 'checkpoints' / (item['record_id'] + '.json')
    if path.exists():
        require(read(path) == row, 'immutable checkpoint differs from provider terminal')
    else:
        write(path, row)
    return row


def _secret():
    value = os.environ.get('GEMINI_API_KEY')
    if not value:
        from dotenv import dotenv_values
        value = dotenv_values(PROJECT / 'finagent_final/.env').get('GEMINI_API_KEY')
    require(isinstance(value, str) and bool(value.strip()), 'GEMINI_API_KEY missing')
    return value.strip()


def _sleep_until(epoch, *, clock=time.time, sleep=time.sleep):
    target = read(epoch / 'epoch_registration.json')['minimum_next_start_epoch']
    while clock() < target:
        sleep(min(30., target-clock()))


def live(output, limit=50):
    require(type(limit) is int and 1 <= limit <= 50, '--limit must be 1..50 logical records')
    out, pr, data = load(output)
    require(not (out / 'prediction_lock.json').exists(), 'already locked; no requery')
    # Load code, certificate store, request stack and secret before the audit guard.
    import requests
    from source_id_contract_v1 import parse_id_answer  # preload, never Decimal backend
    ssl.create_default_context()
    session = requests.Session(); session.trust_env = False
    secret = _secret()
    observed = scan_records(out, data)
    require(len(observed['versions']) <= 1, 'actual model version confound')
    for saved in observed['terminals'].values():
        save_checkpoint(out, saved['item'], case_for(data, saved['item']), saved['value'])
    epoch = choose_epoch(out, data, observed)
    if epoch is None:
        session.close()
        return {'status': 'ALL150_TERMINAL_READY_FOR_JOINT_LOCK', 'completed': 150, 'new_API_calls': 0}
    _sleep_until(epoch)
    allowed = list(pr['input_pins']) + list(pr['code_pins']) + [str(p) for p in out.rglob('*') if p.is_file()]
    guard = GenerationGuard(out, allowed, [c['gold_path'] for c in pr['dataset_configs'].values()])
    guard.install()
    started = time.time(); invocation = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    completed = 0; error = None; transport = None
    try:
        transport = PersistentGeminiTransport(secret, epoch / 'transport', TRANSPORT, guard=guard, session=session)
        meta = read(epoch / 'epoch_registration.json')
        items = {r['record_id']: r for r in canonical_records(data)}
        for identity in meta['record_ids']:
            item = items[identity]; case = case_for(data, item)
            terminal_path = epoch / 'transport/records' / identity / 'terminal.json'
            existed = terminal_path.exists()
            total_starts = len(list((out / 'epochs').glob('epoch_*/transport/records/*/attempt_*_started.json')))
            already_started = len(list(terminal_path.parent.glob('attempt_*_started.json')))
            require(existed or total_starts + (2 - already_started) <= 300,
                    'global HTTP call cap cannot reserve remaining registered attempts')
            try:
                if not existed and not (terminal_path.parent / 'intent.json').exists():
                    # Admission before intent prevents zero-POST folders when
                    # a fresh record cannot fit the persisted epoch deadline.
                    transport._admit(case['input_token_estimates']['source_id'])
                terminal = transport.load_or_run(case['request_bodies']['source_id'], identity,
                                                case['input_token_estimates']['source_id'])
            except BaseException:
                # Fatal provider/model outcomes can be durable before helper raises.
                if terminal_path.exists():
                    save_checkpoint(out, item, case, read(terminal_path))
                raise
            row = save_checkpoint(out, item, case, terminal)
            prior_version = meta['prior_actual_model_version']
            version = terminal.get('actual_model_version')
            require(not prior_version or not version or version == prior_version, 'actual model changed across epochs')
            if not existed:
                completed += 1
                print(json.dumps({'record_id': identity, 'status': row['status'],
                      'model': version, 'elapsed_seconds': round(time.time()-started, 2),
                      'completed_this_invocation': completed}), flush=True)
            if completed >= limit:
                break
        require(guard.gold_reads == 0 and guard.denied == [], 'generation isolation violation')
        # Binary hash verification includes archived evaluation CODE, never
        # Gold content; perform it outside the generation content-read guard.
        guard.active = False
        verify_paths(pr['input_pins']); verify_paths(pr['code_pins'])
    except BaseException as exc:
        error = {'error_type': type(exc).__name__, 'error': str(exc).replace(secret, '[REDACTED_SECRET]')}
        if transport:
            state = transport.snapshot()
            error.update(provider_fatal_status=state['fatal_provider_status'],
                         cooldown_until_epoch=state['cooldown_until_epoch'],
                         epoch_deadline=state['deadline_epoch'])
        write(out / 'stops' / (invocation + '.json'), {'status': 'INCOMPLETE_M2_NOT_QUALITY_PASS',
              'created_at': now(), **error, 'Gold_content_reads': guard.gold_reads,
              'denied_events': guard.denied, 'completed_this_invocation': completed,
              'completed_errors_are_not_retried': True})
        raise
    finally:
        write(out / 'access_logs' / (invocation + '.json'), {'Gold_content_reads': guard.gold_reads,
              'denied_events': guard.denied, 'events': guard.events, 'FPT_opened': False,
              'scope': 'PYTHON_ALLOWLIST_NOT_OS_SANDBOX', 'epoch': epoch.name,
              'completed_this_invocation': completed, 'error': error})
        guard.active = False; session.close()
    final = scan_records(out, data)
    return {'status': 'M2_A_CHECKPOINT_SAVED_NOT_QUALITY_PASS', 'completed_total': len(final['terminals']),
            'completed_this_invocation': completed, 'global_HTTP_calls': len(final['starts']), 'epoch': epoch.name}


def _verify_state(out, pr, data):
    observed = scan_records(out, data)
    expected = canonical_records(data)
    require(len(observed['terminals']) == 150 and set(observed['terminals'])
            == {r['record_id'] for r in expected}, 'all150 durable provider terminals required')
    require(len(observed['versions']) == 1 and not observed['fatal'], 'fatal provider or model confound remains')
    require({p.stem for p in (out / 'checkpoints').glob('*.json')} == {r['record_id'] for r in expected},
            'exact150 checkpoint matrix required')
    rows, epochs = [], []
    for e in observed['epochs']:
        root = e['folder'] / 'transport'
        actual = {}
        zero_start_intents = []
        for record in (root / 'records').glob('*'):
            if not list(record.glob('attempt_*_started.json')):
                # Helper writes immutable intent before admission. Only allowed
                # for registered NEVER_POSTED continuation; not a prediction.
                require(not (record / 'terminal.json').exists(), 'unposted record has terminal')
                zero_start_intents.append(record.name)
                continue
            saved = observed['terminals'][record.name]
            item = saved['item']; case = case_for(data, item)
            actual[record.name] = {'body': case['request_bodies']['source_id'],
                'request_sha256': case['request_sha256']['source_id'],
                'input_token_estimate': case['input_token_estimates']['source_id'], 'terminal': saved['value']}
        # The legacy verifier requires exact folder membership. Zero-start
        # intent folders remain visible and are checked here without mutation.
        if zero_start_intents:
            require(e is not observed['epochs'][-1], 'unposted remainder remains in latest epoch')
            require(e['state'] and time.time() >= e['state']['deadline_epoch'], 'unposted move before genuine epoch expiry')
            # No partial-journal waiver: verify exact nonempty transport in a
            # separate future operations reviewer if this uncommon branch occurs.
            raise ValueError('M2_SOURCE_ID: completed continuation has zero-start intents; dedicated integrity review required')
        if actual:
            epochs.append({'epoch': e['folder'].name,
                           'transport': verify_transport(root, actual, TRANSPORT)})
    for item in expected:
        saved = observed['terminals'][item['record_id']]
        case = case_for(data, item)
        rebuilt = terminal_application(item, case, saved['value'])
        require(read(out / 'checkpoints' / (item['record_id'] + '.json')) == rebuilt,
                'checkpoint application differs from immutable terminal')
        rows.append(rebuilt)
    logs = sorted((out / 'access_logs').glob('*.json'))
    require(bool(logs), 'generation access logs required')
    for p in logs:
        log = read(p)
        require(log['Gold_content_reads'] == 0 and not log['denied_events']
                and log['FPT_opened'] is False, 'access log isolation failure')
    return rows, {'status': 'PASS_M2_A_RUNTIME_AND_SOURCE_ID_INTEGRITY_NOT_SEMANTIC_ACCEPTANCE',
                  'qa_count': 150, 'global_HTTP_calls': len(observed['starts']),
                  'actual_model_version': next(iter(observed['versions'])),
                  'epoch_receipts': epochs, 'Gold_content_reads': 0, 'FPT_opened': False,
                  'all_errors_retained': True, 'source_id_contract_unchanged': True}


def joint_lock(output):
    out, pr, data = load(output)
    require(not (out / 'prediction_lock.json').exists(), 'joint lock already exists')
    rows, integrity = _verify_state(out, pr, data)
    write(out / 'runtime_verification.json', integrity)
    write(out / 'terminal_outcomes.jsonl', rows, True)
    write(out / 'access_log.json', {'Gold_content_reads': 0, 'FPT_opened': False,
          'denied_events': [], 'invocation_logs': {p.relative_to(out).as_posix(): sha(p)
              for p in (out / 'access_logs').glob('*.json')}, 'scope': 'PYTHON_ALLOWLIST_NOT_OS_SANDBOX'})
    write(out / 'prediction_lock.json', {'PREDICTIONS_LOCKED': True, 'qa_count': 150,
          'arm_records': 150, 'all150_before_Gold_evaluation': True, 'Gold_content_reads': 0,
          'created_at': now(), 'actual_model_version': integrity['actual_model_version'],
          'registration_lock_sha256': sha(out / 'registration_lock.json'),
          'source_prepared_lock_sha256': INPUT_LOCK_SHA,
          'artifact_pins': artifact_pins(out), 'selective_requery': False})
    return {'status': 'M2_A_150_PREDICTIONS_LOCKED_NOT_ANSWER_QUALITY_PASS', 'qa_count': 150,
            'prediction_lock_sha256': sha(out / 'prediction_lock.json')}


def verify_completed(output):
    """Public postlock verifier for review adapter; pure local reads, no Gold/API."""
    out, pr, data = load(output)
    lock = read(out / 'prediction_lock.json')
    require(lock.get('PREDICTIONS_LOCKED') is True and lock.get('qa_count') == lock.get('arm_records') == 150
            and lock.get('Gold_content_reads') == 0 and lock.get('all150_before_Gold_evaluation') is True,
            'full150 joint prediction lock required')
    require(lock['registration_lock_sha256'] == sha(out / 'registration_lock.json')
            and lock['source_prepared_lock_sha256'] == INPUT_LOCK_SHA, 'joint lock chain drift')
    verify_artifacts(out, lock['artifact_pins'])
    rows, integrity = _verify_state(out, pr, data)
    require(read(out / 'terminal_outcomes.jsonl', True) == rows, 'joint outcome parity drift')
    require(read(out / 'runtime_verification.json') == integrity, 'runtime verification drift')
    return {'pr': pr, 'data': data, 'prepared': data, 'rows': rows, 'outcomes': rows,
            'status': 'PASS_M2_A_COMPLETED_VERIFICATION',
            'lock': lock, 'prediction_lock': lock, 'lock_sha256': sha(out / 'prediction_lock.json'),
            'integrity': integrity, 'verification': integrity}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True)
    action = parser.add_mutually_exclusive_group(required=True)
    for stage in ('register', 'preflight', 'live', 'joint-lock', 'verify'):
        action.add_argument('--' + stage, action='store_true')
    parser.add_argument('--limit', type=int, default=50)
    args = parser.parse_args()
    if args.register: result = register(args.output)
    elif args.preflight: result = preflight(args.output)
    elif args.live: result = live(args.output, args.limit)
    elif args.joint_lock: result = joint_lock(args.output)
    else:
        result = verify_completed(args.output)['integrity']
    print(json.dumps(result, ensure_ascii=True))
