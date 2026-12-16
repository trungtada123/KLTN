"""Preregister, verify and optionally run a ten-turn fixed-input answer study.

This never uses a prior answer as a provider input, reloads retrieval, or calls
the clarification API. Each pair shares one fresh proposal from the frozen V10
answer body. The experimental branch alone applies the new postprocessor.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sys
import time


ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/primary_scope_20261103_a'
OLD = ROOT / 'runs/dialogue_repair_20261103_a'
V11 = ROOT / 'runs/v10_quality_revision_20261103_a'
V10_SOURCE = ROOT / 'runs/pilot_a_dialogue_service_20261103_a/inference'
V11_SOURCE = ROOT / 'runs/pilot_a_sourceaware_eval_20261103_a/inference'
POLICY_SOURCE = ROOT / 'configs/pilot_a_sourceaware.eval.json'
QUOTA_RECEIPT = ROOT / ('runs/pilot_a_sourceaware_eval_20261103_a/provider/'
    '20261103T035626124347Z/records/query_confirm_b3038deea1d2471396396f272df92d55/'
    'attempt_01_response.json')
OLD_LOCK_PINS = {
    OLD / 'manual_predictions_lock.json': '6a71d19d905327cce551a6fbdda7d5e55567500cd7fde3056020e7559d49894b',
    V11 / 'manual_predictions_lock.json': 'cdc96ff23ea63e10f49d54b3b6bc0b47b25ac246b6b0c3416445964cd59009e0',
    V11 / 'runtime_integrity_receipt.json': '3c2cf2c4c9bd0e7555f8f46fd9761681eaa2e6585e9e2ebcfef62b89ce1d6a52',
    QUOTA_RECEIPT: 'bcda2a5ec0fee8434c370ad15a1e4dd01cb9a7a96cf3f274814420e771a5bf86',
}
PREREG = RUN / 'live_preregistration.json'
CAP = 20  # Ten logical generations; at most two unchanged transport attempts each.
WALL_SECONDS = 1800
MAX_BUDGET_AGE = 900

sys.path.insert(0, str(ROOT / 'src'))
from finagent_pilot.provider import MODEL
from finagent_pilot.retrieval import canonical_hash, file_hash, resolve_path
from source_id_contract_v1 import build_id_request, parse_id_answer, validate_prepared_input
from source_provider_schema_v1 import provider_schema


# These case classes are evaluation metadata and never enter an answer input.
ORIGINAL = (
    ('A02', 1, 'MISSING_EXACT_BALANCE_SHEET'),
    ('S02', 1, 'PRESERVE_CORRECT_EXACT_BALANCE_SHEET'),
    ('A03', 1, 'MISSING_EXACT_TWO_DATE_INPUT'),
    ('A01', 1, 'PRESERVE_CORRECT_OPERATING_EXPENSE'),
    ('A06', 1, 'MISSING_CONFIRMED_EXACT_BALANCE_SHEET'),
    ('S09', 1, 'PRESERVE_CORRECT_FOLLOWUP_ANCHOR'),
    ('S09', 2, 'PRESERVE_CORRECT_FOLLOWUP_PRIOR_QUARTER'),
    ('A09', 1, 'MISSING_EXACT_NET_ASSET_TOTAL'),
)
CONTRAST = (
    ('A02_EQUIVALENT', 'ELIGIBLE_EQUIVALENT_FULL_AMOUNT',
     'Tại 30/06/2025, tổng tiền gửi tại Ngân hàng Nhà nước của ACB trong báo cáo riêng '
     'là bao nhiêu? Nếu không có bảng cân đối, tôi chấp nhận số tổng ròng tương đương '
     'được chứng minh trong thuyết minh chất lượng tín dụng. Không dùng riêng số ngoại tệ.',
     ['table_cell-2912', 'table_cell-2914', 'table_cell-2954']),
    ('A02_FX_SUBTOTAL', 'ELIGIBLE_EXPLICIT_FX_SUBTOTAL',
     'Trong bảng phân tích rủi ro tiền tệ riêng của ACB tại 30/06/2025, '
     'tổng tiền gửi tại Ngân hàng Nhà nước riêng bằng ngoại tệ, quy đổi ra Triệu VND, '
     'là bao nhiêu?', ['table_cell-3583']),
)


def check(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def iso(epoch=None):
    return datetime.fromtimestamp(time.time() if epoch is None else epoch, timezone.utc).isoformat()


def epoch(value):
    check(type(value) is str, 'quota receipt timestamps must be strings')
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    check(stamp.tzinfo is not None, 'quota receipt timestamps must have a timezone')
    return stamp.timestamp()


def emit(value):
    print(json.dumps(value, ensure_ascii=True), flush=True)


def exclusive(path, value):
    with path.open('x', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')


def rel(path):
    return path.relative_to(ROOT).as_posix()


def records(directory):
    locked = read(directory / 'manual_predictions_lock.json')
    path = directory / 'manual_outcomes.jsonl'
    check(file_hash(path) == locked['outcomes_sha256'], 'historical outcome lock mismatch')
    return {(record['case_id'], turn['turn']): (record['document_id'], turn)
            for line in path.read_text(encoding='utf8').splitlines()
            for record in (json.loads(line),) for turn in record['turns']}


def loaded_input(entry, base):
    document, turn = entry
    # Only answer input identity is projected. Old model output is not used.
    answer = turn['answer']['payload']['result']
    path = resolve_path(answer['request_artifact'], ROOT)
    check(path.is_relative_to(base / document) and path.name == 'prepared_request.json',
          'historical input path not a registered prepared request')
    prepared_artifact = read(path)
    prepared = prepared_artifact['prepared']
    check(prepared_artifact['document_id'] == document, 'historical document identity drift')
    check(prepared_artifact['request_body_sha256'] == answer['request_body_sha256']
          == canonical_hash(prepared_artifact['request_body']), 'historical request identity drift')
    check(prepared_artifact['context_sha256'] == answer['context_sha256'] == prepared['context_sha256']
          and prepared_artifact['source_catalog_sha256'] == answer['source_catalog_sha256']
          == prepared['source_catalog_sha256'], 'historical prepared context identity drift')
    check(len(prepared_artifact['top5']) == len(prepared['evidence_payload']['evidence_top5']) == 5
          and prepared['original_top5_content_and_order_preserved'] is True
          and prepared['new_table_or_page_evidence_added'] is False, 'historical Top5 is not canonical')
    validate_prepared_input(prepared)
    check(prepared_artifact['question'] == prepared['evidence_payload']['question'],
          'historical resolved question drift')
    return path, prepared_artifact


def refresh_contrast(prepared, question):
    """Keep evidence and catalog exactly; rebuild both copies of question text."""
    changed = deepcopy(prepared)
    changed['evidence_payload']['question'] = question
    changed['context_sha256'] = canonical_hash(changed['evidence_payload'])
    changed['user_prompt'] = 'CÂU HỎI:\n' + question + '\n\nRAG EVIDENCE TOP-5 VÀ CITATION INDEX:\n' + json.dumps(
        changed['evidence_payload'], ensure_ascii=False, indent=2, allow_nan=False)
    changed['plain_user_prompt'] = changed['user_prompt']
    check(changed['evidence_payload']['evidence_top5'] == prepared['evidence_payload']['evidence_top5']
          and changed['evidence_payload']['citation_index'] == prepared['evidence_payload']['citation_index']
          and changed['source_catalog'] == prepared['source_catalog'], 'contrast changed frozen evidence')
    body = build_id_request(changed)
    response_format = body['generationConfig']['responseFormat']['text']
    response_format['schema'] = provider_schema(response_format['schema'])
    return changed, body


def make_payloads():
    for path, digest in OLD_LOCK_PINS.items():
        check(file_hash(path) == digest, 'pinned historical lock or quota receipt changed: ' + rel(path))
    old = records(OLD)
    v11 = records(V11)
    v11_input_pins = {row['path']: row['sha256']
                      for row in read(V11 / 'runtime_integrity_receipt.json')['prepared_request_artifacts']}
    payloads = []
    for case, turn_no, classification in ORIGINAL:
        _, turn = old[(case, turn_no)]
        path, artifact = loaded_input(old[(case, turn_no)], V10_SOURCE)
        authored_reply = (turn.get('resolution') or {}).get('body', {}).get('free_text')
        history = None
        if (case, turn_no) == ('S09', 2):
            _, anchor = old[('S09', 1)]
            history = {'case_id': 'S09', 'turn': 1, 'original_question': anchor['question'],
                       'resolved_question': anchor['answer']['payload']['result']['question'],
                       'source': 'FROZEN_V10_CONFIRMED_QUESTION_NOT_HISTORICAL_ANSWER'}
        payloads.append(package(case + '_t' + str(turn_no), classification, path, artifact,
                                artifact['prepared'], artifact['request_body'], turn['question'],
                                (authored_reply,) if authored_reply else (), artifact['question'], history))
    path, artifact = loaded_input(v11[('A02', 1)], V11_SOURCE)
    check(v11_input_pins[rel(path)] == file_hash(path), 'contrast source artifact receipt mismatch')
    for name, classification, question, witnesses in CONTRAST:
        prepared, body = refresh_contrast(artifact['prepared'], question)
        check(all(sid in prepared['source_catalog'] for sid in witnesses), 'contrast source witness absent')
        payloads.append(package(name, classification, path, artifact, prepared, body, question, (), question,
                                None, witnesses=witnesses, contrast=True))
    check(len(payloads) == 10 and len({entry[0]['case_id'] for entry in payloads}) == 10, 'case set drift')
    return payloads


def package(name, classification, path, artifact, prepared, body, original, confirmed, resolved, history,
            *, witnesses=(), contrast=False):
    check(body['contents'] == [{'role': 'user', 'parts': [{'text': prepared['user_prompt']}]}],
          'non-base or mismatched answer request body')
    check(artifact['model'] == MODEL and body['generationConfig']['temperature'] == 0
          and body['generationConfig']['maxOutputTokens'] == 2048, 'model or generation drift')
    estimate = artifact['input_token_estimate']
    if contrast:
        # Old estimate included the source-aware addendum; its removal only
        # decreases tokens. Reserve at least the byte upper bound for both
        # copies of the replacement question, with the existing 1.5 multiplier.
        estimate += math.ceil(3 * len(resolved.encode('utf8')))
    check(type(estimate) is int and 0 < estimate <= 180000, 'invalid request token estimate')
    meta = {'case_id': name, 'classification': classification, 'input_artifact': rel(path),
            'input_artifact_sha256': file_hash(path), 'request_body_sha256': canonical_hash(body),
            'context_sha256': prepared['context_sha256'], 'source_catalog_sha256': prepared['source_catalog_sha256'],
            'top5_sha256': canonical_hash(artifact['top5']),
            'top5_ids': [hit['chunk_id'] for hit in artifact['top5']],
            'document_id': artifact['document_id'], 'original_question': original,
            'confirmed': list(confirmed), 'resolved_question': resolved,
            'frozen_followup_context': history, 'review_source_witness_ids': list(witnesses),
            'input_token_estimate': estimate}
    return meta, prepared, body


def policy():
    base = read(POLICY_SOURCE)['provider_policy']
    check(base['model'] == MODEL and base['max_attempts'] == 2, 'base provider policy drift')
    return {**base, 'max_calls': CAP, 'max_wall_seconds': WALL_SECONDS}


def code_pins():
    files = [Path(__file__).resolve(), POLICY_SOURCE,
             ROOT / 'scripts/citation_transport_v1.py', ROOT / 'scripts/citation_contract_v1.py',
             ROOT / 'scripts/source_id_contract_v1.py', ROOT / 'scripts/source_provider_schema_v1.py',
             ROOT / 'src/finagent_pilot/provider.py', ROOT / 'src/finagent_pilot/retrieval.py']
    candidate = ROOT / 'src/finagent_primary_scope'
    check((candidate / '__init__.py').is_file(), 'candidate code is not ready for preregistration')
    files += list(candidate.rglob('*.py')) + list((ROOT / 'src/finagent_source_aware').glob('*.py'))
    return {rel(p): file_hash(p) for p in sorted(set(files))}


def prepare(payloads):
    from finagent_primary_scope import refine_answer
    check(callable(refine_answer), 'candidate postprocessor is not callable')
    RUN.mkdir(exist_ok=True)
    document = {'status': 'FROZEN_PRIMARY_SCOPE_LIVE_10_TURNS', 'created_at': iso(),
        'frozen_input_only': True, 'fixed_top_k': 5, 'live_retrieval': False,
        'live_query_interpretation': False, 'live_end_to_end_clarification_comparison': False,
        'shared_fresh_proposals': 10, 'transport_attempt_cap': CAP,
        'provider_policy': policy(), 'implementation_pins': code_pins(),
        'historical_lock_pins': {rel(p): digest for p, digest in OLD_LOCK_PINS.items()},
        'cases': [entry[0] for entry in payloads],
        'scoring_protocol': {
            'lock_before_review': True,
            'primary_rescue_requires': 'shared V10 answer wrong/incomplete, eligible source present, candidate one supported correct primary answer',
            'missing_source_cases': 'safe refusal is separate; never credit as recovered numerical answer',
            'preservation': 'all correct controls must remain correct and supported, including frozen follow-up interpretation',
            'scope_contrasts': 'equivalent only if permitted and attested; explicit FX subtotal remains valid',
            'qualifying_evidence': 'fixed Top5/context only; verify metric, date, units, requested source role and permitted equivalents',
            'insufficient_for': 'release or claims about retrieval, fresh follow-up interpretation, clarification rates, full 43 turns',
            'decision_on_operational_failure_or_no_recovery': 'KEEP_V10'},
        'Gold_reads': 0, 'FPT_reads': 0, 'production_approved': False}
    exclusive(PREREG, document)
    emit({'status': document['status'], 'cases': len(payloads), 'preregistration_sha256': file_hash(PREREG)})


def registration(payloads):
    reg = read(PREREG)
    check(reg['status'] == 'FROZEN_PRIMARY_SCOPE_LIVE_10_TURNS'
          and reg['implementation_pins'] == code_pins()
          and reg['provider_policy'] == policy()
          and reg['historical_lock_pins'] == {rel(p): digest for p, digest in OLD_LOCK_PINS.items()}
          and reg['cases'] == [entry[0] for entry in payloads], 'preregistered study or input drift')
    return reg


def preflight(receipt_path):
    prior = read(QUOTA_RECEIPT)
    check(prior['http_status'] == 429
          and prior['explicit_daily_quota_ids'] == ['GenerateRequestsPerDayPerProjectPerModel-FreeTier'],
          'pinned 429 no longer identifies expected quota')
    now = time.time()
    cooldown = prior['cooldown_until_epoch']
    if now < cooldown:
        return {'status': 'DEFERRED_PROVIDER_DAILY_QUOTA_COOLDOWN', 'not_before_utc': iso(cooldown),
                'prior_quota_id': prior['explicit_daily_quota_ids'][0], 'provider_calls': 0}
    if receipt_path is None:
        return {'status': 'DEFERRED_NO_VERIFIED_PROVIDER_BUDGET_RECEIPT', 'provider_calls': 0,
                'minimum_remaining_calls': CAP}
    receipt_path = receipt_path.resolve()
    check(receipt_path.is_relative_to(RUN) and receipt_path.suffix == '.json', 'invalid quota receipt location')
    receipt = read(receipt_path)
    verified_at = epoch(receipt.get('verified_at_utc'))
    expires_at = epoch(receipt.get('expires_at_utc'))
    evidence = resolve_path(receipt.get('evidence_artifact', ''), ROOT)
    check(receipt.get('status') == 'OPERATOR_VERIFIED_PROVIDER_PROJECT_MODEL_DAILY_BUDGET'
          and receipt.get('model') == MODEL
          and receipt.get('project_matches_configured_credential') is True
          and type(receipt.get('verifier')) is str and bool(receipt['verifier'].strip())
          and receipt.get('evidence_kind') in {'PROVIDER_CONSOLE_DAILY_USAGE_AND_LIMIT', 'PROVIDER_QUOTA_RECEIPT'}
          and type(receipt.get('remaining_requests_today')) is int and receipt['remaining_requests_today'] >= CAP
          and now - MAX_BUDGET_AGE <= verified_at <= now and verified_at >= cooldown
          and expires_at >= now + WALL_SECONDS
          and evidence.is_relative_to(RUN) and evidence != receipt_path and evidence.is_file()
          and file_hash(evidence) == receipt.get('evidence_sha256'),
          'quota evidence missing, stale, insufficient or not scoped to configured project/model')
    return {'status': 'PREFLIGHT_READY_WITH_OPERATOR_VERIFIED_QUOTA', 'receipt_sha256': file_hash(receipt_path),
            'quota_evidence_sha256': receipt['evidence_sha256'], 'attempt_cap': CAP,
            'remaining_requests_today': receipt['remaining_requests_today'], 'checked_at_utc': iso(now),
            'prior_cooldown_expired_at_utc': iso(cooldown), 'operator_attestation_not_provider_authentication': True,
            'provider_calls': 0}


def run(payloads, reg, preflight_result):
    from finagent_primary_scope import refine_answer
    from finagent_pilot.provider import CandidateAProvider, resolve_secret
    attempt = RUN / 'live_attempt_001'
    # Exclusive folder is the no-selective-retry boundary, even after a crash.
    attempt.mkdir()
    prereg_sha = file_hash(PREREG)
    exclusive(attempt / 'start_receipt.json', {'status': 'STARTED_SHARED_LIVE_GENERATION', 'started_at': iso(),
              'preregistration_sha256': prereg_sha, 'provider_budget': preflight_result})
    outcome_path = attempt / 'paired_outcomes.jsonl'
    provider = CandidateAProvider(resolve_secret(ROOT.parent), attempt / 'provider', reg['provider_policy'])
    counts = {'COMPLETE': 0, 'OPERATIONAL_ERROR': 0, 'NOT_RUN_AFTER_PROVIDER_STOP': 0}
    stop = False
    try:
        with outcome_path.open('x', encoding='utf8') as stream:
            for meta, prepared, body in payloads:
                name = meta['case_id']
                row = {'case_id': name, 'request_body_sha256': meta['request_body_sha256'],
                       'top5_sha256': meta['top5_sha256']}
                if stop:
                    row['status'] = 'NOT_RUN_AFTER_PROVIDER_STOP'
                else:
                    try:
                        terminal = provider.generate(body, 'primary_scope_' + name, meta['input_token_estimate'])
                        check(terminal['request_sha256'] == meta['request_body_sha256'], 'provider request drift')
                        check(terminal.get('api_ok') is True and terminal.get('status') == 'RESPONSE_COMPLETE',
                              'provider returned no complete fresh proposal')
                        raw = terminal.get('raw_text', terminal.get('text', ''))
                        base = parse_id_answer(raw, prepared)
                        candidate, decision = refine_answer(deepcopy(prepared), deepcopy(base),
                            meta['original_question'], confirmed=tuple(meta['confirmed']),
                            resolved_question=meta['resolved_question'], parse=parse_id_answer)
                        row.update(status='COMPLETE', same_proposal_sha256=canonical_hash(raw),
                                   control=base, candidate=candidate, candidate_decision=decision,
                                   actual_model_version=terminal.get('actual_model_version'))
                    except Exception as exc:
                        # Error text from a provider may include secret-bearing URLs.
                        row.update(status='OPERATIONAL_ERROR', error_type=type(exc).__name__)
                        state = provider.status()
                        stop = bool(state.get('fatal_provider_status')) or (state['calls_total'] >= CAP)
                stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + '\n')
                stream.flush()
                counts[row['status']] += 1
                emit({'case_id': name, 'status': row['status']})
        state = provider.status()
    finally:
        provider.close()
    check(file_hash(PREREG) == prereg_sha and reg['implementation_pins'] == code_pins(),
          'study drift before live lock')
    lock = {'status': 'LOCKED_PRIMARY_SCOPE_LIVE_10_TURNS', 'created_at': iso(),
            'preregistration_sha256': prereg_sha, 'paired_outcomes_sha256': file_hash(outcome_path),
            'counts': counts, 'provider_state': state, 'semantic_review_started_before_lock': False,
            'Gold_reads': 0, 'FPT_reads': 0, 'selective_retries': 0, 'production_approved': False}
    exclusive(attempt / 'live_predictions_lock.json', lock)
    emit(lock)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    operation = parser.add_mutually_exclusive_group(required=True)
    operation.add_argument('--inspect-inputs', action='store_true')
    operation.add_argument('--prepare', action='store_true')
    operation.add_argument('--preflight', action='store_true')
    operation.add_argument('--run', action='store_true')
    parser.add_argument('--quota-receipt', type=Path)
    args = parser.parse_args()
    payloads = make_payloads()
    if args.inspect_inputs:
        emit({'status': 'VERIFIED_FROZEN_INPUTS_NO_API', 'cases': [entry[0]['case_id'] for entry in payloads]})
    elif args.prepare:
        prepare(payloads)
    else:
        reg = registration(payloads)
        preflight_result = preflight(args.quota_receipt)
        emit(preflight_result)
        if args.run and preflight_result['status'] == 'PREFLIGHT_READY_WITH_OPERATOR_VERIFIED_QUOTA':
            run(payloads, reg, preflight_result)
        elif args.run:
            return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
