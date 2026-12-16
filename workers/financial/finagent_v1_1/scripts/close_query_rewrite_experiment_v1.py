"""Package immutable query-rewrite results without model, API or Gold reads.

Only pre-existing prediction/evaluation evidence is read. This is an additive
closeout, never a rerun, repaired prediction or new rubric. Full candidate
acceptance includes the independent rewrite-constraint review, not just a
canonical retrieval score.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
from html import escape
import hashlib
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
DEFAULT = ROOT / 'runs/query_rewrite_experiment_20261102_a/execution'
DATASETS = ('sawaco_dev', 'acb_dev2', 'hpg_dev3')
ARMS = ('control', 'original_plus_aux')
ACCEPTED_SELECTED_CONFIG_SHA256 = '0d488bb54a433b0465ac74a2a902515f92485117d9fbf8e78c20b485c28ae30f'


def require(condition, message):
    if not condition:
        raise ValueError('QUERY_REWRITE_CLOSEOUT: ' + message)


def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def read(path, *, lines=False):
    path = Path(path)
    require('fpt' not in str(path).casefold() and not path.name.casefold().startswith('qa_gold'),
            'raw Gold/unseen file is not a closeout input')
    text = path.read_text(encoding='utf-8-sig')
    return [json.loads(line) for line in text.splitlines() if line.strip()] if lines else json.loads(text)


def local(value):
    value = str(value).replace('\\', '/')
    if sys.platform != 'win32' and len(value) > 2 and value[1:3] == ':/':
        value = '/mnt/' + value[0].lower() + value[2:]
    elif sys.platform == 'win32' and value.startswith('/mnt/') and len(value) > 7:
        value = value[5] + ':/' + value[7:]
    path = Path(value)
    return path.resolve() if path.is_absolute() else (ROOT / path).resolve()


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf8', newline='\n') as stream:
        if isinstance(value, str):
            stream.write(value)
        else:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')


def verify_relative(base, pins):
    require(isinstance(pins, dict) and bool(pins), 'nonempty hash pins required')
    observed = {}
    for name, expected in pins.items():
        path = (Path(base) / name).resolve()
        require(path.is_relative_to(Path(base).resolve()) and path != Path(base).resolve(),
                'pin path escapes artifact directory')
        require(path.is_file() and sha(path) == expected, 'artifact drift: ' + name)
        observed[str(path)] = expected
    return observed


def percentile(values, fraction):
    """Linear interpolation, explicitly described; no value inferred if absent."""
    values = sorted(values)
    if not values:
        return None
    position = (len(values) - 1) * fraction
    left, right = math.floor(position), math.ceil(position)
    return values[left] + (values[right] - values[left]) * (position - left)


def transport_summary(execution, prepared, prediction_lock):
    statuses, validations, reasons, models = Counter(), Counter(), Counter(), Counter()
    usages = Counter()
    missing_usage = 0
    durations, starts, ends = [], [], []
    observed_pins = {}
    per_document = {}
    for ds in DATASETS:
        doc_status = Counter()
        for question in prepared['datasets'][ds]['questions']:
            qid = question['qa_id']
            relative = f'rewrites/{ds}/{qid}.json'
            require(relative in prediction_lock['artifact_pins'], 'rewrite not covered by prediction lock')
            path = execution / relative
            record = read(path)
            require(record['qa_id'] == qid and record['question'] == question['question'], 'rewrite identity changed')
            validation = record['validation']
            validations[validation['status']] += 1
            doc_status[validation['status']] += 1
            reasons.update(validation.get('reason_codes', []))
            models[str(validation.get('actual_model_version'))] += 1
            record_dir = execution / 'transport/transport/records' / (ds + '_' + qid)
            began = sorted(record_dir.glob('attempt_*_started.json'))
            responses = sorted(record_dir.glob('attempt_*_response.json'))
            require(len(began) == 1 and len(responses) == 1, 'one network attempt/response per QA required')
            first, response = read(began[0]), read(responses[0])
            require(first['record_id'] == ds + '_' + qid, 'transport identity differs')
            statuses[str(response.get('http_status'))] += 1
            start, end = first['started_epoch'], response['completed_epoch']
            require(isinstance(start, (int, float)) and isinstance(end, (int, float)) and end >= start,
                    'transport time invalid')
            starts.append(start); ends.append(end); durations.append(end - start)
            payload = response.get('provider_response') or {}
            usage = response.get('usage_metadata') or (payload.get('usageMetadata') if isinstance(payload, dict) else None)
            if isinstance(usage, dict):
                for key in ('promptTokenCount', 'candidatesTokenCount', 'totalTokenCount'):
                    value = usage.get(key)
                    if type(value) is int and value >= 0:
                        usages[key] += value
            else:
                missing_usage += 1
            for item in (path, began[0], responses[0], record_dir / 'terminal.json'):
                relative_item = item.relative_to(execution).as_posix()
                require(relative_item in prediction_lock['artifact_pins'], 'transport receipt missing from joint pins')
                observed_pins[str(item)] = sha(item)
        per_document[ds] = dict(doc_status)
    require(sum(validations.values()) == sum(statuses.values()) == 150, '150 transport outcomes required')
    return {'network_requests': sum(statuses.values()), 'http_status_counts': dict(statuses),
        'rewrite_decisions': dict(validations), 'rewrite_decisions_per_document': per_document,
        'rewrite_rejection_reasons': dict(reasons), 'actual_model_versions': dict(models),
        'provider_reported_usage': dict(usages), 'missing_usage_records': missing_usage,
        'usage_is_not_monetary_cost': True, 'monetary_cost': None,
        'http_latency_seconds': {'count': len(durations), 'p50': percentile(durations, .5),
            'p95': percentile(durations, .95), 'minimum': min(durations), 'maximum': max(durations),
            'percentile_method': 'linear interpolation at (n-1)*p', 'includes_pacing_wait': False},
        'generation_elapsed_seconds_including_pacing': max(ends) - min(starts)}, observed_pins


def quality_decision(summary, semantic):
    counts = semantic['verdict_counts']
    require(sum(counts.values()) == 150 and counts.get('NOT_USED', 0) + semantic['accepted_rewrites_reviewed'] == 150,
            'semantic audit must cover all150')
    canonical = summary['gate']['canonical_gate_pass'] is True
    constraint_loss = counts.get('CORRUPTED', 0)
    unresolved = counts.get('UNCERTAIN', 0)
    constraints = constraint_loss == 0 and unresolved == 0
    # The independent audit is still AI-assisted. Even no detected loss would
    # not certify arbitrary user-query robustness or human production approval.
    return {'status': 'NO_GO_QUERY_REWRITE_KEEP_CONTROL' if not (canonical and constraints)
            else 'CANONICAL_AND_AI_CONSTRAINT_CHECKS_PASS_HUMAN_REVIEW_PENDING',
        'canonical_retrieval_gate_pass': canonical, 'used_query_constraint_losses': constraint_loss,
        'used_query_constraint_uncertainties': unresolved,
        'zero_detected_constraint_loss_gate_pass': constraints,
        'used_queries_semantically_reviewed': semantic['accepted_rewrites_reviewed'],
        'candidate_promoted': False, 'active_pilot_changed': False, 'human_accepted': False,
        'answer_accuracy_measured': False, 'FPT_opened': False}


def pct(value):
    return 'n/a' if value is None else f'{100 * value:.2f}%'


def runtime_addendum_checks(execution, preregistration):
    """Prove the narrow metadata repair against the old accepted hash chain."""
    path = execution / 'runtime_allowlist_addendum.json'
    addendum = read(path)
    runner = ROOT / 'scripts/run_query_rewrite_experiment_v1.py'
    adapter = ROOT / 'scripts/run_query_rewrite_runtime_adapter_v1.py'
    selected_path = ROOT / 'runs/m1_m2_handoff_20261101_a/selected_candidate_config.json'
    require(sha(selected_path) == ACCEPTED_SELECTED_CONFIG_SHA256, 'accepted selected configuration changed')
    selected = read(selected_path)
    retrieval_path = local(selected['retrieval']['config_path'])
    require(sha(retrieval_path) == selected['retrieval']['config_sha256'], 'accepted retrieval configuration changed')
    registered_runner = [value for name, value in preregistration['code_pins'].items() if local(name) == runner]
    require(len(registered_runner) == 1 and registered_runner[0] == sha(runner)
            == addendum['original_runner_sha256'], 'original runner differs from registered implementation')
    require(sha(adapter) == addendum['runtime_adapter_sha256'], 'additive runtime adapter changed')
    require(addendum['original_preregistration_sha256'] == sha(execution / 'preregistration.json'),
            'runtime addendum attached to another preregistration')
    expected_metadata = {str(selected_path): ACCEPTED_SELECTED_CONFIG_SHA256,
                         str(retrieval_path): selected['retrieval']['config_sha256']}
    actual_metadata = {str(local(name)): value for name, value in addendum['additional_metadata_read_pins'].items()}
    require(actual_metadata == expected_metadata, 'metadata allowlist repair is broader than accepted two-file chain')
    for key in ('expected_hashes_updated', 'Gold_access_policy_changed', 'model_prompt_queries_weights_K_changed',
                'post_Gold_retrieval_tuning'):
        require(addendum.get(key) is False, 'runtime addendum changes scientific/isolation policy: ' + key)
    preflight_path = execution / 'runtime_addendum_preflight.json'
    preflight = read(preflight_path)
    require(preflight.get('status') == 'GUARDED_RUNTIME_METADATA_PREFLIGHT_PASS'
            and preflight.get('denied_events') == [] and preflight.get('Gold_content_reads') == 0
            and preflight.get('API_calls') == 0 and preflight.get('model_instances') == 0,
            'corrected guarded metadata preflight is not proven')
    diagnostic_path = execution / 'runtime_guard_diagnostic_v1.json'
    diagnostic = read(diagnostic_path)
    require(diagnostic.get('Gold_content_reads') == 0 and diagnostic.get('API_calls') == 0,
            'historical guard diagnostic crossed isolation boundary')
    denied = diagnostic.get('denied_events', [])
    require(all(str(item.get('path', '')).endswith('.pyc') and '__pycache__' in str(item.get('path'))
                and item.get('writing') is False for item in denied),
            'historical denied events contain more than Python cache reads')
    launcher = ROOT / 'scripts/run_query_rewrite_retrieval_window_v1.ps1'
    cache_prefix = '/mnt/d/experiments/finagent_v1_1/.runtime_cache/query_rewrite_pycache'
    require('PYTHONPYCACHEPREFIX=' + cache_prefix in launcher.read_text(encoding='utf8'),
            'runtime cache relocation receipt/script missing')
    result = {'status': 'ADDITIVE_RUNTIME_REPAIR_HASH_CHAIN_VERIFIED',
        'accepted_configuration_files_added_to_read_allowlist': 2,
        'additional_metadata_read_pins': expected_metadata,
        'original_runner_matches_registered_pin': True, 'runtime_adapter_matches_addendum_pin': True,
        'historical_denied_Python_cache_reads_retained': len(denied),
        'corrected_guarded_metadata_preflight_pass': True,
        'PYTHONPYCACHEPREFIX': cache_prefix, 'cache_prefix_change_is_scoring_change': False,
        'Gold_read_guard_weakened': False, 'expected_hashes_changed': False,
        'actual_retrieval_access_audit_still_required': True}
    pins = {str(p): sha(p) for p in (path, runner, adapter, selected_path, retrieval_path,
        preflight_path, diagnostic_path, launcher)}
    return result, pins


def evaluator_revision_checks(execution, evaluation_lock):
    """Verify the active evaluator's pre-Gold pin and an optional path-only repair."""
    started_path = execution / 'evaluation/evaluation_started.json'
    started = read(started_path)
    prediction_sha = sha(execution / 'prediction_lock.json')
    require(started.get('joint_matrix_verified_before_Gold') is True
            and started.get('Gold_content_reads_at_start') == 0
            and started.get('source_prediction_lock_sha256') == prediction_sha,
            'evaluation start does not prove complete pre-Gold prediction verification')
    expected = evaluation_lock['evaluator_sha256']
    require(started.get('evaluator_sha256_before_Gold') == expected,
            'evaluator changed between pre-Gold pin and final evaluation lock')
    candidates = [ROOT / 'scripts/evaluate_query_rewrite_v1.py', ROOT / 'scripts/evaluate_query_rewrite_v2.py']
    matched = [path for path in candidates if path.is_file() and sha(path) == expected]
    require(len(matched) == 1, 'pre-Gold pinned evaluator must match one explicit implementation revision')
    evaluator = matched[0]
    pins = {str(started_path): sha(started_path), str(evaluator): expected}
    result = {'status': 'EVALUATOR_PRE_GOLD_PIN_AND_FINAL_LOCK_VERIFIED',
        'evaluator_path': str(evaluator), 'evaluator_sha256': expected,
        'path_resolution_repair_applied': evaluator.name == 'evaluate_query_rewrite_v2.py',
        'frozen_rubric_changed': False, 'prediction_bytes_changed': False}
    if result['path_resolution_repair_applied']:
        path = execution / 'evaluation_path_resolution_addendum.json'
        addendum = read(path)
        original = ROOT / 'scripts/evaluate_query_rewrite_v1.py'
        require(addendum.get('original_evaluator_sha256') == sha(original)
                and addendum.get('replacement_evaluator_sha256') == expected,
                'path-resolution addendum does not pin old/new evaluator implementations')
        require(addendum.get('source_prediction_lock_sha256') == prediction_sha
                and addendum.get('failure_before_Gold_content_reads') is True,
                'path-resolution repair must preserve the joint lock and document pre-Gold failure')
        for key in ('expected_hashes_updated', 'frozen_rubric_changed', 'prediction_bytes_changed'):
            require(addendum.get(key) is False, 'path-resolution repair changes protected evaluation: ' + key)
        archive_value = addendum.get('archive_path')
        require(isinstance(archive_value, str) and archive_value, 'failed evaluation archive required')
        archive = local(archive_value) if (Path(archive_value).is_absolute() or archive_value.startswith('/mnt/')
            or ':/' in archive_value.replace('\\', '/')) else (execution / archive_value).resolve()
        require(archive.is_relative_to(execution) and archive != execution and archive.is_dir(),
                'failed evaluation archive must remain inside execution attempt')
        pins.update(verify_relative(archive, addendum.get('archive_pins')))
        pins.update({str(path): sha(path), str(original): sha(original)})
        result.update(archive_path=str(archive), archive_artifacts_verified=len(addendum['archive_pins']),
            failure_classification='OPERATIONAL_SOURCE_PATH_RESOLUTION_NOT_RETRIEVAL_OR_ANSWER_FAILURE',
            Gold_content_reads_before_repair=0)
    return result, pins


def close(execution, service_receipt=None):
    execution = local(execution)
    require(execution.parent.name == 'query_rewrite_experiment_20261102_a' and execution.name == 'execution',
            'dedicated existing experiment boundary required')
    base = execution.parent
    targets = [base / 'index.html', base / 'closeout_manifest.json', base / 'closeout_hashes.json',
               ROOT / 'docs/query_rewrite_results_20261102.md']
    require(not any(path.exists() for path in targets), 'append-only closeout output already exists')
    observed = {}
    for registry_path in (ROOT / 'runs/pilot_finish_20261102_a/locked_hashes.json',
                          ROOT / 'runs/pilot_reassessment_20261102_b/hashes.json'):
        registry = read(registry_path)
        observed.update(verify_relative(ROOT, registry['pins']))
        observed[str(registry_path)] = sha(registry_path)
    old_pin_count = len(observed) - 2
    prediction_lock = read(execution / 'prediction_lock.json')
    require(prediction_lock.get('PREDICTIONS_LOCKED') is True
            and prediction_lock.get('qa_count') == 150 and prediction_lock.get('arm_records') == 300
            and prediction_lock.get('Gold_reads_before_lock') == 0
            and prediction_lock.get('all150_before_Gold_evaluation') is True, 'complete joint prediction lock required')
    observed.update(verify_relative(execution, prediction_lock['artifact_pins']))
    prepared_lock = read(execution / 'prepared_lock.json')
    preregistration = read(execution / 'preregistration.json')
    observed.update(verify_relative(execution, prepared_lock['artifact_pins']))
    require(sha(execution / 'prepared_lock.json') == prediction_lock['prepared_lock_sha256']
            and sha(execution / 'preregistration.json') == prediction_lock['preregistration_sha256'],
            'joint preparation hash chain differs')
    runtime_repair, repair_pins = runtime_addendum_checks(execution, preregistration)
    observed.update(repair_pins)
    integrity_lock = read(execution / 'generation_integrity_verification_lock.json')
    require(integrity_lock.get('GENERATION_INTEGRITY_VERIFIED') is True and integrity_lock.get('qa_count') == 150,
            'generation integrity gate required')
    observed.update(verify_relative(execution, integrity_lock['artifact_pins']))
    require(integrity_lock['generation_lock_sha256'] == sha(execution / 'generation_lock.json'),
            'generation integrity source lock differs')
    evaluation = execution / 'evaluation'
    eval_lock = read(evaluation / 'evaluation_lock.json')
    require(eval_lock.get('evaluator_pin_captured_before_Gold') is True
            and eval_lock['source_prediction_lock_sha256'] == sha(execution / 'prediction_lock.json'),
            'frozen evaluation lock chain differs')
    evaluator_revision, evaluator_pins = evaluator_revision_checks(execution, eval_lock)
    observed.update(evaluator_pins)
    observed.update(verify_relative(evaluation, eval_lock['artifact_pins']))
    summary = read(evaluation / 'summary.json')
    require(summary.get('answer_accuracy_measured') is False and summary.get('new_answer_generation') is False,
            'retrieval-only scope differs')
    prepared = read(execution / 'prepared_questions.json')
    paired = read(evaluation / 'paired_changes.jsonl', lines=True)
    require(len(paired) == len({(row['dataset'], row['qa_id']) for row in paired}) == 150,
            'paired150 identities required')
    index = {(row['dataset'], row['arm']): row for row in summary['reports']}
    require(set(index) == {(ds, arm) for ds in DATASETS for arm in ARMS} and len(summary['reports']) == 6,
            'six measured summary arms required')
    for ds in DATASETS:
        questions = prepared['datasets'][ds]['questions']
        require(len(questions) == 50 and all(set(q) == {'qa_id', 'question'} for q in questions),
                '50 question-only records per document required')
        for arm in ARMS:
            path = execution / f'predictions/{ds}/{arm}/raw_top5.jsonl'
            output = read(path, lines=True)
            require([(row['qa_id'], row['question']) for row in output]
                    == [(q['qa_id'], q['question']) for q in questions], 'prediction order differs')
            require(all(len(row['results']) == 5 for row in output), 'all outputs need five chunks')
    research = base / 'research'
    research_registry = read(research / 'research_access_and_hashes.json')
    observed.update(verify_relative(research, research_registry['pins']))
    semantic_root = research / 'rewrite_semantic_audit'
    semantic_registry = read(semantic_root / 'all150_hashes.json')
    observed.update(verify_relative(semantic_root, semantic_registry['pins']))
    semantic = read(semantic_root / 'all150_summary.json')
    semantic_rows = read(semantic_root / 'all150_records.jsonl', lines=True)
    require(semantic['generation_lock_sha256'] == sha(execution / 'generation_lock.json')
            and len(semantic_rows) == len({(r['dataset'], r['qa_id']) for r in semantic_rows}) == 150,
            'semantic review is not aligned with generated150')
    generation, receipt_pins = transport_summary(execution, prepared, prediction_lock)
    observed.update(receipt_pins)
    decision = quality_decision(summary, semantic)
    runtime = read(execution / 'retrieval_runtime.json')
    require(runtime.get('fresh_query_embeddings') is True and runtime.get('new_answer_generation') is False,
            'fresh retrieval runtime evidence required')
    retrieval_access_path = execution / 'retrieval_access_log.json'
    retrieval_access = read(retrieval_access_path)
    require(retrieval_access.get('Gold_content_reads') == 0 and retrieval_access.get('FPT_opened') is False
            and retrieval_access.get('denied_events') == []
            and retrieval_access.get('network_during_retrieval') == 'DENIED',
            'actual retrieval access audit does not prove registered isolation')
    generation_access_path = execution / 'generation_access_log.json'
    generation_access = read(generation_access_path)
    require(generation_access.get('Gold_content_reads') == 0 and generation_access.get('FPT_opened') is False
            and generation_access.get('denied_events') == [], 'actual generation access audit does not prove isolation')
    for path in (retrieval_access_path, generation_access_path):
        observed[str(path)] = sha(path)
    runtime_repair['actual_retrieval_access_audit_verified'] = True
    observed[str(execution / 'retrieval_runtime.json')] = sha(execution / 'retrieval_runtime.json')
    service = {'status': 'NOT_PROVIDED_NOT_CLAIMED_READY', 'restored_ready_verified': False}
    if service_receipt:
        path = local(service_receipt)
        service = read(path)
        require(not any(word in str(service).casefold() for word in ('api_key', 'reviewer_api_key', 'bearer ')),
                'service receipt must be redacted and contain no credentials')
        health, state = service.get('health', {}), service.get('runtime', {})
        service['restored_ready_verified'] = (health.get('status') == 'UP'
            and state.get('model_state') == 'READY' and state.get('generation_busy') is False)
        observed[str(path)] = sha(path)
    total_control = sum(index[ds, 'control']['canonical_complete5_count'] for ds in DATASETS)
    total_candidate = sum(index[ds, 'original_plus_aux']['canonical_complete5_count'] for ds in DATASETS)
    metric_lines, html_rows = [], []
    for ds in DATASETS:
        control, candidate = index[ds, 'control'], index[ds, 'original_plus_aux']
        a, b = control['overall'], candidate['overall']
        metric_lines.append(f"| {ds} | {control['canonical_complete5_count']}/50 → {candidate['canonical_complete5_count']}/50 | {pct(a['P@1'])} → {pct(b['P@1'])} | {pct(a['EvidenceRecall@5'])} → {pct(b['EvidenceRecall@5'])} |")
        html_rows.append('<tr><td>' + escape(ds) + '</td><td>' + str(control['canonical_complete5_count'])
            + '/50</td><td>' + str(candidate['canonical_complete5_count']) + '/50</td><td>'
            + escape(pct(a['P@1']) + ' → ' + pct(b['P@1'])) + '</td><td>'
            + escape(pct(a['EvidenceRecall@5']) + ' → ' + pct(b['EvidenceRecall@5'])) + '</td></tr>')
    gains = [row for row in paired if row['change'] == 'GAIN']
    losses = [row for row in paired if row['change'] == 'LOSS']
    unchanged = [row for row in paired if row['change'] == 'UNCHANGED']
    def ids(items):
        return ', '.join(row['dataset'] + '/' + row['qa_id'] for row in items) or 'Không có'
    report = f'''# Kết quả thí nghiệm query rewrite — 02/11/2026

**Quyết định: `{decision['status']}`.** Giữ cấu hình control/pilot hiện tại; không tự promote query rewrite.

Đã tạo đủ150 outcomes rewrite, giữ cả rejected/error và chạy đủ150 câu ×2 nhánh retrieval. Mọi300 retrieval outputs được joint-lock trước khi evaluator mở Gold. Đây là phép đo DEV, không phải test unseen hoặc accuracy đáp án mới. FPT chưa mở; HPG Gold còn human review pending.

## Kết quả đo thật

| Tài liệu | Complete evidence@5 control → query phụ | Top1 trúng evidence | Evidence Recall@5 |
|---|---:|---:|---:|
{chr(10).join(metric_lines)}
| Tổng Complete@5 | {total_control}/150 → {total_candidate}/150 | Không gộp thành accuracy đáp án | Không suy semantic sufficiency từ canonical ID |

Gain{len(gains)}, loss{len(losses)}, unchanged{len(unchanged)}. Các con số complete@5 dùng evaluator frozen và cùng Gold; nguồn thay thế hợp lệ có thể không trùng canonical. Chưa có semantic adjudication toàn bộ các Top5 mới.

- Gain IDs: {ids(gains)}.
- Loss IDs: {ids(losses)}.

Canonical gate: `{summary['gate']['status']}`. Dù canonical score có tăng, full candidate gate còn cần giữ ràng buộc và review source losses.

## Query phụ có giữ đúng câu hỏi không?

Validator dùng {generation['rewrite_decisions'].get('AUX_ACCEPTED', 0)} query phụ; {generation['rewrite_decisions'].get('AUX_REJECTED', 0)} trường hợp bỏ nhánh phụ và vẫn tìm bằng câu gốc. Audit độc lập toàn150 pairs ghi {semantic['verdict_counts'].get('PRESERVED', 0)} PRESERVED, {semantic['verdict_counts'].get('CORRUPTED', 0)} constraint omissions và {semantic['verdict_counts'].get('UNCERTAIN', 0)} UNCERTAIN trong các query được dùng.

Các omission đã giữ nguyên trong thí nghiệm: {', '.join(semantic.get('unit_constraint_loss_ids', []))}. Chúng mất đơn vị được hỏi; không được lọc hậu nghiệm hoặc sửa prompt sau khi thấy outputs. Một query {', '.join(semantic.get('uncertain_ids', []))} thêm scope từ metadata nên còn chưa chắc. Câu hỏi gốc vẫn được dùng khi rerank/reader; omission không tự chứng minh đáp án tài chính sai vì lượt này không sinh đáp án.

Gate zero used-query constraint loss: `{semantic['zero_used_rewrite_explicit_constraint_loss_gate']}`. Đây là lý do độc lập khiến candidate không được chọn tự động. Audit là AI hỗ trợ, không phải human ký nghiệm thu.

## Vận hành và chi phí

- Network requests thực tế: {generation['network_requests']}; HTTP counts: `{json.dumps(generation['http_status_counts'], ensure_ascii=False)}`. Không đổi key, model fallback hoặc retry chọn lọc.
- Actual model versions: `{json.dumps(generation['actual_model_versions'], ensure_ascii=False)}`.
- Provider usage: `{json.dumps(generation['provider_reported_usage'], ensure_ascii=False)}`; missing usage records={generation['missing_usage_records']}. Không quy token thành tiền khi chưa có pricing authority.
- HTTP latency p50={generation['http_latency_seconds']['p50']:.3f}s, p95={generation['http_latency_seconds']['p95']:.3f}s; không gồm pacing/cooldown. Elapsed generation gồm pacing={generation['generation_elapsed_seconds_including_pacing']:.2f}s. Đây không phải end-to-end latency của một câu hỏi trong sản phẩm.
- Query embedding/retrieval runtime thực tế giữ riêng trong `execution/retrieval_runtime.json`; reuse corpus matrix có lineage đã pin, query embeddings mới. Corpus/model/prompt/query policy được pin; đây là adapter nghiên cứu max80, không phải historical exact max40.

Lượt đầu runner dừng vì thiếu quyền đọc hai accepted configuration files; additive runtime allowlist receipt giữ lỗi cũ và không đổi expected hashes. Các resource windows/cache-path repairs nếu có được giữ dưới experiment directory; không gọi chúng là quality gain. Không tái sinh150 queries để bỏ outcomes xấu.

Đã đối chiếu adapter với hash addendum, runner với pin preregistration và hai config với accepted Candidate A hash chain. Diagnostic các lượt đọc `.pyc` bị chặn được giữ nguyên; `PYTHONPYCACHEPREFIX` chuyển cache vào `.runtime_cache`, không nới Gold guard hoặc đổi scoring. Guarded metadata preflight sau sửa có zero denied/Gold/API/model calls; access audit retrieval thực tế được giữ riêng.

Evaluator revision thực tế: `{Path(evaluator_revision['evaluator_path']).name}`. Path-resolution repair={evaluator_revision['path_resolution_repair_applied']}. Nếu có repair, lượt evaluator v1 dừng trước đọc Gold do resolve đường dẫn project-relative từ sai thư mục; metadata lỗi được archive và v2 chỉ sửa root đường dẫn nguồn. Prediction bytes, expected hashes và frozen rubric giữ nguyên. Đây là lỗi vận hành evaluator, không phải một failure retrieval hoặc đáp án mới.

Trạng thái khôi phục pilot được xác minh từ receipt: `{service.get('restored_ready_verified', False)}`. Giá trị False khi thiếu receipt không đồng nghĩa service bị hỏng; chỉ là closeout không có chứng cứ READY để khẳng định.

## Học được gì từ nghiên cứu?

[Rewrite–Retrieve–Read](https://aclanthology.org/2023.emnlp-main.322/) tách query tìm kiếm khỏi câu hỏi trả lời. Nhánh prompt-only tăng EM ở các tập trong paper, nhưng nhánh T5-large tốt hơn cần warm-up/PPO. Retriever Bing và task web QA khác PDF tài chính tiếng Việt; không chuyển các mức tăng của paper thành lời hứa FinAgent.

[Nghiên cứu expansion thất bại](https://aclanthology.org/2024.findings-eacl.134/) cho thấy expansion có thể tăng hoặc giảm tùy retriever/task và thêm nhiễu. Nó không thử đúng BGE-M3/constraint-preserving auxiliary query ở đây, nên cũng không phải bằng chứng phương án của ta chắc chắn thất bại.

Phần đáng tái sử dụng là baseline rõ, original question luôn giữ, tối đa một nhánh query phụ, source/constraint audit và đo gains/losses. Không bê nhánh oracle Gold của repo nghiên cứu vào inference hoặc coi một query được JSON-schema chấp nhận là giữ đúng nghĩa.

## Kết luận và điểm dừng

Thí nghiệm này kết thúc với số đo retrieval và bài học cụ thể. Không mở một candidate khác trong cùng lượt để cứu điểm. Giữ pilot Candidate A với review như trước; không thay active retrieval config, Gold, prompt hoặc v1. Các lỗi constraint/validator được ghi làm việc phát triển sau, không được âm thầm sửa vào outcomes đã khóa.

Không có answer accuracy mới, không có production approval và không mở FPT. [Workbench150 trước/sau](../runs/query_rewrite_experiment_20261102_a/execution/evaluation/index.html), [đọc paper](../runs/query_rewrite_experiment_20261102_a/research/paper_review.md), [closeout manifest](../runs/query_rewrite_experiment_20261102_a/closeout_manifest.json).
'''
    timestamp = datetime.now(timezone.utc).isoformat()
    manifest = {'created_at': timestamp, 'status': 'QUERY_REWRITE_RESEARCH_AND_150_DEV_MEASUREMENT_COMPLETE',
        'decision': decision, 'canonical_complete5': {'control': total_control, 'original_plus_aux': total_candidate,
            'denominator': 150}, 'paired_changes': {'GAIN': len(gains), 'LOSS': len(losses), 'UNCHANGED': len(unchanged)},
        'generation': generation, 'semantic_audit': semantic, 'retrieval_runtime': runtime,
        'runtime_repair_verification': runtime_repair,
        'evaluation_revision_verification': evaluator_revision,
        'isolation_verified': {'generation_Gold_reads': 0, 'retrieval_Gold_reads': 0,
            'retrieval_network': 'DENIED', 'denied_events': [], 'boundary': 'PYTHON_AUDIT_NOT_OS_SANDBOX'},
        'service_restore_evidence': service, 'old_artifact_pins_verified_unchanged': old_pin_count,
        'question_count': 150, 'retrieval_output_count': 300,
        'source_prediction_lock_sha256': sha(execution / 'prediction_lock.json'),
        'source_evaluation_lock_sha256': sha(evaluation / 'evaluation_lock.json'),
        'source_generation_integrity_lock_sha256': sha(execution / 'generation_integrity_verification_lock.json'),
        'new_provider_calls_by_closeout': 0, 'new_retrieval_by_closeout': False,
        'raw_Gold_or_FPT_content_reads_by_closeout': 0, 'new_answer_accuracy_claim': False,
        'posthoc_rewrite_filtering': False, 'production_promoted': False,
        'closeout_implementation_sha256': sha(__file__), 'protected_input_pins': observed}
    write(ROOT / 'docs/query_rewrite_results_20261102.md', report)
    write(base / 'closeout_manifest.json', manifest)
    html = '''<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>FinAgent: kết quả query rewrite</title>
<style>body{font:16px/1.65 system-ui,sans-serif;color:#173451;background:#f2f6fb;margin:0}main{max-width:1050px;margin:26px auto;padding:24px}section{background:white;border:1px solid #d5e1ee;border-radius:10px;padding:22px;margin:18px 0}h1{font-size:29px;line-height:1.3}h2{font-size:21px}.notice{padding:15px;background:#e6effa;border-left:4px solid #1d60a8}table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:10px;border-bottom:1px solid #dce6ef}a{color:#185da8}code{overflow-wrap:anywhere}.table{overflow:auto}li{margin:8px 0}@media(max-width:650px){main{padding:12px;margin:0}section{padding:16px}}</style><main>
<h1>Đã đọc nghiên cứu và đo query phụ trên150 DEV</h1><p class="notice"><b>DECISION</b><br>Không tự thay pilot. Đây là độ phủ nguồn retrieval, không phải accuracy đáp án hoặc human nghiệm thu.</p>
<section><h2>Top5 có đủ bằng chứng canonical không?</h2><div class="table"><table><tr><th>Tài liệu</th><th>Control</th><th>Original + auxiliary</th><th>Top1 trước → sau</th><th>Recall@5 trước → sau</th></tr>ROWS</table></div><p>Tổng COMPLETE_CONTROL/150 → COMPLETE_CANDIDATE/150. Gain GAINS, loss LOSSES. Nguồn thay thế và scope cần review riêng.</p><p><a href="execution/evaluation/index.html">Xem150 câu: query và hai Top5</a> · <a href="execution/evaluation/paired_changes.jsonl">Gain/loss chi tiết</a></p></section>
<section><h2>Query rewrite có giữ nghĩa không?</h2><p>USED query phụ được dùng; CORRUPTED mất đơn vị được hỏi; UNCERTAIN trường hợp chưa chắc. Chúng giữ nguyên trong phép đo, không lọc hậu nghiệm. Original question vẫn điều khiển rerank/reader; chưa sinh đáp án mới để suy accuracy.</p><p><a href="research/rewrite_semantic_audit/all150_records.jsonl">Audit150 query pairs</a> · <a href="research/validator_limits.md">Giới hạn validator</a></p></section>
<section><h2>Học phương pháp và phản biện từ paper</h2><p>Tách query tìm kiếm khỏi câu hỏi trả lời là đáng thử. Huấn luyện T5/PPO của paper khác một prompt Gemini; expansion cũng có thể làm retriever tốt bị nhiễu. Số đo FinAgent bên trên mới quyết định adaptation cụ thể có đạt hay không.</p><p><a href="research/paper_review.md">Đọc hai nghiên cứu gốc</a> · <a href="../../docs/query_rewrite_results_20261102.md">Báo cáo kết quả đầy đủ</a></p></section>
<section><h2>Chứng cứ và phạm vi</h2><ul><li>150 rewrite outcomes,300 retrieval outputs joint-locked trước Gold evaluation.</li><li>HTTP_REQUESTS requests rewrite thực tế; không sinh lại đáp án tài chính hoặc đổi model/key.</li><li>Đây là ba báo cáo DEV; HPG human Gold pending; FPT chưa mở.</li><li>Giữ cấu hình pilot cũ. Không có production promotion.</li></ul><p><a href="closeout_manifest.json">Closeout manifest</a> · <a href="closeout_hashes.json">Hash registry</a> · <a href="http://127.0.0.1:8788/">Pilot nội bộ</a></p></section></main></html>'''
    replacements = {'DECISION': escape(decision['status']), 'ROWS': ''.join(html_rows),
        'COMPLETE_CONTROL': str(total_control), 'COMPLETE_CANDIDATE': str(total_candidate),
        'GAINS': str(len(gains)), 'LOSSES': str(len(losses)),
        'USED': str(semantic['accepted_rewrites_reviewed']), 'CORRUPTED': str(semantic['verdict_counts'].get('CORRUPTED', 0)),
        'UNCERTAIN': str(semantic['verdict_counts'].get('UNCERTAIN', 0)), 'HTTP_REQUESTS': str(generation['network_requests'])}
    for key, value in replacements.items():
        html = html.replace(key, value)
    write(base / 'index.html', html)
    for path, expected in observed.items():
        require(sha(path) == expected, 'protected artifact changed during closeout: ' + path)
    artifacts = {str(p.relative_to(ROOT)): sha(p) for p in sorted(base.rglob('*')) if p.is_file()}
    artifacts['docs/query_rewrite_results_20261102.md'] = sha(ROOT / 'docs/query_rewrite_results_20261102.md')
    artifacts[str(Path(__file__).relative_to(ROOT))] = sha(__file__)
    write(base / 'closeout_hashes.json', {'created_at': timestamp, 'self_reference': False,
        'design': 'External registry pins closeout manifest, report, input evidence and code; no self hash.', 'pins': artifacts})
    return {'status': manifest['status'], 'decision': decision['status'], 'questions': 150,
        'retrieval_outputs': 300, 'complete5_control': total_control, 'complete5_candidate': total_candidate,
        'gain': len(gains), 'loss': len(losses), 'human_accepted': False, 'closeout_API_calls': 0,
        'report': str(ROOT / 'docs/query_rewrite_results_20261102.md')}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execution', type=Path, default=DEFAULT)
    parser.add_argument('--service-receipt', type=Path)
    args = parser.parse_args()
    print(json.dumps(close(args.execution, args.service_receipt), ensure_ascii=False))


if __name__ == '__main__':
    main()
