"""Full operational restart of the sealed pair; no selective question replay."""
import argparse
from datetime import datetime, timezone
from functools import wraps
import getpass
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import FunctionType
import warnings

import run_statement_context_eval_v2 as scientific
import finagent_pilot_context.runtime as runtime


ROOT = scientific.ROOT
ORIGINAL = scientific.RUN_ROOT
OUTPUT = ORIGINAL / 'operational_restart_002'


def check(condition, text):
    if not condition:
        raise ValueError(text)


def append(path, value):
    with path.open('a', encoding='utf8') as f:
        f.write(json.dumps(value, ensure_ascii=False, allow_nan=False) + '\n')
        f.flush()
        os.fsync(f.fileno())


def status():
    credential = json.loads((ROOT / '.runtime_cache/pilot_a_v1/demo_access.json').read_text(encoding='utf8'))['api_key']
    conn = http.client.HTTPConnection('127.0.0.1', 8788, timeout=5)
    try:
        conn.request('GET', '/v1/runtime/status', headers={'Authorization': 'Bearer ' + credential})
        response = conn.getresponse()
        check(response.status == 200, 'V10 runtime not accessible')
        return json.loads(response.read())
    finally:
        conn.close()


def clone(fn, replacements):
    value = FunctionType(fn.__code__, {**fn.__globals__, **replacements}, fn.__name__, fn.__defaults__, fn.__closure__)
    value.__kwdefaults__ = fn.__kwdefaults__
    return value


def worker():
    cohorts = scientific.load_cases()
    reg = scientific.verify_registration(cohorts)
    log = OUTPUT / 'execution_journal.jsonl'
    check((OUTPUT / 'operational_addendum.json').exists(), 'restart not registered')
    check(not (OUTPUT / 'live_attempt_001').exists(), 'restart already began; no re-entry')
    boot_id = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    start_ticks = Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()[19]
    scientific.exclusive(OUTPUT / 'worker_identity.json', {'pid': os.getpid(), 'boot_id': boot_id, 'start_ticks': start_ticks,
        'argv': sys.argv, 'script_sha256': scientific.file_hash(__file__), 'started_at': scientific.iso()})
    stop = threading.Event()

    def heartbeat():
        while not stop.wait(15):
            append(log, {'event': 'HEARTBEAT', 'at': scientific.iso(), 'pid': os.getpid(), 'boot_id': boot_id})

    thread = threading.Thread(target=heartbeat, daemon=True)
    thread.start()
    restart_gate = scientific.read(OUTPUT / 'operational_addendum.json')
    create_pair = clone(runtime.create_pair, {'RUN_ROOT': OUTPUT})

    def call(client, method, route, body=None):
        append(log, {'event': 'APP_STAGE_STARTED', 'at': scientific.iso(), 'method': method, 'route': route,
                     'body': body})
        result = scientific.call(client, method, route, body)
        append(log, {'event': 'APP_STAGE_COMPLETED', 'at': scientific.iso(), 'result': result})
        return result

    visit = clone(scientific.visit, {'call': call})

    def checked_pair(attempt, secret):
        append(log, {'event': 'CREATING_PAIRED_RUNTIME', 'at': scientific.iso()})
        pair = create_pair(attempt, secret)
        append(log, {'event': 'PAIRED_RUNTIME_READY', 'at': scientific.iso()})
        return pair

    run = clone(scientific.run, {'RUN_ROOT': OUTPUT, 'create_pair': checked_pair, 'visit': visit})
    code = 1
    must_restore = False
    try:
        state = status()
        check(state['model_state'] == 'READY' and not state['generation_busy'], 'V10 must be idle/ready')
        from stop_candidate_a_dialogue_pilot_v1 import inspect_or_stop
        stopped, stop_code = inspect_or_stop(stop=True, wait_seconds=30)
        append(log, {'event': 'V10_STOP_RESULT', 'at': scientific.iso(), 'result': stopped})
        check(stop_code == 0, 'V10 did not stop safely')
        must_restore = True
        run(cohorts, restart_gate, reg)
        code = 0
    except BaseException as exc:
        append(log, {'event': 'EVALUATION_EXITED_WITH_ERROR', 'at': scientific.iso(), 'error_type': type(exc).__name__})
    finally:
        # Never leak the supplied experiment key into the restored V10 service.
        os.environ.pop('GEMINI_API_KEY', None)
        if must_restore:
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
            cache = ROOT / '.runtime_cache/pilot_a_v1'
            with (cache / ('stdout_context_restore_' + stamp + '.log')).open('xb') as out, (
                    cache / ('stderr_context_restore_' + stamp + '.log')).open('xb') as err:
                child = subprocess.Popen([sys.executable, '-B', '-m', 'finagent_pilot_dialogue', '--config',
                    str(ROOT / 'configs/pilot_a_dialogue.local.json'), '--local-demo'], cwd=ROOT,
                    stdin=subprocess.DEVNULL, stdout=out, stderr=err, env=dict(os.environ), start_new_session=True)
            append(log, {'event': 'V10_RESTORATION_LAUNCHED', 'at': scientific.iso(), 'pid': child.pid})
        stop.set()
        scientific.exclusive(OUTPUT / 'worker_terminal.json', {'exit_code': code, 'finished_at': scientific.iso(),
            'prediction_lock_present': (OUTPUT / 'live_attempt_001/predictions_lock.json').exists()})
    return code


def start():
    cohorts = scientific.load_cases()
    reg = scientific.verify_registration(cohorts)
    interrupted = ORIGINAL / 'live_attempt_001/interruption_lock.json'
    check(scientific.read(interrupted)['status'] == 'INTERRUPTED_RUNTIME_ATTEMPT_NOT_SELECTED_FOR_QUALITY',
          'original attempt must be sealed as interrupted')
    check(not OUTPUT.exists(), 'operational restart already exists')
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        key = getpass.getpass('Same authorized Gemini credential (hidden): ').strip()
    check(key and key.isascii() and not any(c.isspace() for c in key), 'invalid credential shape')
    OUTPUT.mkdir()
    for name in ('cases.jsonl', 'source_expectations.jsonl', 'preregistration.json'):
        (OUTPUT / name).write_bytes((ORIGINAL / name).read_bytes())
    receipt = {'status': 'FULL_OPERATIONAL_RESTART_NO_CANDIDATE_OR_CASE_CHANGES', 'created_at': scientific.iso(),
        'original_interruption_lock_sha256': scientific.file_hash(interrupted),
        'preregistration_sha256': scientific.file_hash(scientific.PREREG), 'restart_script_sha256': scientific.file_hash(__file__),
        'all_case_count': sum(map(len, cohorts.values())), 'maximum_attempts': reg['provider_policy']['max_calls'],
        'quota_remaining_unverified': True, 'no_key_rotation': True,
        'reason': 'WSL process absent after runtime restart; full replacement operational attempt rather than selective retry.',
        'old_outputs_retained_and_not_scored_together': True, 'candidate_tuned_after_partial_outputs': False,
        'request_stage_journal': 'append-only fsync; all requests recorded before and after dispatch',
        'restoration': 'Worker finally launches unchanged V10, stripped of supplied key; root verifies READY afterwards.'}
    scientific.exclusive(OUTPUT / 'operational_addendum.json', receipt)
    env = dict(os.environ)
    env['GEMINI_API_KEY'] = key
    del key
    with (OUTPUT / 'stdout.log').open('xb') as out, (OUTPUT / 'stderr.log').open('xb') as err:
        process = subprocess.Popen([sys.executable, '-B', str(Path(__file__).resolve()), '--worker'],
                                   cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                   start_new_session=True)
    env.pop('GEMINI_API_KEY', None)
    print(json.dumps({'status': 'DETACHED_OPERATIONAL_RESTART_STARTED', 'pid': process.pid,
                      'receipt': str(OUTPUT / 'operational_addendum.json')}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--worker', action='store_true')
    args = parser.parse_args()
    sys.exit(worker() if args.worker else start())
