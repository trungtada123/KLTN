"""One preregistered original+auxiliary query experiment on three DEV reports.

Generation reads inference questions/document selection only. Retrieval uses
fresh query embeddings and proven canonical corpus vectors; joint predictions
must be locked before the separate frozen Gold evaluator can run.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT.parent
sys.dont_write_bytecode = True
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'scripts'), str(ROOT)]
OUT = ROOT / 'runs/query_rewrite_experiment_20261102_a/execution'
DATASETS = ('sawaco_dev', 'acb_dev2', 'hpg_dev3')
ARMS = ('control', 'original_plus_aux')


def now():
    return datetime.now(timezone.utc).isoformat()


def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def read(path, lines=False):
    text = Path(path).read_text(encoding='utf-8-sig')
    return [json.loads(line) for line in text.splitlines() if line.strip()] if lines else json.loads(text)


def write(path, value, lines=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf8', newline='\n') as stream:
        if lines:
            for item in value:
                stream.write(json.dumps(item, ensure_ascii=False, allow_nan=False) + '\n')
        else:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write('\n')
        stream.flush()
        import os
        os.fsync(stream.fileno())


def pins(folder):
    return {p.relative_to(folder).as_posix(): sha(p) for p in sorted(Path(folder).rglob('*')) if p.is_file()}


def verify(values):
    from finagent_pilot.retrieval import resolve_path
    for name, expected in values.items():
        assert sha(resolve_path(name, ROOT)) == expected, 'registered artifact drift: ' + name


def policy():
    from query_rewrite_generator_v1 import POLICY as generator_policy
    from query_rewrite_pool_v1 import POLICY as pool_policy
    return {'classification': 'DEV_QUERY_REWRITE_EXPERIMENT_NOT_FROZEN_HISTORICAL_EXACT',
        'qa_count': 150, 'arms': list(ARMS), 'prior_DEV_target_exposure': True,
        'HPG_human_review_pending': True, 'final_top_k': 5,
        'rewriter': generator_policy, 'pool_adapter': pool_policy,
        'generation_order': 'ROUND_ROBIN_DOCUMENT_PER_QA_INDEX',
        'fresh_query_embeddings': True, 'corpus_vectors': 'ACCEPTED_PINNED_CORPUS_MATRIX_REUSE',
        'original_question_used_for_metadata_and_answer': True,
        'all_errors_retained_no_selective_retry': True,
        'gate': 'ACB_COMPLETE5_GAIN_AND_NO_DOCUMENT_COMPLETE5_OR_RECALL5_LOSS',
        'used_rewrite_semantic_constraint_review_required': True,
        'answer_accuracy_measured': False, 'production_promoted': False,
        'FPT_opened': False, 'pilot_configuration_modified': False}


def register():
    from finagent_pilot.retrieval import load_selected_config, resolve_path, _accepted_m1_pins
    from finagent_v11.frozen_reference_r5 import verify_frozen_package
    from run_context_retrieval_experiment_v1 import validate_questions
    assert not OUT.exists(), 'execution attempt already exists'
    selection, retrieval, implementation = load_selected_config(ROOT)
    frozen, package = verify_frozen_package(PROJECT)
    authority = _accepted_m1_pins(ROOT, retrieval)
    names = [n for n in retrieval['source_prediction_locks'] if 'retrieval_header_role_20261031_a' in n]
    source_pr = resolve_path(names[0], ROOT).with_name('preregistration.json')
    configuration = read(source_pr)['dataset_configs']
    manifest_path = ROOT / 'configs/pilot_source_manifest.json'
    assert sha(manifest_path) == 'a506a1e1026946861c9438677ef43d7720750ba901e505c5cdfa2ef661a53087'
    manifest = read(manifest_path)
    input_pins = {str(manifest_path): sha(manifest_path), str(source_pr): sha(source_pr)}
    prepared, configs = {}, {}
    for ds in DATASETS:
        cfg = configuration[ds]
        question_path = resolve_path(cfg['questions_path'], ROOT)
        assert authority[question_path] == sha(question_path), 'question source authority drift'
        qs = read(question_path, True)
        validate_questions(qs)
        entry = manifest['documents'][ds]
        verify(entry['input_pins'])
        input_pins.update({str(resolve_path(name, ROOT)): expected for name, expected in entry['input_pins'].items()})
        input_pins[str(question_path)] = sha(question_path)
        cache = entry['corpus_cache']
        for field in ('path', 'runtime_path', 'checkpoint_lock_path'):
            p = resolve_path(cache[field], ROOT)
            expected = cache['sha256' if field == 'path' else field.replace('_path', '_sha256')]
            assert sha(p) == expected
            input_pins[str(p)] = expected
        producer = resolve_path(cache['path'], ROOT).parents[3]
        for p in (producer / 'preregistration.json', producer / 'model_runtime.json'):
            assert sha(p) == authority[p], 'corpus producer authority drift'
            input_pins[str(p)] = authority[p]
        # metadata only; never follow Gold here.
        configs[ds] = {k: cfg[k] for k in ('questions_path', 'gold_path', 'gold_sha256',
            'chunks_path', 'tables_path', 'registry_path', 'document_manifest_path')}
        metadata = {k: entry[k] for k in ('document_id', 'display_name', 'source_document_id')}
        prepared[ds] = {'questions': qs, 'document_metadata': metadata}
    # Source/code pins are complete before either generation or new retrieval.
    paths = list((ROOT / 'src').rglob('*.py')) + list((ROOT / 'scripts').glob('*.py'))
    code_pins = {str(p): sha(p) for p in paths}
    code_pins.update({str(frozen / name): expected for name, expected in package.items()})
    code_pins[str(frozen / 'FINAL_PIPELINE_MANIFEST.json')] = sha(frozen / 'FINAL_PIPELINE_MANIFEST.json')
    code_pins.update({str(resolve_path(name, ROOT)): expected for name, expected in implementation.items()})
    # Accepted lineage metadata is read only to prove corpus provenance.
    for path, expected in authority.items():
        if path.name in {'preregistration.json', 'prediction_lock.json'}:
            input_pins[str(path)] = expected
    for name in retrieval['source_prediction_locks']:
        p = resolve_path(name, ROOT)
        input_pins[str(p)] = retrieval['source_prediction_locks'][name]
        if 'retrieval_header_role_20261031_a' in name:
            input_pins[str(p.with_name('preregistration.json'))] = sha(p.with_name('preregistration.json'))
    OUT.mkdir(parents=True)
    write(OUT / 'preregistration.json', {'created_at': now(), 'policy': policy(),
        'dataset_order': list(DATASETS), 'dataset_configs': configs,
        'selected_candidate': selection['candidate_id'], 'input_pins': input_pins,
        'code_pins': code_pins, 'frozen_package_pins': package,
        'source_preregistration': str(source_pr), 'Gold_content_reads': 0})
    write(OUT / 'prepared_questions.json', {'datasets': prepared})
    write(OUT / 'prepared_lock.json', {'PREPARED_INPUTS_LOCKED': True, 'qa_count': 150,
        'artifact_pins': pins(OUT), 'created_at': now()})
    return {'status': 'QUERY_REWRITE_PREREGISTERED', 'questions': 150, 'API_calls': 0}


def load():
    from run_context_retrieval_experiment_v1 import verify_artifacts
    pr, lock = read(OUT / 'preregistration.json'), read(OUT / 'prepared_lock.json')
    assert pr['policy'] == policy(), 'registered policy changed'
    verify(pr['input_pins']); verify(pr['code_pins'])
    verify_artifacts(OUT, lock['artifact_pins'])
    return pr, read(OUT / 'prepared_questions.json')


def guard_for(pr, *, network=False, secret_preloaded=False):
    from run_context_retrieval_experiment_v1 import RetrievalGuard, local
    class Guard(RetrievalGuard):
        def audit(self, event, args):
            if network and event in {'socket.connect', 'socket.getaddrinfo', 'socket.sendto', 'socket.sendmsg'}:
                return
            return super().audit(event, args)
    allowed = list(pr['input_pins']) + list(pr['code_pins'])
    allowed += [str(p) for p in OUT.rglob('*') if p.is_file()]
    guard = Guard(PROJECT, OUT, allowed, [local(c['gold_path']) for c in pr['dataset_configs'].values()])
    guard.install()
    return guard


def generate():
    from query_rewrite_generator_v1 import QueryRewriteGenerator
    from finagent_pilot.provider import resolve_secret
    pr, prepared = load()
    secret = resolve_secret(PROJECT)
    guard = guard_for(pr, network=True, secret_preloaded=True)
    generator = QueryRewriteGenerator(secret, OUT / 'transport')
    completed = 0
    try:
        for index in range(50):
            for ds in DATASETS:
                dataset = prepared['datasets'][ds]
                question = dataset['questions'][index]
                path = OUT / 'rewrites' / ds / (question['qa_id'] + '.json')
                if path.exists():
                    old = read(path)
                    assert old['question'] == question['question'] and old['qa_id'] == question['qa_id']
                    completed += 1
                    continue
                record = generator.generate(question['question'], ds + '_' + question['qa_id'],
                    document_metadata=dataset['document_metadata'])
                write(path, {'created_at': now(), 'dataset': ds, **question, 'validation': record})
                completed += 1
                print(json.dumps({'phase': 'QUERY_REWRITE', 'completed': completed, 'total': 150,
                    'dataset': ds, 'qa_id': question['qa_id'],
                    'status': record.get('status')}, ensure_ascii=False), flush=True)
        assert guard.gold_content_reads == 0 and not guard.denied
        verify(pr['input_pins']); verify(pr['code_pins'])
        write(OUT / 'generation_access_log.json', {'created_at': now(), 'Gold_content_reads': 0,
            'FPT_opened': False, 'denied_events': guard.denied, 'events': guard.events,
            'network': 'PINNED_GEMINI_TRANSPORT_ONLY', 'secret_read_before_guard': True,
            'rewriter_source_inputs': 'QUESTIONS_AND_DOCUMENT_SELECTION_METADATA_ONLY'})
        targets = {str(p.relative_to(OUT)): sha(p) for p in sorted((OUT / 'rewrites').rglob('*.json'))}
        write(OUT / 'generation_lock.json', {'GENERATIONS_LOCKED': True, 'qa_count': 150,
            'created_at': now(), 'artifact_pins': targets, 'Gold_content_reads': 0,
            'preregistration_sha256': sha(OUT / 'preregistration.json')})
        return {'status': 'ALL_150_QUERY_REWRITES_LOCKED', 'questions': completed}
    finally:
        generator.close()


def predict():
    from finagent_pilot.retrieval import SourceDocument, FrozenModelOwner, FrozenRawRetrieval, load_selected_config
    from query_rewrite_pool_v1 import rerank_original_and_auxiliary
    from run_pool_rerank_experiment import project_top5
    from run_context_retrieval_experiment_v1 import verify_artifacts
    import numpy as np
    pr, prepared = load()
    generation_lock = read(OUT / 'generation_lock.json')
    verify_artifacts(OUT, generation_lock['artifact_pins'])
    assert generation_lock['GENERATIONS_LOCKED'] and generation_lock['qa_count'] == 150
    assert not (OUT / 'prediction_lock.json').exists()
    guard = guard_for(pr)
    selection, retrieval_config, _ = load_selected_config(ROOT)
    owner = FrozenModelOwner(ROOT)
    matrix, timings = [], []
    for ds in DATASETS:
        dataset_dir = OUT / 'predictions' / ds
        checkpoint = dataset_dir / 'checkpoint_lock.json'
        questions = prepared['datasets'][ds]['questions']
        if checkpoint.exists():
            current = read(checkpoint)
            verify_artifacts(dataset_dir, current['artifact_pins'])
            assert current['preregistration_sha256'] == sha(OUT / 'preregistration.json')
            matrix.extend(current['matrix']); timings.append(current['runtime'])
            continue
        assert not dataset_dir.exists(), 'partial dataset needs reconciliation, not silent overwrite'
        document = SourceDocument(ROOT, ds, selection=selection)
        retriever = FrozenRawRetrieval(document, retrieval_config,
            model_owner=owner, output_directory=OUT / 'indexes' / ds)
        rewrites = {q['qa_id']: read(OUT / 'rewrites' / ds / (q['qa_id'] + '.json')) for q in questions}
        auxiliary = [{'qa_id': q['qa_id'], 'question': rewrites[q['qa_id']]['validation']['auxiliary_query']}
            for q in questions if rewrites[q['qa_id']]['validation']['status'] == 'AUX_ACCEPTED']
        began = time.monotonic()
        with owner.lock:
            retriever.prepare_index()
            raw = retriever.raw
            raw.model = owner.model()
            original = raw.predict(questions)
            original_seconds = raw.query_seconds
            write(OUT / 'raw' / ds / 'original.json', original)
            (OUT / 'raw' / ds).mkdir(parents=True, exist_ok=True)
            np.save(OUT / 'raw' / ds / 'original_query_embeddings.npy', raw.query_embeddings, allow_pickle=False)
            if auxiliary:
                aux_results = raw.predict(auxiliary)
                aux_seconds = raw.query_seconds
                write(OUT / 'raw' / ds / 'auxiliary.json', aux_results)
                np.save(OUT / 'raw' / ds / 'auxiliary_query_embeddings.npy', raw.query_embeddings, allow_pickle=False)
            else:
                aux_results, aux_seconds = {'rrf_rankings': []}, 0.0
            raw.model = None
        original_pools = {row['qa_id']: row['results'] for row in original['rrf_rankings']}
        aux_pools = {row['qa_id']: row['results'] for row in aux_results['rrf_rankings']}
        predictions = {arm: [] for arm in ARMS}
        traces = {arm: [] for arm in ARMS}
        for q in questions:
            record = rewrites[q['qa_id']]
            result = rerank_original_and_auxiliary(q['question'], original_pool=original_pools[q['qa_id']],
                auxiliary_pool=aux_pools.get(q['qa_id']), metadata=document.metadata,
                auxiliary_valid=record['validation']['status'] == 'AUX_ACCEPTED')
            for arm, key in (('control', 'original'), ('original_plus_aux', 'candidate')):
                row = project_top5(q, result[key]['ranking'], document.chunks)
                if arm == 'original_plus_aux' and result['auxiliary_used']:
                    for item in row['results']:
                        item['score_type'] = 'weighted_original_aux_rrf_with_unchanged_source_rerank_order'
                predictions[arm].append(row)
                traces[arm].append({**q, **result[key], 'auxiliary_used': result['auxiliary_used'],
                    'fallback_reason': result['fallback_reason'],
                    'auxiliary_query': record['validation'].get('auxiliary_query'),
                    'fusion_provenance': result['fusion_provenance'] if arm != 'control' else [],
                    'original_pool_size': len(original_pools[q['qa_id']]),
                    'auxiliary_pool_size': len(aux_pools.get(q['qa_id'], [])),
                    'union_pool_size': len(result['fused_pool'])})
        document.verify()
        ds_matrix = []
        for arm in ARMS:
            target = dataset_dir / arm / 'raw_top5.jsonl'
            write(target, predictions[arm], True)
            write(dataset_dir / arm / 'trace.jsonl', traces[arm], True)
            ds_matrix.append({'dataset': ds, 'arm': arm, 'qa_count': 50,
                'qa_ids': [q['qa_id'] for q in questions], 'path': target.relative_to(OUT).as_posix(),
                'sha256': sha(target)})
        runtime = {'dataset': ds, 'qa_count': 50, 'auxiliary_query_count': len(auxiliary),
            'elapsed_seconds': time.monotonic() - began,
            'original_query_embedding_seconds': original_seconds,
            'auxiliary_query_embedding_seconds': aux_seconds,
            'corpus_provenance': retriever.corpus_provenance,
            'encoder': {'model_identity': owner.session.model_identity,
                'parameter_devices': sorted({str(p.device) for p in owner.session.model.parameters()}),
                'parameter_dtypes': sorted({str(p.dtype) for p in owner.session.model.parameters()}),
                'max_seq_length': owner.session.model.max_seq_length}, 'fresh_query_embeddings': True}
        write(checkpoint, {'preregistration_sha256': sha(OUT / 'preregistration.json'),
            'matrix': ds_matrix, 'runtime': runtime, 'artifact_pins': pins(dataset_dir)})
        matrix.extend(ds_matrix); timings.append(runtime)
        print(json.dumps({'phase': 'RETRIEVAL_DATASET_COMPLETE', 'dataset': ds,
            'questions': 50, 'auxiliary_queries': len(auxiliary)}, ensure_ascii=False), flush=True)
    assert len(matrix) == 6 and all(row['qa_count'] == 50 for row in matrix)
    assert guard.gold_content_reads == 0 and not guard.denied
    verify(pr['input_pins']); verify(pr['code_pins'])
    write(OUT / 'retrieval_runtime.json', {'datasets': timings, 'fresh_query_embeddings': True,
        'new_Gemini_calls_during_retrieval': 0, 'new_answer_generation': False})
    write(OUT / 'retrieval_access_log.json', {'Gold_content_reads': 0, 'FPT_opened': False,
        'denied_events': guard.denied, 'events': guard.events,
        'network_during_retrieval': 'DENIED', 'scope': 'PYTHON_AUDIT_NOT_OS_SANDBOX'})
    write(OUT / 'prediction_lock.json', {'PREDICTIONS_LOCKED': True, 'created_at': now(),
        'qa_count': 150, 'arm_records': 300, 'Gold_reads_before_lock': 0,
        'all150_before_Gold_evaluation': True, 'predictions': matrix,
        'preregistration_sha256': sha(OUT / 'preregistration.json'),
        'prepared_lock_sha256': sha(OUT / 'prepared_lock.json'), 'artifact_pins': pins(OUT)})
    return {'status': 'QUERY_REWRITE_300_RETRIEVAL_OUTPUTS_LOCKED', 'qa_count': 150}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    for action in ('register', 'generate', 'predict', 'preflight'):
        group.add_argument('--' + action, action='store_true')
    args = parser.parse_args()
    if args.register:
        result = register()
    elif args.generate:
        result = generate()
    elif args.predict:
        result = predict()
    else:
        pr, prepared = load()
        from finagent_pilot.retrieval import SourceDocument, load_selected_config, load_accepted_corpus
        from query_rewrite_generator_v1 import make_request
        selection, retrieval_config, _ = load_selected_config(ROOT)
        source_checks = []
        for ds in DATASETS:
            doc = SourceDocument(ROOT, ds, selection=selection)
            matrix, provenance = load_accepted_corpus(doc, retrieval_config, doc.config['corpus_cache'])
            for q in prepared['datasets'][ds]['questions']:
                body = make_request(q['question'], prepared['datasets'][ds]['document_metadata'])
                assert body['generationConfig']['maxOutputTokens'] == 512
            source_checks.append({'dataset': ds, 'chunks': len(doc.chunks),
                'corpus_matrix_shape': list(matrix.shape), 'corpus_policy': provenance['policy']})
        result = {'status': 'QUERY_REWRITE_PREFLIGHT_PASS', 'qa_count':
            sum(len(row['questions']) for row in prepared['datasets'].values()), 'API_calls': 0,
            'source_checks': source_checks, 'model_loaded': False, 'query_encoded': False}
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
