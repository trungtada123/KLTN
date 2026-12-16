"""Thí nghiệm paired raw retrieval: chỉ thay corpus indexed text.

prepare/predict không đọc Gold; evaluate chỉ mở Gold sau joint prediction lock.
Tái dùng nguyên frozen RawRetriever/model factory/evaluator, không S2/Gemini.
"""
import argparse
from collections import Counter
import copy
from datetime import datetime, timezone
import gc
import hashlib
import importlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import re
import sys
import time

OWN = Path(__file__).resolve().parents[1]
PROJECT = OWN.parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(OWN / 'src'))
sys.path.insert(0, str(OWN / 'scripts'))
from finagent_v11.storage import audit_path
ARMS = ('control', 'source_context')
EXPECTED_PACKAGES = {'numpy': '1.26.4', 'torch': '2.5.1+cu124', 'faiss-cpu': '1.9.0.post1',
                     'sentence-transformers': '3.2.1', 'transformers': '4.46.3', 'rank-bm25': '0.2.2'}
POLICY = {'classification': 'PAIRED_SOURCE_CONTEXT_INDEXED_TEXT_ONLY_RESEARCH',
          'raw_dense_top_k': 20, 'raw_bm25_top_k': 20, 'rrf_k': 60, 'raw_top_k': 5,
          'corpus_batch': 8, 'query_batch': 16, 'max_seq_length': 8192,
          'dtype': 'float32', 'normalize_embeddings': True, 'index': 'FAISS_IndexFlatIP',
          'frozen_factory': True, 'fresh_embeddings': True, 'shared_model_instance': True,
          'query_embedding_policy': 'FRESH_EXACT_FROZEN_PREDICT_PER_ARM_NO_CACHED_EMBEDDINGS',
          'only_changed_factor': 'INDEXED_CORPUS_CONTENT_PREFIX',
          'research_quality_gate': 'ACB_COMPLETE5_GAIN_AND_NO_COMPLETE5_OR_EVIDENCERECALL5_REGRESSION_ANY_DATASET',
          'downstream_result_content': 'ORIGINAL_CANONICAL_C1_CONTENT',
          'raw_input_guard_exception': 'HUMAN_APPROVED_EMPTY_TOKEN_DIAGNOSTIC_KEEP_ALL_DOCS',
          'new_gemini_calls': 0, 'atomic_or_selector_executed': False,
          'calculation_executed': False, 'automatic_release_authorized': False}
METRICS = ('P@1', 'Hit@3', 'Hit@5', 'MRR', 'EvidenceRecall@3', 'EvidenceRecall@5',
           'CompleteCoverage@3', 'CompleteCoverage@5', 'CorrectPage@1', 'CorrectTable@5')


def require(ok, message):
    if not ok:
        raise ValueError('CONTEXT_RETRIEVAL: ' + message)


def now():
    return datetime.now(timezone.utc).isoformat()


def local(value, project=PROJECT):
    value = str(value).replace('\\', '/')
    if os.name == 'nt' and re.match(r'^/mnt/[A-Za-z]/', value):
        value = value[5] + ':/' + value[7:]
    elif os.name != 'nt' and re.match(r'^[A-Za-z]:/', value):
        value = '/mnt/' + value[0].lower() + value[2:]
    path = Path(value)
    return path.resolve() if path.is_absolute() else (Path(project) / path).resolve()


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def json_sha(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(',', ':')).encode('utf8')).hexdigest()


def read(path, jsonl=False):
    text = Path(path).read_text(encoding='utf-8-sig')
    return [json.loads(x) for x in text.splitlines() if x.strip()] if jsonl else json.loads(text)


def json_finite(value):
    """Chỉ serialization: metric không áp dụng (NaN) thành JSON null."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {key: json_finite(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_finite(item) for item in value]
    return value


def write(path, value, jsonl=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf8', newline='\n') as stream:
        if jsonl:
            for row in value:
                stream.write(json.dumps(json_finite(row), ensure_ascii=False, allow_nan=False) + '\n')
        else:
            json.dump(json_finite(value), stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())


def boundary(value):
    path = local(value)
    require(path.parent == OWN / 'runs' and path.name.startswith('context_retrieval_'), 'append-only output boundary')
    return path


def artifact_pins(root, excluded=()):
    return {p.relative_to(root).as_posix(): sha(p) for p in sorted(root.rglob('*'))
            if p.is_file() and p.relative_to(root).as_posix() not in excluded}


def verify_artifacts(root, pins):
    require(isinstance(pins, dict) and pins, 'artifact pins missing')
    for rel, expected in pins.items():
        target = (Path(root) / rel).resolve()
        require(target.is_relative_to(Path(root).resolve()) and target != Path(root).resolve()
                and not Path(rel).is_absolute(), 'artifact pin path escape')
        require(sha(target) == expected, 'artifact drift: ' + rel)


def validate_questions(rows, count=50):
    require(isinstance(rows, list) and len(rows) == count, 'question count')
    require(all(isinstance(r, dict) and set(r) == {'qa_id', 'question'} and
                all(isinstance(r[k], str) and r[k].strip() for k in r) for r in rows),
            'inference projection permits qa_id/question only')
    require(len({r['qa_id'] for r in rows}) == count, 'duplicate question IDs')


def reject_annotations(value):
    if isinstance(value, dict):
        for key, item in value.items():
            folded = str(key).casefold()
            require(not folded.startswith('gold') and folded not in {'category', 'answer_text',
                'answer_components', 'expected_answer', 'expected_trace', 'trap_note',
                'routing_label', 'calculation_trace', 'top5_support_label'}, 'Gold/evaluation annotations in inference data')
            reject_annotations(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            reject_annotations(item)


def canonical_result_projection(records, chunks):
    """Đổi payload text về nguyên C1; tuyệt đối không thay score/rank/order."""
    originals = {r['chunk_id']: r for r in chunks}
    require(len(originals) == len(chunks), 'canonical corpus duplicate chunk ID')
    output = copy.deepcopy(records)
    for row in output:
        require(len(row.get('results', [])) == 5 and [r['rank'] for r in row['results']] == list(range(1, 6)),
                'exact ordered raw Top5 required')
        for item in row['results']:
            canonical = originals.get(item['chunk_id'])
            require(canonical is not None and item['page'] == canonical['page']
                    and item['source_type'] == canonical['source_type'], 'result/canonical identity mismatch')
            item['content'] = canonical['content']
    return output


def validate_prediction_matrix(matrix, dataset_ids):
    require(len(matrix) == len(dataset_ids) * len(ARMS), 'joint arm matrix incomplete')
    observed = [(r.get('dataset'), r.get('arm')) for r in matrix]
    require(len(set(observed)) == len(observed) and set(observed) == {(d, a) for d in dataset_ids for a in ARMS},
            'joint dataset/arm matrix differs')
    for item in matrix:
        ids = item.get('qa_ids', [])
        require(item.get('qa_count') == 50 and len(ids) == len(set(ids)) == 50, 'joint 50-QA arm incomplete')


def verify_hpg_target_metadata(config, input_pins, project, source_document_id):
    path = local(config.get('gold_lock_path', ''), project)
    require(str(path) in input_pins, 'HPG independent research target lock must be pinned before prediction')
    lock = read(path)
    valid_lock = lock.get('GOLD_LOCKED') is True or (
        lock.get('RESEARCH_TARGET_LOCKED') is True and lock.get('DRAFT_LOCKED_BEFORE_FIRST_RETRIEVAL') is True)
    require(valid_lock and lock.get('qa_count') == 50, 'HPG target not independently locked before first retrieval')
    # Metadata only: Gold bytes are deliberately not opened in prepare/predict.
    expected = (lock.get('gold_sha256') or lock.get('final_gold_sha256')
                or lock.get('gold_draft_sha256') or lock.get('draft_sha256'))
    require(expected == config.get('gold_sha256'), 'HPG target hash metadata differs')
    gold_name = lock.get('gold_draft_path') or lock.get('gold_path') or lock.get('final_gold_path')
    require(gold_name and local(gold_name, project) == local(config['gold_path'], project), 'HPG target Gold path metadata differs')
    qpath = local(config['questions_path'], project)
    require(str(qpath) in input_pins and lock.get('questions_inference_sha256') == input_pins[str(qpath)],
            'HPG target questions hash metadata differs')
    require(lock.get('questions_inference_path') and local(lock['questions_inference_path'], project) == qpath,
            'HPG target questions path metadata differs')
    require(source_document_id and lock.get('source_document_id') == source_document_id,
            'HPG target/canonical source document differs')
    return {'path': str(path), 'sha256': sha(path), 'human_review_accepted': lock.get('human_review_accepted', False),
            'Gold_content_read': False, 'target_status': lock.get('status'), 'RESEARCH_TARGET_LOCKED': valid_lock}


def implementation_pins():
    names = ('scripts/run_context_retrieval_experiment_v1.py', 'scripts/retrieval_context_representation_v1.py',
             'scripts/run_live_baseline_r5.py', 'scripts/run_capability_r2.py',
             'src/finagent_v11/frozen_reference_r5.py', 'src/finagent_v11/storage.py')
    return {str(OWN / name): sha(OWN / name) for name in names}


def verify_paths(pins, project=PROJECT):
    found = {}
    for name, expected in pins.items():
        path = local(name, project)
        require(path.name != '.env' and 'fpt' not in str(path).casefold()
                and not path.name.casefold().startswith('qa_gold'), 'forbidden inference dependency')
        require(str(path) not in found, 'duplicate canonical path pin')
        require(sha(path) == expected, 'source/code pin drift: ' + str(path))
        found[str(path)] = expected
    return found


def prepare(project, registration, output):
    from finagent_v11.frozen_reference_r5 import verify_frozen_package
    from retrieval_context_representation_v1 import build_contextual_corpus
    output, project, registration = boundary(output), local(project), local(registration)
    require(not output.exists(), 'prepared attempt already exists')
    config = read(registration)
    datasets = config.get('datasets')
    require(isinstance(datasets, dict) and {'sawaco_dev', 'acb_dev2'}.issubset(datasets), 'SAWACO/ACB paired dataset registration required')
    require(all(re.fullmatch(r'[a-z0-9_]+', d) and 'fpt' not in d for d in datasets), 'dataset identifier')
    frozen, frozen_pins = verify_frozen_package(project)
    own_pins = implementation_pins()
    input_pins, prepared, logged_reads, targets = {}, {}, [], {}
    for dataset, item in datasets.items():
        required = {'chunks_path', 'registry_path', 'document_manifest_path', 'questions_path', 'tables_path',
                    'gold_path', 'gold_sha256', 'input_pins'}
        require(required.issubset(item), 'dataset registration fields missing: ' + dataset)
        resolved = verify_paths(item['input_pins'], project)
        input_pins.update(resolved)
        paths = {key: local(item[key + '_path'], project) for key in
                 ('chunks', 'registry', 'document_manifest', 'questions', 'tables')}
        require(all(str(p) in resolved for p in paths.values()), 'all canonical input files must have expected pins')
        gold_path = local(item['gold_path'], project)
        require(str(gold_path) not in resolved and re.fullmatch(r'[0-9a-f]{64}', item['gold_sha256']), 'Gold may only be registered as metadata')
        content = {}
        for key, path in paths.items():
            content[key] = read(path, key in {'chunks', 'registry', 'questions'})
            logged_reads.append({'dataset': dataset, 'path': str(path), 'role': 'CANONICAL_INFERENCE_INPUT', 'sha256': resolved[str(path)]})
        validate_questions(content['questions'])
        reject_annotations((content['chunks'], content['registry'], content['questions']))
        manifest = content['document_manifest']
        doc_id = manifest.get('source_document_id')
        require(doc_id and {r.get('source_document_id') for r in content['registry']} == {doc_id}, 'source document identity mismatch')
        if dataset.startswith('hpg'):
            targets[dataset] = verify_hpg_target_metadata(item, resolved, project, doc_id)
        chunks = content['chunks']
        require(len(chunks) >= 20 and len({r['chunk_id'] for r in chunks}) == len(chunks), 'corpus IDs/count invalid')
        if dataset in {'sawaco_dev', 'acb_dev2'}:
            require(len(chunks) == {'sawaco_dev': 137, 'acb_dev2': 426}[dataset], 'accepted corpus count drift')
        contextual = build_contextual_corpus(chunks, content['registry'], manifest)
        require([r['chunk_id'] for r in contextual['rows']] == [r['chunk_id'] for r in chunks], 'representation changed corpus membership/order')
        prepared[dataset] = {'questions': content['questions'], 'original_chunks': chunks,
            'indexed_chunks': contextual['rows'], 'context_proofs': contextual['proofs'],
            'representation_summary': contextual['summary'], 'source_document_id': doc_id}
    output.mkdir(parents=True)
    prereg = {'created_at': now(), 'policy': POLICY, 'dataset_configs': datasets,
        'dataset_order': list(datasets), 'registration_path': str(registration), 'registration_sha256': sha(registration),
        'input_pins': input_pins, 'implementation_pins': own_pins,
        'frozen_pipeline_manifest_sha256': sha(frozen / 'FINAL_PIPELINE_MANIFEST.json'),
        'frozen_package_pins': frozen_pins, 'independent_target_metadata': targets,
        'gold_content_reads': 0, 'FPT_opened': False}
    write(output / 'preregistration.json', prereg)
    write(output / 'prepared.json', {'datasets': prepared})
    write(output / 'prepare_access_log.json', {'reads': logged_reads, 'gold_content_reads': 0,
        'new_api_calls': 0, 'boundary': 'CANONICAL_READER_NO_GOLD_CONTENT_NOT_OS_SANDBOX'})
    write(output / 'prepared_lock.json', {'PREPARED_INPUTS_LOCKED': True, 'qa_count': 50 * len(datasets),
        'created_at': now(), 'artifact_pins': artifact_pins(output)})
    return {'status': 'PREPARED_LOCKED_NOT_RETRIEVAL_PASS', 'datasets': list(datasets), 'qa_count': 50 * len(datasets)}


class RetrievalGuard:
    """Python audit allowlist; không phải OS sandbox."""
    def __init__(self, project, output, allowed, golds):
        self.project, self.output = local(project), local(output)
        self.own = self.project / 'finagent_v1_1'
        self.allowed = {str(local(p, project)) for p in allowed}
        self.golds = {str(local(p, project)) for p in golds}
        self.events, self.denied = [], []
        self.gold_content_reads = 0
        self.cache_roots = [self.own / '.runtime_cache', self.project / 'finagent_final/.runtime_cache',
                            self.project / 'finagent_final/.venv', self.own / '.venv']

    def check(self, value, writing=False):
        if isinstance(value, int):
            return
        try:
            path = Path(os.fsdecode(value)).resolve()
        except (TypeError, ValueError):
            return
        name = str(path)
        if name in self.golds or path.name.casefold().startswith('qa_gold') or path.name == '.env' or 'fpt' in name.casefold():
            self.gold_content_reads += int(not writing and (name in self.golds or path.name.casefold().startswith('qa_gold')))
            self.denied.append({'path': name, 'writing': writing})
            raise PermissionError('Gold/secret/unseen content forbidden in retrieval')
        if writing:
            ok = path.is_relative_to(self.output) or path.is_relative_to(self.own / '.runtime_cache')
        else:
            ok = (name in self.allowed or path.is_relative_to(self.output)
                  or any(path.is_relative_to(root) for root in self.cache_roots)
                  or not path.is_relative_to(self.project))
        if not ok:
            self.denied.append({'path': name, 'writing': writing})
            raise PermissionError('Unregistered retrieval file access: ' + name)
        if path.is_relative_to(self.project) and not any(path.is_relative_to(root) for root in self.cache_roots):
            self.events.append({'path': name, 'access': 'write' if writing else 'read'})

    def install(self):
        sys.addaudithook(self.audit)

    def audit(self, event, args):
        if event == 'open' and args and not isinstance(args[0], int):
            flags = args[2] if len(args) > 2 else 0
            writing = any(c in str(args[1] or '') for c in 'wax+') or bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT))
            self.check(args[0], writing)
        elif event in {'os.mkdir', 'os.remove', 'os.rmdir'}:
            index = 2 if event == 'os.mkdir' else 1
            self.check(audit_path(args[0], args[index] if len(args) > index else None), True)
        elif event == 'os.rename':
            for index in (0, 1):
                self.check(audit_path(args[index], args[index + 2] if len(args) > index + 2 else None), True)
        elif event == 'os.link':
            source = audit_path(args[0], args[2] if len(args) > 2 else None)
            target = audit_path(args[1], args[3] if len(args) > 3 else None)
            self.check(source, False)
            self.check(target, True)
            # Hard-link alias writable từ frozen input có thể sửa inode nguồn.
            # Chỉ cho link giữa các vùng vốn đã được ghi (attempt/cache).
            resolved = Path(source).resolve()
            if not (resolved.is_relative_to(self.output) or resolved.is_relative_to(self.own / '.runtime_cache')):
                self.denied.append({'path': str(resolved), 'event': event, 'reason': 'READ_ONLY_SOURCE_HARDLINK_ALIAS'})
                raise PermissionError('Hard-link alias to a read-only source is forbidden')
        elif event == 'os.symlink':
            # Symlink không mở target; chỉ destination là mutation filesystem.
            self.check(audit_path(args[1], args[2] if len(args) > 2 else None), True)
        elif event in {'socket.connect', 'socket.getaddrinfo', 'socket.sendto', 'socket.sendmsg'}:
            self.denied.append({'event': event, 'reason': 'OFFLINE_RETRIEVAL'})
            raise PermissionError('Network forbidden during retrieval')


def token_diagnostic(model, chunks):
    lengths = [len(model.tokenizer(r['content'], truncation=False, add_special_tokens=True)['input_ids']) for r in chunks]
    return {'pre_truncation_tokenizer_lengths': lengths, 'max_tokens': max(lengths),
            'chunks_over_frozen_8192': sum(n > 8192 for n in lengths), 'frozen_max_seq_length': 8192,
            'diagnostic_only_no_budget_or_text_changes': True}


def load_prepared(project, output):
    output = boundary(output)
    lock = read(output / 'prepared_lock.json')
    require(lock.get('PREPARED_INPUTS_LOCKED') is True, 'prepared lock missing')
    verify_artifacts(output, lock.get('artifact_pins'))
    prereg = read(output / 'preregistration.json')
    require(prereg.get('policy') == POLICY, 'policy drift')
    verify_paths(prereg['input_pins'], project)
    verify_paths(prereg['implementation_pins'], project)
    require(sha(local(prereg['registration_path'], project)) == prereg['registration_sha256'], 'registration drift')
    return prereg, read(output / 'prepared.json')


def predict(project, output):
    from finagent_v11.frozen_reference_r5 import verify_frozen_package, _frozen_imports
    from run_live_baseline_r5 import configure_runtime
    project, output = local(project), boundary(output)
    prereg, payload = load_prepared(project, output)
    require(not (output / 'prediction_started.json').exists() and not (output / 'prediction_lock.json').exists(), 'prediction already attempted; preserve partial attempt')
    frozen, pins = verify_frozen_package(project)
    require(pins == prereg['frozen_package_pins'], 'frozen package identity changed')
    configure_runtime(project)
    # Đọc source đã pin thay cho pyc cũ của frozen/v1.1 modules.
    sys.pycache_prefix = str(OWN / '.runtime_cache/context_retrieval/pycache')
    packages = {name: importlib.metadata.version(name) for name in EXPECTED_PACKAGES}
    require(packages == EXPECTED_PACKAGES, 'accepted ML runtime versions differ')
    frozen_paths = {str(frozen / p) for p in pins} | {str(frozen / 'FINAL_PIPELINE_MANIFEST.json')}
    prepared_paths = {str(p) for p in output.iterdir() if p.is_file()}
    golds = [local(c['gold_path'], project) for c in prereg['dataset_configs'].values()]
    allowed = list(prereg['input_pins']) + list(prereg['implementation_pins']) + list(frozen_paths) + list(prepared_paths)
    guard = RetrievalGuard(project, output, allowed, golds)
    write(output / 'prediction_started.json', {'created_at': now(), 'prepared_lock_sha256': sha(output / 'prepared_lock.json'),
        'packages': packages, 'fresh_embeddings_requested': True, 'gold_content_reads': 0})
    guard.install()
    matrix, runtime_rows = [], []
    start = time.perf_counter()
    model = None
    try:
        with _frozen_imports(frozen, pins):
            RawRetriever = importlib.import_module('finagent.retrieval.engine').RawRetriever
            load_model = importlib.import_module('finagent.retrieval.models').load_bge_model
            config = read(frozen / 'configs/frozen_pipeline.json')
            approved = config['human_approved_empty_bm25_input_guard_exception']['approved']
            require(approved is True, 'approved empty-token guard exception unavailable')
            model = load_model(frozen / 'configs/model_revision.json', atomic=False)
            model_runtime = {'actual_parameter_devices': sorted({str(p.device) for p in model.parameters()}),
                'actual_parameter_dtypes': sorted({str(p.dtype) for p in model.parameters()}),
                'actual_model_device': str(model.device), 'actual_max_seq_length': model.max_seq_length,
                'actual_embedding_dimension': model.get_sentence_embedding_dimension(),
                'finagent_allocation_metadata': copy.deepcopy(getattr(model, 'finagent_allocation_metadata', None))}
            write(output / 'model_runtime.json', model_runtime)
            np = importlib.import_module('numpy')
            for dataset in prereg['dataset_order']:
                data = payload['datasets'][dataset]
                validate_questions(data['questions'])
                for arm in ARMS:
                    arm_start = time.perf_counter()
                    indexed = data['original_chunks'] if arm == 'control' else data['indexed_chunks']
                    root = output / 'predictions' / dataset / arm
                    require(not root.exists(), 'arm checkpoint directory already exists')
                    root.mkdir(parents=True)
                    raw = RawRetriever(model, approved)
                    try:
                        diag = token_diagnostic(model, indexed)
                        raw.build(indexed, root / 'work')
                        values = raw.predict(data['questions'])
                        for kind in ('dense_top20', 'bm25_top20', 'rrf_rankings'):
                            write(root / (kind + '.jsonl'), values[kind], True)
                        for key, filename in (('r0', 'dense_top5'), ('r1', 'bm25_top5'), ('r2', 'raw_top5')):
                            write(root / ('indexed_' + filename + '.jsonl'), values[key], True)
                            write(root / (filename + '.jsonl'), canonical_result_projection(values[key], data['original_chunks']), True)
                        np.save(root / 'corpus_embeddings.npy', raw.corpus_embeddings, allow_pickle=False)
                        np.save(root / 'query_embeddings.npy', raw.query_embeddings, allow_pickle=False)
                        runtime = {'dataset': dataset, 'arm': arm, 'qa_count': len(data['questions']),
                            'c1_chunk_count': len(indexed), 'corpus_texts_sha256': json_sha([r['content'] for r in indexed]),
                            'question_texts_sha256': json_sha([q['question'].strip() for q in data['questions']]),
                            'corpus_embeddings_shape': list(raw.corpus_embeddings.shape),
                            'query_embeddings_shape': list(raw.query_embeddings.shape),
                            'corpus_seconds': raw.corpus_seconds, 'query_seconds': raw.query_seconds,
                            'total_arm_seconds': time.perf_counter() - arm_start, 'input_guard': raw.audit,
                            'token_diagnostic': diag, 'fresh_embeddings_executed': True,
                            'cached_prediction_or_embedding_inputs': False, 'model_load_count_entire_run': 1}
                        write(root / 'runtime.json', runtime)
                        write(root / 'checkpoint_lock.json', {'PREDICTIONS_LOCKED': True, 'dataset': dataset, 'arm': arm,
                            'qa_count': 50, 'created_at': now(), 'artifact_pins': artifact_pins(root)})
                        runtime_rows.append(runtime)
                        matrix.append({'dataset': dataset, 'arm': arm, 'qa_count': 50,
                            'qa_ids': [q['qa_id'] for q in data['questions']],
                            'path': (root / 'raw_top5.jsonl').relative_to(output).as_posix(),
                            'sha256': sha(root / 'raw_top5.jsonl'), 'checkpoint_lock_sha256': sha(root / 'checkpoint_lock.json')})
                    finally:
                        raw.release_model()
                        del raw
                        gc.collect()
            validate_prediction_matrix(matrix, prereg['dataset_order'])
            require(guard.gold_content_reads == 0 and not guard.denied, 'isolation failed')
            verify_paths(prereg['input_pins'], project)
            verify_paths(prereg['implementation_pins'], project)
        write(output / 'runtime.json', {'status': 'PAIRED_LIVE_RAW_RETRIEVAL_COMPLETE_NOT_EVALUATED',
            'model_loads': 1, 'packages': packages, 'model_revision': read(frozen / 'configs/model_revision.json'),
            'actual_model_runtime': model_runtime,
            'elapsed_seconds': time.perf_counter() - start, 'arms': runtime_rows, 'gemini_calls': 0})
        write(output / 'access_log.json', {'reads_and_writes': guard.events, 'denied_events': guard.denied,
            'gold_content_reads': guard.gold_content_reads, 'boundary': 'PYTHON_AUDIT_ALLOWLIST_NOT_OS_SANDBOX',
            'new_api_calls': 0, 'FPT_opened': False})
        write(output / 'prediction_lock.json', {'PREDICTIONS_LOCKED': True, 'all_datasets_all_arms_before_gold': True,
            'created_at': now(), 'predictions': matrix, 'gold_reads_before_lock': 0,
            'prepared_lock_sha256': sha(output / 'prepared_lock.json'), 'preregistration_sha256': sha(output / 'preregistration.json'),
            'artifact_pins': artifact_pins(output), 'new_api_calls': 0})
        return {'status': 'PASS_PAIRED_RAW_RETRIEVAL_LOCKED_NOT_QUALITY_ACCEPTED', 'qa_count': 50 * len(prereg['dataset_order']),
                'arm_records': 100 * len(prereg['dataset_order']), 'gold_reads': 0}
    except BaseException as error:
        if not (output / 'failure.json').exists():
            write(output / 'failure.json', {'status': 'BLOCKED_CONTEXT_RETRIEVAL', 'error_type': type(error).__name__,
                'error': str(error), 'completed_arms': matrix, 'gold_content_reads': guard.gold_content_reads,
                'denied_events': guard.denied, 'created_at': now(), 'do_not_overwrite_or_change_parameters': True})
        if not (output / 'failed_access_log.json').exists():
            write(output / 'failed_access_log.json', {'events': guard.events, 'denied_events': guard.denied})
        raise
    finally:
        model = None
        gc.collect()


def adapt_gold_schema(rows):
    """Schema-only adapter already used for ACB: source_type table_cell -> table."""
    copied = copy.deepcopy(rows)
    for qa in copied:
        require(isinstance(qa.get('id'), str) and isinstance(qa.get('question'), str), 'canonical Gold id/question required')
        for evidence in qa.get('evidence', []):
            if evidence.get('source_type') == 'table_cell':
                evidence['source_type'] = 'table'
            elif evidence.get('source_type') in {'narrative', 'text_block', 'paragraph'}:
                evidence['source_type'] = 'text'
    return copied


def metric_summary(rows):
    summary = {}
    for metric in METRICS:
        values = [float(r[metric]) for r in rows if r.get(metric) is not None and math.isfinite(float(r[metric]))]
        summary[metric] = sum(values) / len(values) if values else None
    return summary


def retrieval_gate(reports):
    by_key = {(r['dataset'], r['arm']): r for r in reports}
    datasets = sorted({r['dataset'] for r in reports})
    deltas = {d: {m: by_key[d, 'source_context']['overall'][m] - by_key[d, 'control']['overall'][m]
                  for m in ('CompleteCoverage@5', 'EvidenceRecall@5')} for d in datasets}
    # Criterion chosen before prediction: ACB improves and no dataset regresses on both evidence measures.
    passed = (deltas['acb_dev2']['CompleteCoverage@5'] > 0 and
              all(v >= -1e-12 for item in deltas.values() for v in item.values()))
    return {'status': 'PASS_CANONICAL_RETRIEVAL_RESEARCH_GATE' if passed else 'FAIL_CANONICAL_RETRIEVAL_RESEARCH_GATE',
        'criterion': 'ACB_COMPLETE5_GAIN_AND_NO_COMPLETE5_OR_EVIDENCERECALL5_REGRESSION_ANY_DATASET',
        'deltas': deltas, 'semantic_support_accepted': False, 'answer_accuracy_measured': False,
        'production_promoted': False}


def evaluate(project, output):
    from finagent_v11.frozen_reference_r5 import verify_frozen_package, _frozen_imports
    project, output = local(project), boundary(output)
    prereg, payload = load_prepared(project, output)
    require(not (output / 'failure.json').exists() and not (output / 'evaluation').exists(), 'failed/already evaluated attempt')
    lock = read(output / 'prediction_lock.json')
    require(lock.get('PREDICTIONS_LOCKED') is True and lock.get('all_datasets_all_arms_before_gold') is True
            and lock.get('gold_reads_before_lock') == 0, 'joint pre-Gold lock required')
    require(lock.get('preregistration_sha256') == sha(output / 'preregistration.json')
            and lock.get('prepared_lock_sha256') == sha(output / 'prepared_lock.json'), 'joint lock prereg/prepared chain drift')
    verify_artifacts(output, lock.get('artifact_pins'))
    validate_prediction_matrix(lock['predictions'], prereg['dataset_order'])
    access = read(output / 'access_log.json')
    require(access.get('gold_content_reads') == 0 and access.get('denied_events') == [], 'pre-lock isolation drift')
    frozen, pins = verify_frozen_package(project)
    require(pins == prereg['frozen_package_pins'], 'evaluator frozen source drift')
    destination = output / 'evaluation'
    reports, details, paired = [], [], []
    evaluation_reads = []
    with _frozen_imports(frozen, pins):
        targets_module = importlib.import_module('finagent.evaluation.gold_targets')
        raw_module = importlib.import_module('finagent.evaluation.raw')
        canonical_ids = importlib.import_module('finagent.evaluation.benchmark').canonical_gold_ids
        for dataset in prereg['dataset_order']:
            config = prereg['dataset_configs'][dataset]
            gold_path = local(config['gold_path'], project)
            require(sha(gold_path) == config['gold_sha256'], 'Gold hash drift after prediction lock')
            gold = adapt_gold_schema(read(gold_path, True))
            evaluation_reads.append({'path': str(gold_path), 'sha256': sha(gold_path), 'after_joint_lock': True})
            expected = payload['datasets'][dataset]['questions']
            require(len(gold) == 50 and [(q['id'], q['question']) for q in gold] == [(q['qa_id'], q['question']) for q in expected], 'Gold/question order/string mismatch')
            tables = read(local(config['tables_path'], project))
            if isinstance(tables, dict):
                require(isinstance(tables.get('tables'), list), 'table container schema')
                tables = tables['tables']
            registry = read(local(config['registry_path'], project), True)
            canonical_ids(gold, registry)  # Integrity only, never a ranking input.
            targets = {r['qa_id']: r for r in targets_module.make_gold_targets(gold, tables)}
            indexes = {}
            for arm in ARMS:
                row_info = next(r for r in lock['predictions'] if r['dataset'] == dataset and r['arm'] == arm)
                path = output / row_info['path']
                require(sha(path) == row_info['sha256'], 'raw prediction hash drift')
                rows = read(path, True)
                require([r['qa_id'] for r in rows] == [q['qa_id'] for q in expected], 'prediction question matrix differs')
                evaluated = [raw_module.evaluate_question('R2_HYBRID', targets[r['qa_id']], r) for r in rows]
                indexes[arm] = {r['qa_id']: r for r in evaluated}
                details.extend({'dataset': dataset, 'arm': arm, **r} for r in evaluated)
                reports.append({'dataset': dataset, 'arm': arm, 'qa_count': 50, 'overall': metric_summary(evaluated),
                    'canonical_complete5_count': sum(r['CompleteCoverage@5'] == 1 for r in evaluated),
                    'by_category': [{'category': c, 'qa_count': len(group), 'overall': metric_summary(group)}
                                    for c in sorted({r['category'] for r in evaluated})
                                    for group in [[r for r in evaluated if r['category'] == c]]]})
            for q in expected:
                qa_id = q['qa_id']
                c, n = indexes['control'][qa_id], indexes['source_context'][qa_id]
                paired.append({'dataset': dataset, 'qa_id': qa_id, 'question': q['question'],
                    'category': c['category'], 'control_complete5': bool(c['CompleteCoverage@5']),
                    'context_complete5': bool(n['CompleteCoverage@5']),
                    'change': 'GAIN' if n['CompleteCoverage@5'] > c['CompleteCoverage@5'] else
                              'LOSS' if n['CompleteCoverage@5'] < c['CompleteCoverage@5'] else 'UNCHANGED'})
    destination.mkdir()
    write(destination / 'per_question.jsonl', details, True)
    write(destination / 'paired_changes.jsonl', paired, True)
    summary = {'status': 'PAIRED_RETRIEVAL_EVALUATION_COMPLETE_NOT_ANSWER_ACCURACY', 'reports': reports,
        'gate': retrieval_gate(reports), 'semantic_support': {'status': 'MANUAL_REVIEW_NOT_RUN', 'automatic_proxy_used': False},
        'evaluation_gold_reads_after_joint_lock': evaluation_reads, 'new_gemini_calls': 0,
        'HPG_human_review_pending': any(d.startswith('hpg') for d in prereg['dataset_order'])}
    write(destination / 'summary.json', summary)
    write(destination / 'evaluation_lock.json', {'created_at': now(), 'source_prediction_lock_sha256': sha(output / 'prediction_lock.json'),
        'artifact_pins': artifact_pins(destination), 'Gold_modified': False, 'new_api_calls': 0})
    return summary


def main():
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project-root', default=str(PROJECT))
    parser.add_argument('--registration')
    parser.add_argument('--output', required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--prepare', action='store_true')
    mode.add_argument('--predict', action='store_true')
    mode.add_argument('--evaluate', action='store_true')
    args = parser.parse_args()
    if args.prepare:
        require(args.registration, '--registration required for prepare')
        value = prepare(args.project_root, args.registration, args.output)
    elif args.predict:
        value = predict(args.project_root, args.output)
    else:
        value = evaluate(args.project_root, args.output)
    print(json.dumps(value, ensure_ascii=True))


if __name__ == '__main__':
    main()
