"""Sealed V10/C4 pair: six new questions and all nineteen C3 regressions."""
from __future__ import annotations

import argparse
from pathlib import Path
import re

import run_query_semantics_eval_v3 as c3
import finagent_pilot_source_catalog.runtime as runtime
from finagent_pilot_source_catalog.api import VERSION

ROOT = c3.ROOT
RUN_ROOT = ROOT / 'runs/source_catalog_v4_20261103_d'
CASES = RUN_ROOT / 'cases.jsonl'
EXPECTATIONS = RUN_ROOT / 'source_expectations.jsonl'
PREREG = RUN_ROOT / 'preregistration.json'
PREVIOUS = c3.RUN_ROOT
ARMS, DOCUMENTS = c3.ARMS, c3.DOCUMENTS
c2 = c3.c2
read, lines, check, exclusive, file_hash, iso, clone = (
    c3.read, c3.lines, c3.check, c3.exclusive, c3.file_hash, c3.iso, c3.clone)

# Post-lock review may combine these source bundles while retaining original
# case IDs and separate cohorts. The runner hashes their bytes; inference does
# not open any expectation file or use an authored financial answer.
EXPECTATION_BUNDLES = {
    'fresh_dev': EXPECTATIONS,
    'previous_fresh_regression': c3.EXPECTATIONS,
    'query_semantics_regression': c2.EXPECTATIONS,
    'context_retention_regression': c2.PREVIOUS / 'source_expectations.jsonl',
}
LAST_COMPLETED_CREDENTIAL_LOCK = PREVIOUS / 'live_attempt_001/predictions_lock.json'


def load_cases():
    prior = c3.load_cases()
    c3.verify_registration(prior)
    fresh = lines(CASES)
    check(len(fresh) == 6 and {x.get('document_id') for x in fresh} == set(DOCUMENTS),
          'expected six fresh cross-document source cases')
    allowed = {'case_id', 'document_id', 'question', 'resolution_reply'}
    check(all(set(x) <= allowed and {'case_id', 'document_id', 'question'} <= set(x)
              and isinstance(x['case_id'], str) and re.fullmatch(r'[A-Za-z0-9_-]{1,80}', x['case_id'])
              and isinstance(x['question'], str) and 0 < len(x['question'].strip()) <= 4000
              and (x.get('resolution_reply') is None or isinstance(x['resolution_reply'], str)
                   and 0 < len(x['resolution_reply'].strip()) <= 1500) for x in fresh),
          'unrecognized fresh inference case fields')
    known_questions = {x['question'].strip() for group in prior.values() for x in group}
    check(not any(x['question'].strip() in known_questions for x in fresh), 'known question mislabeled fresh')
    cohorts = {'fresh_dev': fresh, 'previous_fresh_regression': prior['fresh_dev'],
        'query_semantics_regression': prior['query_semantics_regression'],
        'context_retention_regression': prior['context_retention_regression'],
        'known_regression_smoke': prior['known_regression_smoke']}
    check({key: len(group) for key, group in cohorts.items()} == {
        'fresh_dev': 6, 'previous_fresh_regression': 8, 'query_semantics_regression': 2,
        'context_retention_regression': 5, 'known_regression_smoke': 4}, 'C4 cohort identity/count drift')
    rows = [x for group in cohorts.values() for x in group]
    check(len(rows) == len({x['case_id'] for x in rows}) == len({x['question'].strip() for x in rows}) == 25,
          'duplicate case ID/question across C4 cohorts')
    return cohorts


def pins():
    # Recheck the completed C3 registration and all inherited V10/source/code
    # dependencies. C4 does not silently redefine a C3 pin after its outcomes.
    c3.verify_registration(c3.load_cases())
    result = c3.pins()
    paths = [Path(__file__).resolve(), ROOT / 'scripts/start_source_catalog_eval_v4.py',
        c3.CASES, c3.PREREG, c3.EXPECTATIONS, LAST_COMPLETED_CREDENTIAL_LOCK,
        ROOT / 'docs/source_catalog_revision_protocol_20261103.md',
        ROOT / 'tests/test_statement_catalog_v2.py', ROOT / 'tests/test_query_cashflow_semantics_v1.py',
        ROOT / 'tests/test_source_catalog_integration_v4.py', RUN_ROOT / 'authoring_receipt.json']
    for package in ('finagent_pilot_source_catalog', 'finagent_statement_catalog_v2',
                    'finagent_query_cashflow_semantics'):
        modules = sorted((ROOT / 'src' / package).rglob('*.py'))
        check(bool(modules), 'C4 integration package not implemented: ' + package)
        paths.extend(modules)
    # Root prepares these post-lock review tools before preregistration. If
    # present they are part of the freeze, rather than unpinned review code.
    paths += [path for path in (ROOT / 'scripts/source_catalog_review_tools_v4.py',
        ROOT / 'scripts/close_source_catalog_v4.py') if path.is_file()]
    check(all(path.is_file() for path in paths), 'C4 source revision dependencies not implemented yet')
    result.update({path.relative_to(ROOT).as_posix(): file_hash(path) for path in sorted(set(paths))})
    return result


def registration_fields(cohorts):
    policy = runtime.config()['provider_policy']
    check(policy == c2.config()['provider_policy'] and policy['max_calls'] == 100,
          'C4 provider policy drift')
    return {'cases_sha256': file_hash(CASES), 'expectations_sha256': file_hash(EXPECTATIONS),
        'implementation_pins': pins(), 'provider_policy': policy,
        'cohort_case_ids': {key: [x['case_id'] for x in group] for key, group in cohorts.items()},
        'expectation_bundle_sha256': {key: file_hash(path) for key, path in EXPECTATION_BUNDLES.items()},
        'previous_preregistration_sha256': file_hash(c3.PREREG),
        'last_completed_credential_lock_sha256': file_hash(LAST_COMPLETED_CREDENTIAL_LOCK),
        'model': c2.MODEL, 'top_k': 5, 'pair_count': 25, 'api_version': VERSION}


def preregister(cohorts):
    check(not (RUN_ROOT / 'live_attempt_001').exists(), 'attempt already started')
    value = {'status': 'SOURCE_CATALOG_V4_PREREGISTERED', 'created_at': iso(), **registration_fields(cohorts),
        'comparison': 'Actual V10 routes versus C4 whole-table source catalog, prior statement context, and cash-flow row measure-kind query semantics. Same frozen BGE/model/Top5/transport policy.',
        'rubric': 'Correct answer and every requested metric, source, period, unit and scope; valid canonical citations and actual PDF opening. Partial answers, refusal, operational errors and excess clarification remain separate.',
        'gate': 'More correct-supported fresh answers; no loss of a correct V10 control in any cohort; no new wrong scope or source; no recurrent smoke error; no greater excess clarification; no unmeasured operational gaps. Former C3 fresh cases are regressions.',
        'budget': '25 pairs; maximum 100 total provider attempts including transport retries. Stop on new provider fatal/call cap. No selective semantic retry, credential rotation or selective resume.',
        'credential_evidence_limit': 'The completed C3 provider lock proves only prior credential operation, not remaining quota. Current remaining quota is unknown; no quota attestation is inferred.',
        'causality_limit': 'The live pair measures the integrated C4 candidate against V10; component-only source tests do not establish exclusive attribution of live changes.',
        'no_semantic_tuning_after_partial_outputs': True, 'automatic_release': False,
        'production_approved': False, 'FPT_opened': False}
    exclusive(PREREG, value)
    import json
    print(json.dumps({'status': value['status'], 'counts': {key: len(group) for key, group in cohorts.items()},
        'preregistration_sha256': file_hash(PREREG), 'provider_calls': 0}))


def verify_registration(cohorts):
    value = read(PREREG)
    check(value['status'] == 'SOURCE_CATALOG_V4_PREREGISTERED'
          and all(value[key] == field for key, field in registration_fields(cohorts).items()),
          'C4 source catalog registration drift')
    return value


create_pair = runtime.create_pair


def run(cohorts, gate, reg):
    return clone(c2.run, {'RUN_ROOT': RUN_ROOT, 'CASES': CASES, 'PREREG': PREREG, 'VERSION': VERSION,
        'create_pair': create_pair, 'pins': pins})(cohorts, gate, reg)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--preregister', action='store_true', required=True)
    args = parser.parse_args()
    preregister(load_cases())
