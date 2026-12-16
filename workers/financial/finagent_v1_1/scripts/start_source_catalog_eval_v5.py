"""Detached sealed evaluation, ephemeral authorized credential and V10 restoration."""
from __future__ import annotations

from datetime import datetime, timezone
import argparse
import getpass
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import warnings

import run_source_catalog_eval_v5 as scientific

ROOT, OUTPUT = scientific.ROOT, scientific.RUN_ROOT


def status():
    token = json.loads((ROOT / '.runtime_cache/pilot_a_v1/demo_access.json').read_text(encoding='utf8'))['api_key']
    conn = http.client.HTTPConnection('127.0.0.1', 8788, timeout=5)
    try:
        conn.request('GET', '/v1/runtime/status', headers={'Authorization': 'Bearer ' + token})
        response = conn.getresponse()
        scientific.check(response.status == 200, 'V10 runtime inaccessible')
        return json.loads(response.read())
    finally:
        conn.close()


def append(data):
    with (OUTPUT / 'execution_journal.jsonl').open('a', encoding='utf8') as stream:
        stream.write(json.dumps(data, ensure_ascii=False, allow_nan=False) + '\n')
        stream.flush()
        os.fsync(stream.fileno())


def worker():
    cohorts = scientific.load_cases()
    reg = scientific.verify_registration(cohorts)
    scientific.check(not (OUTPUT / 'live_attempt_001').exists(), 'attempt exists; no selective resume')
    scientific.check((OUTPUT / 'execution_authorization.json').exists(), 'missing operational preflight')
    authorization = scientific.read(OUTPUT / 'execution_authorization.json')
    scientific.check(authorization['preregistration_sha256'] == scientific.file_hash(scientific.PREREG)
        and authorization['maximum_provider_attempts'] == reg['provider_policy']['max_calls'] == scientific.runtime.MAX_PROVIDER_ATTEMPTS
        and authorization.get('unknown_remaining_quota') is True,
        'operational authorization does not match the sealed C5 experiment')
    identity = {'pid': os.getpid(), 'boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                'start_ticks': Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()[19],
                'started_at': scientific.iso(), 'script_sha256': scientific.file_hash(__file__)}
    scientific.exclusive(OUTPUT / 'worker_identity.json', identity)
    stop = threading.Event()

    def heartbeat():
        while not stop.wait(15):
            append({'event': 'HEARTBEAT', 'at': scientific.iso(), **identity})

    threading.Thread(target=heartbeat, daemon=True).start()
    base_call = scientific.c2.call

    def call(client, method, route, body=None):
        append({'event': 'APP_STAGE_STARTED', 'at': scientific.iso(), 'method': method, 'route': route, 'body': body})
        result = base_call(client, method, route, body)
        append({'event': 'APP_STAGE_COMPLETED', 'at': scientific.iso(), 'result': result})
        return result

    visit = scientific.clone(scientific.visit, {'call': call})
    base_pair = scientific.create_pair

    def create_pair(attempt, secret):
        append({'event': 'CREATING_PAIRED_RUNTIME', 'at': scientific.iso()})
        pair = base_pair(attempt, secret)
        append({'event': 'PAIRED_RUNTIME_READY', 'at': scientific.iso()})
        return pair

    run = scientific.clone(scientific.c2.run, {'RUN_ROOT': OUTPUT, 'CASES': scientific.CASES,
        'PREREG': scientific.PREREG, 'VERSION': scientific.VERSION, 'create_pair': create_pair,
        'pins': scientific.pins, 'visit': visit})
    code, restore = 1, False
    try:
        current = status()
        scientific.check(current['model_state'] == 'READY' and not current['generation_busy'], 'V10 must be idle READY')
        from stop_candidate_a_dialogue_pilot_v1 import inspect_or_stop
        stopped, stop_code = inspect_or_stop(stop=True, wait_seconds=30)
        append({'event': 'V10_STOP_RESULT', 'at': scientific.iso(), 'result': stopped})
        # A SIGTERM may have succeeded even if the process exceeds the first
        # grace period. Retain restoration responsibility in that case.
        restore = bool(stopped.get('signaled_pids')) or stop_code == 0
        scientific.check(stop_code == 0, 'V10 stop failed')
        run(cohorts, scientific.read(OUTPUT / 'execution_authorization.json'), reg)
        code = 0
    except BaseException as error:
        append({'event': 'EVALUATION_ERROR', 'at': scientific.iso(), 'error_type': type(error).__name__})
    finally:
        os.environ.pop('GEMINI_API_KEY', None)
        if restore:
            from stop_candidate_a_dialogue_pilot_v1 import candidates
            deadline = time.monotonic() + 120
            # No new owner while the old process is still releasing its GPU.
            while candidates() and time.monotonic() < deadline:
                time.sleep(1)
            if candidates() or scientific.c2.pilot_listener_active():
                append({'event': 'V10_RESTORATION_DEFERRED_EXISTING_OWNER', 'at': scientific.iso()})
                scientific.exclusive(OUTPUT / 'worker_terminal.json', {'exit_code': 2,
                    'finished_at': scientific.iso(), 'restoration_needs_inspection': True,
                    'prediction_lock_present': (OUTPUT / 'live_attempt_001/predictions_lock.json').exists()})
                stop.set()
                return 2
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
            cache = ROOT / '.runtime_cache/pilot_a_v1'
            with (cache / ('stdout_source_catalog_v5_restore_' + stamp + '.log')).open('xb') as out, (
                    cache / ('stderr_source_catalog_v5_restore_' + stamp + '.log')).open('xb') as err:
                child = subprocess.Popen([sys.executable, '-B', '-m', 'finagent_pilot_dialogue', '--config',
                    str(ROOT / 'configs/pilot_a_dialogue.local.json'), '--local-demo'], cwd=ROOT,
                    stdin=subprocess.DEVNULL, stdout=out, stderr=err, env=dict(os.environ), start_new_session=True)
            append({'event': 'V10_RESTORATION_LAUNCHED', 'at': scientific.iso(), 'pid': child.pid})
        stop.set()
        scientific.exclusive(OUTPUT / 'worker_terminal.json', {'exit_code': code, 'finished_at': scientific.iso(),
            'prediction_lock_present': (OUTPUT / 'live_attempt_001/predictions_lock.json').exists()})
    return code


def start():
    cohorts = scientific.load_cases()
    reg = scientific.verify_registration(cohorts)
    scientific.check(not (OUTPUT / 'execution_authorization.json').exists(), 'execution already registered')
    state = status()
    scientific.check(state['model_state'] == 'READY' and not state['generation_busy'], 'V10 must be idle READY')
    prior = scientific.LAST_COMPLETED_CREDENTIAL_LOCK
    previous = scientific.read(prior)
    scientific.check(previous['status'] == 'LOCKED_STATEMENT_INTEGRATED_PAIRED_OUTCOMES' and
        previous['preregistration_sha256'] == scientific.file_hash(scientific.c4.PREREG) and
        previous['provider_state']['fatal_provider_status'] is None, 'last completed credential lock invalid')
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        key = getpass.getpass('Authorized experiment Gemini credential (hidden): ').strip()
    scientific.check(key and key.isascii() and not any(ch.isspace() for ch in key), 'invalid credential shape')
    scientific.exclusive(OUTPUT / 'execution_authorization.json', {
        'status': 'AUTHORIZED_SEALED_EXPERIMENT_WITH_UNKNOWN_REMAINING_QUOTA', 'created_at': scientific.iso(),
        'preregistration_sha256': scientific.file_hash(scientific.PREREG),
        'credential_basis': 'Existing explicit user authorization; supplied ephemerally for this experiment.',
        'credential_project_identity_verified': False,
        'last_provider_lock_sha256': scientific.file_hash(prior), 'quota_remaining_verified': False,
        'unknown_remaining_quota': True,
        'prior_success_is_not_remaining_quota_evidence': True,
        'maximum_provider_attempts': reg['provider_policy']['max_calls'],
        'retired_static_cooldown_is_not_current_credential_evidence': True,
        'stop_on_new_provider_fatal': True, 'credential_rotation': False,
        'all_outcomes_retained': True, 'semantic_retry': False, 'automatic_release': False})
    env = dict(os.environ, GEMINI_API_KEY=key)
    del key
    with (OUTPUT / 'stdout.log').open('xb') as out, (OUTPUT / 'stderr.log').open('xb') as err:
        process = subprocess.Popen([sys.executable, '-B', str(Path(__file__).resolve()), '--worker'],
            cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err, start_new_session=True)
    env.pop('GEMINI_API_KEY', None)
    print(json.dumps({'status': 'DETACHED_SOURCE_CATALOG_V5_STARTED', 'pid': process.pid,
                      'preregistration_sha256': scientific.file_hash(scientific.PREREG)}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--worker', action='store_true')
    args = parser.parse_args()
    sys.exit(worker() if args.worker else start())
