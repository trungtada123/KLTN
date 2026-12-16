"""Sealed actual V10/C5 comparison: nine new DEV questions and all C4 regressions."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import re

import run_source_catalog_eval_v4 as c4
from finagent_pilot_source_catalog_v5 import runtime
from finagent_pilot_source_catalog_v5.api import VERSION

ROOT = c4.ROOT
RUN_ROOT = ROOT / 'runs/source_catalog_v5_20261104_a'
CASES, EXPECTATIONS = RUN_ROOT / 'cases.jsonl', RUN_ROOT / 'source_expectations.jsonl'
PREREG = RUN_ROOT / 'preregistration.json'
PREVIOUS = c4.RUN_ROOT
ARMS, DOCUMENTS, c2 = c4.ARMS, c4.DOCUMENTS, c4.c2
read, lines, check, exclusive, file_hash, iso, clone = (
    c4.read, c4.lines, c4.check, c4.exclusive, c4.file_hash, c4.iso, c4.clone)
LAST_COMPLETED_CREDENTIAL_LOCK = PREVIOUS / 'live_attempt_001/predictions_lock.json'
EXPECTATION_BUNDLES = {'fresh_dev': EXPECTATIONS,
    'catalog_regression': c4.EXPECTATIONS,
    **{cohort: path for cohort, path in c4.EXPECTATION_BUNDLES.items() if cohort != 'fresh_dev'}}


def load_cases():
    prior = c4.load_cases()
    c4.verify_registration(prior)
    fresh = lines(CASES)
    allowed = {'case_id', 'document_id', 'question', 'resolution_reply'}
    check(len(fresh) == 9 and {row.get('document_id') for row in fresh} == set(DOCUMENTS),
          'expected nine source-authored fresh questions across the three DEV documents')
    check(all(set(row) <= allowed and {'case_id', 'document_id', 'question'} <= set(row)
        and isinstance(row['case_id'], str) and re.fullmatch(r'[A-Za-z0-9_-]{1,80}', row['case_id'])
        and isinstance(row['question'], str) and 0 < len(row['question'].strip()) <= 4000
        and (row.get('resolution_reply') is None or isinstance(row['resolution_reply'], str)
             and 0 < len(row['resolution_reply'].strip()) <= 1500) for row in fresh),
        'invalid fresh inference-only case fields')
    cohorts = {'fresh_dev': fresh, 'catalog_regression': prior['fresh_dev'],
        **{cohort: group for cohort, group in prior.items() if cohort != 'fresh_dev'}}
    check({name: len(group) for name, group in cohorts.items()} == {
        'fresh_dev': 9, 'catalog_regression': 6, 'previous_fresh_regression': 8,
        'query_semantics_regression': 2, 'context_retention_regression': 5,
        'known_regression_smoke': 4}, 'C5 cohort count/identity differs')
    rows = [row for group in cohorts.values() for row in group]
    check(len(rows) == len({row['case_id'] for row in rows})
          == len({row['question'].strip() for row in rows}) == 34,
          'duplicate case or known question relabeled fresh')
    return cohorts


def pins():
    c4.verify_registration(c4.load_cases())
    result = c4.pins()
    paths = [Path(__file__).resolve(), ROOT / 'scripts/start_source_catalog_eval_v5.py',
        ROOT / 'scripts/close_source_catalog_v5.py', ROOT / 'scripts/source_catalog_review_tools_v5.py',
        ROOT / 'scripts/verify_source_catalog_evidence_v5.py',
        ROOT / 'scripts/author_source_catalog_cases_v5.py',
        ROOT / 'scripts/probe_input_citation_schema_v2.py',
        ROOT / 'docs/source_catalog_v5_protocol_20261104.md',
        RUN_ROOT / 'authoring_receipt.json',
        RUN_ROOT / 'component_test_receipt.json',
        RUN_ROOT / 'schema_probe_001/final_receipt.json',
        RUN_ROOT / 'schema_probe_002_corrected_input/final_receipt.json',
        RUN_ROOT / 'credential_input_correction.json', c4.CASES, c4.EXPECTATIONS, c4.PREREG,
        c4.RUN_ROOT / 'gate_review.json', LAST_COMPLETED_CREDENTIAL_LOCK,
        ROOT / 'tests/test_statement_catalog_v3.py',
        ROOT / 'tests/test_input_citation_constraint_v2.py',
        ROOT / 'tests/test_source_catalog_integration_v5.py']
    for package in ('finagent_pilot_source_catalog_v5', 'finagent_statement_catalog_v3',
                    'finagent_input_citation_v2'):
        modules = sorted((ROOT / 'src' / package).glob('*.py'))
        check(bool(modules), 'C5 package not implemented: ' + package)
        paths.extend(modules)
    check(all(path.is_file() for path in paths), 'C5 dependency not implemented')
    result.update({path.relative_to(ROOT).as_posix(): file_hash(path) for path in paths})
    return result


def verified_schema_probe():
    first_path = RUN_ROOT / 'schema_probe_001/final_receipt.json'
    path = RUN_ROOT / 'schema_probe_002_corrected_input/final_receipt.json'
    first, receipt = read(first_path), read(path)
    correction = read(RUN_ROOT / 'credential_input_correction.json')
    check(first['transport_result']['http_status'] == 401
          and first['provider_status']['calls_total'] == 1
          and correction['cause'] == 'OPERATOR_TRUNCATED_MANUAL_CREDENTIAL_INPUT'
          and correction['first_receipt_sha256'] == file_hash(first_path),
          'initial synthetic probe input failure not accounted for')
    check(receipt['synthetic'] is True and receipt['financial_quality_claim'] is False
          and receipt['transport_schema_compatible'] is True and receipt['http_200'] is True
          and receipt['unchanged_backend_valid_abstain_empty_claims'] is True
          and receipt['source_count'] == 1024
          and receipt['provider_status']['calls_total'] == 1
          and receipt['provider_status']['fatal_provider_status'] is None
          and receipt['provider_status']['requested_model'] == c2.MODEL,
          'current finite-ID provider schema has not passed its synthetic compatibility probe')
    body = read(path.parent / 'request.json')
    provenance = read(path.parent / 'provenance.json')
    from finagent_pilot.retrieval import canonical_hash
    check(canonical_hash(body) == receipt['request_body_sha256'] == provenance['request_body_sha256'],
          'synthetic request/provenance identity differs')
    for name, expected in provenance['code_sha256'].items():
        check(file_hash(ROOT / name) == expected, 'probe implementation changed after compatibility check')
    return {'receipt_sha256': file_hash(path), 'failed_input_receipt_sha256': file_hash(first_path),
        'credential_input_correction_sha256': file_hash(RUN_ROOT / 'credential_input_correction.json'),
        'provider_attempts_total': 2, 'synthetic_sources': 1024,
        'financial_quality_claim': False, 'remaining_provider_quota_verified': False}


def registration_fields(cohorts):
    policy = runtime.config()['provider_policy']
    expected = {**c4.runtime.config()['provider_policy'], 'max_calls': 34 * 2 * 3 * 2}
    check(policy == expected, 'C5 operational policy drift beyond prospective attempt budget')
    tests = read(RUN_ROOT / 'component_test_receipt.json')
    check(tests['status'] == 'C5_COMPONENT_AND_APP_SEAM_TESTS_PASS' and tests['exit_code'] == 0,
          'component and app-seam preflight tests have not passed')
    for name, expected_hash in tests['test_files_sha256'].items():
        check(file_hash(ROOT / name) == expected_hash, 'tested app/component files changed')
    return {'cases_sha256': file_hash(CASES), 'expectations_sha256': file_hash(EXPECTATIONS),
        'implementation_pins': pins(), 'provider_policy': policy,
        'cohort_case_ids': {name: [row['case_id'] for row in group] for name, group in cohorts.items()},
        'expectation_bundle_sha256': {name: file_hash(path) for name, path in EXPECTATION_BUNDLES.items()},
        'previous_preregistration_sha256': file_hash(c4.PREREG),
        'last_completed_credential_lock_sha256': file_hash(LAST_COMPLETED_CREDENTIAL_LOCK),
        'model': c2.MODEL, 'top_k': 5, 'pair_count': 34, 'api_version': VERSION,
        'synthetic_schema_probe': verified_schema_probe()}


def preregister(cohorts):
    check(not (RUN_ROOT / 'live_attempt_001').exists(), 'attempt already exists')
    value = {'status': 'SOURCE_CATALOG_V5_PREREGISTERED', 'created_at': iso(),
        **registration_fields(cohorts),
        'comparison': 'Actual V10 versus C4 context/query candidate with scoped-label admission and finite actual-input citation-ID schema. Original model, system prompt, response shape and raw retrieval stay unchanged.',
        'rubric': 'Correct content and every requested source/metric/operation/period/unit/scope with structurally valid citations and real PDF opening; reasonable rounding is allowed where consistent with the question. Source-backed inability to provide an explicitly unavailable numeric value is LIMITATION_SUPPORTED, separate from correct answers and never a fresh gain.',
        'gate': 'More correct-supported fresh; preserve every correct-supported V10 answer; no new wrong source/scope; no old smoke wrong-scope recurrence; no more fresh unnecessary clarification; all arms measured without operational/contract gaps; source-backed limitation or safe refusal on the explicitly unanswerable case.',
        'budget': '408 attempts = 34 pairs * 2 arms * at most 3 model operations * 2 transport attempts; 5400 seconds shared deadline. No selective semantic retry, key rotation or partial-output tuning.',
        'quota_remaining_verified': False,
        'credential_evidence_limit': 'Only actual current-credential receipts establish provider errors. Prior successful operation is not an attestation of remaining quota.',
        'causality_limit': 'Integrated candidate comparison; component contrasts are not exclusive attribution of live gains.',
        'no_semantic_tuning_after_partial_outputs': True, 'automatic_release': False,
        'production_approved': False, 'FPT_opened': False}
    exclusive(PREREG, value)
    print(__import__('json').dumps({'status': value['status'],
        'preregistration_sha256': file_hash(PREREG), 'counts': {k: len(v) for k, v in cohorts.items()},
        'maximum_provider_attempts': value['provider_policy']['max_calls'], 'provider_calls': 0}))


def verify_registration(cohorts):
    value = read(PREREG)
    check(value['status'] == 'SOURCE_CATALOG_V5_PREREGISTERED'
          and all(value[key] == field for key, field in registration_fields(cohorts).items()),
          'C5 registration/source/code drift')
    return value


create_pair = runtime.create_pair

# Bound route algorithm is inherited, except every distinct resolved citation
# is opened, including table/block/chunk sources. A multi-table answer cannot
# appear verified after opening only its first table.
call = c2.call


def visit(client, attempt, arm, case):
    row = {'case_id': case['case_id'], 'document_id': case['document_id'], 'question': case['question']}
    doc = case['document_id']
    initial = call(client, 'POST', '/v1/query/interpret', {'document_id': doc, 'question': case['question']})
    row['interpret'] = initial
    decision = initial.get('payload') or {}
    if initial['http_status'] != 200:
        return row | {'status': 'OPERATIONAL_ERROR'}
    if decision.get('action') == 'CLARIFY' and case.get('resolution_reply'):
        resolved = call(client, 'POST', '/v1/query/resolve', {'document_id': doc,
            'session_id': decision['session_id'], 'expected_revision': decision['revision'],
            'free_text': case['resolution_reply']})
        row['resolve'] = resolved
        decision = resolved.get('payload') or {}
        if resolved['http_status'] != 200:
            return row | {'status': 'OPERATIONAL_ERROR'}
    action = decision.get('action')
    if action not in {'SEARCH', 'CLARIFY', 'NEEDS_SOURCE', 'NEEDS_REVIEW'}:
        return row | {'status': 'APP_CONTRACT_ERROR', 'action': action}
    if action != 'SEARCH':
        return row | {'status': 'INTERPRETATION_TERMINAL', 'action': action}
    answered = call(client, 'POST', '/v1/query/answer', {'document_id': doc,
        'session_id': decision['session_id'], 'expected_revision': decision['revision']})
    row['answer'] = answered
    if answered['http_status'] != 200:
        return row | {'status': 'OPERATIONAL_ERROR'}
    body = answered.get('payload') or {}
    result = body.get('result') or {}
    if not isinstance(result.get('status'), str):
        return row | {'status': 'APP_CONTRACT_ERROR', 'action': action}
    draft_id = (body.get('review') or {}).get('draft_id')
    row['source_open'], pages = [], set()
    if draft_id:
        for sid in dict.fromkeys(citation['source_id'] for citation in result.get('citations') or []):
            opened = call(client, 'POST', '/v1/source-highlight', {'document_id': doc,
                'draft_id': draft_id, 'source_id': sid})
            row['source_open'].append(opened | {'source_id': sid})
            page = (opened.get('payload') or {}).get('pdf_page') if opened['http_status'] == 200 else None
            if type(page) is int and page > 0:
                pages.add(page)
    row['source_pages'] = []
    for page in sorted(pages):
        try:
            image = client.get(f'/v1/documents/{doc}/pages/{page}/image')
            valid = image.status_code == 200 and image.content.startswith(b'\x89PNG\r\n\x1a\n')
            item = {'page': page, 'http_status': image.status_code, 'png_valid': valid}
            if valid:
                dest = attempt / 'source_pages' / f'{arm}_{case["case_id"]}_{page}.png'
                with dest.open('xb') as stream:
                    stream.write(image.content)
                item['sha256'] = file_hash(dest)
            row['source_pages'].append(item)
        except Exception as error:
            row['source_pages'].append({'page': page, 'http_status': None,
                                       'error_type': type(error).__name__})
    return row | {'status': 'DRAFT_CAPTURED', 'action': action}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--preregister', action='store_true', required=True)
    parser.parse_args()
    preregister(load_cases())
