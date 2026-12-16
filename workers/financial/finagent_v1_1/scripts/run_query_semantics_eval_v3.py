"""Sealed V10/full-candidate pair. Reuse C2 transport/routes; no semantic retries."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path
from types import FunctionType
import json
import re

import run_statement_context_eval_v2 as c2
import finagent_pilot_context.runtime as runtime
from finagent_pilot_semantics.api import VERSION, create_app

ROOT = c2.ROOT
RUN_ROOT = ROOT / 'runs/query_semantics_source_20261103_c'
CASES = RUN_ROOT / 'cases.jsonl'
EXPECTATIONS = RUN_ROOT / 'source_expectations.jsonl'
PREREG = RUN_ROOT / 'preregistration.json'
PREVIOUS = c2.RUN_ROOT
ARMS = c2.ARMS
DOCUMENTS = c2.DOCUMENTS
read, lines, check, exclusive, file_hash, iso = c2.read, c2.lines, c2.check, c2.exclusive, c2.file_hash, c2.iso


def clone(fn, values):
    """Bind experiment output/dependency globals without editing the sealed C2."""
    result = FunctionType(fn.__code__, {**fn.__globals__, **values}, fn.__name__, fn.__defaults__, fn.__closure__)
    result.__kwdefaults__ = fn.__kwdefaults__
    return result


def load_cases():
    fresh = lines(CASES)
    check(len(fresh) == 8 and {x['document_id'] for x in fresh} == set(DOCUMENTS), 'expected eight new cross-document cases')
    allowed = {'case_id', 'document_id', 'question', 'resolution_reply'}
    check(all(set(x) <= allowed and {'case_id', 'document_id', 'question'} <= set(x)
              and re.fullmatch(r'[A-Za-z0-9_-]{1,80}', x['case_id']) for x in fresh), 'unrecognized inference case fields')
    prior = c2.load_cases()
    questions = {x['question'].strip() for group in prior.values() for x in group}
    check(not any(x['question'].strip() in questions for x in fresh), 'known question mislabeled fresh')
    query_ids = {'CTX_B_ACB_02', 'CTX_B_HPG_03'}
    query_regressions = [x for x in prior['fresh_dev'] if x['case_id'] in query_ids]
    check(len(query_regressions) == 2, 'query regression pack changed')
    return {'fresh_dev': fresh, 'query_semantics_regression': query_regressions,
            'context_retention_regression': prior['context_retention_regression'],
            'known_regression_smoke': prior['known_regression_smoke']}


def pins():
    # c2.pins verifies all original V10/source/retrieval identities first.
    result = c2.pins()
    paths = [Path(__file__), ROOT / 'scripts/start_query_semantics_eval_v3.py',
             ROOT / 'scripts/close_query_semantics_v3.py', ROOT / 'scripts/query_semantics_review_tools_v3.py',
             ROOT / 'scripts/stop_candidate_a_dialogue_pilot_v1.py', ROOT / 'scripts/build_statement_context_review_v2.py',
             ROOT / 'scripts/verify_statement_context_evidence_v2.py',
             ROOT / 'scripts/author_query_semantics_cases_v3.py', ROOT / 'scripts/replay_query_semantics_guard_v3.py',
             RUN_ROOT / 'authoring_receipt.json', RUN_ROOT / 'offline_guard_replay_final.json',
             c2.CASES, c2.PREREG, c2.EXPECTATIONS,
             ROOT / 'docs/query_semantics_revision_protocol_20261103.md',
             ROOT / 'tests/test_query_source_semantics_v1.py']
    for package in ('finagent_pilot_semantics', 'finagent_query_source_semantics'):
        paths += sorted((ROOT / 'src' / package).rglob('*.py'))
    check(all(x.is_file() for x in paths), 'query revision not implemented yet')
    result.update({x.relative_to(ROOT).as_posix(): file_hash(x) for x in paths})
    return result


def registration_fields(cohorts):
    return {'cases_sha256': file_hash(CASES), 'expectations_sha256': file_hash(EXPECTATIONS),
            'implementation_pins': pins(), 'provider_policy': c2.config()['provider_policy'],
            'cohort_case_ids': {k: [x['case_id'] for x in v] for k, v in cohorts.items()},
            'model': c2.MODEL, 'top_k': 5}


def preregister(cohorts):
    check(not (RUN_ROOT / 'live_attempt_001').exists(), 'attempt already started')
    value = {'status': 'SOURCE_SEMANTICS_PREREGISTERED', 'created_at': iso(), **registration_fields(cohorts),
             'comparison': 'Actual V10 versus C2 source-context/catalog candidate with proof-backed query semantics; same BGE/model/Top5 policy and transport. Source authored fresh questions separate from regression cohorts.',
             'rubric': 'Correct answer, correct metric/period/unit/scope and requested source; valid citation and actual PDF source opening. Review uses same strict requested-source rules. Refusal, operational error, partial answer and excessive clarification are separate.',
             'gate': 'More correct-supported on fresh cases; no loss of correct controls in any cohort; no new wrong-scope; no recurrent smoke scope error; no greater excessive clarification; no unmeasured operational gaps.',
             'budget': 'Maximum 100 provider attempts; transport retries as already pinned. Stop on provider fatal; retain every error. No selective question retries or credential rotation.',
             'causality_limit': 'Live pair changes query semantics plus prior C2 context/catalog compared with V10. Guard replay separately isolates query changes; live gains are not attributed exclusively to a single component.',
             'no_semantic_tuning_after_partial_outputs': True, 'automatic_release': False,
             'production_approved': False, 'FPT_opened': False}
    exclusive(PREREG, value)
    print(json.dumps({'status': value['status'], 'counts': {k: len(v) for k, v in cohorts.items()},
                      'preregistration_sha256': file_hash(PREREG)}))


def verify_registration(cohorts):
    value = read(PREREG)
    check(value['status'] == 'SOURCE_SEMANTICS_PREREGISTERED' and
          all(value[k] == v for k, v in registration_fields(cohorts).items()), 'source semantics registration drift')
    return value


create_pair = clone(runtime.create_pair, {'RUN_ROOT': RUN_ROOT, 'create_statement': create_app})


def run(cohorts, gate, reg):
    return clone(c2.run, {'RUN_ROOT': RUN_ROOT, 'CASES': CASES, 'PREREG': PREREG, 'VERSION': VERSION,
                         'create_pair': create_pair, 'pins': pins})(cohorts, gate, reg)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--preregister', action='store_true', required=True)
    args = parser.parse_args()
    preregister(load_cases())
