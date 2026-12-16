"""Kiểm chứng sau joint lock: nguồn, paired request, receipt và citation cấu trúc.

Không gọi API, không đọc nội dung Gold/frozen, không đánh giá đúng/sai câu trả lời.
Receipt mới nằm ngoài prediction_lock; mọi artifact đã khóa được giữ nguyên.
"""
import argparse
from collections import Counter
import copy
import json
import math
from pathlib import Path
import sys

OWN = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
for folder in (OWN / 'scripts', OWN / 'src'):
    sys.path.insert(0, str(folder))
import run_citation_answer_v1 as runner
from citation_contract_v1 import prepare_citation_input, validate_citation_response
from citation_transport_v1 import PersistentGeminiTransport, canonical_hash
from run_context_retrieval_experiment_v1 import read, write, sha, local, verify_artifacts
from finagent_v11.frozen_reference_r5 import FROZEN_PIPELINE_SHA256


def require(ok, message):
    if not ok:
        raise ValueError('CITATION_RUN_VERIFY: ' + message)


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def verify_pin_map(pins):
    require(isinstance(pins, dict) and pins, 'missing path pins')
    for name, expected in pins.items():
        require(sha(local(name)) == expected, 'hash drift: ' + name)


def path_pin(pins, path):
    """Compare canonical files when a Windows generation is checked in WSL."""
    target = local(path)
    matches = {digest for name, digest in pins.items() if local(name) == target}
    require(len(matches) <= 1, 'contradictory aliases for pinned path')
    return next(iter(matches)) if matches else None


def forgery_contrasts(prepared):
    """Run negative validator contrasts locally; never send another prompt."""
    before = copy.deepcopy(prepared)
    usable = [(sid, source) for sid, source in prepared['source_catalog'].items()
              if isinstance(source.get('text'), str) and source['text'].strip()]
    require(bool(usable), 'no nonempty source for forgery contrasts')
    source_id, source = usable[0]
    unknown = '__synthetic_unknown_citation_id__'
    while unknown in prepared['source_catalog']:
        unknown += '_'
    quote = '__synthetic_quote_absent_from_source__'
    while quote in source['text']:
        quote += '_'
    def rejected(sid, text, code):
        value = {'status': 'ANSWER', 'answer_text': 'Synthetic claim',
                 'citations': [{'source_id': sid, 'quote': text, 'claim_text': 'Synthetic claim'}]}
        result = validate_citation_response(value, prepared)
        return result['valid'] is False and code in {e['code'] for e in result['errors']}
    result = {'unknown_id_rejected': rejected(unknown, source['text'][:1], 'SOURCE_ID_NOT_IN_INPUT'),
              'inexact_quote_rejected': rejected(source_id, quote, 'QUOTE_NOT_EXACT_IN_INPUT_SOURCE')}
    require(prepared == before and all(result.values()), 'forged citation accepted or input mutated')
    return result


def structural_summary(rows):
    precision = Counter({p: 0 for p in ('CELL', 'TABLE', 'BLOCK', 'CHUNK')})
    errors = Counter(); statuses = Counter(); by_group = {}; valid_answers = abstentions = citations = 0
    for row in rows:
        statuses[row['arm'] + ':' + row['status']] += 1
        key = row['dataset'] + '/' + row['arm']
        group = by_group.setdefault(key, {'records': 0, 'status_counts': Counter(), 'citation_error_counts': Counter(),
                                         'resolved_citation_precision_counts': Counter({p: 0 for p in precision})})
        group['records'] += 1; group['status_counts'][row['status']] += 1
        validation = row.get('citation_validation')
        if not isinstance(validation, dict):
            continue
        valid_answers += validation.get('status') == 'CITATION_STRUCTURALLY_VALID_DRAFT'
        abstentions += validation.get('status') == 'VALID_ABSTENTION'
        for error in validation['errors']:
            errors[error['code']] += 1; group['citation_error_counts'][error['code']] += 1
        for resolved in validation['resolved_citations']:
            # A structural empty header or blank quote is never positive evidence.
            if not isinstance(resolved.get('quote'), str) or not resolved['quote'].strip():
                continue
            p = resolved.get('locator_precision')
            p = 'CHUNK' if p == 'CHUNK_PAGE' else p
            require(p in precision, 'unknown source locator precision')
            precision[p] += 1; group['resolved_citation_precision_counts'][p] += 1; citations += 1
    return {'records': len(rows), 'status_counts': dict(statuses), 'datasets_and_arms': by_group,
            'structurally_valid_citation_answers': valid_answers, 'valid_abstentions': abstentions,
            'resolved_citation_count': citations, 'resolved_citation_precision_counts': dict(precision),
            'citation_error_counts': dict(errors), 'answer_accuracy_measured': False,
            'scope': 'ID_EXACT_QUOTE_LOCATOR_ONLY_NOT_ENTAILMENT_OR_ANSWER_ACCURACY'}


def terminal_from_receipt(folder, intent, terminal, last_receipt, policy):
    receipt = last_receipt or {}; http = receipt.get('http_status')
    if last_receipt is None:
        status, error, message = 'INTERRUPTED_INFLIGHT', 'InterruptedRuntime', 'Durable start exists without response; not requeried'
    elif http == 200:
        payload = receipt.get('provider_response'); candidates = payload.get('candidates') if isinstance(payload, dict) else None
        valid = isinstance(candidates, list) and len(candidates) == 1 and isinstance(candidates[0], dict)
        require(isinstance(receipt.get('actual_model_version'), str) and receipt['actual_model_version'].strip(), 'model version absent')
        status = 'RESPONSE_RECEIVED' if valid and candidates[0].get('finishReason') == 'STOP' else 'PROVIDER_INCOMPLETE'
        error, message = (None if status == 'RESPONSE_RECEIVED' else 'IncompleteProviderEnvelope'), None
    elif http in (400, 401, 403, 404):
        status, error, message = 'FATAL_PROVIDER_ERROR', 'FatalProviderError', 'HTTP ' + str(http)
    elif receipt.get('explicit_daily_quota_ids'):
        status, error, message = 'API_FAILURE', 'ExplicitDailyQuota', None
    else:
        transient = http == 429 or isinstance(http, int) and http >= 500 or receipt.get('error_type') in ('Timeout', 'ConnectionError')
        require(not transient or receipt['attempt_index'] == policy['max_attempts'], 'premature terminal before registered retry')
        status, error, message = 'API_FAILURE', receipt.get('error_type') or 'HTTPFailure', 'HTTP ' + str(http)
    # This is a pure reconstruction. __init__ (and its session, network, writes) is not called.
    offline = object.__new__(PersistentGeminiTransport)
    offline.policy = policy; offline.key = '__unused_offline_verifier_secret__'
    return offline._terminal_value(folder, intent, status=status, receipt=last_receipt, error_type=error,
                                   error_message=message, completed_epoch=terminal['completed_epoch'])


def verify_transport(path, expected, policy):
    path = Path(path).resolve(); policy_hash = canonical_hash(policy)
    require({p.name for p in (path / 'records').iterdir()} == set(expected), 'transport record matrix drift')
    snapshots = sorted((path / 'states').glob('*.json'))
    require(bool(snapshots), 'missing journal state chain')
    prior = None; first_state = None; previous_state = None; seals = {}; last_state = None
    for i, file in enumerate(snapshots, 1):
        row = read(file); state = row['state']
        require(file.name == f'state_{i:06d}.json' and row['schema_version'] == 1 and row['sequence'] == i
                and row['previous_snapshot_sha256'] == prior and row['policy_sha256'] == policy_hash, 'journal chain drift')
        first_state = first_state or state
        require(finite(state['created_epoch']) and state['created_epoch'] == first_state['created_epoch']
                and state['deadline_epoch'] == state['created_epoch'] + policy['max_wall_seconds'], 'journal deadline drift')
        require(type(state['calls_total']) is int and policy['external_discovery_call_reservation'] <= state['calls_total'] <= policy['max_calls'], 'state call cap')
        if previous_state is not None:
            require(state['calls_total'] >= previous_state['calls_total'], 'state calls decrease')
            require(all(state['terminal_sha256'].get(k) == v for k, v in previous_state['terminal_sha256'].items()), 'terminal journal seal changed')
            require(previous_state['actual_model_version'] in (None, state['actual_model_version']), 'journal model confound')
        for identity, digest in state['terminal_sha256'].items():
            require(identity in expected and sha(path / 'records' / identity / 'terminal.json') == digest, 'terminal SHA journal drift')
            seals.setdefault(identity, state['calls_total'])
        prior = sha(file); previous_state = state; last_state = state
    require(set(last_state['terminal_sha256']) == set(expected), 'all terminals must be journal sealed')
    starts = []; versions = set(); usage_totals = Counter(); retry_count = 0; response_count = 0; missing_usage = 0
    terminal_statuses = Counter()
    for identity, item in expected.items():
        folder = path / 'records' / identity
        require(not folder.is_symlink(), 'record path symlink')
        intent = read(folder / 'intent.json')
        intended = {'record_id': identity, 'request_sha256': canonical_hash(item['body']),
                    'input_token_estimate': item['input_token_estimate'], 'policy_sha256': policy_hash, 'requested_model': policy['model']}
        require(item['request_sha256'] == intended['request_sha256'] and intent == intended, 'intent/request fingerprint drift')
        attempts = sorted(folder.glob('attempt_*_started.json'))
        require(1 <= len(attempts) <= policy['max_attempts'], 'attempt cap or missing durable start')
        receipt = None; previous_receipt = None
        for index, file in enumerate(attempts, 1):
            start = read(file)
            require(file.name == f'attempt_{index:02d}_started.json' and all(start.get(k) == v for k, v in intent.items())
                    and start['attempt_index'] == index, 'attempt intent/index drift')
            require(type(start['call_index']) is int and start['call_index'] <= seals[identity], 'retry after completed terminal seal')
            require(finite(start['started_epoch']) and first_state['created_epoch'] <= start['started_epoch'] < first_state['deadline_epoch'], 'start outside persisted deadline')
            if index > 1:
                require(previous_receipt is not None, 'retry after interrupted inflight')
                http = previous_receipt.get('http_status')
                transient = http == 429 or isinstance(http, int) and http >= 500 or previous_receipt.get('error_type') in ('Timeout', 'ConnectionError')
                require(transient and not previous_receipt.get('explicit_daily_quota_ids'), 'selective retry of completed response')
                require(start['started_epoch'] >= max(previous_receipt['completed_epoch'], previous_receipt.get('cooldown_until_epoch', 0)), 'retry cooldown violated')
                retry_count += 1
            response_path = file.with_name(file.name.replace('_started', '_response'))
            receipt = read(response_path) if response_path.exists() else None
            if receipt is not None:
                require(all(receipt.get(k) == v for k, v in start.items()), 'raw receipt/start drift')
                require(finite(receipt['completed_epoch']) and start['started_epoch'] <= receipt['completed_epoch'], 'receipt time drift')
                payload = receipt.get('provider_response')
                if isinstance(payload, dict):
                    require(receipt.get('actual_model_version') == payload.get('modelVersion')
                            and receipt.get('usage_metadata') == payload.get('usageMetadata'), 'receipt model/usage metadata drift')
                usage = receipt.get('usage_metadata') or {}
                require(isinstance(usage, dict), 'usage metadata schema')
                missing_usage += receipt.get('usage_metadata') is None
                for key, value in usage.items():
                    if key.endswith('TokenCount'):
                        require(type(value) is int and value >= 0, 'invalid usage token count'); usage_totals[key] += value
                if receipt.get('http_status') == 200:
                    require(isinstance(receipt.get('actual_model_version'), str) and receipt['actual_model_version'].strip(), 'model version absent')
                    versions.add(receipt['actual_model_version'])
                response_count += 1
            else:
                require(index == len(attempts), 'attempt after missing raw response')
            actual_usage = (receipt or {}).get('usage_metadata') or {}
            starts.append({'record_id': identity, **start, 'receipt': receipt,
                           'reserved_input_tokens': max(start['input_token_estimate'], actual_usage.get('promptTokenCount', 0))})
            previous_receipt = receipt
        files = {'intent.json', 'terminal.json'} | {p.name for p in attempts} | {
            p.name.replace('_started', '_response') for p in attempts if p.with_name(p.name.replace('_started', '_response')).exists()}
        require({p.name for p in folder.iterdir()} == files, 'unexpected record/attempt file')
        terminal = read(folder / 'terminal.json')
        require(terminal == item['terminal'] and terminal == terminal_from_receipt(folder, intent, terminal, receipt, policy), 'terminal differs from original raw receipt')
        require(terminal['completed_epoch'] >= (receipt or start)['completed_epoch' if receipt else 'started_epoch'], 'terminal before receipt')
        terminal_statuses[terminal['terminal_status']] += 1
    starts.sort(key=lambda row: row['call_index'])
    base = policy['external_discovery_call_reservation']
    require([s['call_index'] for s in starts] == list(range(base + 1, base + len(starts) + 1)), 'call receipt sequence drift')
    require(last_state['calls_total'] == base + len(starts) <= policy['max_calls'], 'final call count/cap drift')
    require(len(versions) <= 1 and last_state['actual_model_version'] == (next(iter(versions)) if versions else None), 'actual model confound')
    require(last_state['fatal_provider_status'] is None, 'fatal provider/model condition retained in final state')
    require([s['record_id'] for s in starts] == sorted(s['record_id'] for s in starts), 'selective out-of-order record retry')
    max_rpm = max_tpm = 0
    for index, start in enumerate(starts):
        at = start['started_epoch']
        if index:
            previous = starts[index - 1]
            require(at - previous['started_epoch'] >= policy['min_interval_seconds'] - 1e-6, 'pacing min interval violated')
            require(at >= (previous['receipt'] or previous)['completed_epoch' if previous['receipt'] else 'started_epoch'], 'serial request overlap')
        window = [s for s in starts[:index] if s['started_epoch'] > at - 60]
        tokens = sum(s['reserved_input_tokens'] for s in window) + start['input_token_estimate']
        require(len(window) + 1 <= policy['requests_per_60_seconds'] and tokens <= policy['input_tokens_per_60_seconds'], 'rolling rate/token admission violated')
        max_rpm = max(max_rpm, len(window) + 1); max_tpm = max(max_tpm, tokens)
    return {'terminal_count': len(expected), 'generation_calls': len(starts), 'raw_response_receipts': response_count,
            'calls_including_discovery_reservation': base + len(starts), 'registered_retries': retry_count,
            'actual_model_version': next(iter(versions)) if versions else None, 'usage_totals': dict(usage_totals),
            'usage_metadata_missing_receipts': missing_usage,
            'journal_snapshots': len(snapshots), 'last_journal_sha256': prior, 'terminal_status_counts': dict(terminal_statuses),
            'max_observed_requests_in_60_seconds': max_rpm, 'max_admitted_input_tokens_in_60_seconds': max_tpm,
            'created_epoch': first_state['created_epoch'], 'deadline_epoch': first_state['deadline_epoch'],
            'last_request_start_epoch': starts[-1]['started_epoch'] if starts else None,
            'local_JSON_body_hash_verified': True, 'wire_capture_available': False,
            'wire_capture_limitation': 'Persisted intent pins canonical local body; source code passes json=body. No independent TLS wire capture.'}


def verify(run):
    run = Path(run).resolve()
    # This gate MUST precede all QA, prepared-input, output, or evaluation reads.
    require((run / 'prediction_lock.json').is_file(), 'joint prediction lock required before payload reads')
    run = runner.boundary(run); lock = read(run / 'prediction_lock.json')
    require(lock.get('PREDICTIONS_LOCKED') is True and lock.get('all300_before_Gold') is True
            and lock.get('qa_count') == 150 and lock.get('arm_records') == 300 and lock.get('Gold_reads_before_lock') == 0
            and lock.get('all_terminal_errors_retained') is True and lock.get('selective_rerun') is False
            and lock.get('new_retrieval') is False, 'invalid joint 300 prediction lock')
    verify_artifacts(run, lock['artifact_pins'])
    required = {'preregistration.json', 'prepared_lock.json', 'prepared.json', 'prepare_access_log.json', 'access_log.json', 'terminal_outcomes.jsonl'}
    require(required <= set(lock['artifact_pins']), 'critical run artifact not pinned')
    for prefix in ('transport', 'checkpoints'):
        actual = {p.relative_to(run).as_posix() for p in (run / prefix).rglob('*') if p.is_file()}
        pinned = {p for p in lock['artifact_pins'] if p.startswith(prefix + '/')}
        require(actual == pinned, 'unlocked added/missing ' + prefix + ' artifacts')
    require(sha(run / 'preregistration.json') == lock['preregistration_sha256']
            and sha(run / 'prepared_lock.json') == lock['prepared_lock_sha256'], 'preparation lock anchor drift')
    _, pr, data = runner.load(run)
    require(pr['Gold_content_reads'] == 0 and pr['source_prediction_lock_sha256'] == runner.SOURCE_SHA, 'preregistration source/Gold drift')
    for name in ('run_citation_answer_v1.py', 'citation_transport_v1.py', 'citation_contract_v1.py'):
        require(path_pin(pr['code_pins'], OWN / 'scripts' / name) == sha(OWN / 'scripts' / name), 'critical source code unpinned')
    source = runner.SOURCE; source_lock = read(source / 'prediction_lock.json')
    require(sha(source / 'prediction_lock.json') == runner.SOURCE_SHA and source_lock['arm_records'] == 750
            and source_lock['all150_all5_arms_before_Gold'] is True and source_lock['Gold_reads_before_lock'] == 0, '750 retrieval lock drift')
    verify_artifacts(source, source_lock['artifact_pins'])
    source_data = read(source / 'prepared.json')
    runner.retrieval.validate_matrix(source_lock['predictions'], source_data)
    candidate = runner.CANDIDATE; candidate_lock = read(candidate / 'retrieval_candidate_lock.json')
    candidate_config = read(candidate / 'retrieval_candidate_config.json')
    require(candidate_lock['selected_arm'] == 'period_only' and candidate_lock['prediction_lock_sha256'] == runner.SOURCE_SHA
            and candidate_lock['config_sha256'] == sha(candidate / 'retrieval_candidate_config.json') == pr['candidate_config_sha256'], 'candidate path/config drift')
    for name, digest in candidate_config['source_code_sha256_relative_to_project'].items():
        require(sha(OWN / name) == digest, 'candidate source code drift')
    for name in ('retrieval_candidate_lock.json', 'retrieval_candidate_config.json'):
        require(path_pin(pr['input_pins'], candidate / name) == sha(candidate / name), 'candidate path not pinned')
    access = read(run / 'access_log.json'); preparation_access = read(run / 'prepare_access_log.json')
    require(access['Gold_content_reads'] == 0 and access['denied_events'] == [] and access['FPT_opened'] is False
            and preparation_access['Gold_content_reads'] == 0, 'generation guard Gold/denied events')
    forbidden_reads = []
    golds = {local(c['gold_path']) for c in pr['dataset_configs'].values()}
    for event in access['events']:
        p = local(event['path'])
        if not event.get('writing') and (p in golds or p.name.casefold().startswith('qa_gold')
                or any('fpt' in part.casefold() for part in p.parts) or 'evaluation' in [x.casefold() for x in p.parts]):
            forbidden_reads.append(event)
    require(not forbidden_reads, 'forbidden path in generation access log')
    import tiktoken
    encoding = tiktoken.get_encoding('cl100k_base')
    rebuilt_count = retrieval_records = 0; contrasts = []; expected = {}
    require(set(data['datasets']) == set(runner.DATASETS) == set(source_data['datasets']), 'dataset matrix drift')
    for ds in runner.DATASETS:
        saved = data['datasets'][ds]; original = source_data['datasets'][ds]; cfg = pr['dataset_configs'][ds]
        require(saved['questions'] == original['questions'] and len(saved['questions']) == 50
                and len({q['qa_id'] for q in saved['questions']}) == 50, 'question identity/count drift')
        require(set(saved['cases']) == {q['qa_id'] for q in saved['questions']}, 'case matrix drift')
        registry = read(local(cfg['registry_path']), True); manifest = read(local(cfg['document_manifest_path']))
        require(sha(local(cfg['gold_path'])) == cfg['gold_sha256'], 'Gold hash drift')
        pdf = local(runner.PDF_PATHS[ds])
        require(sha(pdf) == manifest['pdf']['sha256'] and local(saved['pdf']['path']) == pdf
                and saved['pdf']['sha256'] == manifest['pdf']['sha256'], 'canonical PDF path/hash drift')
        rows = None
        for arm in runner.retrieval.ARMS:
            retrieved = read(source / f'predictions/{ds}/{arm}/raw_top5.jsonl', True)
            require([(r['qa_id'], r['question']) for r in retrieved] == [(q['qa_id'], q['question']) for q in original['questions']], 'retrieval matrix identity drift')
            retrieval_records += len(retrieved)
            if arm == 'period_only': rows = retrieved
        for question, retrieved in zip(saved['questions'], rows):
            case = saved['cases'][question['qa_id']]
            require(case['hits'] == retrieved['results'], 'original raw Top5 content/order drift')
            for hit in case['hits']:
                require(hit['content'] == original['chunks'][hit['position']]['content'], 'C1 source content changed')
            rebuilt = prepare_citation_input(question, case['hits'], original['context_proofs'], registry, manifest)
            require(rebuilt == case['prepared'], 'canonical source catalog/context/prompt drift')
            require(case['request_bodies']['plain']['contents'] == case['request_bodies']['citation_only']['contents'], 'paired payload differs')
            for arm in runner.ARMS:
                body = runner.body_for(rebuilt, arm)
                require(body == case['request_bodies'][arm] and canonical_hash(body) == case['request_sha256'][arm], 'prompt/request local JSON body drift')
                estimate = math.ceil(1.5 * sum(len(encoding.encode(part['text'])) for group in
                    [body['systemInstruction'], *body['contents']] for part in group['parts']))
                require(estimate == case['input_token_estimates'][arm], 'registered tokenizer estimate drift')
            rebuilt_count += 1
        contrasts.append({'dataset': ds, **forgery_contrasts(saved['cases'][saved['questions'][0]['qa_id']]['prepared'])})
    require(rebuilt_count == 150 and retrieval_records == 750, 'full QA/retrieval count drift')
    rows = read(run / 'terminal_outcomes.jsonl', True); runner.validate_matrix(rows, data)
    require({p.name for p in (run / 'checkpoints').iterdir()} == {r['record_id'] + '.json' for r in rows}, 'checkpoint matrix drift')
    for row, item in zip(rows, runner.matrix_records(data['datasets'])):
        case = data['datasets'][item['dataset']]['cases'][item['qa_id']]
        terminal = read(run / 'transport/records' / item['record_id'] / 'terminal.json')
        require(row == read(run / 'checkpoints' / (item['record_id'] + '.json'))
                == runner.terminal_application(item, case, terminal), 'application checkpoint differs from raw terminal application')
        expected[item['record_id']] = {'body': case['request_bodies'][item['arm']], 'request_sha256': case['request_sha256'][item['arm']],
                                       'input_token_estimate': case['input_token_estimates'][item['arm']], 'terminal': terminal}
    transport = verify_transport(run / 'transport', expected, runner.TRANSPORT_POLICY)
    frozen = runner.PROJECT / 'finagent_final'
    require(len(pr['frozen_package_pins']) == 95 and sha(frozen / 'FINAL_PIPELINE_MANIFEST.json') == FROZEN_PIPELINE_SHA256, 'frozen manifest/count drift')
    for relative, digest in pr['frozen_package_pins'].items():
        p = (frozen / relative).resolve()
        require(p.is_relative_to(frozen.resolve()) and p != frozen.resolve() and sha(p) == digest, 'frozen package hash drift')
    # Recheck external and locked artifacts after every reconstruction and validation.
    verify_pin_map(pr['input_pins']); verify_pin_map(pr['code_pins']); verify_artifacts(run, lock['artifact_pins'])
    result = {'status': 'PASS_CITATION_ANSWER_RUN_INTEGRITY_NOT_ANSWER_ACCURACY',
              'prediction_lock_sha256': sha(run / 'prediction_lock.json'), 'qa_count': 150, 'arm_records': 300,
              'retrieval_records_unchanged': 750, 'prepared_inputs_rebuilt': rebuilt_count,
              'selected_retrieval_arm': 'period_only', 'candidate_path': str(candidate),
              'integrity': {'no_gold_leakage': True, 'no_hash_drift': True, 'no_model_confound': True, 'forged_citations_rejected': True},
              'forgery_contrasts': contrasts, 'transport': transport, 'citation_structure': structural_summary(rows),
              'frozen_files_hash_verified': 95, 'Gold_files_hash_verified': len(golds), 'Gold_content_reads_by_verifier': 0,
              'new_API_calls': 0, 'FPT_opened': False, 'production_promoted': False, 'answer_accuracy_measured': False,
              'scope_limitation': 'Python guard logs and persisted receipts; no independent OS audit or TLS wire capture.'}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True)
    parser.add_argument('--output', help='New receipt path; default: RUN/postlock_integrity_verification_v1.json')
    args = parser.parse_args(); result = verify(args.run)
    output = Path(args.output) if args.output else Path(args.run) / 'postlock_integrity_verification_v1.json'
    write(output, result)
    print(json.dumps(result, ensure_ascii=True))


if __name__ == '__main__':
    main()
