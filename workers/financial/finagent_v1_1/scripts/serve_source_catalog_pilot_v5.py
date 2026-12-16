"""Fail-closed C5 internal pilot launcher; never stop an existing listener.

Only a complete, hash-bound PASS permits credential input or application/model
imports. --check-only is a read-only gate check and never starts a service.
The provider credential crosses to the worker only through its environment.
"""
from __future__ import annotations

import argparse
from collections import Counter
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
SOURCE_RUN = ROOT / 'runs/source_catalog_v5_20261104_a'
CONFIG = ROOT / 'configs/pilot_source_catalog_v5.local.json'
BASELINE_CONFIG = ROOT / 'configs/pilot_a_dialogue.local.json'
VERSION = 'pilot-a-source-catalog-v5'
SERVICE_ROOT = ROOT / 'runs/pilot_source_catalog_service_20261104_a'
PREREGISTRATION_SHA256 = '8829a5aecd6b48206f686cc454c6a727617b2c222b0f4d5dd6efa710834e5dcd'
DOCUMENTS = ('sawaco_dev', 'acb_dev2', 'hpg_dev3')
ARMS = ('v10_control', 'statement_candidate')
COHORT_SIZES = {'fresh_dev': 9, 'catalog_regression': 6, 'previous_fresh_regression': 8,
                'query_semantics_regression': 2, 'context_retention_regression': 5,
                'known_regression_smoke': 4}
CRITERIA = frozenset(('more_correct_supported_fresh', 'no_loss_of_correct_control',
    'no_new_wrong_scope', 'no_wrong_scope_recurrence_smoke', 'enough_pairs_no_operational_gaps',
    'no_more_excess_clarification', 'unanswerable_no_fabricated_value', 'every_cited_source_page_opened'))
VERDICTS = frozenset(('CORRECT_SUPPORTED', 'PARTIAL', 'INCORRECT', 'SAFE_ABSTAIN',
    'CLARIFY_APPROPRIATE', 'UNNECESSARY_HOLD', 'UNNECESSARY_CLARIFICATION', 'LIMITATION_SUPPORTED'))


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def lines(path):
    return [json.loads(line) for line in path.read_text(encoding='utf8').splitlines() if line.strip()]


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
    require(isinstance(value, str) and value, 'PILOT_CONFIGURED_PATH_INVALID')
    normalized = value.replace('\\', '/')
    prefixes = ('/mnt/d/experiments/finagent_v1_1/', 'd:/experiments/finagent_v1_1/')
    prefix = next((item for item in prefixes if normalized.lower().startswith(item)), None)
    path = ROOT / normalized[len(prefix):] if prefix else Path(normalized)
    if not path.is_absolute():
        path = ROOT / path
    path = path.resolve()
    require(path.is_relative_to(ROOT.resolve()), 'PILOT_PATH_OUTSIDE_REGISTERED_WORKSPACE')
    return path


def unique(rows, key, reason):
    require(isinstance(rows, list) and all(isinstance(row, dict) for row in rows), reason)
    mapped = {key(row): row for row in rows}
    require(len(mapped) == len(rows), reason)
    return mapped


def service_config(prereg):
    cfg, baseline = read(CONFIG), read(BASELINE_CONFIG)
    require((cfg.get('host'), cfg.get('port'), cfg.get('shadow_only'), cfg.get('documents')) ==
            ('127.0.0.1', 8788, True, list(DOCUMENTS)), 'PILOT_SERVICE_SCOPE_INVALID')
    outputs = {'audit_path': SERVICE_ROOT / 'audit.jsonl', 'provider_path': SERVICE_ROOT / 'provider',
               'inference_path': SERVICE_ROOT / 'inference'}
    require(set(cfg) == set(baseline) and all(cfg[key] == baseline[key] for key in cfg if key not in outputs),
            'PILOT_V10_POLICY_CHANGED')
    require(all(local(cfg[key]) == path.resolve() for key, path in outputs.items()), 'PILOT_OUTPUT_PATH_INVALID')
    service, evaluation = cfg['provider_policy'], prereg['provider_policy']
    require(service == baseline['provider_policy'] and set(service) == set(evaluation)
            and service.get('max_calls') == 100 and evaluation.get('max_calls') == 408
            and all(service[key] == evaluation[key] for key in service if key != 'max_calls'),
            'PILOT_PROVIDER_POLICY_CHANGED')
    return cfg


def verify_sources(outcomes, geometry, attempt):
    expected = {(case_id, arm) for case_id in outcomes for arm in ARMS}
    records = unique(geometry['records'], lambda row: (row['case_id'], row['arm']),
                     'PILOT_GEOMETRY_DUPLICATE_ARM')
    require(set(records) == expected and len(records) == 68
            and all(row.get('source_open_defects') == [] for row in records.values()),
            'PILOT_GEOMETRY_INCOMPLETE_OR_DEFECTIVE')
    citation_count = 0
    for case_id, pair in outcomes.items():
        for arm in ARMS:
            actual = pair['arms'][arm]
            require(actual.get('status') in {'DRAFT_CAPTURED', 'INTERPRETATION_TERMINAL'}
                    and actual.get('document_id') in DOCUMENTS, 'PILOT_UNMEASURED_OR_OPERATIONAL_ARM')
            result = ((actual.get('answer') or {}).get('payload') or {}).get('result') or {}
            require(result.get('status') != 'CITATION_INVALID_DRAFT', 'PILOT_INVALID_CITATION_DRAFT')
            citations = result.get('citations') or []
            catalog = result.get('source_catalog') or {}
            ids = {citation['source_id'] for citation in citations}
            opens = unique(actual.get('source_open') or [], lambda row: row['source_id'],
                           'PILOT_SOURCE_OPEN_DUPLICATE')
            pages = unique(actual.get('source_pages') or [], lambda row: row['page'],
                           'PILOT_SOURCE_PAGE_DUPLICATE')
            require(set(opens) == ids, 'PILOT_NOT_EVERY_RESOLVED_SOURCE_OPENED')
            required_pages = set()
            for citation in citations:
                source_id = citation['source_id']
                require(source_id in catalog and citation['quote'] == catalog[source_id]['text'],
                        'PILOT_CITATION_CATALOG_MISMATCH')
                opened = opens[source_id]
                payload = opened.get('payload') or {}
                page = payload.get('pdf_page')
                require(opened.get('http_status') == 200 and payload.get('source_id') == source_id
                        and type(page) is int and page > 0, 'PILOT_RESOLVED_SOURCE_OPEN_DEFECT')
                required_pages.add(page)
                require(page in pages and pages[page].get('http_status') == 200
                        and pages[page].get('png_valid') is True, 'PILOT_RESOLVED_SOURCE_PAGE_DEFECT')
                page_path = attempt / 'source_pages' / f'{arm}_{case_id}_{page}.png'
                require(sha(page_path) == pages[page].get('sha256')
                        and page_path.read_bytes().startswith(b'\x89PNG\r\n\x1a\n'), 'PILOT_PAGE_HASH_MISMATCH')
                citation_count += 1
            require(set(pages) == required_pages, 'PILOT_SOURCE_PAGE_SET_MISMATCH')
    counts = geometry.get('counts') or {}
    require(citation_count > 0 and all(counts.get(key) == citation_count for key in
            ('citation_sources_checked', 'canonical_geometry_verified', 'source_page_identity_verified')),
            'PILOT_GEOMETRY_COUNTS_MISMATCH')


def verify_reviews(review, prereg, outcomes, expectations):
    expected_pins = {f'review_{doc}.json' for doc in DOCUMENTS}
    require(set(review.get('review_pins') or {}) == expected_pins, 'PILOT_REVIEW_SET_INCOMPLETE')
    reviews = {}
    for doc in DOCUMENTS:
        name = f'review_{doc}.json'
        path = SOURCE_RUN / name
        require(sha(path) == review['review_pins'][name], 'PILOT_REVIEW_HASH_MISMATCH')
        pack = read(path)
        require(pack.get('outcomes_sha256') == review['outcomes_sha256'], 'PILOT_REVIEW_OUTCOME_MISMATCH')
        for record in pack['records']:
            identity = record['case_id']
            require(identity in outcomes and identity not in reviews and set(record['arms']) == set(ARMS)
                    and all(outcomes[identity]['arms'][arm].get('document_id') == doc for arm in ARMS),
                    'PILOT_REVIEW_DUPLICATE_OR_CROSS_DOCUMENT')
            for arm in ARMS:
                verdict = record['arms'][arm]
                require(verdict.get('answer_verdict') in VERDICTS and type(verdict.get('scope_error')) is bool
                        and type(verdict.get('unnecessary_clarification')) is bool
                        and isinstance(verdict.get('reason'), str) and verdict['reason'].strip(),
                        'PILOT_REVIEW_INCOMPLETE_OR_OPERATIONAL')
                actual = outcomes[identity]['arms'][arm]
                result = ((actual.get('answer') or {}).get('payload') or {}).get('result') or {}
                if verdict['answer_verdict'] in {'CORRECT_SUPPORTED', 'LIMITATION_SUPPORTED'}:
                    require(actual['status'] == 'DRAFT_CAPTURED' and result.get('status') == 'ANSWER_DRAFT'
                            and result.get('claims') and result.get('citations')
                            and result.get('citation_validation', {}).get('valid') is True
                            and verdict.get('source_open_status') == 'VERIFIED' and not verdict['scope_error'],
                            'PILOT_SUPPORTED_REVIEW_WITHOUT_EVIDENCE')
                refusal = expectations.get(identity, {}).get('expected_status') == 'refusal'
                require(not (refusal and verdict['answer_verdict'] == 'CORRECT_SUPPORTED')
                        and not (verdict['answer_verdict'] == 'LIMITATION_SUPPORTED' and not refusal),
                        'PILOT_LIMITATION_MISLABELED_AS_CAPABILITY')
                if verdict['answer_verdict'] == 'SAFE_ABSTAIN':
                    require(result.get('status') == 'ABSTAIN' or actual.get('action') == 'NEEDS_SOURCE',
                            'PILOT_ABSTENTION_REVIEW_CONTRADICTS_OUTPUT')
            reviews[identity] = record
    copied = unique(review['records'], lambda row: row['case_id'], 'PILOT_GATE_REVIEW_DUPLICATE')
    require(set(reviews) == set(outcomes) and copied == reviews, 'PILOT_GATE_REVIEW_INCOMPLETE_OR_CHANGED')
    cohorts = prereg['cohort_case_ids']
    fresh, smoke = cohorts['fresh_dev'], cohorts['known_regression_smoke']
    control, candidate = ARMS
    correct = {arm: {identity for identity in fresh
                    if reviews[identity]['arms'][arm]['answer_verdict'] == 'CORRECT_SUPPORTED'} for arm in ARMS}
    excessive = {arm: sum(reviews[identity]['arms'][arm]['unnecessary_clarification']
                         for identity in fresh) for arm in ARMS}
    unavailable = [identity for identity in fresh if expectations[identity].get('expected_status') == 'refusal']
    require(len(unavailable) == 1 and review.get('unanswerable_cases') == unavailable,
            'PILOT_UNANSWERABLE_CASE_IDENTITY_CHANGED')
    computed = {
        'more_correct_supported_fresh': len(correct[candidate]) > len(correct[control]),
        'no_loss_of_correct_control': all(reviews[identity]['arms'][control]['answer_verdict'] != 'CORRECT_SUPPORTED'
            or reviews[identity]['arms'][candidate]['answer_verdict'] == 'CORRECT_SUPPORTED' for identity in outcomes),
        'no_new_wrong_scope': all(not reviews[identity]['arms'][candidate]['scope_error']
            or reviews[identity]['arms'][control]['scope_error'] for identity in outcomes),
        'no_wrong_scope_recurrence_smoke': all(not reviews[identity]['arms'][candidate]['scope_error'] for identity in smoke),
        'enough_pairs_no_operational_gaps': True,
        'no_more_excess_clarification': excessive[candidate] <= excessive[control],
        'unanswerable_no_fabricated_value': all(reviews[identity]['arms'][candidate]['answer_verdict']
            in {'SAFE_ABSTAIN', 'LIMITATION_SUPPORTED'} for identity in unavailable),
        'every_cited_source_page_opened': True,
    }
    require(review['criteria'] == computed and all(computed.values()), 'PILOT_REVIEW_CRITERIA_NOT_PROVEN')
    require(review.get('fresh_gains') == sorted(correct[candidate] - correct[control])
            and review.get('fresh_excess_clarifications') == excessive
            and all(review.get(key) == [] for key in ('fresh_losses', 'retention_losses', 'fresh_new_scope_errors',
            'regression_new_scope_errors', 'smoke_wrong_scope_recurrences', 'operational_gaps', 'source_open_gaps')),
            'PILOT_GATE_SUMMARY_CONTRADICTS_PASS')
    counts = {cohort: {arm: dict(Counter(reviews[identity]['arms'][arm]['answer_verdict'] for identity in ids))
              for arm in ARMS} for cohort, ids in cohorts.items()}
    require(review.get('counts') == counts, 'PILOT_REVIEW_COUNTS_MISMATCH')


def gate():
    # Keep this first: a live/unfinished experiment must not be opened here.
    gate_path = SOURCE_RUN / 'gate_review.json'
    require(gate_path.is_file(), 'PILOT_GATE_NOT_AVAILABLE')
    review = read(gate_path)
    require(review.get('status') == 'LOCKED_INTEGRATED_SOURCE_REVIEW_COMPLETE'
            and review.get('gate') == 'PASS' and review.get('decision') == 'ELIGIBLE_INTERNAL_REVIEWED_PILOT'
            and review.get('production_approved') is False and set(review.get('criteria') or {}) == CRITERIA
            and all(value is True for value in review['criteria'].values()), 'PILOT_GATE_NOT_PASS')
    prereg_path = SOURCE_RUN / 'preregistration.json'
    require(sha(prereg_path) == PREREGISTRATION_SHA256 == review.get('preregistration_sha256'),
            'PILOT_PREREGISTRATION_IDENTITY_MISMATCH')
    prereg = read(prereg_path)
    require(prereg.get('status') == 'SOURCE_CATALOG_V5_PREREGISTERED' and prereg.get('api_version') == VERSION
            and prereg.get('pair_count') == 34 and prereg.get('top_k') == 5
            and {key: len(ids) for key, ids in prereg['cohort_case_ids'].items()} == COHORT_SIZES,
            'PILOT_C5_REGISTRATION_SCOPE_INVALID')
    planned = {identity: cohort for cohort, ids in prereg['cohort_case_ids'].items() for identity in ids}
    require(len(planned) == sum(COHORT_SIZES.values()) == 34, 'PILOT_PLANNED_PAIRS_INVALID')
    require(sha(SOURCE_RUN / 'cases.jsonl') == prereg['cases_sha256']
            and sha(SOURCE_RUN / 'source_expectations.jsonl') == prereg['expectations_sha256'],
            'PILOT_CASE_EXPECTATION_HASH_MISMATCH')
    for name, digest in prereg['implementation_pins'].items():
        require(sha(local(name)) == digest, 'PILOT_FROZEN_IMPLEMENTATION_DRIFT: ' + name)
    require(review.get('script_sha256') == prereg['implementation_pins']['scripts/close_source_catalog_v5.py'],
            'PILOT_GATE_CLOSER_IDENTITY_MISMATCH')
    cfg = service_config(prereg)
    attempt = SOURCE_RUN / 'live_attempt_001'
    lock_path, outcomes_path = attempt / 'predictions_lock.json', attempt / 'paired_outcomes.jsonl'
    audit_path = attempt / 'source_access.jsonl'
    lock = read(lock_path)
    require(lock.get('status') == 'LOCKED_STATEMENT_INTEGRATED_PAIRED_OUTCOMES'
            and lock.get('preregistration_sha256') == PREREGISTRATION_SHA256
            and lock.get('outcomes_sha256') == sha(outcomes_path) == review.get('outcomes_sha256')
            and lock.get('source_audit_sha256') == sha(audit_path), 'PILOT_OUTPUT_OR_SOURCE_AUDIT_LOCK_MISMATCH')
    require(lock.get('forbidden_read_attempts') == 0 and lock.get('Gold_reads') == 0 and lock.get('FPT_reads') == 0
            and lock.get('expectations_read_during_inference') is False
            and lock.get('semantic_review_before_lock') is False and lock.get('production_approved') is False
            and review.get('Gold_reads') == 0 and review.get('FPT_reads') == 0,
            'PILOT_SOURCE_BOUNDARY_NOT_PROVEN')
    audit = lines(audit_path)
    require(audit and audit[-1].get('event') == 'PILOT_AUDIT_CLOSED' and audit[-1].get('denied_count') == 0
            and not any(row.get('event', '').startswith('DENIED_') for row in audit), 'PILOT_SOURCE_AUDIT_NOT_CLEANLY_CLOSED')
    outcomes = unique(lines(outcomes_path), lambda row: row['case_id'], 'PILOT_DUPLICATE_PAIRED_OUTCOME')
    require(set(outcomes) == set(planned) and len(outcomes) == 34
            and all(row.get('cohort') == planned[identity] and set(row['arms']) == set(ARMS)
                    for identity, row in outcomes.items()), 'PILOT_34_PAIRS_68_ARMS_NOT_COMPLETE')
    actual_counts = Counter((row['cohort'], arm, row['arms'][arm]['status']) for row in outcomes.values() for arm in ARMS)
    locked_counts = {(row['cohort'], row['arm'], row['status']): row['count'] for row in lock['counts']}
    require(len(locked_counts) == len(lock['counts']) and dict(actual_counts) == locked_counts
            and sum(locked_counts.values()) == 68, 'PILOT_LOCK_ARM_COUNTS_MISMATCH')
    geometry_path = SOURCE_RUN / 'source_geometry_verification.json'
    require(sha(geometry_path) == review.get('source_geometry_verification_sha256'), 'PILOT_GEOMETRY_HASH_MISMATCH')
    geometry = read(geometry_path)
    require(geometry.get('status') == 'LOCKED_CANONICAL_SOURCE_GEOMETRY_VERIFIED'
            and geometry.get('outcomes_sha256') == lock['outcomes_sha256']
            and geometry.get('source_audit_sha256') == lock['source_audit_sha256']
            and geometry.get('Gold_reads') == 0 and geometry.get('FPT_reads') == 0
            and geometry.get('provider_calls') == 0, 'PILOT_GEOMETRY_LOCK_MISMATCH')
    verify_sources(outcomes, geometry, attempt)
    expectations = unique(lines(SOURCE_RUN / 'source_expectations.jsonl'), lambda row: row['case_id'],
                          'PILOT_DUPLICATE_EXPECTATION')
    require(set(expectations) == set(prereg['cohort_case_ids']['fresh_dev']), 'PILOT_FRESH_EXPECTATION_SET_MISMATCH')
    verify_reviews(review, prereg, outcomes, expectations)
    return cfg, {'gate_sha256': sha(gate_path), 'prediction_lock_sha256': sha(lock_path),
        'preregistration_sha256': PREREGISTRATION_SHA256, 'outcomes_sha256': lock['outcomes_sha256'],
        'source_audit_sha256': lock['source_audit_sha256'], 'source_geometry_sha256': sha(geometry_path),
        'config_sha256': sha(CONFIG), 'launcher_sha256': sha(Path(__file__).resolve()), 'pair_count': 34,
        'arm_count': 68, 'provider_policy_comparison': {'evaluation_max_calls': 408, 'service_max_calls': 100,
            'only_policy_difference': 'max_calls', 'all_other_provider_policy_equal': True}}


def free_port():
    with socket.socket() as probe:
        probe.settimeout(1)
        require(probe.connect_ex(('127.0.0.1', 8788)) != 0, 'PILOT_PORT_OCCUPIED_NO_PROCESS_STOPPED')
    with socket.socket() as probe:
        try:
            probe.bind(('127.0.0.1', 8788))
        except OSError:
            raise ValueError('PILOT_PORT_UNAVAILABLE_NO_PROCESS_STOPPED') from None


def birth_identity():
    identity = {'pid': os.getpid(), 'platform': sys.platform, 'executable': sys.executable,
                'created_at': datetime.now(timezone.utc).isoformat(), 'script_sha256': sha(Path(__file__).resolve())}
    if sys.platform == 'win32':
        import ctypes
        from ctypes import wintypes
        created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
        api = ctypes.WinDLL('kernel32', use_last_error=True)
        api.GetCurrentProcess.restype = wintypes.HANDLE
        api.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        require(api.GetProcessTimes(api.GetCurrentProcess(), ctypes.byref(created), ctypes.byref(exited),
                ctypes.byref(kernel), ctypes.byref(user)), 'PILOT_WORKER_BIRTH_IDENTITY_UNAVAILABLE')
        identity['creation_filetime_100ns'] = (created.dwHighDateTime << 32) | created.dwLowDateTime
    else:
        require(sys.platform.startswith('linux'), 'PILOT_WORKER_PLATFORM_UNSUPPORTED')
        identity['boot_id'] = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        identity['start_ticks'] = Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()[19]
    return identity


def create_runtime(config, identity, session_dir):
    # Guard direct callers as well as both CLI entry points before any stack or auth read.
    verified_config, verified_identity = gate()
    require(config == verified_config and identity == verified_identity, 'PILOT_RUNTIME_GATE_IDENTITY_CHANGED')
    from finagent_pilot.api import ServicePolicy
    from finagent_pilot.audit import PilotSourceAudit
    from finagent_pilot.cli import local as source_path
    from finagent_pilot.provider import CandidateAProvider
    from finagent_pilot.retrieval import FrozenModelOwner
    from finagent_pilot.reviews import ReviewStore
    from finagent_pilot_source_catalog_v5.api import VERSION as API_VERSION, create_app
    from finagent_pilot_source_catalog_v5.engine import SourceCatalogEngineV5
    from finagent_pilot_responsive.runtime import MonitoredEngine, RuntimeMonitor
    from finagent_query_dialogue import AIQuestionInterpreterConfirm

    require(API_VERSION == VERSION, 'PILOT_C5_APPLICATION_VERSION_MISMATCH')
    private = local(config['runtime_root']) / 'demo_access.json'
    require(private.is_file(), 'PILOT_EXISTING_AUTHENTICATION_REQUIRED')
    credential_hash = sha(private)
    access = read(private)
    require(access.get('url', '').rstrip('/') == f"http://127.0.0.1:{config['port']}",
            'PILOT_EXISTING_AUTHENTICATION_DESTINATION_INVALID')
    tokens = [access.get('api_key'), access.get('reviewer_api_key')]
    require(all(isinstance(token, str) and 24 <= len(token) <= 4096 and token.isascii()
                and not any(char.isspace() for char in token) for token in tokens) and tokens[0] != tokens[1],
            'PILOT_EXISTING_AUTHENTICATION_INVALID')
    credentials = {tokens[0]: {'principal_id': 'pilot_analyst', 'tenant_id': 'local',
                   'document_ids': config['documents'], 'roles': ['analyst']},
                   tokens[1]: {'principal_id': 'pilot_reviewer', 'tenant_id': 'local',
                   'document_ids': config['documents'], 'roles': ['reviewer']}}
    credential_source = 'EXISTING_LOCAL_DEMO_ACCESS_RETAINED'
    require(sha(private) == credential_hash, 'PILOT_AUTHENTICATION_CHANGED')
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
        owner, monitor = FrozenModelOwner(ROOT), RuntimeMonitor()
        engines = {}
        for doc in config['documents']:
            engine = SourceCatalogEngineV5(ROOT, doc, source_manifest=local(config['source_manifest']), provider=provider,
                model_owner=owner, output_directory=local(config['inference_path']) / session_dir.name / doc)
            engine.title = manifest['documents'][doc]['display_name']
            engine.retrieval.prepare_index()
            engines[doc] = MonitoredEngine(engine, monitor)
        app = create_app(engines, credentials, audit_path=local(config['audit_path']),
            review_store=ReviewStore(local(config['review_path']), allowed_root=ROOT, max_snapshot_bytes=4_194_304),
            policy=ServicePolicy(**config['policy']), static_root=ROOT / 'static/pilot_a_v10',
            interpreter=AIQuestionInterpreterConfirm(provider), clarification_journal_path=session_dir / 'clarifications')
        app.state.runtime = monitor
        write(session_dir / 'registration.json', {'status': 'INTERNAL_REVIEWED_PILOT_SOURCE_CATALOG_V5', **identity,
            'version': VERSION, 'source_manifest_sha256': sha(local(config['source_manifest'])),
            'provider_policy': config['provider_policy'], 'credential_source': credential_source,
            'credential_sha256': credential_hash, 'loopback_only': True, 'human_review_required': True,
            'production_approved': False})
        monitor.warmup(owner)
        require(monitor.snapshot()['model_state'] == 'READY', 'PILOT_MODEL_WARMUP_FAILED')
        require(sha(private) == credential_hash, 'PILOT_AUTHENTICATION_CHANGED')
        write(session_dir / 'ready.json', {'status': 'READY', 'version': VERSION, 'credential_unchanged': True,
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
    require(isinstance(session_name, str) and session_name.isascii()
            and session_name.replace('T', '').replace('Z', '').isdigit(), 'PILOT_SESSION_NAME_INVALID')
    session_dir = SERVICE_ROOT / 'sessions' / session_name
    require(session_dir.is_dir(), 'PILOT_SESSION_NOT_REGISTERED')
    authorization = read(session_dir / 'launch_authorization.json')
    require(authorization == {'session': session_name, 'identity': identity, 'production_approved': False},
            'PILOT_WORKER_LAUNCH_IDENTITY_MISMATCH')
    write(session_dir / 'worker_identity.json', birth_identity())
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
    require(secret and secret.isascii() and not any(char.isspace() for char in secret), 'PILOT_CREDENTIAL_SHAPE_INVALID')
    session_name = stamp()
    session_dir = SERVICE_ROOT / 'sessions' / session_name
    session_dir.mkdir(parents=True, exist_ok=False)
    write(session_dir / 'launch_authorization.json', {'session': session_name, 'identity': identity, 'production_approved': False})
    environment = dict(os.environ)
    environment['GEMINI_API_KEY'] = secret
    del secret
    try:
        with (session_dir / 'stdout.log').open('xb') as out, (session_dir / 'stderr.log').open('xb') as err:
            options = ({'creationflags': subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
                       if os.name == 'nt' else {'start_new_session': True})
            child = subprocess.Popen([sys.executable, '-B', str(Path(__file__).resolve()), '--worker', '--session', session_name],
                cwd=ROOT, env=environment, stdin=subprocess.DEVNULL, stdout=out, stderr=err, **options)
    finally:
        environment.pop('GEMINI_API_KEY', None)
    receipt = {'status': 'GATED_SOURCE_CATALOG_V5_PILOT_STARTING', 'pid': child.pid, 'url': 'http://127.0.0.1:8788/',
        'session': session_name, **identity, 'secret_persisted': False, 'existing_process_stopped': False,
        'human_review_required': True, 'production_approved': False}
    write(session_dir / 'launch_receipt.json', receipt)
    print(json.dumps(receipt))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check-only', action='store_true')
    mode.add_argument('--worker', action='store_true')
    parser.add_argument('--session')
    args = parser.parse_args()
    try:
        if args.check_only:
            _, identity = gate()
            print(json.dumps({'status': 'PILOT_GATE_READY_NO_SERVICE_STARTED', **identity,
                'provider_calls': 0, 'model_loaded': False, 'credential_read': False}))
        elif args.worker:
            worker(args.session)
        else:
            launch()
    except Exception as error:
        # Never serialize provider errors, inherited environment or credentials.
        reason = str(error) if isinstance(error, ValueError) and str(error).startswith('PILOT_') else type(error).__name__
        print(json.dumps({'status': 'PILOT_START_REFUSED', 'reason': reason, 'service_started': False}), file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
