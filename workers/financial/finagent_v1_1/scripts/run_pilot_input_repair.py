"""Two source-input repairs; sealed ten-case app check and reviewed pilot."""
from __future__ import annotations
import argparse
import asyncio
from contextlib import nullcontext
from datetime import datetime, timezone
import getpass
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
import warnings

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/pilot_input_repair_20261104_b'
PREREG = RUN / 'preregistration.json'
SCRIPT = Path(__file__).resolve()

def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def stamp():
    return datetime.now(timezone.utc).isoformat()

def require(ok, reason):
    if not ok:
        raise ValueError('FINAL_PILOT_' + reason)

def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf8') as stream:
        stream.write(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n')
        stream.flush()
        os.fsync(stream.fileno())

def journal(event, **fields):
    with (RUN / 'execution_journal.jsonl').open('a', encoding='utf8') as stream:
        stream.write(json.dumps({'event': event, 'at': stamp(), **fields}, ensure_ascii=False) + '\n')
        stream.flush()
        os.fsync(stream.fileno())

def config():
    cfg = read(ROOT / 'configs/pilot_a_dialogue.local.json')
    require((cfg['host'], cfg['port'], cfg['documents']) ==
            ('127.0.0.1', 8788, ['sawaco_dev', 'acb_dev2', 'hpg_dev3']), 'CONFIG_SCOPE')
    return cfg

def pins():
    from run_source_catalog_eval_v5 import pins as previous_pins
    result = previous_pins()
    paths = [ROOT / 'scripts/run_pilot_final.py', SCRIPT, ROOT / 'scripts/rollback_pilot_input_repair.py',
        ROOT / 'scripts/author_input_repair_cases.py', ROOT / 'docs/pilot_input_repair_protocol_20261104.md',
        ROOT / 'configs/pilot_a_dialogue.local.json', ROOT / 'tests/test_pilot_input_repair_integration.py',
        ROOT / 'tests/test_table_input_recovery.py', ROOT / 'tests/test_query_requirements.py',
        ROOT / 'tests/test_explicit_source_context.py', ROOT / 'scripts/verify_input_repair_sources.py',
        ROOT / 'scripts/close_pilot_input_repair.py',
        ROOT / 'tests/test_query_pilot_final_v1.py', ROOT / 'tests/test_pilot_task_completion.py']
    for package in ('finagent_pilot_input_repair', 'finagent_query_requirements', 'finagent_table_input_recovery', 'finagent_explicit_source_context', 'finagent_pilot_final', 'finagent_query_pilot_final', 'finagent_pilot_task_completion'):
        paths.extend(sorted((ROOT / 'src' / package).glob('*.py')))
    require(all(path.is_file() for path in paths), 'IMPLEMENTATION_INCOMPLETE')
    result.update({path.relative_to(ROOT).as_posix(): sha(path) for path in paths})
    return result

def register():
    cases = [json.loads(line) for line in (RUN / 'cases.jsonl').read_text(encoding='utf8').splitlines() if line]
    require(len(cases) == len({row['case_id'] for row in cases}) == 10, 'TEN_CASES_REQUIRED')
    require(all(set(row) <= {'case_id', 'document_id', 'question', 'resolution_reply'} for row in cases), 'INFERENCE_FIELDS_ONLY')
    require(read(RUN / 'offline_test_receipt.json')['exit_code'] == 0, 'OFFLINE_TESTS_FAILED')
    write(PREREG, {'status': 'INPUT_REPAIR_REVIEWED_PILOT_PREREGISTERED', 'at': stamp(),
        'cases_sha256': sha(RUN / 'cases.jsonl'), 'source_expectations_sha256': sha(RUN / 'source_expectations.jsonl'),
        'code_pins': pins(), 'offline_tests_sha256': sha(RUN / 'offline_test_receipt.json'),
        'model': config()['provider_policy']['model'], 'top_k': 5,
        'case_ids': [row['case_id'] for row in cases], 'case_count': 10,
        'maximum_validation_provider_attempts': 60, 'validation_wall_seconds': 3600,
        'maximum_complete_passes': 2, 'second_pass_only_after_first_provider_503': True,
        'overall_service_provider_policy': config()['provider_policy'],
        'old_research_gates_unchanged': True, 'production_approved': False, 'FPT_opened': False})
    print(json.dumps({'status': 'PREREGISTERED', 'cases': 10, 'preregistration_sha256': sha(PREREG)}))

def verify():
    reg = read(PREREG)
    require(reg['status'] == 'INPUT_REPAIR_REVIEWED_PILOT_PREREGISTERED' and reg['code_pins'] == pins(), 'PIN_DRIFT')
    require(sha(RUN / 'cases.jsonl') == reg['cases_sha256']
            and sha(RUN / 'source_expectations.jsonl') == reg['source_expectations_sha256'], 'CASE_DRIFT')
    return reg

def free_port():
    with socket.socket() as sock:
        require(sock.connect_ex(('127.0.0.1', 8788)) != 0, 'OTHER_LISTENER_PRESENT')

def stop_idle_original():
    from stop_candidate_a_dialogue_pilot_v1 import candidates, inspect_or_stop
    if candidates():
        from start_source_catalog_eval_v5 import status
        state = status()
        require(state.get('model_state') == 'READY' and not state.get('generation_busy'), 'ORIGINAL_NOT_IDLE')
        result, code = inspect_or_stop(stop=True, wait_seconds=30)
        journal('ORIGINAL_STOP', result=result)
        require(code == 0, 'ORIGINAL_STOP_FAILED')
    else:
        journal('ORIGINAL_ALREADY_NOT_RUNNING', existing_process_stopped=False)
    free_port()

def restore_original():
    from stop_candidate_a_dialogue_pilot_v1 import candidates
    if candidates():
        journal('ORIGINAL_ALREADY_RESTORED')
        return
    free_port()
    target = RUN / 'rollback'
    target.mkdir(exist_ok=True)
    suffix = str(time.time_ns())
    environment = dict(os.environ)
    environment.pop('GEMINI_API_KEY', None)
    with (target / (suffix + '_stdout.log')).open('xb') as out, (target / (suffix + '_stderr.log')).open('xb') as err:
        child = subprocess.Popen([sys.executable, '-B', '-m', 'finagent_pilot_dialogue', '--config',
            str(ROOT / 'configs/pilot_a_dialogue.local.json'), '--local-demo'], cwd=ROOT,
            env=environment, stdin=subprocess.DEVNULL, stdout=out, stderr=err, start_new_session=True)
    journal('ORIGINAL_RESTORATION_LAUNCHED', pid=child.pid)

def create_runtime(secret, attempt):
    from finagent_pilot.api import ServicePolicy
    from finagent_pilot.provider import CandidateAProvider
    from finagent_pilot.retrieval import FrozenModelOwner, resolve_path
    from finagent_pilot.reviews import ReviewStore
    from finagent_pilot_source_catalog.runtime import InferenceSourceAudit
    from finagent_pilot_responsive.runtime import MonitoredEngine, RuntimeMonitor
    from finagent_query_requirements import AIQuestionInterpreterConfirm
    from finagent_pilot_input_repair.engine import SourceInputRepairEngine as FinalPilotEngine
    from finagent_pilot_input_repair.api import create_app
    cfg = config()
    private = ROOT / cfg['runtime_root'] / 'demo_access.json'
    credential_hash, access = sha(private), read(private)
    tokens = (access['api_key'], access['reviewer_api_key'])
    require(all(isinstance(token, str) and 24 <= len(token) <= 4096 and token.isascii()
                and not any(ch.isspace() for ch in token) for token in tokens)
            and tokens[0] != tokens[1], 'PRIVATE_ACCESS_INVALID')
    credentials = {tokens[0]: {'principal_id': 'pilot_analyst', 'tenant_id': 'local',
        'document_ids': cfg['documents'], 'roles': ['analyst']},
        tokens[1]: {'principal_id': 'pilot_reviewer', 'tenant_id': 'local',
        'document_ids': cfg['documents'], 'roles': ['reviewer']}}
    manifest_path = ROOT / cfg['source_manifest']
    manifest = read(manifest_path)
    sources = [resolve_path(path, ROOT) for doc in cfg['documents'] for path in manifest['documents'][doc]['input_pins']]
    audit = InferenceSourceAudit(attempt / 'source_access.jsonl', source_paths=sources, output_root=RUN)
    audit.install()
    provider = CandidateAProvider(secret, RUN / 'provider', cfg['provider_policy'])
    owner, monitor = FrozenModelOwner(ROOT), RuntimeMonitor()
    engines = {}
    for doc in cfg['documents']:
        engine = FinalPilotEngine(ROOT, doc, source_manifest=manifest_path, provider=provider,
            model_owner=owner, output_directory=attempt / 'inference' / doc)
        engine.title = manifest['documents'][doc]['display_name']
        engine.retrieval.prepare_index()
        engines[doc] = MonitoredEngine(engine, monitor)
    app = create_app(engines, credentials, audit_path=RUN / 'app_audit.jsonl',
        review_store=ReviewStore(ROOT / cfg['review_path'], allowed_root=ROOT, max_snapshot_bytes=4_194_304),
        policy=ServicePolicy(**cfg['policy']), static_root=ROOT / 'static/pilot_a_v10',
        interpreter=AIQuestionInterpreterConfirm(provider), clarification_journal_path=RUN / 'clarifications')
    app.state.runtime = monitor
    monitor.warmup(owner)
    require(monitor.snapshot()['model_state'] == 'READY', 'MODEL_NOT_READY')
    require(sha(private) == credential_hash, 'AUTHENTICATION_CHANGED')
    write(RUN / 'runtime_ready.json', {'status': 'READY_FOR_TEN_CHECKS', 'at': stamp(),
        'model_state': monitor.snapshot(), 'existing_access_unchanged': True,
        'credential_file_sha256': credential_hash, 'secret_persisted': False})
    return app, provider, audit, tokens

def technical_review(client, reviewer_token, row):
    payload = (row.get('answer') or {}).get('payload') or {}
    draft_id = (payload.get('review') or {}).get('draft_id')
    if not draft_id:
        return {'status': 'NO_DRAFT'}
    headers = {'Authorization': 'Bearer ' + reviewer_token}
    first = client.get('/v1/reviews/' + draft_id, headers=headers)
    if first.status_code != 200:
        return {'status': 'REVIEW_GET_FAILED', 'http_status': first.status_code}
    detail = first.json()
    event = client.post('/v1/reviews/' + draft_id + '/events', headers=headers, json={
        'expected_revision': detail['revision'], 'action': 'comment',
        'comment': 'Automated technical pilot validation (' + row['case_id'] + '). Source opening and persistence only; not financial acceptance or human confirmation.'})
    after = client.get('/v1/reviews/' + draft_id, headers=headers)
    result = after.json() if after.status_code == 200 else {}
    return {'status': 'COMMENT_PERSISTED' if event.status_code == after.status_code == 200
        and result.get('revision') != detail['revision'] and result.get('human_review_status') == 'PENDING_HUMAN_REVIEW'
        else 'REVIEW_CHECK_FAILED', 'event_http_status': event.status_code,
        'get_http_status': after.status_code, 'draft_id': draft_id,
        'before_revision': detail['revision'], 'after_revision': result.get('revision'), 'human_confirmed': False}

def validate_app(app, provider, audit, tokens, attempt, client):
    from run_source_catalog_eval_v5 import visit as inherited_visit, call as original_call, clone
    cases = [json.loads(line) for line in (RUN / 'cases.jsonl').read_text(encoding='utf8').splitlines() if line]
    started = time.monotonic()
    initial_calls = provider.status()['calls_total']
    def call(client, method, route, body=None):
        journal('APP_STAGE_STARTED', method=method, route=route, body=body)
        result = original_call(client, method, route, body)
        journal('APP_STAGE_COMPLETED', method=method, route=route, result=result)
        return result
    visit = clone(inherited_visit, {'call': call})
    rows = []
    (attempt / 'source_pages').mkdir()
    with nullcontext(client):
        page = client.get('/')
        assets = {name: client.get('/assets/pilot_a_v10/' + name).status_code for name in ('app.js', 'style.css')}
        unauthorized = client.get('/v1/documents', headers={'Authorization': 'Bearer invalid-technical-test-token'})
        write(attempt / 'ui_check.json', {'root_status': page.status_code, 'assets': assets,
            'unauthorized_documents_status': unauthorized.status_code})
        for case in cases:
            journal('CASE_STARTED', case_id=case['case_id'])
            try:
                state = provider.status()
                require(time.monotonic() - started <= 3600
                        and state['calls_total'] - initial_calls < 60 and state['calls_total'] < 100,
                        'VALIDATION_BUDGET_EXHAUSTED')
                row = visit(client, attempt, 'input_repair', case)
                row['technical_review'] = technical_review(client, tokens[1], row)
            except Exception as error:
                row = {**case, 'status': 'OPERATIONAL_ERROR', 'error_type': type(error).__name__}
            rows.append(row)
            with (attempt / 'outcomes.jsonl').open('a', encoding='utf8') as stream:
                stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + '\n')
                stream.flush()
                os.fsync(stream.fileno())
            journal('CASE_COMPLETED', case_id=case['case_id'], status=row['status'], provider_state=provider.status())
    audit.close()
    write(attempt / 'predictions_lock.json', {'status': 'TEN_INPUT_REPAIR_OUTPUTS_LOCKED', 'at': stamp(),
        'case_count': len(rows), 'preregistration_sha256': sha(PREREG),
        'outcomes_sha256': sha(attempt / 'outcomes.jsonl'), 'source_audit_sha256': sha(attempt / 'source_access.jsonl'),
        'provider_state': provider.status(), 'validation_elapsed_seconds': time.monotonic() - started,
        'provider_attempts_this_pass': provider.status()['calls_total'] - initial_calls,
        'forbidden_read_attempts': audit.denied_count, 'expectations_read_during_inference': False,
        'Gold_reads': 0, 'FPT_reads': 0, 'semantic_review_before_lock': False, 'production_approved': False})
    journal('OUTPUTS_LOCKED_AWAITING_REVIEW', outcomes_sha256=sha(attempt / 'outcomes.jsonl'))
    return rows

def worker():
    verify()
    identity = {'pid': os.getpid(), 'boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
        'start_ticks': Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()[19],
        'argv': [sys.executable, '-B', str(SCRIPT), '--worker'], 'at': stamp()}
    write(RUN / 'worker_identity.json', identity)
    stopping = threading.Event()
    def heartbeat():
        while not stopping.wait(15):
            journal('HEARTBEAT', pid=os.getpid())
    threading.Thread(target=heartbeat, daemon=True).start()
    provider = audit = None
    serving = False
    try:
        stop_idle_original()
        attempt = RUN / 'live_attempt_001'
        attempt.mkdir(exist_ok=False)
        secret = os.environ.pop('GEMINI_API_KEY', '')
        require(bool(secret), 'CREDENTIAL_MISSING')
        journal('CREATING_RUNTIME')
        app, provider, audit, tokens = create_runtime(secret, attempt)
        del secret
        journal('RUNTIME_READY')
        async def run_same_loop():
            nonlocal serving, audit, attempt
            import httpx
            loop = asyncio.get_running_loop()
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://testserver',
                    headers={'Authorization': 'Bearer ' + tokens[0]}, timeout=300) as async_client:
                class SyncRoutes:
                    def request(self, method, url, **kwargs):
                        return asyncio.run_coroutine_threadsafe(async_client.request(method, url, **kwargs), loop).result()
                    def get(self, url, **kwargs):
                        return self.request('GET', url, **kwargs)
                    def post(self, url, **kwargs):
                        return self.request('POST', url, **kwargs)
                await asyncio.to_thread(validate_app, app, provider, audit, tokens, attempt, SyncRoutes())
                provider_503 = any(read(path).get('http_status') == 503
                    and read(path).get('terminal_status') == 'API_FAILURE'
                    for path in (RUN / 'provider/records').glob('*/terminal.json'))
                attempts = [attempt]
                if provider_503:
                    # One prospective operational repeat of all ten slots, never
                    # a selected retry or a new version after inspecting answers.
                    from finagent_pilot_source_catalog.runtime import InferenceSourceAudit
                    prior_sources = audit.sources
                    attempt = RUN / 'live_attempt_002'
                    attempt.mkdir(exist_ok=False)
                    audit = InferenceSourceAudit(attempt / 'source_access.jsonl',
                        source_paths=prior_sources, output_root=RUN)
                    audit.install()
                    journal('WHOLE_PASS_OPERATIONAL_REPEAT', trigger='FIRST_PASS_PROVIDER_503', code_changed=False)
                    await asyncio.to_thread(validate_app, app, provider, audit, tokens, attempt, SyncRoutes())
                    attempts.append(attempt)
                write(RUN / 'selected_attempt.json', {'selected_attempt': attempt.name,
                    'whole_pass_selection': True, 'primary_attempt': 'live_attempt_001',
                    'attempts': [{'name': p.name, 'lock_sha256': sha(p / 'predictions_lock.json'),
                        'outcomes_sha256': sha(p / 'outcomes.jsonl')} for p in attempts],
                    'reason': 'LATEST_WHOLE_PASS_AFTER_PREDECLARED_PROVIDER_503_REPEAT' if provider_503
                              else 'SINGLE_WHOLE_PASS', 'semantic_tuning': False})
            deadline = time.monotonic() + 1800
            while not (RUN / 'activation_gate.json').exists() and time.monotonic() < deadline:
                await asyncio.sleep(1)
            require((RUN / 'activation_gate.json').exists(), 'SEMANTIC_GATE_TIMEOUT')
            gate = read(RUN / 'activation_gate.json')
            from close_pilot_input_repair import assess
            require(gate.get('decision') == 'PASS_INTERNAL_REVIEWED_PILOT'
                and gate == assess()
                and gate.get('outcomes_sha256') == sha(attempt / 'outcomes.jsonl')
                and gate.get('prediction_lock_sha256') == sha(attempt / 'predictions_lock.json')
                and gate.get('preregistration_sha256') == sha(PREREG)
                and gate.get('production_approved') is False, 'PILOT_ACCEPTANCE_FAILED')
            verify()
            state = provider.status()
            require(not state['fatal_provider_status'] and state['calls_total'] < state['max_calls']
                and max(time.time(), state.get('cooldown_until_epoch') or 0) < state['deadline_epoch'],
                'PROVIDER_BUDGET_UNAVAILABLE_AT_ACTIVATION')
            free_port()
            from finagent_pilot.audit import PilotSourceAudit
            audit = PilotSourceAudit(RUN / 'service_source_access.jsonl', output_root=RUN)
            audit.install()
            from finagent_pilot_input_repair.api import VERSION
            import uvicorn
            server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=8788,
                access_log=False, log_level='warning'))
            task = asyncio.create_task(server.serve())
            while not server.started and not task.done():
                await asyncio.sleep(0.1)
            if task.done():
                await task
            require(server.started, 'LISTENER_START_FAILED')
            serving = True
            write(RUN / 'activation_receipt.json', {'status': 'EXPERIMENTAL_INTERNAL_PILOT_READY', 'at': stamp(),
                'version': VERSION, 'url': 'http://127.0.0.1:8788/', 'same_evaluated_process_and_model': True,
                'same_event_loop': True, 'same_existing_access': True, 'human_review_required': True,
                'production_approved': False, 'gate_sha256': sha(RUN / 'activation_gate.json'),
                'provider_state': state, 'remaining_provider_attempts': state['max_calls'] - state['calls_total'],
                'remaining_provider_seconds': max(0, state['deadline_epoch'] - time.time())})
            journal('SERVING_REVIEWED_PILOT')
            await task
        asyncio.run(run_same_loop())
        return 0
    except BaseException as error:
        journal('WORKER_TERMINAL_ERROR', error_type=type(error).__name__,
            reason=str(error) if isinstance(error, ValueError) and str(error).startswith('FINAL_PILOT_') else None)
        return 2
    finally:
        if audit is not None:
            audit.close()
        if provider is not None:
            provider.close()
        stopping.set()
        if not serving:
            restore_original()
        write(RUN / 'worker_terminal.json', {'at': stamp(), 'service_started': serving,
            'prediction_lock_present': (RUN / 'live_attempt_001/predictions_lock.json').exists()})

def launch():
    verify()
    require(not (RUN / 'worker_identity.json').exists() and not (RUN / 'launch_receipt.json').exists(), 'ALREADY_LAUNCHED')
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        secret = getpass.getpass('Authorized Gemini credential (hidden): ').strip()
    require(secret and secret.isascii() and not any(ch.isspace() for ch in secret), 'CREDENTIAL_SHAPE')
    environment = dict(os.environ, GEMINI_API_KEY=secret)
    del secret
    with (RUN / 'stdout.log').open('xb') as out, (RUN / 'stderr.log').open('xb') as err:
        child = subprocess.Popen([sys.executable, '-B', str(SCRIPT), '--worker'], cwd=ROOT,
            env=environment, stdin=subprocess.DEVNULL, stdout=out, stderr=err, start_new_session=True)
    environment.pop('GEMINI_API_KEY', None)
    receipt = {'status': 'BOUNDED_PILOT_VALIDATION_STARTED', 'at': stamp(), 'pid': child.pid,
        'preregistration_sha256': sha(PREREG), 'case_count': 10, 'credential_persisted': False}
    write(RUN / 'launch_receipt.json', receipt)
    print(json.dumps(receipt))

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--register', action='store_true')
    mode.add_argument('--check-only', action='store_true')
    mode.add_argument('--worker', action='store_true')
    args = parser.parse_args()
    if args.register:
        register()
    elif args.check_only:
        verify()
        print(json.dumps({'status': 'PREFLIGHT_PASS', 'provider_calls': 0}))
    elif args.worker:
        raise SystemExit(worker())
    else:
        launch()
