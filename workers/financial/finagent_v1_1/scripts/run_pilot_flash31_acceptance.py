"""One isolated 3.1 full pass; fixed financial gate and unchanged V10 rollback."""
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
import run_pilot_input_repair_recheck as frozen

FROZEN_RUN = frozen.RUN
FROZEN_PREREG_SHA = 'f0ea9cee4d37df3091ebc00fc7ba311ccf5078854e71d7b50de37117af0340da'
RUN = ROOT / 'runs/pilot_flash31_acceptance_20261105_a'
PREREG = RUN / 'preregistration.json'
SCRIPT = Path(__file__).resolve()
MODEL_ID = 'gemini-3.1-flash-lite'
PREFLIGHT = ROOT / 'runs/pilot_flash31_scope_preflight_20261105_a'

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
    # Effective config differs only in the explicitly authorized model.
    require(cfg['provider_policy']['model'] == 'gemini-3.5-flash-lite', 'ORIGINAL_MODEL_DRIFT')
    cfg['provider_policy']['model'] = MODEL_ID
    return cfg

def pins(frozen_registration):
    result = dict(frozen_registration['code_pins'])
    for name in ('run_pilot_flash31_acceptance.py', 'verify_pilot_flash31_acceptance_sources.py',
                 'close_pilot_flash31_acceptance.py', 'rollback_pilot_flash31_acceptance.py',
                 'verify_pilot_flash31_acceptance_service.py'):
        path = ROOT / 'scripts' / name
        result[path.relative_to(ROOT).as_posix()] = sha(path)
    for directory in ('src/finagent_pilot_flash31_runtime', 'src/finagent_pilot_flash31_scope'):
        paths = sorted((ROOT / directory).glob('*.py'))
        require(bool(paths), 'NEW_SOURCE_PACKAGE_MISSING:' + directory)
        for path in paths:
            result[path.relative_to(ROOT).as_posix()] = sha(path)
    for path in sorted((ROOT / 'tests').glob('test*flash31*.py')):
        result[path.relative_to(ROOT).as_posix()] = sha(path)
    for path in (PREFLIGHT / 'preflight_semantic_receipt.json', PREFLIGHT / 'offline_tests_receipt.json'):
        result[path.relative_to(ROOT).as_posix()] = sha(path)
        for relative, digest in read(path).get('file_pins', {}).items():
            target = resolve_project_file(relative)
            require(sha(target) == digest, 'PREFLIGHT_SOURCE_PIN_DRIFT:' + relative)
            result[target.relative_to(ROOT).as_posix()] = digest
    return result


def resolve_project_file(relative):
    value = str(relative).replace('\\', '/')
    if value.startswith('/mnt/d/experiments/finagent_v1_1/'):
        value = value.split('/finagent_v1_1/', 1)[1]
    elif value.lower().startswith('d:/experiments/finagent_v1_1/'):
        value = value.split('/finagent_v1_1/', 1)[1]
    target = (ROOT / value).resolve()
    require(target.is_relative_to(ROOT.resolve()) and target.is_file(), 'PIN_PATH_OUTSIDE_PROJECT')
    return target


def original_registration():
    require(sha(frozen.PREREG) == FROZEN_PREREG_SHA, 'ORIGINAL_REGISTRATION_DRIFT')
    return frozen.verify()


def availability():
    receipt = PREFLIGHT / 'preflight_semantic_receipt.json'
    probe = read(receipt)
    require(probe['status'] == 'PASS_REAL_PAYLOADS_WITH_BACKEND_SCOPE_REPLAY'
            and probe['model'] == MODEL_ID and probe['actual_provider_calls'] == 0
            and probe['archived_provider_calls'] == 3
            and len(probe['results']) == 3
            and probe['raw_model_passes'] == 2 and probe['backend_supported_replays'] == 3
            and {item['case_id']: item['verdict'] for item in probe['results']} == {
                'SRC_E_SAW_03': 'CORRECT_SUPPORTED', 'A02_FX_SUBTOTAL': 'CORRECT_SUPPORTED',
                'SRC_E_HPG_03': 'LIMITATION_SUPPORTED'}
            and all(item['http_status'] == 200 for item in probe['results']),
            'REVIEWED_REAL_PAYLOAD_PREFLIGHT_NOT_PASSED')
    require(bool(probe.get('file_pins')), 'PREFLIGHT_EVIDENCE_PINS_MISSING')
    tests = read(PREFLIGHT / 'offline_tests_receipt.json')
    require(tests.get('status') == 'PASS' and tests.get('test_count', 0) > 0
            and bool(tests.get('file_pins')), 'NEW_OFFLINE_TESTS_NOT_PASSED')
    return sha(receipt)


def additions(old):
    return {'code_pins': pins(old), 'maximum_complete_passes': 1,
        'second_pass_only_after_first_provider_503': False, 'recheck_only': True,
        'frozen_preregistration_sha256': FROZEN_PREREG_SHA,
        'availability_probe_sha256': availability(), 'frozen_cases_and_financial_criteria': True,
        'model': MODEL_ID, 'effective_config': config(),
        'overall_service_provider_policy': config()['provider_policy'],
        'configuration_changes': ['provider_policy.model'],
        'original_config_sha256': sha(ROOT / 'configs/pilot_a_dialogue.local.json'),
        'new_offline_tests_sha256': sha(PREFLIGHT / 'offline_tests_receipt.json'),
        'new_offline_tests_receipt': (PREFLIGHT.relative_to(ROOT) / 'offline_tests_receipt.json').as_posix(),
        'archived_raw_model_supported_cases': 2, 'archived_backend_replay_supported_cases': 3,
        'preflight_is_fresh_generation': False,
        'preflight_proposal_reconstructed_from_sealed_parsed_claims': True,
        'live_raw_model_output_preserved_on_backend_correction': True,
        'new_model_provenance_required_in_every_captured_result_and_session': True,
        'old_offline_receipt_is_historical_only': True}


def register():
    old = original_registration()
    availability()
    require(not PREREG.exists() and not (RUN / 'live_attempt_001').exists(), 'RECHECK_ALREADY_REGISTERED')
    RUN.mkdir(parents=True, exist_ok=True)
    for name, key in (('cases.jsonl', 'cases_sha256'),
                      ('source_expectations.jsonl', 'source_expectations_sha256'),
                      ('offline_test_receipt.json', 'offline_tests_sha256')):
        content = (FROZEN_RUN / name).read_bytes()
        require(hashlib.sha256(content).hexdigest() == old[key], 'ORIGINAL_ARTIFACT_DRIFT:' + name)
        with (RUN / name).open('xb') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
    write(PREREG, {**old, 'at': stamp(), **additions(old)})
    print(json.dumps({'status': 'PREREGISTERED', 'cases': 10, 'maximum_complete_passes': 1,
        'preregistration_sha256': sha(PREREG)}))


def verify():
    old = original_registration()
    reg = read(PREREG)
    expected = {**old, 'at': reg['at'], **additions(old)}
    require(reg == expected, 'RECHECK_PIN_OR_PROTOCOL_DRIFT')
    for name, key in (('cases.jsonl', 'cases_sha256'),
                      ('source_expectations.jsonl', 'source_expectations_sha256'),
                      ('offline_test_receipt.json', 'offline_tests_sha256')):
        require(sha(RUN / name) == reg[key], 'RECHECK_ARTIFACT_DRIFT:' + name)
    return reg


def model_audit(attempt):
    """Prospective provenance gate; no model generation or semantic grading."""
    records, blockers = [], []
    def check(ok, case_id, reason):
        if not ok:
            blockers.append({'attempt': attempt.name, 'case_id': case_id, 'reason': reason})
    lock = read(attempt / 'predictions_lock.json')
    check(lock['provider_state'].get('requested_model') == MODEL_ID, 'ALL', 'PROVIDER_REQUESTED_MODEL_DRIFT')
    rows = [json.loads(line) for line in (attempt / 'outcomes.jsonl').read_text(encoding='utf8').splitlines() if line]
    for row in rows:
        cid = row['case_id']
        stages = []
        for stage in ('interpret', 'resolve'):
            response = row.get(stage) or {}
            payload = response.get('payload') or {}
            if response.get('http_status') == 200:
                ai = payload.get('ai_interpretation') or {}
                check(payload.get('interpreter_model') == MODEL_ID and ai.get('model') == MODEL_ID,
                    cid, 'INTERPRETATION_MODEL_DRIFT:' + stage)
                stages.append(stage)
        value = ((row.get('answer') or {}).get('payload') or {}).get('result') or {}
        if row.get('status') == 'DRAFT_CAPTURED':
            check(all(value.get(key) == MODEL_ID for key in ('model', 'requested_model', 'actual_model_version')),
                cid, 'CAPTURED_ANSWER_MODEL_DRIFT')
            request_path = resolve_project_file(value.get('request_artifact', ''))
            prepared = read(request_path)
            check(prepared.get('model') == MODEL_ID and prepared.get('request_body_sha256') == value.get('request_body_sha256'),
                cid, 'CAPTURED_PREPARED_REQUEST_MODEL_DRIFT')
        records.append({'case_id': cid, 'captured': row.get('status') == 'DRAFT_CAPTURED',
            'interpretation_stages_checked': stages,
            'model': value.get('model'), 'requested_model': value.get('requested_model'),
            'actual_model_version': value.get('actual_model_version')})
    terminals = sorted((RUN / 'provider/records').glob('*/terminal.json'))
    for path in terminals:
        terminal = read(path)
        if terminal.get('api_ok') is True:
            check(terminal.get('actual_model_version') == MODEL_ID, 'ALL', 'SUCCESSFUL_TRANSPORT_MODEL_DRIFT')
    journal_count = 0
    for path in sorted((RUN / 'clarifications').glob('event_*.json')):
        ai = read(path).get('ai_interpretation')
        if ai is not None:
            journal_count += 1
            check(ai.get('model') == MODEL_ID, 'ALL', 'PERSISTED_INTERPRETATION_MODEL_DRIFT')
    return {'status': 'PASS' if not blockers else 'FAIL', 'model': MODEL_ID,
        'records': records, 'provider_terminals_checked': len(terminals),
        'interpretation_journal_records_checked': journal_count,
        'blockers': blockers, 'provider_calls': 0}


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
    from finagent_pilot_flash31_runtime.model import CandidateAProvider
    from finagent_pilot.retrieval import FrozenModelOwner, resolve_path
    from finagent_pilot.reviews import ReviewStore
    from finagent_pilot_source_catalog.runtime import InferenceSourceAudit
    from finagent_pilot_responsive.runtime import MonitoredEngine, RuntimeMonitor
    from finagent_pilot_flash31_runtime.model import AIQuestionInterpreterConfirm
    from finagent_pilot_flash31_runtime.engine import Flash31ScopeEngine as FinalPilotEngine
    from finagent_pilot_flash31_runtime.api import create_app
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
                write(RUN / 'selected_attempt.json', {'selected_attempt': attempt.name,
                    'whole_pass_selection': True, 'primary_attempt': attempt.name,
                    'attempts': [{'name': attempt.name, 'lock_sha256': sha(attempt / 'predictions_lock.json'),
                        'outcomes_sha256': sha(attempt / 'outcomes.jsonl')}],
                    'reason': 'SINGLE_RECHECK_PASS', 'semantic_tuning': False})
            deadline = time.monotonic() + 1800
            while not (RUN / 'activation_gate.json').exists() and time.monotonic() < deadline:
                await asyncio.sleep(1)
            require((RUN / 'activation_gate.json').exists(), 'SEMANTIC_GATE_TIMEOUT')
            gate = read(RUN / 'activation_gate.json')
            from close_pilot_flash31_acceptance import assess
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
            from finagent_pilot_flash31_runtime.api import VERSION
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
