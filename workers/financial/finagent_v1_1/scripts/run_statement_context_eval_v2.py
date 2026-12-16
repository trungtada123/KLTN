"""Preregister or run the paired V10 / statement-lane test without a listener."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import ExitStack
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import socket
import time

from fastapi.testclient import TestClient

from finagent_pilot.provider import MODEL, resolve_secret
from finagent_pilot.retrieval import file_hash, load_selected_config, resolve_path
from finagent_pilot_context.api import VERSION
from finagent_pilot_context.runtime import ARMS, CONFIG, DOCUMENTS, MANIFEST, ROOT, RUN_ROOT, config, create_pair
from run_primary_scope_live_v1 import OLD, OLD_LOCK_PINS, QUOTA_RECEIPT, epoch


CASES = RUN_ROOT / 'cases.jsonl'
EXPECTATIONS = RUN_ROOT / 'source_expectations.jsonl'
PREREG = RUN_ROOT / 'preregistration.json'
PRIMARY = ROOT / 'runs/primary_scope_20261103_a'
SMOKE = ('A02', 'A03', 'A06', 'A09')
PREVIOUS = ROOT / 'runs/statement_integrated_20261103_a'
CONTEXT_REGRESSIONS = ('NEW_SAWACO_01', 'NEW_HPG_01', 'NEW_HPG_03', 'NEW_ACB_01', 'NEW_ACB_02')


def check(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def lines(path):
    return [json.loads(line) for line in path.read_text(encoding='utf8').splitlines() if line.strip()]


def iso(epoch_seconds=None):
    now = time.time() if epoch_seconds is None else epoch_seconds
    return datetime.fromtimestamp(now, timezone.utc).isoformat()


def exclusive(path, data):
    with path.open('x', encoding='utf8', newline='\n') as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')


def load_cases():
    fresh = lines(CASES)
    check(len(fresh) == 10 and {x.get('document_id') for x in fresh} == set(DOCUMENTS),
          'expected 10 fresh turns across all registered DEV documents')
    check(all(set(x) == {'case_id', 'document_id', 'question'} and
              re.fullmatch(r'[A-Za-z0-9_-]{1,80}', x['case_id']) and
              isinstance(x['question'], str) and 0 < len(x['question'].strip()) <= 4000 for x in fresh),
          'fresh inference input must contain only ID, document, and question')
    check(len({x['case_id'] for x in fresh}) == len({x['question'].strip() for x in fresh}) == len(fresh),
          'duplicate new case or question')
    old_path = OLD / 'manual_cases.jsonl'
    old_lock = OLD / 'manual_predictions_lock.json'
    check(file_hash(old_lock) == OLD_LOCK_PINS[old_lock] and
          file_hash(old_path) == read(old_lock)['manual_cases_sha256'], 'historical smoke case identity drift')
    old = {case['id']: case for case in lines(old_path)}
    known = {turn['question'].strip() for case in old.values() for turn in case['turns']}
    earlier_reg = read(PREVIOUS / 'preregistration.json')
    check(file_hash(PREVIOUS / 'cases.jsonl') == earlier_reg['cases_sha256'], 'previous new-case pack drift')
    earlier_cases = {r['case_id']: r for r in lines(PREVIOUS / 'cases.jsonl')}
    known.update(r['question'].strip() for r in earlier_cases.values())
    check(not any(x['question'].strip() in known for x in fresh), 'historical case included as fresh')
    smoke = [{'case_id': 'smoke_' + key, 'document_id': old[key]['document_id'],
              'question': old[key]['turns'][0]['question'],
              'resolution_reply': old[key]['turns'][0].get('resolution_reply')}
             for key in SMOKE]
    check(not {x['case_id'] for x in smoke}.intersection(x['case_id'] for x in fresh), 'cohort ID collision')
    retention = [earlier_cases[name] for name in CONTEXT_REGRESSIONS]
    return {'fresh_dev': fresh, 'context_retention_regression': retention, 'known_regression_smoke': smoke}


def pins():
    prior = read(OLD / 'preregistration.json')
    prior_lock = read(OLD / 'manual_predictions_lock.json')
    check(file_hash(OLD / 'preregistration.json') == prior_lock['preregistration_sha256'], 'V10 prereg drift')
    check(file_hash(MANIFEST) == prior['source_manifest_sha256'], 'registered source manifest drift')
    for path, expected in {**prior['upstream_implementation_pins'], **prior['implementation_pins']}.items():
        check(file_hash(ROOT / path) == expected, 'V10 implementation drift: ' + path)
    _, _, scientific = load_selected_config(ROOT)
    check(scientific == prior['selected_retrieval_pins'], 'frozen retrieval pins changed')
    paths = [Path(__file__).resolve(), CONFIG, MANIFEST, QUOTA_RECEIPT,
             PREVIOUS / 'cases.jsonl', PREVIOUS / 'preregistration.json', PREVIOUS / 'gate_review.json',
             PREVIOUS / 'source_expectations.jsonl',
             ROOT / 'tests/test_statement_context_enrich_v1.py',
             ROOT / 'tests/test_statement_context_routes_v2.py',
             ROOT / 'docs/statement_context_revision_protocol_20261103.md',
             ROOT / 'tests/test_statement_lane_routes_v1.py',
             ROOT / 'scripts/run_primary_scope_live_v1.py', ROOT / 'scripts/citation_transport_v1.py',
             ROOT / 'src/finagent_pilot/provider.py', ROOT / 'src/finagent_pilot/engine.py',
             ROOT / 'src/finagent_pilot/api.py', ROOT / 'src/finagent_pilot_sourceaware/api.py',
             ROOT / 'src/finagent_pilot_sourceaware/request_scope.py']
    for package in ('finagent_pilot_context', 'finagent_pilot_statement', 'finagent_statement_lane', 'finagent_primary_scope', 'finagent_statement_context'):
        modules = sorted((ROOT / 'src' / package).rglob('*.py'))
        check(bool(modules), 'integration package not yet implemented: ' + package)
        paths.extend(modules)
    return {path.relative_to(ROOT).as_posix(): file_hash(path) for path in sorted(set(paths))}


def registration_fields(cohorts):
    return {'cases_sha256': file_hash(CASES),
            # Read the sealed review artifact's bytes solely at registration or
            # preflight, never from the in-process inference apps.
            'expectations_sha256': file_hash(EXPECTATIONS),
            'v10_preregistration_sha256': file_hash(OLD / 'preregistration.json'),
            'v10_cases_sha256': file_hash(OLD / 'manual_cases.jsonl'),
            'implementation_pins': pins(), 'provider_policy': config()['provider_policy'],
            'cohort_case_ids': {key: [x['case_id'] for x in group] for key, group in cohorts.items()},
            'model': MODEL, 'top_k': 5}


def preregister(cohorts):
    check(not (RUN_ROOT / 'live_attempt_001').exists(), 'attempt already exists')
    value = {'status': 'STATEMENT_INTEGRATED_PREREGISTERED', 'created_at': iso(),
             **registration_fields(cohorts),
             'comparison': 'Paired actual ASGI routes on fresh retrieval and generation for each arm; one frozen BGE owner and provider; each arm sees only original/confirmed user text.',
             'call_budget': '100 total provider attempts maximum across both arms, retaining transport retry policy. No selective retry or key rotation.',
             'scoring': {'separate_cohorts': True,
                         'primary': 'Correct supported answers on fresh DEV: numeric/result correctness, period/scope, correct table and cell citation.',
                         'gate': 'More correct supported fresh answers, no loss of correct controls on fresh or either regression cohort, no new wrong-scope answers; preserve supported risk-table requests; treat missing source/ambiguity and transport errors separately.',
             'regression_smoke': 'Known ACB failures and previous context regression cases are reported separately; never count them as fresh generalization.',
                         'open_source': 'Exercise source-highlight and page image routes; then verify cell identity and geometry against sealed expectations after output lock.'},
             'local_isolation': 'No listener, no update to current V10 pilot. Tests requiring GPU cannot start while the pilot listener is active.',
             'automatic_release': False, 'production_approved': False}
    exclusive(PREREG, value)
    print(json.dumps({'status': value['status'], 'preregistration_sha256': file_hash(PREREG),
                      'cohort_counts': {k: len(v) for k, v in cohorts.items()}, 'provider_calls': 0}))


def verify_registration(cohorts):
    reg = read(PREREG)
    check(reg['status'] == 'STATEMENT_INTEGRATED_PREREGISTERED' and
          all(reg[key] == value for key, value in registration_fields(cohorts).items()),
          'integrated preregistration drift')
    return reg


def preflight(quota_receipt):
    prior = read(QUOTA_RECEIPT)
    check(file_hash(QUOTA_RECEIPT) == OLD_LOCK_PINS[QUOTA_RECEIPT] and prior['http_status'] == 429 and
          prior['explicit_daily_quota_ids'] == ['GenerateRequestsPerDayPerProjectPerModel-FreeTier'],
          'historical quota receipt drift')
    now = time.time()
    cooldown = prior['cooldown_until_epoch']
    if now < cooldown:
        return {'status': 'DEFERRED_PROVIDER_DAILY_QUOTA_COOLDOWN', 'not_before_utc': iso(cooldown), 'provider_calls': 0}
    prior_dir = PRIMARY / 'live_attempt_001'
    lock_file = prior_dir / 'live_predictions_lock.json'
    if not lock_file.is_file():
        return {'status': 'DEFERRED_FIXED_INPUT_STUDY_NOT_LOCKED', 'provider_calls': 0}
    lock = read(lock_file)
    check(lock['status'] == 'LOCKED_PRIMARY_SCOPE_LIVE_10_TURNS' and
          lock['preregistration_sha256'] == file_hash(PRIMARY / 'live_preregistration.json') and
          lock['paired_outcomes_sha256'] == file_hash(prior_dir / 'paired_outcomes.jsonl') and
          lock['counts'] == {'COMPLETE': 10, 'OPERATIONAL_ERROR': 0, 'NOT_RUN_AFTER_PROVIDER_STOP': 0},
          'fixed-input study incomplete or invalid')
    policy = config()['provider_policy']
    cap = policy['max_calls']
    if quota_receipt is None:
        return {'status': 'DEFERRED_NO_VERIFIED_PROVIDER_BUDGET_RECEIPT', 'minimum_remaining_calls': cap,
                'provider_calls': 0}
    quota_receipt = quota_receipt.resolve()
    check(quota_receipt.is_relative_to(RUN_ROOT) and quota_receipt.suffix == '.json', 'invalid quota receipt path')
    receipt = read(quota_receipt)
    evidence = resolve_path(receipt['evidence_artifact'], ROOT)
    verified, expires = epoch(receipt['verified_at_utc']), epoch(receipt['expires_at_utc'])
    check(receipt['status'] == 'OPERATOR_VERIFIED_PROVIDER_PROJECT_MODEL_DAILY_BUDGET' and
          receipt['model'] == MODEL and receipt.get('project_matches_configured_credential') is True and
          isinstance(receipt.get('verifier'), str) and receipt['verifier'].strip() and
          receipt.get('evidence_kind') in {'PROVIDER_CONSOLE_DAILY_USAGE_AND_LIMIT', 'PROVIDER_QUOTA_RECEIPT'} and
          type(receipt['remaining_requests_today']) is int and receipt['remaining_requests_today'] >= cap and
          now - 900 <= verified <= now and verified >= cooldown and expires >= now + policy['max_wall_seconds'] and
          evidence.is_relative_to(RUN_ROOT) and evidence != quota_receipt and evidence.is_file() and
          file_hash(evidence) == receipt['evidence_sha256'], 'quota evidence is missing, stale, or insufficient')
    return {'status': 'PREFLIGHT_READY_WITH_OPERATOR_VERIFIED_QUOTA', 'quota_receipt_sha256': file_hash(quota_receipt),
            'fixed_input_lock_sha256': file_hash(lock_file), 'attempt_cap': cap, 'provider_calls': 0}


def call(client, method, path, body=None):
    start = time.monotonic()
    try:
        response = client.request(method, path, **({'json': body} if body is not None else {}))
        try:
            payload = response.json()
        except ValueError:
            payload = None
        result = {'http_status': response.status_code, 'payload': payload}
    except Exception as error:
        result = {'http_status': None, 'error_type': type(error).__name__}
    return {**result, 'method': method, 'path': path, 'seconds': time.monotonic() - start}


def visit(client, attempt, arm, case):
    row = {'case_id': case['case_id'], 'document_id': case['document_id'], 'question': case['question']}
    doc = case['document_id']
    initial = call(client, 'POST', '/v1/query/interpret', {'document_id': doc, 'question': case['question']})
    row['interpret'] = initial
    decision = initial.get('payload') or {}
    if initial['http_status'] != 200:
        return row | {'status': 'OPERATIONAL_ERROR'}
    if decision.get('action') == 'CLARIFY' and case.get('resolution_reply'):
        resolved = call(client, 'POST', '/v1/query/resolve', {'document_id': doc, 'session_id': decision['session_id'],
                        'expected_revision': decision['revision'], 'free_text': case['resolution_reply']})
        row['resolve'] = resolved
        decision = resolved.get('payload') or {}
        if resolved['http_status'] != 200:
            return row | {'status': 'OPERATIONAL_ERROR'}
    action = decision.get('action')
    if action not in {'SEARCH', 'CLARIFY', 'NEEDS_SOURCE', 'NEEDS_REVIEW'}:
        return row | {'status': 'APP_CONTRACT_ERROR', 'action': action}
    if action != 'SEARCH':
        return row | {'status': 'INTERPRETATION_TERMINAL', 'action': action}
    answered = call(client, 'POST', '/v1/query/answer', {'document_id': doc, 'session_id': decision['session_id'],
                    'expected_revision': decision['revision']})
    row['answer'] = answered
    if answered['http_status'] != 200:
        return row | {'status': 'OPERATIONAL_ERROR'}
    body = answered.get('payload') or {}
    result = body.get('result') or {}
    if not isinstance(result.get('status'), str):
        return row | {'status': 'APP_CONTRACT_ERROR', 'action': action}
    draft_id = (body.get('review') or {}).get('draft_id')
    citations = result.get('citations') or []
    targets = [c for c in citations if c.get('locator_precision') == 'CELL'] or citations[:1]
    row['source_open'] = []
    pages = set()
    if draft_id:
        for source in dict.fromkeys(c['source_id'] for c in targets):
            opened = call(client, 'POST', '/v1/source-highlight', {'document_id': doc,
                          'draft_id': draft_id, 'source_id': source})
            row['source_open'].append(opened | {'source_id': source})
            page = (opened.get('payload') or {}).get('pdf_page') if opened['http_status'] == 200 else None
            if type(page) is int and page > 0:
                pages.add(page)
    row['source_pages'] = []
    for page in sorted(pages):
        try:
            image = client.get(f'/v1/documents/{doc}/pages/{page}/image')
            valid = image.status_code == 200 and image.content.startswith(b'\x89PNG\r\n\x1a\n')
            record = {'page': page, 'http_status': image.status_code, 'png_valid': valid}
            if valid:
                dest = attempt / 'source_pages' / f"{arm}_{case['case_id']}_{page}.png"
                with dest.open('xb') as stream:
                    stream.write(image.content)
                record['sha256'] = file_hash(dest)
            row['source_pages'].append(record)
        except Exception as error:
            row['source_pages'].append({'page': page, 'http_status': None, 'error_type': type(error).__name__})
    return row | {'status': 'DRAFT_CAPTURED', 'action': action}


def pilot_listener_active():
    with socket.socket() as client:
        client.settimeout(1)
        return client.connect_ex(('127.0.0.1', 8788)) == 0


def run(cohorts, gate, reg):
    check(not pilot_listener_active(), 'isolated GPU trial cannot borrow a running V10 pilot; no process was stopped')
    # No private credential is read until the quota and ownership gates pass.
    secret = resolve_secret(ROOT.parent)
    attempt = RUN_ROOT / 'live_attempt_001'
    attempt.mkdir(exist_ok=False)
    (attempt / 'source_pages').mkdir()
    prereg_sha = file_hash(PREREG)
    exclusive(attempt / 'start_receipt.json', {'status': 'STARTED_ISOLATED_ASGI_PAIR', 'started_at': iso(),
              'preregistration_sha256': prereg_sha, 'quota': gate})
    pair = create_pair(attempt, secret)
    state = None
    counts = Counter()
    path = attempt / 'paired_outcomes.jsonl'
    try:
        with ExitStack() as stack:
            clients = {arm: stack.enter_context(TestClient(app, raise_server_exceptions=False))
                       for arm, app in pair.apps.items()}
            for arm, client in clients.items():
                client.headers.update({'Authorization': 'Bearer ' + pair.access_token,
                                       'X-Pilot-Test-Run': 'statement_isolated_pair'})
                status = client.get('/v1/query/status')
                expected = 'pilot-a-v10-dialogue' if arm == 'v10_control' else VERSION
                check(status.status_code == 200 and status.json()['version'] == expected,
                      'incorrect experiment routes')
            with path.open('x', encoding='utf8', newline='\n') as stream:
                for cohort, group in cohorts.items():
                    for item in group:
                        row = {'case_id': item['case_id'], 'cohort': cohort, 'arms': {}}
                        for arm in ARMS:
                            state = pair.provider.status()
                            if state['fatal_provider_status'] or state['calls_total'] >= state['max_calls']:
                                result = {'status': 'NOT_RUN_AFTER_PROVIDER_STOP'}
                            else:
                                result = visit(clients[arm], attempt, arm, item)
                            row['arms'][arm] = result
                            counts[(cohort, arm, result['status'])] += 1
                        stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + '\n')
                        stream.flush()
            state = pair.provider.status()
    finally:
        pair.close()
    # Never reopen the sealed human expectations inside inference. Recheck
    # the source-only/code pins and case hash after closing the audit.
    check(file_hash(PREREG) == prereg_sha and file_hash(CASES) == reg['cases_sha256'] and
          pins() == reg['implementation_pins'], 'experiment inputs drifted before output lock')
    lock = {'status': 'LOCKED_STATEMENT_INTEGRATED_PAIRED_OUTCOMES', 'created_at': iso(),
            'preregistration_sha256': prereg_sha, 'outcomes_sha256': file_hash(path), 'provider_state': state,
            'source_audit_sha256': file_hash(attempt / 'source_access.jsonl'),
            'forbidden_read_attempts': pair.audit.denied_count,
            'counts': [{'cohort': key[0], 'arm': key[1], 'status': key[2], 'count': value}
                       for key, value in sorted(counts.items())],
            'Gold_reads': 0, 'FPT_reads': 0, 'expectations_read_during_inference': False,
            'semantic_review_before_lock': False, 'production_approved': False}
    exclusive(attempt / 'predictions_lock.json', lock)
    print(json.dumps(lock, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--preregister', action='store_true')
    modes.add_argument('--preflight', action='store_true')
    modes.add_argument('--run', action='store_true')
    parser.add_argument('--quota-receipt', type=Path)
    args = parser.parse_args()
    cohorts = load_cases()
    if args.preregister:
        preregister(cohorts)
        return 0
    reg = verify_registration(cohorts)
    gate = preflight(args.quota_receipt)
    print(json.dumps(gate), flush=True)
    if args.run and gate['status'] == 'PREFLIGHT_READY_WITH_OPERATOR_VERIFIED_QUOTA':
        run(cohorts, gate, reg)
    elif args.run:
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
