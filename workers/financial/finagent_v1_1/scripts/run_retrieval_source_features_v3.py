"""Offline source-feature repair; same pool, weights, K and frozen evaluator."""
import argparse
import copy
from datetime import datetime, timezone
import importlib
import json
from pathlib import Path
import sys
import time

OWN = Path(__file__).resolve().parents[1]
PROJECT = OWN.parent
sys.dont_write_bytecode = True
for folder in (OWN, OWN / 'src', OWN / 'scripts'):
    sys.path.insert(0, str(folder))
import run_pool_metadata_revision_v2 as old
from run_context_retrieval_experiment_v1 import (
    local, read, write, sha, artifact_pins, verify_artifacts, RetrievalGuard,
    validate_questions, reject_annotations, adapt_gold_schema, metric_summary)
from source_witness_pool_reranker_v1 import rerank_pool, POLICY as WEIGHTS
from source_partial_period_relation_v3 import rerank_partial_period
from source_presentation_features_v3 import enrich_presentation_metadata

SOURCE = OWN / 'runs/pool_metadata_revision_20261027_a'
SOURCE_SHA = '13f89b2a4b5e544ac398a2496da6e438b7a03c7708c89650b7aa396cb5329ee2'
PROTOCOL = OWN / 'docs/retrieval_source_features_protocol_20261029.md'
DATASETS = old.DATASETS
ARMS = ('period_control', 'labels', 'headings', 'partial_period', 'combined')
POLICY = {'classification': 'OFFLINE_SOURCE_FEATURE_REPAIR_NOT_FRESH_EMBEDDINGS',
          'arms': list(ARMS), 'primary_reference': 'period_control', 'raw_top_k': 5,
          'dense_top_k': 20, 'bm25_top_k': 20, 'rrf_k': 60, 'maximum_pool': 40,
          'weights': dict(WEIGHTS), 'new_API_calls': 0, 'new_embeddings': False,
          'no_per_QA_mix': True, 'automatic_service_promotion': False,
          'gate': 'ACB_COMPLETE_GAIN_NO_COMPLETE_OR_RECALL_LOSS_ALL_DOCS',
          'selection': 'ACB_COMPLETE_TOTAL_COMPLETE_TOTAL_RECALL_FEWEST_CHANGES_NAME',
          'answer_accuracy_measured': False, 'FPT_opened': False}


def require(ok, message):
    if not ok:
        raise ValueError('SOURCE_FEATURE_REPAIR: ' + message)


def now():
    return datetime.now(timezone.utc).isoformat()


def boundary(value):
    path = local(value)
    require(path.parent == OWN / 'runs' and path.name.startswith('retrieval_source_features_'),
            'new dedicated inference output boundary required')
    return path


def prepare(output):
    out = boundary(output)
    require(not out.exists(), 'attempt already exists')
    require(sha(SOURCE / 'prediction_lock.json') == SOURCE_SHA, 'parent prediction lock drift')
    _, pr, source = old.load(SOURCE)
    lock = read(SOURCE / 'prediction_lock.json')
    verify_artifacts(SOURCE, lock['artifact_pins'])
    require(lock['Gold_reads_before_lock'] == 0 and lock['PREDICTIONS_LOCKED'], 'invalid parent')
    pins = dict(pr['input_pins'])
    pins.update({str(SOURCE / rel): h for rel, h in lock['artifact_pins'].items()})
    pins[str(SOURCE / 'prediction_lock.json')] = SOURCE_SHA
    old.previous.verify_paths(pins)
    datasets = {}
    for ds in DATASETS:
        d, cfg = source['datasets'][ds], pr['dataset_configs'][ds]
        validate_questions(d['questions'])
        for key in ('tables_path', 'registry_path', 'document_manifest_path'):
            pins[str(local(cfg[key]))] = sha(local(cfg[key]))
        tables = read(local(cfg['tables_path']))
        registry = read(local(cfg['registry_path']), True)
        manifest = read(local(cfg['document_manifest_path']))
        reject_annotations((d['questions'], d['chunks'], registry))
        args = dict(tables=tables, source_registry=registry, document_manifest=manifest)
        base = d['catalogs']['period_only']
        catalogs = {'period_control': base, 'partial_period': base,
                    'labels': enrich_presentation_metadata(base, **args, labels=True, headings=False),
                    'headings': enrich_presentation_metadata(base, **args, labels=False, headings=True),
                    'combined': enrich_presentation_metadata(base, **args)}
        reference = read(SOURCE / f'predictions/{ds}/period_only/raw_top5.jsonl', True)
        datasets[ds] = {k: d[k] for k in ('questions', 'chunks', 'pools', 'source_document_id')}
        datasets[ds].update(catalogs=catalogs, reference=reference)
    code = old.previous.code_pins()
    code[str(PROTOCOL)] = sha(PROTOCOL)
    out.mkdir()
    write(out / 'preregistration.json', {'created_at': now(), 'policy': POLICY,
          'source_prediction_lock_sha256': SOURCE_SHA, 'protocol_sha256': sha(PROTOCOL),
          'input_pins': pins, 'code_pins': code, 'frozen_package_pins': pr['frozen_package_pins'],
          'dataset_configs': pr['dataset_configs'], 'prior_DEV_target_exposure': True,
          'Gold_in_prediction_inputs': False, 'HPG_human_review_pending': True})
    write(out / 'prepared.json', {'datasets': datasets})
    write(out / 'prepare_access_log.json', {'read_paths': list(pins), 'Gold_content_reads': 0,
          'new_API_calls': 0, 'FPT_opened': False, 'diagnosis_used_as_prediction_input': False})
    write(out / 'prepared_lock.json', {'PREPARED_INPUTS_LOCKED': True, 'qa_count': 150,
          'artifact_pins': artifact_pins(out)})
    return {'status': 'PREPARED_SOURCE_FEATURE_REPAIR', 'qa_count': 150, 'arms': list(ARMS)}


def load(output):
    out = boundary(output)
    lock = read(out / 'prepared_lock.json')
    require(lock['PREPARED_INPUTS_LOCKED'], 'preparation lock required')
    verify_artifacts(out, lock['artifact_pins'])
    pr = read(out / 'preregistration.json')
    require(pr['policy'] == POLICY and sha(SOURCE / 'prediction_lock.json') == SOURCE_SHA,
            'policy or parent drift')
    old.previous.verify_paths(pr['input_pins'])
    old.previous.verify_paths(pr['code_pins'])
    return out, pr, read(out / 'prepared.json')


def validate_matrix(matrix, payload):
    require(len(matrix) == 15 and {(x['dataset'], x['arm']) for x in matrix}
            == {(d, a) for d in DATASETS for a in ARMS}, 'joint 750-record matrix required')
    for item in matrix:
        require(item['qa_count'] == 50 and item['qa_ids']
                == [q['qa_id'] for q in payload['datasets'][item['dataset']]['questions']], 'QA/order drift')


def predict(output):
    out, pr, payload = load(output)
    require(not (out / 'prediction_started.json').exists(), 'prediction already attempted')
    allowed = list(pr['input_pins']) + list(pr['code_pins']) + [str(p) for p in out.iterdir() if p.is_file()]
    guard = RetrievalGuard(PROJECT, out, allowed, [local(c['gold_path']) for c in pr['dataset_configs'].values()])
    guard.install()
    write(out / 'prediction_started.json', {'created_at': now(), 'preregistration_sha256': sha(out / 'preregistration.json')})
    matrix, runtime = [], []
    try:
        # Complete the exact control replay on all datasets before new-arm output.
        for ds, data in payload['datasets'].items():
            for i, q in enumerate(data['questions']):
                r = old.checked_call(rerank_pool, q['question'], data['pools'][q['qa_id']], data['catalogs']['period_control'])
                p = old.previous.project_top5(q, r['ranking'], data['chunks'])
                require(p == data['reference'][i], 'current period_only control replay drift')
        for ds, data in payload['datasets'].items():
            for arm in ARMS:
                started = time.monotonic()
                predictions, traces = [], []
                function = rerank_partial_period if arm in ('partial_period', 'combined') else rerank_pool
                for q in data['questions']:
                    result = old.checked_call(function, q['question'], data['pools'][q['qa_id']], data['catalogs'][arm])
                    require(result['policy'] == WEIGHTS, 'ranking weights drift')
                    predictions.append(old.previous.project_top5(q, result['ranking'], data['chunks']))
                    traces.append({**q, 'ranking': result['ranking'], 'top5_ids': result['top5_ids'],
                                   'trace': result['trace'], 'query_features': result['query_features'],
                                   'catalog_sha256': result['catalog_sha256']})
                root = out / 'predictions' / ds / arm
                write(root / 'raw_top5.jsonl', predictions, True)
                write(root / 'full_pool_trace.jsonl', traces, True)
                matrix.append({'dataset': ds, 'arm': arm, 'qa_count': 50,
                               'qa_ids': [q['qa_id'] for q in data['questions']],
                               'path': (root / 'raw_top5.jsonl').relative_to(out).as_posix(),
                               'sha256': sha(root / 'raw_top5.jsonl')})
                runtime.append({'dataset': ds, 'arm': arm, 'seconds': time.monotonic() - started})
        validate_matrix(matrix, payload)
        require(guard.gold_content_reads == 0 and guard.denied == [], 'prediction isolation failure')
        old.previous.verify_paths(pr['code_pins'])
        old.previous.verify_paths(pr['input_pins'])
        write(out / 'runtime.json', {'arms': runtime, 'API_calls': 0, 'new_embeddings': False})
        write(out / 'access_log.json', {'reads_and_writes': guard.events, 'Gold_content_reads': guard.gold_content_reads,
              'denied_events': guard.denied, 'new_API_calls': 0, 'FPT_opened': False,
              'scope': 'PYTHON_ALLOWLIST_NOT_OS_SANDBOX', 'control_replayed_exact': 150})
        write(out / 'prediction_lock.json', {'PREDICTIONS_LOCKED': True, 'qa_count': 150,
              'arm_records': 750, 'all_arms_before_current_Gold_evaluation': True,
              'Gold_reads_before_lock': 0, 'created_at': now(), 'predictions': matrix,
              'preregistration_sha256': sha(out / 'preregistration.json'),
              'prepared_lock_sha256': sha(out / 'prepared_lock.json'), 'artifact_pins': artifact_pins(out)})
    except BaseException as error:
        write(out / 'failure.json', {'status': 'BLOCKED_SOURCE_FEATURE_REPAIR',
              'error_type': type(error).__name__, 'error': str(error), 'completed_arms': matrix,
              'Gold_content_reads': guard.gold_content_reads, 'denied_events': guard.denied})
        raise
    return {'status': 'PREDICTIONS_LOCKED_NOT_QUALITY_ACCEPTANCE', 'arm_records': 750}


def decision(reports):
    by = {(r['dataset'], r['arm']): r for r in reports}
    gates = []
    for arm in ARMS[1:]:
        delta = {d: {m: by[d, arm]['overall'][m] - by[d, 'period_control']['overall'][m]
                     for m in ('CompleteCoverage@5', 'EvidenceRecall@5')} for d in DATASETS}
        passed = delta['acb_dev2']['CompleteCoverage@5'] > 1e-12 and all(
            v >= -1e-12 for values in delta.values() for v in values.values())
        gates.append({'arm': arm, 'passed': passed, 'deltas': delta})
    eligible = [x['arm'] for x in gates if x['passed']]
    def key(arm):
        return (-by['acb_dev2', arm]['canonical_complete5_count'],
                -sum(by[d, arm]['canonical_complete5_count'] for d in DATASETS),
                -sum(by[d, arm]['overall']['EvidenceRecall@5'] for d in DATASETS),
                3 if arm == 'combined' else 1, arm)
    selected = min(eligible, key=key) if eligible else None
    return {'status': 'PASS_SOURCE_FEATURE_RESEARCH_GATE' if selected else 'FAIL_SOURCE_FEATURE_RESEARCH_GATE',
            'selected_arm': selected, 'gates': gates, 'production_promoted': False,
            'answer_accuracy_measured': False}


def evaluate(output):
    from finagent_v11.frozen_reference_r5 import verify_frozen_package, _frozen_imports
    out, pr, payload = load(output)
    lock = read(out / 'prediction_lock.json')
    require(lock['PREDICTIONS_LOCKED'] and lock['Gold_reads_before_lock'] == 0
            and lock['all_arms_before_current_Gold_evaluation'], 'joint prediction lock required')
    require(lock['preregistration_sha256'] == sha(out / 'preregistration.json')
            and lock['prepared_lock_sha256'] == sha(out / 'prepared_lock.json'), 'joint lock chain drift')
    verify_artifacts(out, lock['artifact_pins'])
    validate_matrix(lock['predictions'], payload)
    require(not (out / 'evaluation').exists(), 'evaluation already exists')
    frozen, pins = verify_frozen_package(PROJECT)
    require(pins == pr['frozen_package_pins'], 'frozen evaluator drift')
    reports, details, paired, reads = [], [], [], []
    with _frozen_imports(frozen, pins):
        targets_fn = importlib.import_module('finagent.evaluation.gold_targets').make_gold_targets
        evaluator = importlib.import_module('finagent.evaluation.raw').evaluate_question
        canonical = importlib.import_module('finagent.evaluation.benchmark').canonical_gold_ids
        for ds, data in payload['datasets'].items():
            cfg = pr['dataset_configs'][ds]
            path = local(cfg['gold_path'])
            require(sha(path) == cfg['gold_sha256'], 'Gold drift')
            gold = adapt_gold_schema(read(path, True))
            reads.append({'path': str(path), 'sha256': sha(path), 'after_joint_lock': True})
            require([(r['id'], r['question']) for r in gold]
                    == [(r['qa_id'], r['question']) for r in data['questions']], 'questions drift')
            tables = read(local(cfg['tables_path']))
            tables = tables['tables'] if isinstance(tables, dict) else tables
            canonical(gold, read(local(cfg['registry_path']), True))
            targets = {r['qa_id']: r for r in targets_fn(gold, tables)}
            index = {}
            for arm in ARMS:
                predictions = read(out / f'predictions/{ds}/{arm}/raw_top5.jsonl', True)
                scored = [evaluator(arm, targets[p['qa_id']], p) for p in predictions]
                index[arm] = {r['qa_id']: r for r in scored}
                details.extend({'dataset': ds, 'arm': arm, **r} for r in scored)
                reports.append({'dataset': ds, 'arm': arm, 'qa_count': 50,
                                'canonical_complete5_count': sum(r['CompleteCoverage@5'] == 1 for r in scored),
                                'overall': metric_summary(scored)})
            for arm in ARMS[1:]:
                for q in data['questions']:
                    a, b = index['period_control'][q['qa_id']], index[arm][q['qa_id']]
                    paired.append({'dataset': ds, 'arm': arm, **q,
                                   'control_complete5': bool(a['CompleteCoverage@5']),
                                   'candidate_complete5': bool(b['CompleteCoverage@5']),
                                   'change': 'GAIN' if b['CompleteCoverage@5'] > a['CompleteCoverage@5']
                                   else 'LOSS' if b['CompleteCoverage@5'] < a['CompleteCoverage@5'] else 'UNCHANGED'})
    dest = out / 'evaluation'
    write(dest / 'per_question.jsonl', details, True)
    write(dest / 'paired_changes.jsonl', paired, True)
    result = {'status': 'SOURCE_FEATURE_REPAIR_EVALUATED_NOT_ANSWER_ACCURACY',
              'reports': reports, 'decision': decision(reports), 'Gold_reads_after_joint_lock': reads,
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
    fn = prepare if args.prepare else predict if args.predict else evaluate
    print(json.dumps(fn(args.output), ensure_ascii=True))
