"""Preregister and replay every locked C5 proposal through the v2 selector.

This is an OFFLINE_DETERMINISTIC_INTERVENTION on the same provider proposals,
not a new live generation or a change to C5's decision. No prediction content is
read until C5 has an immutable, complete 34-pair lock. Preregistration pins the
raw terminals and exact prepared inputs before any derived output is computed.
"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import secrets
import sys

from finagent_pilot.retrieval import canonical_hash, file_hash, resolve_path


ROOT = Path(__file__).resolve().parents[1]
C5_ROOT = ROOT / 'runs/source_catalog_v5_20261104_a'
C5_ATTEMPT = C5_ROOT / 'live_attempt_001'
C5_LOCK = C5_ATTEMPT / 'predictions_lock.json'
C5_OUTCOMES = C5_ATTEMPT / 'paired_outcomes.jsonl'
RUN_ROOT = ROOT / 'runs/source_scope_postprocess_20261104_b'
PREREG = RUN_ROOT / 'preregistration.json'
ATTEMPT = RUN_ROOT / 'live_attempt_001'
PROTOCOL = ROOT / 'docs/source_scope_postprocess_protocol_20261104.md'
ARMS = ('v10_control', 'statement_candidate')
DOCUMENTS = ('sawaco_dev', 'acb_dev2', 'hpg_dev3')
MODE = 'OFFLINE_DETERMINISTIC_SAME_PROVIDER_PROPOSALS'
PARSE_FIELDS = frozenset(('status', 'answer_text', 'claims', 'citations',
    'citation_validation', 'raw_model_output', 'semantic_answer_verified',
    'human_review_required', 'automatic_release_authorized'))
SELECTOR_FIELD = 'statement_answer_selection'
REGISTRATION_STATUS = 'SOURCE_SCOPE_POSTPROCESS_V2_PREREGISTERED'


def check(condition, message):
    if not condition:
        raise ValueError(message)


def _reject_constant(value):
    raise ValueError('nonfinite JSON is not admissible: ' + value)


def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'), parse_constant=_reject_constant)


def lines(path):
    return [json.loads(line, parse_constant=_reject_constant)
            for line in Path(path).read_text(encoding='utf8').splitlines() if line.strip()]


def iso():
    return datetime.now(timezone.utc).isoformat()


def exclusive(path, value):
    with Path(path).open('x', encoding='utf8', newline='\n') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())


def _write_row(stream, value):
    stream.write(json.dumps(value, ensure_ascii=False, allow_nan=False) + '\n')
    stream.flush()
    os.fsync(stream.fileno())


def _relative(path):
    path = Path(path).resolve()
    check(path.is_relative_to(ROOT), 'pinned artifact escaped the workspace')
    return path.relative_to(ROOT).as_posix()


def _inside(value, directory):
    path = resolve_path(value, ROOT)
    check(path.is_relative_to(directory.resolve()) and path.is_file() and not path.is_symlink(),
          'C5 artifact is absent or outside its original branch')
    return path


def _pin(target, path):
    path = Path(path).resolve()
    name = path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else path.as_posix()
    digest = file_hash(path)
    check(name not in target or target[name] == digest, 'conflicting input pins')
    target[name] = digest
    return digest


def require_c5_lock():
    """Fail before touching outcomes, cases, raw terminals or source expectations."""
    check(C5_LOCK.is_file(), 'C5 complete prediction lock is absent; no live outcomes were read')
    lock = read(C5_LOCK)
    check(lock.get('status') == 'LOCKED_STATEMENT_INTEGRATED_PAIRED_OUTCOMES',
          'C5 prediction lock has an unexpected identity')
    counts = lock.get('counts')
    check(isinstance(counts, list) and all(isinstance(row, dict)
        and row.get('arm') in ARMS and type(row.get('count')) is int and row['count'] > 0
        for row in counts) and sum(row['count'] for row in counts) == 68,
        'C5 lock does not cover all 34 pairs')
    check(all(sum(row['count'] for row in counts if row['arm'] == arm) == 34 for arm in ARMS),
          'C5 lock is missing a planned arm')
    check(lock.get('forbidden_read_attempts') == 0 and lock.get('Gold_reads') == 0
          and lock.get('FPT_reads') == 0 and lock.get('expectations_read_during_inference') is False
          and lock.get('semantic_review_before_lock') is False,
          'C5 source boundary or prereview seal is invalid')
    check(lock.get('preregistration_sha256') == file_hash(C5_ROOT / 'preregistration.json')
          and lock.get('outcomes_sha256') == file_hash(C5_OUTCOMES)
          and lock.get('source_audit_sha256') == file_hash(C5_ATTEMPT / 'source_access.jsonl'),
          'C5 lock, preregistration, outcomes or source-audit hash differs')
    events = lines(C5_ATTEMPT / 'source_access.jsonl')
    check(events and events[0].get('event') == 'PILOT_AUDIT_OPENED'
          and events[-1].get('event') == 'PILOT_AUDIT_CLOSED'
          and events[-1].get('denied_count') == 0
          and not any(event.get('event') == 'DENIED_FORBIDDEN_RESEARCH_READ' for event in events),
          'C5 source audit is not closed and clean')
    return lock


def _candidate_input(case_id, entry, input_pins):
    """Bind a captured draft to its own request/result/raw provider receipt."""
    from source_id_contract_v1 import validate_prepared_input

    check(entry.get('status') == 'DRAFT_CAPTURED', 'only captured drafts have replay inputs')
    answer = entry.get('answer') or {}
    body = answer.get('payload') or {}
    old = body.get('result') or {}
    check(answer.get('http_status') == 200 and isinstance(old.get('status'), str),
          'captured C5 candidate has no successful original answer envelope')
    request_id = old.get('request_id')
    check(isinstance(request_id, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,120}', request_id),
          'unsafe original request ID')
    doc = entry.get('document_id')
    check(doc in DOCUMENTS and old.get('document_id') == doc, 'original document identity differs')
    branch = C5_ATTEMPT / 'statement_candidate'
    request_path = _inside(old['request_artifact'], branch / 'inference' / doc)
    result_path = _inside(old['result_artifact'], request_path.parent)
    check(request_path.name == 'prepared_request.json' and request_path.parent.name == request_id
          and result_path.name == 'answer_draft.json', 'C5 request/result path binding differs')
    request, saved_result = read(request_path), read(result_path)
    check(saved_result == old, 'C5 outcome is not the saved original candidate result')
    prepared, request_body = request['prepared'], request['request_body']
    validate_prepared_input(prepared)
    body_hash = canonical_hash(request_body)
    check(request.get('request_id') == request_id
          and request.get('document_id') == doc
          and request.get('request_body_sha256') == old.get('request_body_sha256') == body_hash,
          'C5 result/prepared/provider request identity differs')
    check(request.get('context_sha256') == old.get('context_sha256') == prepared.get('context_sha256')
          and prepared['context_sha256'] == canonical_hash(prepared['evidence_payload'])
          and request.get('source_catalog_sha256') == old.get('source_catalog_sha256')
              == prepared.get('source_catalog_sha256')
          and request.get('top5') == old.get('top5')
          and prepared['source_catalog'] == old.get('source_catalog')
          and prepared['evidence_payload'] == old.get('context')
          and request.get('retrieval_trace') == old.get('retrieval_trace')
          and request.get('catalog_identity') == old.get('catalog_identity'),
          'C5 prepared source catalog/Top5/context/retrieval binding differs')
    user = prepared['evidence_payload'].get('user_request')
    check(isinstance(user, dict) and user.get('original_question') == entry.get('question')
          and user.get('origin') == 'SERVER_BOUND_SAME_DOCUMENT_USER_TEXT'
          and user.get('model_proposal_is_user_confirmation') is False
          and isinstance(user.get('confirmed_clarifications'), list)
          and all(isinstance(value, str) for value in user['confirmed_clarifications'])
          and user.get('resolved_search_query') == request.get('question') == old.get('question')
              == prepared['evidence_payload'].get('question'),
          'original/confirmed C5 user request is not present in the prepared input')
    terminal_path = _inside(C5_ATTEMPT / 'provider/records' / request_id / 'terminal.json',
                            C5_ATTEMPT / 'provider/records')
    terminal = read(terminal_path)
    check(terminal.get('record_id') == request_id
          and terminal.get('request_sha256') == body_hash
          and terminal.get('api_ok') is True and terminal.get('status') == 'RESPONSE_COMPLETE'
          and terminal.get('terminal_status') == 'RESPONSE_RECEIVED'
          and terminal.get('operational_error') is False and terminal.get('http_status') == 200
          and isinstance(terminal.get('text'), str)
          and terminal.get('raw_text') == terminal['text']
          and terminal.get('actual_model_version') == old.get('actual_model_version'),
          'captured C5 draft lacks its own complete, hash-matched raw provider proposal')
    draft_id = (body.get('review') or {}).get('draft_id')
    check(isinstance(draft_id, str) and re.fullmatch(r'[a-f0-9]{32}-[a-f0-9]{64}', draft_id),
          'captured C5 draft has no immutable source snapshot')
    review_dir = branch / 'reviews/local' / draft_id
    snapshot_path = _inside(review_dir / 'snapshot.json', branch / 'reviews')
    check(file_hash(snapshot_path) == draft_id.split('-', 1)[1], 'original C5 review snapshot hash differs')
    snapshot = read(snapshot_path)
    check(snapshot.get('tenant_id') == 'local' and snapshot.get('document_id') == doc
          and snapshot.get('request_id') == request_id and snapshot.get('result') == old
          and snapshot.get('catalog_identity') == old.get('catalog_identity'),
          'original C5 source snapshot is not bound to the exact prepared result')
    for path in (request_path, result_path, terminal_path, snapshot_path):
        _pin(input_pins, path)
    check((review_dir / 'events').is_dir(), 'original C5 review event directory absent')
    check(not any((review_dir / 'events').iterdir()),
          'isolated C5 snapshot has review annotations; these cannot enter replay/source validation')
    return {'case_id': case_id, 'status': entry['status'], 'document_id': doc,
        'request_id': request_id, 'draft_id': draft_id,
        'prepared_request': _relative(request_path), 'prepared_request_sha256': file_hash(request_path),
        'saved_result': _relative(result_path), 'saved_result_sha256': file_hash(result_path),
        'raw_provider_terminal': _relative(terminal_path), 'raw_provider_terminal_sha256': file_hash(terminal_path),
        'raw_provider_text_sha256': canonical_hash(terminal['text']),
        'snapshot': _relative(snapshot_path), 'snapshot_sha256': file_hash(snapshot_path),
        'request_body_sha256': body_hash, 'prepared_sha256': canonical_hash(prepared),
        'context_sha256': prepared['context_sha256'],
        'source_catalog_sha256': prepared['source_catalog_sha256'],
        'top5_sha256': canonical_hash(request['top5'])}


def implementation_pins():
    from finagent_primary_scope_v2 import verify_dependencies
    verify_dependencies()
    paths = [Path(__file__), PROTOCOL, ROOT / 'scripts/source_scope_review_tools_v2.py',
        ROOT / 'scripts/close_source_catalog_v5.py',
        ROOT / 'scripts/build_statement_context_review_v2.py',
        ROOT / 'scripts/verify_source_catalog_evidence_v5.py',
        ROOT / 'tests/test_primary_scope_v2.py',
        ROOT / 'tests/test_source_scope_engine_v2.py', RUN_ROOT / 'source_scope_component_tests.json',
        ROOT / 'src/finagent_pilot_visual/api.py', ROOT / 'src/finagent_pilot_visual/geometry.py',
        ROOT / 'src/finagent_pilot/api.py', ROOT / 'src/finagent_pilot/engine.py',
        ROOT / 'src/finagent_pilot/reviews.py', ROOT / 'src/finagent_v11/reviews.py',
        ROOT / 'src/finagent_pilot/audit.py', ROOT / 'scripts/source_id_contract_v1.py']
    for directory in sorted((ROOT / 'src').glob('finagent_*scope_v2')):
        paths.extend(directory.rglob('*.py'))
    paths.extend(sorted((ROOT / 'tests').glob('test*source_scope*postprocess*.py')))
    check(all(path.is_file() for path in paths), 'postprocess code/protocol/tests are incomplete')
    tests = read(RUN_ROOT / 'source_scope_component_tests.json')
    check(tests.get('exit_code') == 0, 'new selector/app component tests have not passed')
    for group in ('code_sha256', 'test_files_sha256'):
        check(isinstance(tests.get(group), dict) and tests[group], 'component test receipt lacks ' + group)
        for name, digest in tests[group].items():
            check(file_hash(resolve_path(name, ROOT)) == digest, 'component-tested file drift: ' + name)
    return {_relative(path): file_hash(path) for path in sorted(set(paths))}


def registration_fields():
    """Verification may hash sealed expectations; never run this under inference audit."""
    lock = require_c5_lock()
    import run_source_catalog_eval_v5 as c5
    cohorts = c5.load_cases()
    c5_reg = c5.verify_registration(cohorts)
    expected = [(cohort, case) for cohort, group in cohorts.items() for case in group]
    check(len(expected) == 34 and tuple(c5.ARMS) == ARMS and tuple(c5.DOCUMENTS) == DOCUMENTS,
          'unexpected C5 matrix/arm identity')
    outcomes = lines(C5_OUTCOMES)
    check(len(outcomes) == 34 and len({row['case_id'] for row in outcomes}) == 34,
          'C5 outcomes are not the full unique 34-pair matrix')
    check([(row.get('cohort'), row.get('case_id')) for row in outcomes]
          == [(cohort, case['case_id']) for cohort, case in expected], 'C5 case order/identity differs')
    pins = {}
    for path in (C5_LOCK, C5_OUTCOMES, C5_ATTEMPT / 'source_access.jsonl',
                 C5_ROOT / 'preregistration.json', c5.CASES, c5.EXPECTATIONS, c5.runtime.MANIFEST):
        _pin(pins, path)
    for name, digest in c5_reg['implementation_pins'].items():
        check(file_hash(ROOT / name) == digest, 'C5 implementation pin differs: ' + name)
        _pin(pins, ROOT / name)
    for path in c5.EXPECTATION_BUNDLES.values():
        _pin(pins, path)
    manifest = read(c5.runtime.MANIFEST)
    canonical_source_pins = {}
    for doc in DOCUMENTS:
        cfg = manifest['documents'][doc]
        for name, digest in cfg['input_pins'].items():
            path = resolve_path(name, ROOT)
            check(file_hash(path) == digest, 'canonical C5 source pin differs')
            _pin(canonical_source_pins, path)
        pdf = resolve_path(cfg['pdf_path'], ROOT)
        check(file_hash(pdf) == cfg['pdf_sha256'], 'canonical C5 PDF pin differs')
        _pin(canonical_source_pins, pdf)
    pins.update(canonical_source_pins)
    inputs, observed_counts = [], Counter()
    for row, (cohort, case) in zip(outcomes, expected):
        check(set(row.get('arms', {})) == set(ARMS), 'C5 pair is missing a registered arm')
        for arm, entry in row['arms'].items():
            observed_counts[(cohort, arm, entry['status'])] += 1
            if entry['status'] != 'NOT_RUN_AFTER_PROVIDER_STOP':
                check(entry.get('document_id') == case['document_id']
                      and entry.get('question') == case['question'], 'C5 arm/case source identity differs')
        candidate = row['arms']['statement_candidate']
        if candidate['status'] == 'DRAFT_CAPTURED':
            inputs.append(_candidate_input(row['case_id'], candidate, pins))
        else:
            inputs.append({'case_id': row['case_id'], 'status': candidate['status'],
                           'intervention': 'COPY_UNCHANGED_NO_RAW_RECOVERY'})
    check(lock['counts'] == [{'cohort': key[0], 'arm': key[1], 'status': key[2], 'count': count}
                            for key, count in sorted(observed_counts.items())],
          'C5 lock counts differ from its complete matrix')
    # Preserve the exact original control image artifacts as well as its row.
    for path in sorted((C5_ATTEMPT / 'source_pages').glob('*.png')):
        _pin(pins, path)
    # Protect all original candidate review files, including empty write locks,
    # from any accidental mutation by the read-only source validation app.
    for path in sorted((C5_ATTEMPT / 'statement_candidate/reviews').rglob('*')):
        if path.is_file():
            _pin(pins, path)
    return {'pair_count': 34, 'arms': list(ARMS),
        'cases_sha256': c5_reg['cases_sha256'],
        'expectations_sha256': c5_reg['expectations_sha256'],
        'cohort_case_ids': c5_reg['cohort_case_ids'], 'model': c5_reg['model'], 'top_k': 5,
        'C5_input_pins': dict(sorted(pins.items())),
        'C5_lock_sha256': file_hash(C5_LOCK), 'C5_outcomes_sha256': file_hash(C5_OUTCOMES),
        'C5_source_audit_sha256': file_hash(C5_ATTEMPT / 'source_access.jsonl'),
        'C5_preregistration_sha256': file_hash(C5_ROOT / 'preregistration.json'),
        'canonical_source_pins': canonical_source_pins, 'candidate_arm_inputs': inputs,
        'implementation_pins': implementation_pins(), 'provider_generations_planned': 0,
        'retrieval_calls_planned': 0, 'model_loads_planned': 0,
        'offline_source_validation_policy': {'rate_per_minute': 600,
            'scope': 'LOCAL_IN_PROCESS_SOURCE_HIGHLIGHT_AND_PNG_ONLY',
            'production_policy_changed': False, 'production_load_test': False}}


def preregister():
    check(not ATTEMPT.exists(), 'postprocess attempt already exists')
    fields = registration_fields()
    RUN_ROOT.mkdir(parents=True, exist_ok=True)
    value = {'status': REGISTRATION_STATUS, 'created_at': iso(), 'experiment_mode': MODE,
        'intervention': 'OFFLINE_DETERMINISTIC_INTERVENTION', **fields,
        'comparison': 'Every original V10 control copied exactly; every captured C5 candidate reparsed '
            'from its own pinned provider terminal.text with the unchanged source_id_contract_v1, '
            'then only finagent_primary_scope_v2.refine_answer. Non-draft arms are copied unchanged.',
        'immutable_inputs': 'Same C5 retrieval, prepared request body, user request, Top5, context, '
            'catalog, source text, model, temperature, transport outcome and raw provider proposal.',
        'source_open_binding': 'Actual source-highlight and PNG routes use the original immutable '
            'C5 draft snapshot and prepared input catalog, including newly selected input IDs. '
            'This is not a new live answer route or a new review snapshot.',
        'scoring': 'All 34 pairs and original separate cohorts use the same pre-authored source '
            'requirements and substantive C5 acceptance conditions. Limitations/refusals remain '
            'separate from correct-supported capability gains. Operational/unrun/invalid citation '
            'or unopened-source gaps cannot be repaired by another question or another run.',
        'causality_limit': 'Selector effect on these exact historical live proposals only; no new '
            'generation accuracy, new model sample robustness or unseen-report result is established.',
        'C5_original_verdict_and_gate_unchanged': True, 'selective_replay': False,
        'semantic_review_of_derived_outcomes_before_registration': False,
        'automatic_release': False, 'production_approved': False, 'FPT_opened': False}
    exclusive(PREREG, value)
    print(json.dumps({'status': value['status'], 'preregistration_sha256': file_hash(PREREG),
        'pair_count': 34, 'captured_candidates': sum(item['status'] == 'DRAFT_CAPTURED'
            for item in fields['candidate_arm_inputs']), 'provider_generations': 0}, allow_nan=False))


def verify_registration():
    # Even a stale/malicious new registration cannot bypass the original lock.
    require_c5_lock()
    value = read(PREREG)
    check(value.get('status') == REGISTRATION_STATUS and value.get('experiment_mode') == MODE
          and value.get('intervention') == 'OFFLINE_DETERMINISTIC_INTERVENTION',
          'unexpected deterministic intervention registration')
    check(all(value.get(name) == field for name, field in registration_fields().items()),
          'postprocess registration/C5 input/code drift')
    return value


def field_changes(before, after, path=''):
    """Small field ledger; unchanged factual inputs never appear as changes."""
    if type(before) is dict and type(after) is dict:
        changed = []
        for key in sorted(set(before) | set(after)):
            location = path + '/' + str(key).replace('~', '~0').replace('/', '~1')
            if key not in before or key not in after:
                changed.append({'field': location, 'before_present': key in before,
                    'after_present': key in after, 'before': before.get(key), 'after': after.get(key)})
            else:
                changed.extend(field_changes(before[key], after[key], location))
        return changed
    if type(before) is type(after) and before == after:
        return []
    return [{'field': path, 'before': before, 'after': after}]


def derive_candidate(entry, binding):
    from finagent_primary_scope_v2 import refine_answer
    from source_id_contract_v1 import parse_id_answer

    request = read(ROOT / binding['prepared_request'])
    terminal = read(ROOT / binding['raw_provider_terminal'])
    check(file_hash(ROOT / binding['prepared_request']) == binding['prepared_request_sha256']
          and file_hash(ROOT / binding['raw_provider_terminal']) == binding['raw_provider_terminal_sha256'],
          'C5 replay inputs changed after registration')
    prepared = request['prepared']
    check(canonical_hash(prepared) == binding['prepared_sha256']
          and terminal['api_ok'] is True and terminal['status'] == 'RESPONSE_COMPLETE'
          and terminal['request_sha256'] == request['request_body_sha256']
              == binding['request_body_sha256'] == canonical_hash(request['request_body'])
          and canonical_hash(terminal['text']) == binding['raw_provider_text_sha256'],
          'C5 raw provider proposal/request binding changed')
    initial = parse_id_answer(terminal['text'], prepared)
    user = prepared['evidence_payload']['user_request']
    updated, decision = refine_answer(prepared, initial, user['original_question'],
        confirmed=tuple(user['confirmed_clarifications']),
        resolved_question=user['resolved_search_query'], parse=parse_id_answer)
    check(canonical_hash(prepared) == binding['prepared_sha256'], 'selector mutated its prepared input')
    check(set(updated) <= PARSE_FIELDS, 'selector introduced a non-parse result field')
    if initial.get('status') not in {'ANSWER_DRAFT', 'ABSTAIN'}:
        check(updated == initial, 'raw contract/ID/JSON failure was altered by the selector')
    result = deepcopy(entry['answer']['payload']['result'])
    for name in PARSE_FIELDS:
        if name in updated:
            result[name] = deepcopy(updated[name])
    result['citations'] = deepcopy(updated['citation_validation']['resolved_citations'])
    result[SELECTOR_FIELD] = deepcopy(decision)
    check(all(name in PARSE_FIELDS | {SELECTOR_FIELD}
              for name in set(result) | set(entry['answer']['payload']['result'])
              if result.get(name) != entry['answer']['payload']['result'].get(name)),
          'postprocess changed a factual/provenance field')
    output = deepcopy(entry)
    output['answer']['payload']['result'] = result
    return output, {'raw_parse_status': initial['status'], 'raw_parse_sha256': canonical_hash(initial),
        'derived_parse_sha256': canonical_hash(updated), 'selector_trace': decision}


def build_read_only_source_app(attempt):
    """Canonical source metadata only: no BGE, provider, answer or search call."""
    from finagent_pilot.api import ServicePolicy
    from finagent_pilot.engine import CandidateAEngine
    from finagent_pilot.reviews import ReviewError, ReviewStore
    from finagent_pilot_visual.api import create_app
    from finagent_pilot_source_catalog_v5 import runtime

    class DisabledModelOwner:
        def model(self, *args, **kwargs):
            raise RuntimeError('offline source validation cannot load a model')

        def exports(self, *args, **kwargs):
            raise RuntimeError('offline source validation cannot prepare retrieval')

    class SourceOnlyEngine(CandidateAEngine):
        def answer(self, *args, **kwargs):
            raise RuntimeError('offline source validation cannot generate answers')

        def search(self, *args, **kwargs):
            raise RuntimeError('offline source validation cannot retrieve')

    class ReadOnlyReviewStore(ReviewStore):
        def _mkdir(self, path):
            self._check_path(path)
            if not Path(path).is_dir():
                raise ReviewError('read-only C5 review directory is absent')

        def _write_new(self, *args, **kwargs):
            raise ReviewError('original C5 review store is read-only')

        def _load(self, principal, draft_id):
            tenant, _ = self._principal(principal)
            directory = self._draft_directory(self._tenant_path(tenant), draft_id)
            self._check_path(directory / 'events')
            if not (directory / 'events').is_dir() or any((directory / 'events').iterdir()):
                raise ReviewError('C5 source snapshot must have no review annotations')
            return super()._load(principal, draft_id)

        def save_draft(self, *args, **kwargs):
            raise ReviewError('original C5 review store is read-only')

        def review(self, *args, **kwargs):
            raise ReviewError('original C5 review store is read-only')

    owner = DisabledModelOwner()
    engines = {doc: SourceOnlyEngine(ROOT, doc, source_manifest=runtime.MANIFEST,
        model_owner=owner, provider=None, output_directory=attempt / 'unused_inference' / doc)
        for doc in DOCUMENTS}
    check(all(engine.retrieval.raw is None and engine.provider is None for engine in engines.values()),
          'source-only app initialized retrieval/provider state')
    token = secrets.token_urlsafe(36)
    principal = {'principal_id': 'source_scope_offline_source_validation', 'tenant_id': 'local',
                 'document_ids': list(DOCUMENTS), 'roles': ['analyst']}
    store = ReadOnlyReviewStore(C5_ATTEMPT / 'statement_candidate/reviews', allowed_root=ROOT,
                               max_snapshot_bytes=4_194_304)
    policy = ServicePolicy(**{**runtime.config()['policy'], 'rate_per_minute': 600})
    app = create_app(engines, {token: principal}, review_store=store, policy=policy,
        audit_path=attempt / 'source_validation_route_audit.jsonl', static_root=ROOT / 'static/pilot_a_v10')
    # The factory supplies the actual unchanged visual routes. Enforce a tiny
    # allowlist even if a future caller accidentally requests another app route.
    @app.middleware('http')
    async def source_routes_only(request, call_next):
        from starlette.responses import JSONResponse
        allowed = request.method == 'POST' and request.url.path == '/v1/source-highlight'
        allowed = allowed or request.method == 'GET' and bool(re.fullmatch(
            r'/v1/documents/[A-Za-z0-9_-]+/pages/[1-9][0-9]*/image', request.url.path))
        if not allowed:
            return JSONResponse({'detail': 'OFFLINE_SOURCE_VALIDATION_ROUTE_ONLY'}, status_code=403)
        return await call_next(request)
    return app, token, store, principal, engines


def open_derived_sources(client, entry, binding, attempt, store, principal, engines):
    from run_source_catalog_eval_v5 import call

    doc, case_id = entry['document_id'], binding['case_id']
    result = entry['answer']['payload']['result']
    snapshot = store.get(principal, binding['draft_id'])['snapshot']
    check(snapshot['request_id'] == binding['request_id']
          and snapshot['result']['source_catalog'] == result['source_catalog']
          and snapshot['result']['context_sha256'] == result['context_sha256']
          and snapshot['catalog_identity'] == engines[doc].catalog_identity,
          'derived source open is not bound to the same immutable C5 input snapshot')
    entry['source_open'], entry['source_pages'] = [], []
    pages = set()
    # Every distinct derived citation is visited, including blocks/tables/chunks.
    for sid in dict.fromkeys(citation['source_id'] for citation in result.get('citations') or []):
        check(sid in result['source_catalog'], 'derived citation not in its unchanged input catalog')
        opened = call(client, 'POST', '/v1/source-highlight', {'document_id': doc,
            'draft_id': binding['draft_id'], 'source_id': sid})
        entry['source_open'].append(opened | {'source_id': sid})
        page = (opened.get('payload') or {}).get('pdf_page') if opened['http_status'] == 200 else None
        if type(page) is int and page > 0:
            pages.add(page)
    for page in sorted(pages):
        try:
            image = client.get(f'/v1/documents/{doc}/pages/{page}/image')
            valid = image.status_code == 200 and image.content.startswith(b'\x89PNG\r\n\x1a\n')
            item = {'page': page, 'http_status': image.status_code, 'png_valid': valid}
            if valid:
                dest = attempt / 'source_pages' / f'statement_candidate_{case_id}_{page}.png'
                with dest.open('xb') as stream:
                    stream.write(image.content)
                item['sha256'] = file_hash(dest)
            entry['source_pages'].append(item)
        except Exception as error:
            entry['source_pages'].append({'page': page, 'http_status': None,
                                          'error_type': type(error).__name__})


def _offline_boundary(event, args):
    if event in {'socket.connect', 'socket.getaddrinfo', 'urllib.Request', 'socket.bind'}:
        raise RuntimeError('offline deterministic replay cannot use network/listener/provider')


def _copy_new(source, target):
    with Path(source).open('rb') as incoming, Path(target).open('xb') as outgoing:
        for block in iter(lambda: incoming.read(1 << 20), b''):
            outgoing.write(block)


def run(reg):
    from fastapi.testclient import TestClient
    from finagent_pilot_source_catalog.runtime import InferenceSourceAudit

    check(not ATTEMPT.exists(), 'attempt already exists; selective replay/resume is forbidden')
    prereg_sha = file_hash(PREREG)
    ATTEMPT.mkdir(exist_ok=False)
    (ATTEMPT / 'source_pages').mkdir()
    (ATTEMPT / 'derived_requests').mkdir()
    exclusive(ATTEMPT / 'start_receipt.json', {'status': 'STARTED_OFFLINE_DETERMINISTIC_INTERVENTION',
        'started_at': iso(), 'experiment_mode': MODE, 'preregistration_sha256': prereg_sha,
        'C5_lock_sha256': reg['C5_lock_sha256'], 'provider_generations': 0,
        'source_open_binding': 'ORIGINAL_IMMUTABLE_C5_PREPARED_INPUT_SNAPSHOT',
        'new_live_answer_route_exercised': False})
    sys.addaudithook(_offline_boundary)
    audit = InferenceSourceAudit(ATTEMPT / 'source_access.jsonl',
        source_paths=[resolve_path(name, ROOT) for name in reg['canonical_source_pins']], output_root=ATTEMPT)
    # All registration, upstream/source-code and sealed expectation hash checks
    # happened before this inference boundary. No expectation file is opened
    # again until the boundary is closed and all derived predictions are saved.
    audit.install()
    counts, changed, replayed = Counter(), 0, 0
    outputs = ATTEMPT / 'paired_outcomes.jsonl'
    ledger_path = ATTEMPT / 'field_change_ledger.jsonl'
    provenance_path = ATTEMPT / 'candidate_parallel_provenance.jsonl'
    old_candidates_path = ATTEMPT / 'C5_original_candidates.jsonl'
    try:
        originals = lines(C5_OUTCOMES)
        _copy_new(C5_OUTCOMES, ATTEMPT / 'C5_paired_outcomes_original.jsonl')
        app, token, store, principal, engines = build_read_only_source_app(ATTEMPT)
        with TestClient(app, raise_server_exceptions=False) as client, outputs.open('x', encoding='utf8', newline='\n') as stream, \
                ledger_path.open('x', encoding='utf8', newline='\n') as ledger, \
                provenance_path.open('x', encoding='utf8', newline='\n') as provenance, \
                old_candidates_path.open('x', encoding='utf8', newline='\n') as old_candidates:
            client.headers.update({'Authorization': 'Bearer ' + token,
                                   'X-Pilot-Test-Run': 'source_scope_offline_source_validation'})
            for original, binding in zip(originals, reg['candidate_arm_inputs']):
                check(original['case_id'] == binding['case_id'], 'registration replay order differs')
                row = deepcopy(original)
                old_candidate = original['arms']['statement_candidate']
                _write_row(old_candidates, {'case_id': original['case_id'], 'cohort': original['cohort'],
                    'C5_original_candidate': old_candidate})
                # Control rows and their old real page PNGs remain byte-exact.
                for item in original['arms']['v10_control'].get('source_pages') or []:
                    if item.get('png_valid') is True:
                        name = f"v10_control_{original['case_id']}_{item['page']}.png"
                        source = C5_ATTEMPT / 'source_pages' / name
                        check(file_hash(source) == item.get('sha256'), 'original control PNG changed')
                        _copy_new(source, ATTEMPT / 'source_pages' / name)
                parse_receipt = {'action': 'COPY_UNCHANGED_NO_RAW_RECOVERY'}
                if binding['status'] == 'DRAFT_CAPTURED':
                    candidate, parse_receipt = derive_candidate(old_candidate, binding)
                    open_derived_sources(client, candidate, binding, ATTEMPT, store, principal, engines)
                    row['arms']['statement_candidate'] = candidate
                    destination = ATTEMPT / 'derived_requests' / binding['request_id']
                    destination.mkdir()
                    exclusive(destination / 'answer_draft.json', candidate['answer']['payload']['result'])
                    replayed += 1
                else:
                    check(row['arms']['statement_candidate'] == old_candidate,
                          'non-draft C5 arm was changed/recovered')
                check(row['arms']['v10_control'] == original['arms']['v10_control'],
                      'original V10 control was altered')
                delta = field_changes(original, row)
                allowed = ('/arms/statement_candidate/answer/payload/result/',
                           '/arms/statement_candidate/source_open', '/arms/statement_candidate/source_pages')
                check(all(any(item['field'].startswith(prefix) for prefix in allowed) for item in delta),
                      'replay changed fields beyond candidate parsing/source validation')
                changed += bool(delta)
                _write_row(ledger, {'case_id': row['case_id'], 'cohort': row['cohort'],
                    'original_pair_sha256': canonical_hash(original), 'derived_pair_sha256': canonical_hash(row),
                    'control_unchanged': True, 'changes': delta})
                _write_row(provenance, {'case_id': row['case_id'], 'cohort': row['cohort'],
                    'experiment_mode': MODE, 'C5_input': binding,
                    'C5_old_candidate_sha256': canonical_hash(old_candidate),
                    'derived_candidate_sha256': canonical_hash(row['arms']['statement_candidate']),
                    'derived_result_artifact': (_relative(destination / 'answer_draft.json')
                        if binding['status'] == 'DRAFT_CAPTURED' else None),
                    'result_artifact_field_retains_original_C5_provenance': True,
                    'source_snapshot_role': 'ORIGINAL_C5_SAME_PREPARED_INPUT_CATALOG_ONLY',
                    'new_live_answer_route_exercised': False, 'provider_generations': 0,
                    'parse': parse_receipt})
                _write_row(stream, row)
                for arm in ARMS:
                    counts[(row['cohort'], arm, row['arms'][arm]['status'])] += 1
            check(len(originals) == len(reg['candidate_arm_inputs']) == 34,
                  'replay did not cover all 34 planned pairs')
    finally:
        audit.close()
    # Final pin verification is outside the closed inference audit, because
    # upstream preregistration integrity includes hashes of sealed expectations.
    check(file_hash(PREREG) == prereg_sha and verify_registration() == reg,
          'registration/C5 sources/code drifted during deterministic intervention')
    lock = {'status': 'LOCKED_STATEMENT_INTEGRATED_PAIRED_OUTCOMES', 'created_at': iso(),
        'experiment_mode': MODE, 'intervention': 'OFFLINE_DETERMINISTIC_INTERVENTION',
        'preregistration_sha256': prereg_sha, 'outcomes_sha256': file_hash(outputs),
        'source_audit_sha256': file_hash(ATTEMPT / 'source_access.jsonl'),
        'source_validation_route_audit_sha256': file_hash(ATTEMPT / 'source_validation_route_audit.jsonl'),
        'field_change_ledger_sha256': file_hash(ledger_path),
        'candidate_parallel_provenance_sha256': file_hash(provenance_path),
        'C5_original_candidates_sha256': file_hash(old_candidates_path),
        'C5_original_outcomes_copy_sha256': file_hash(ATTEMPT / 'C5_paired_outcomes_original.jsonl'),
        'C5_lock_sha256': reg['C5_lock_sha256'], 'C5_input_pins': reg['C5_input_pins'],
        'changed_code_pins': reg['implementation_pins'],
        'pair_count': 34, 'captured_candidates_reprocessed': replayed, 'pairs_with_field_changes': changed,
        'counts': [{'cohort': key[0], 'arm': key[1], 'status': key[2], 'count': count}
                   for key, count in sorted(counts.items())],
        'provider_state': {'requested_model': reg['model'], 'calls_total': 0,
            'provider_generations': 0, 'provider_instantiated': False, 'offline_intervention': True},
        'provider_generations': 0, 'retrieval_calls': 0, 'BGE_model_loads': 0,
        'forbidden_read_attempts': audit.denied_count, 'Gold_reads': 0, 'FPT_reads': 0,
        'expectations_read_during_inference': False, 'semantic_review_before_lock': False,
        'source_open_binding': 'ORIGINAL_IMMUTABLE_C5_PREPARED_INPUT_SNAPSHOT',
        'new_live_answer_route_exercised': False, 'new_generation_accuracy_claim': False,
        'C5_original_verdict_and_gate_unchanged': True,
        'offline_source_validation_policy': reg['offline_source_validation_policy'],
        'production_approved': False}
    check(audit.denied_count == 0, 'forbidden source read attempted; output cannot be locked')
    exclusive(ATTEMPT / 'predictions_lock.json', lock)
    print(json.dumps({key: value for key, value in lock.items()
        if key not in {'C5_input_pins', 'changed_code_pins'}}, ensure_ascii=False, allow_nan=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--preregister', action='store_true')
    modes.add_argument('--run', action='store_true')
    modes.add_argument('--dry-check', action='store_true',
        help='Check only that C5 has a complete lock; never preregister or replay.')
    args = parser.parse_args()
    if args.dry_check:
        require_c5_lock()
        print(json.dumps({'status': 'C5_COMPLETE_LOCK_PRESENT_NO_REPLAY', 'provider_generations': 0}))
    elif args.preregister:
        preregister()
    else:
        run(verify_registration())
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
