"""Append-only repair of source-header classification; no model/API calls."""
import argparse
from datetime import datetime, timezone
import importlib
import json
from pathlib import Path
import sys

OWN = Path(__file__).resolve().parents[1]
PROJECT = OWN.parent
sys.dont_write_bytecode = True
for folder in (OWN, OWN / 'scripts', OWN / 'src'):
    sys.path.insert(0, str(folder))
import run_retrieval_source_features_v3 as previous
from run_context_retrieval_experiment_v1 import (
    local, read, write, sha, artifact_pins, verify_artifacts, RetrievalGuard,
    adapt_gold_schema, metric_summary, validate_questions)
from source_header_role_filter_v4 import filter_header_role_features
from source_partial_period_relation_v3 import rerank_partial_period

SOURCE = OWN / 'runs/retrieval_source_features_20261029_a'
SOURCE_SHA = '2bc7f146e98d7b8e7dcdbe2a2810e3f8d8af2dd077e30ff25b1b5d19c39fa4e3'
PROTOCOL = OWN / 'docs/retrieval_header_role_repair_protocol_20261031.md'
DATASETS = previous.DATASETS
ARMS = ('combined_v3', 'header_role_fixed_v4')
POLICY = {'classification': 'OFFLINE_SAVED_POOL_COLUMN_ROLE_CLASSIFICATION_REPAIR',
          'arms': list(ARMS), 'weights': previous.WEIGHTS, 'top_k': 5,
          'only_change': 'EXCLUDE_LITERAL_COLUMN_ROLES_FROM_NEW_TABLE_HEADER_HEADING_FEATURES',
          'new_embeddings': False, 'API_calls': 0, 'Gold_in_prediction_inputs': False,
          'gate': 'NO_COMPLETE_RECALL_P1_LOSS_ANY_DOC_AND_ACB_P1_GAIN',
          'production_promoted': False, 'answer_accuracy_measured': False}


def require(ok, message):
    if not ok:
        raise ValueError('HEADER_ROLE_REPAIR: ' + message)


def now():
    return datetime.now(timezone.utc).isoformat()


def boundary(value):
    path = local(value)
    require(path.parent == OWN / 'runs' and path.name.startswith('retrieval_header_role_'), 'new output boundary')
    return path


def prepare(output):
    out = boundary(output)
    require(not out.exists(), 'attempt already exists')
    require(sha(SOURCE / 'prediction_lock.json') == SOURCE_SHA, 'parent lock drift')
    _, pr, source = previous.load(SOURCE)
    lock = read(SOURCE / 'prediction_lock.json')
    verify_artifacts(SOURCE, lock['artifact_pins'])
    require(lock['Gold_reads_before_lock'] == 0 and lock['arm_records'] == 750, 'invalid parent')
    pins = dict(pr['input_pins'])
    pins.update({str(SOURCE / name): value for name, value in lock['artifact_pins'].items()})
    pins[str(SOURCE / 'prediction_lock.json')] = SOURCE_SHA
    previous.old.previous.verify_paths(pins)
    payload = {}
    for ds, d in source['datasets'].items():
        validate_questions(d['questions'])
        original = d['catalogs']['combined']
        payload[ds] = {key: d[key] for key in ('questions', 'chunks', 'pools', 'source_document_id')}
        payload[ds].update(catalogs={'combined_v3': original,
                                    'header_role_fixed_v4': filter_header_role_features(original)},
                           reference=read(SOURCE / f'predictions/{ds}/combined/raw_top5.jsonl', True))
    code = previous.old.previous.code_pins()
    code[str(PROTOCOL)] = sha(PROTOCOL)
    out.mkdir()
    write(out / 'preregistration.json', {'created_at': now(), 'policy': POLICY,
          'source_prediction_lock_sha256': SOURCE_SHA, 'protocol_sha256': sha(PROTOCOL),
          'input_pins': pins, 'code_pins': code, 'dataset_configs': pr['dataset_configs'],
          'frozen_package_pins': pr['frozen_package_pins'], 'prior_DEV_target_exposure': True,
          'FPT_opened': False, 'HPG_human_review_pending': True})
    write(out / 'prepared.json', {'datasets': payload})
    write(out / 'prepare_access_log.json', {'source_paths': list(pins), 'Gold_content_reads': 0,
          'API_calls': 0, 'FPT_opened': False, 'diagnosis_used_as_prediction_input': False})
    write(out / 'prepared_lock.json', {'PREPARED_INPUTS_LOCKED': True,
          'artifact_pins': artifact_pins(out), 'qa_count': 150})
    return {'status': 'PREPARED_HEADER_ROLE_REPAIR', 'qa_count': 150}


def load(output):
    out = boundary(output)
    lock = read(out / 'prepared_lock.json')
    require(lock['PREPARED_INPUTS_LOCKED'], 'preparation required')
    verify_artifacts(out, lock['artifact_pins'])
    pr = read(out / 'preregistration.json')
    require(pr['policy'] == POLICY and sha(SOURCE / 'prediction_lock.json') == SOURCE_SHA, 'policy/parent drift')
    previous.old.previous.verify_paths(pr['input_pins'])
    previous.old.previous.verify_paths(pr['code_pins'])
    return out, pr, read(out / 'prepared.json')


def validate_matrix(matrix, data):
    require(len(matrix) == 6 and {(r['dataset'], r['arm']) for r in matrix}
            == {(ds, arm) for ds in DATASETS for arm in ARMS}, 'joint 300 records required')
    for row in matrix:
        require(row['qa_count'] == 50 and row['qa_ids'] == [q['qa_id']
                for q in data['datasets'][row['dataset']]['questions']], 'QA/order drift')


def predict(output):
    out, pr, payload = load(output)
    require(not (out / 'prediction_started.json').exists(), 'attempt already started')
    allowed = list(pr['input_pins']) + list(pr['code_pins']) + [str(p) for p in out.iterdir() if p.is_file()]
    guard = RetrievalGuard(PROJECT, out, allowed, [local(c['gold_path']) for c in pr['dataset_configs'].values()])
    guard.install()
    write(out / 'prediction_started.json', {'created_at': now()})
    matrix = []
    try:
        for ds, data in payload['datasets'].items():
            for i, q in enumerate(data['questions']):
                result = previous.old.checked_call(rerank_partial_period, q['question'],
                    data['pools'][q['qa_id']], data['catalogs']['combined_v3'])
                require(previous.old.previous.project_top5(q, result['ranking'], data['chunks'])
                        == data['reference'][i], 'all150 V3 replay required before new outputs')
        for ds, data in payload['datasets'].items():
            for arm in ARMS:
                rows, traces = [], []
                for q in data['questions']:
                    result = previous.old.checked_call(rerank_partial_period, q['question'],
                        data['pools'][q['qa_id']], data['catalogs'][arm])
                    require(result['policy'] == previous.WEIGHTS, 'ranking policy drift')
                    rows.append(previous.old.previous.project_top5(q, result['ranking'], data['chunks']))
                    traces.append({**q, 'ranking': result['ranking'], 'trace': result['trace'],
                                   'top5_ids': result['top5_ids'], 'query_features': result['query_features']})
                dest = out / 'predictions' / ds / arm
                write(dest / 'raw_top5.jsonl', rows, True)
                write(dest / 'full_pool_trace.jsonl', traces, True)
                matrix.append({'dataset': ds, 'arm': arm, 'qa_count': 50,
                               'qa_ids': [q['qa_id'] for q in data['questions']],
                               'path': (dest / 'raw_top5.jsonl').relative_to(out).as_posix(),
                               'sha256': sha(dest / 'raw_top5.jsonl')})
        validate_matrix(matrix, payload)
        require(guard.gold_content_reads == 0 and not guard.denied, 'prediction isolation failure')
        previous.old.previous.verify_paths(pr['code_pins'])
        previous.old.previous.verify_paths(pr['input_pins'])
        write(out / 'access_log.json', {'reads_and_writes': guard.events, 'Gold_content_reads': 0,
              'denied_events': guard.denied, 'API_calls': 0, 'FPT_opened': False,
              'exact_control_replay': 150, 'scope': 'PYTHON_ALLOWLIST_NOT_OS_SANDBOX'})
        write(out / 'prediction_lock.json', {'PREDICTIONS_LOCKED': True, 'arm_records': 300,
              'qa_count': 150, 'all_arms_before_Gold': True, 'Gold_reads_before_lock': 0,
              'created_at': now(), 'predictions': matrix,
              'preregistration_sha256': sha(out / 'preregistration.json'),
              'prepared_lock_sha256': sha(out / 'prepared_lock.json'), 'artifact_pins': artifact_pins(out)})
    except BaseException as error:
        write(out / 'failure.json', {'status': 'BLOCKED_HEADER_ROLE_REPAIR',
              'error_type': type(error).__name__, 'error': str(error), 'completed_arms': matrix,
              'Gold_content_reads': guard.gold_content_reads, 'denied_events': guard.denied})
        raise
    return {'status': 'PREDICTIONS_LOCKED_NOT_QUALITY_ACCEPTANCE', 'arm_records': 300}


def decision(reports):
    by = {(r['dataset'], r['arm']): r for r in reports}
    delta = {d: {m: by[d, ARMS[1]]['overall'][m] - by[d, ARMS[0]]['overall'][m]
                 for m in ('CompleteCoverage@5', 'EvidenceRecall@5', 'P@1')} for d in DATASETS}
    passed = (delta['acb_dev2']['P@1'] > 1e-12
              and all(v >= -1e-12 for row in delta.values() for v in row.values()))
    return {'status': 'PASS_HEADER_ROLE_REPAIR_GATE' if passed else 'FAIL_HEADER_ROLE_REPAIR_GATE',
            'deltas': delta, 'selected_arm': ARMS[1] if passed else None,
            'production_promoted': False, 'answer_accuracy_measured': False}


def evaluate(output):
    from finagent_v11.frozen_reference_r5 import verify_frozen_package, _frozen_imports
    out, pr, payload = load(output)
    lock = read(out / 'prediction_lock.json')
    require(lock['PREDICTIONS_LOCKED'] and lock['all_arms_before_Gold']
            and lock['Gold_reads_before_lock'] == 0, 'joint lock required')
    require(lock['preregistration_sha256'] == sha(out / 'preregistration.json')
            and lock['prepared_lock_sha256'] == sha(out / 'prepared_lock.json'), 'joint lock chain drift')
    verify_artifacts(out, lock['artifact_pins'])
    validate_matrix(lock['predictions'], payload)
    require(not (out / 'evaluation').exists(), 'evaluation already exists')
    frozen, pins = verify_frozen_package(PROJECT)
    require(pins == pr['frozen_package_pins'], 'frozen evaluator drift')
    reports, details, reads, paired = [], [], [], []
    with _frozen_imports(frozen, pins):
        gt = importlib.import_module('finagent.evaluation.gold_targets').make_gold_targets
        ev = importlib.import_module('finagent.evaluation.raw').evaluate_question
        canonical = importlib.import_module('finagent.evaluation.benchmark').canonical_gold_ids
        for ds, data in payload['datasets'].items():
            cfg = pr['dataset_configs'][ds]
            gold_path = local(cfg['gold_path'])
            require(sha(gold_path) == cfg['gold_sha256'], 'Gold hash drift')
            gold = adapt_gold_schema(read(gold_path, True))
            require([(g['id'], g['question']) for g in gold]
                    == [(q['qa_id'], q['question']) for q in data['questions']], 'questions drift')
            reads.append({'path': str(gold_path), 'sha256': sha(gold_path), 'after_joint_lock': True})
            tables = read(local(cfg['tables_path']))
            canonical(gold, read(local(cfg['registry_path']), True))
            targets = {r['qa_id']: r for r in gt(gold, tables['tables'] if isinstance(tables, dict) else tables)}
            index = {}
            for arm in ARMS:
                rows = read(out / f'predictions/{ds}/{arm}/raw_top5.jsonl', True)
                scored = [ev(arm, targets[r['qa_id']], r) for r in rows]
                index[arm] = {r['qa_id']: r for r in scored}
                details.extend({'dataset': ds, 'arm': arm, **r} for r in scored)
                reports.append({'dataset': ds, 'arm': arm, 'qa_count': 50,
                                'canonical_complete5_count': sum(r['CompleteCoverage@5'] == 1 for r in scored),
                                'overall': metric_summary(scored)})
            for q in data['questions']:
                a, b = index[ARMS[0]][q['qa_id']], index[ARMS[1]][q['qa_id']]
                paired.append({'dataset': ds, **q, 'changes': {m: b[m] - a[m]
                    for m in ('P@1', 'EvidenceRecall@5', 'CompleteCoverage@5')}})
    dest = out / 'evaluation'
    write(dest / 'per_question.jsonl', details, True)
    write(dest / 'paired_changes.jsonl', paired, True)
    result = {'reports': reports, 'decision': decision(reports), 'Gold_reads_after_joint_lock': reads,
              'HPG_human_review_pending': True, 'API_calls': 0, 'FPT_opened': False}
    write(dest / 'summary.json', result)
    write(dest / 'evaluation_lock.json', {'source_prediction_lock_sha256': sha(out / 'prediction_lock.json'),
                                        'artifact_pins': artifact_pins(dest)})
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True)
    stage = parser.add_mutually_exclusive_group(required=True)
    for name in ('prepare', 'predict', 'evaluate'):
        stage.add_argument('--' + name, action='store_true')
    args = parser.parse_args()
    function = prepare if args.prepare else predict if args.predict else evaluate
    print(json.dumps(function(args.output), ensure_ascii=True))
