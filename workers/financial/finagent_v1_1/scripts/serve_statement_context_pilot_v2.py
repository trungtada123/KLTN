"""Gate-checked internal draft pilot; never stop the existing V10 listener.

The parent command reads a credential without echo and spawns a detached worker.
The credential exists only in the child environment/memory, never argv or disk.
Gate checks happen before prompting, reading authentication tokens, or importing
the model/application stack.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import getpass
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import warnings


ROOT = Path(__file__).resolve().parents[1]
SOURCE_RUN = ROOT / 'runs/statement_context_20261103_b'
SELECTED_RUN = SOURCE_RUN / 'operational_restart_002'
CONFIG = ROOT / 'configs/pilot_a_context.local.json'
BASELINE_CONFIG = ROOT / 'configs/pilot_a_dialogue.local.json'
VERSION = 'pilot-a-statement-context-v2'
SERVICE_ROOT = ROOT / 'runs/pilot_a_context_service_20261103_b'


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def stamp():
    return datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())


def local(value):
    require(isinstance(value, str) and value, 'invalid configured path')
    path = Path(value)
    if value.startswith('/mnt/d/experiments/finagent_v1_1/'):
        path = ROOT / value.split('/mnt/d/experiments/finagent_v1_1/', 1)[1]
    elif value.lower().startswith('d:/experiments/finagent_v1_1/'):
        path = ROOT / value.split('/', 3)[3]
    elif not path.is_absolute():
        path = ROOT / path
    path = path.resolve()
    require(path.is_relative_to(ROOT), 'configured path outside registered workspace')
    return path


def gate():
    gate_path = SELECTED_RUN / 'gate_review.json'
    require(gate_path.is_file(), 'PILOT_GATE_NOT_AVAILABLE')
    review = read(gate_path)
    require(review.get('gate') == 'PASS' and review.get('decision') == 'ELIGIBLE_INTERNAL_REVIEWED_PILOT'
            and review.get('production_approved') is False
            and review.get('criteria') and all(value is True for value in review['criteria'].values()),
            'PILOT_GATE_NOT_PASS')
    prereg_path = SOURCE_RUN / 'preregistration.json'
    prereg = read(prereg_path)
    lock_path = SELECTED_RUN / 'live_attempt_001/predictions_lock.json'
    lock = read(lock_path)
    require(lock.get('status') == 'LOCKED_STATEMENT_INTEGRATED_PAIRED_OUTCOMES'
            and sha(prereg_path) == lock.get('preregistration_sha256') == review.get('preregistration_sha256')
            and sha(SELECTED_RUN / 'preregistration.json') == sha(prereg_path), 'PILOT_PREREG_LOCK_MISMATCH')
    outcomes_path = SELECTED_RUN / 'live_attempt_001/paired_outcomes.jsonl'
    require(sha(outcomes_path) == lock.get('outcomes_sha256') == review.get('outcomes_sha256'),
            'PILOT_OUTCOME_LOCK_MISMATCH')
    require(lock.get('forbidden_read_attempts') == 0 and lock.get('Gold_reads') == 0
            and lock.get('FPT_reads') == 0 and lock.get('expectations_read_during_inference') is False,
            'PILOT_SOURCE_BOUNDARY_NOT_PROVEN')
    require(sha(SELECTED_RUN / 'cases.jsonl') == prereg['cases_sha256']
            and sha(SELECTED_RUN / 'source_expectations.jsonl') == prereg['expectations_sha256'],
            'PILOT_CASE_EXPECTATION_HASH_MISMATCH')
    for name, digest in prereg['implementation_pins'].items():
        require(sha(local(name)) == digest, 'PILOT_FROZEN_IMPLEMENTATION_DRIFT: ' + name)
    for name, digest in review['review_pins'].items():
        require(sha(SELECTED_RUN / name) == digest, 'PILOT_REVIEW_HASH_MISMATCH')
    cfg, baseline = read(CONFIG), read(BASELINE_CONFIG)
    require((cfg.get('host'), cfg.get('port'), cfg.get('shadow_only'), cfg.get('documents')) ==
            ('127.0.0.1', 8788, True, ['sawaco_dev', 'acb_dev2', 'hpg_dev3']), 'PILOT_SERVICE_SCOPE_INVALID')
    allowed_differences = {'audit_path', 'provider_path', 'inference_path'}
    require(set(cfg) == set(baseline) and all(cfg[key] == baseline[key]
            for key in cfg if key not in allowed_differences), 'PILOT_V10_POLICY_CHANGED')
    require(cfg['provider_policy'] == prereg['provider_policy'], 'PILOT_PROVIDER_POLICY_CHANGED')
    require(all(local(cfg[key]).is_relative_to(SERVICE_ROOT) for key in allowed_differences),
            'PILOT_OUTPUT_PATH_INVALID')
    return cfg, {'gate_sha256': sha(gate_path), 'prediction_lock_sha256': sha(lock_path),
                 'preregistration_sha256': sha(prereg_path), 'outcomes_sha256': sha(outcomes_path)}


def free_port():
    with socket.socket() as client:
        client.settimeout(1)
        require(client.connect_ex(('127.0.0.1', 8788)) != 0,
                'PILOT_PORT_OCCUPIED_NO_PROCESS_STOPPED')


def create_runtime(config, identity, session_dir):
    from finagent_pilot.api import ServicePolicy
    from finagent_pilot.audit import PilotSourceAudit
    from finagent_pilot.cli import local as source_path
    from finagent_pilot.provider import CandidateAProvider
    from finagent_pilot.retrieval import FrozenModelOwner
    from finagent_pilot.reviews import ReviewStore
    from finagent_pilot_dialogue.cli import credentials_for_demo
    from finagent_pilot_context.api import create_app
    from finagent_pilot_responsive.runtime import MonitoredEngine, RuntimeMonitor
    from finagent_query_dialogue import AIQuestionInterpreterConfirm
    from finagent_statement_context.engine import ContextStatementEngine

    private = local(config['runtime_root']) / 'demo_access.json'
    require(private.is_file(), 'PILOT_EXISTING_AUTHENTICATION_REQUIRED')
    credential_hash = sha(private)
    credentials, credential_source = credentials_for_demo(config, session_dir.name)
    require(credential_source == 'EXISTING_LOCAL_DEMO_ACCESS_RETAINED' and sha(private) == credential_hash,
            'PILOT_AUTHENTICATION_CHANGED')
    manifest = read(local(config['source_manifest']))
    source_paths = [source_path(path) for doc in config['documents'] for path in manifest['documents'][doc]['input_pins']]
    audit = PilotSourceAudit(session_dir / 'source_access.jsonl', source_paths=source_paths, output_root=SERVICE_ROOT)
    audit.install()
    provider = None
    try:
        secret = os.environ.pop('GEMINI_API_KEY', '')
        require(secret, 'PILOT_PROCESS_CREDENTIAL_MISSING')
        provider = CandidateAProvider(secret, local(config['provider_path']) / session_dir.name, config['provider_policy'])
        del secret
        owner = FrozenModelOwner(ROOT)
        engines = {}
        for doc in config['documents']:
            engine = ContextStatementEngine(ROOT, doc, source_manifest=local(config['source_manifest']),
                       provider=provider, model_owner=owner, output_directory=local(config['inference_path']) / doc)
            engine.title = manifest['documents'][doc]['display_name']
            engine.retrieval.prepare_index()
            engines[doc] = engine
        monitor = RuntimeMonitor()
        app = create_app({doc: MonitoredEngine(engine, monitor) for doc, engine in engines.items()}, credentials,
            audit_path=local(config['audit_path']), review_store=ReviewStore(local(config['review_path']),
            allowed_root=ROOT, max_snapshot_bytes=4_194_304), policy=ServicePolicy(**config['policy']),
            static_root=ROOT / 'static/pilot_a_v10', interpreter=AIQuestionInterpreterConfirm(provider),
            clarification_journal_path=session_dir / 'clarifications')
        app.state.runtime = monitor
        write(session_dir / 'registration.json', {'status': 'INTERNAL_REVIEWED_PILOT_CONTEXT', **identity,
              'version': VERSION, 'source_manifest_sha256': sha(local(config['source_manifest'])),
              'provider_policy': config['provider_policy'], 'config_sha256': sha(CONFIG),
              'credential_source': credential_source, 'credential_sha256': credential_hash,
              'loopback_only': True, 'human_review_required': True, 'production_approved': False})
        monitor.warmup(owner)
        require(monitor.snapshot()['model_state'] == 'READY', 'PILOT_MODEL_WARMUP_FAILED')
        write(session_dir / 'ready.json', {'status': 'READY', 'version': VERSION, 'credential_unchanged': sha(private) == credential_hash,
              'created_at': datetime.now(timezone.utc).isoformat(), 'production_approved': False})
        return app, audit, provider
    except BaseException:
        if provider is not None:
            provider.close()
        audit.close()
        raise


def worker(session_name):
    config, identity = gate()
    free_port()
    require(session_name and session_name.isascii() and session_name.replace('T', '').replace('Z', '').isdigit(),
            'PILOT_SESSION_NAME_INVALID')
    session_dir = SERVICE_ROOT / 'sessions' / session_name
    require(session_dir.is_dir(), 'PILOT_SESSION_NOT_REGISTERED')
    write(session_dir / 'worker_identity.json', {'pid': os.getpid(), 'argv': sys.argv,
          'boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
          'start_ticks': Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()[19]})
    app, audit, provider = create_runtime(config, identity, session_dir)
    import uvicorn
    try:
        uvicorn.run(app, host=config['host'], port=config['port'], access_log=False, log_level='warning')
    finally:
        audit.close()
        provider.close()


def launch():
    _, identity = gate()
    free_port()
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        secret = getpass.getpass('Authorized Gemini credential (hidden): ').strip()
    require(secret and secret.isascii() and not any(c.isspace() for c in secret), 'PILOT_CREDENTIAL_SHAPE_INVALID')
    session_name = stamp()
    session_dir = SERVICE_ROOT / 'sessions' / session_name
    session_dir.mkdir(parents=True)
    environment = dict(os.environ)
    environment['GEMINI_API_KEY'] = secret
    del secret
    with (session_dir / 'stdout.log').open('xb') as out, (session_dir / 'stderr.log').open('xb') as err:
        child = subprocess.Popen([sys.executable, '-B', str(Path(__file__).resolve()), '--worker', '--session', session_name],
            cwd=ROOT, env=environment, stdin=subprocess.DEVNULL, stdout=out, stderr=err, start_new_session=True)
    environment.pop('GEMINI_API_KEY', None)
    receipt = {'status': 'GATED_CONTEXT_PILOT_STARTING', 'pid': child.pid, 'url': 'http://127.0.0.1:8788/',
               'session': session_name, **identity, 'secret_persisted': False,
               'existing_process_stopped': False, 'production_approved': False}
    write(session_dir / 'launch_receipt.json', receipt)
    print(json.dumps(receipt))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-only', action='store_true')
    parser.add_argument('--worker', action='store_true')
    parser.add_argument('--session')
    args = parser.parse_args()
    try:
        if args.check_only:
            config, identity = gate()
            print(json.dumps({'status': 'PILOT_GATE_READY_NO_SERVICE_STARTED', **identity, 'provider_calls': 0,
                              'model_loaded': False, 'credential_read': False}))
        elif args.worker:
            worker(args.session)
        else:
            launch()
    except (ValueError, OSError, KeyError, json.JSONDecodeError) as error:
        # Generated gate failures contain local identifiers only. Never emit
        # provider exceptions or inherited environment/credential content.
        print(json.dumps({'status': 'PILOT_START_REFUSED', 'reason': str(error) if isinstance(error, ValueError)
                          else type(error).__name__, 'service_started': False}), file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
