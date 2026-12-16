"""Register only canonical sources and accepted corpus vectors for live questions.

Reads registration metadata, source artifacts and canonical PDFs. Does not read
benchmark questions, Gold, model answers, retrieval results or FPT contents.
"""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT.parent
OUT = ROOT / 'configs/pilot_source_manifest.json'
REG = ROOT / 'runs/pilot_a_integration_20261102_a'
SELECTED = ROOT / 'runs/m1_m2_handoff_20261101_a/selected_candidate_config.json'
SELECTED_SHA = '0d488bb54a433b0465ac74a2a902515f92485117d9fbf8e78c20b485c28ae30f'
M1 = ROOT / 'runs/retrieval_header_role_20261031_a'
M1_LOCK_SHA = '213dcbc31c50b87afcd0a2c1b699b1b3a953e759d3feb9a3edee29fbf07f0930'

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))

def local(name):
    p = Path(name)
    return p if p.is_absolute() else PROJECT / p

def main():
    assert not OUT.exists(), 'append-only source registration'
    assert sha(SELECTED) == SELECTED_SHA and sha(M1 / 'prediction_lock.json') == M1_LOCK_SHA
    m1_lock = read(M1 / 'prediction_lock.json')
    assert sha(M1 / 'preregistration.json') == m1_lock['preregistration_sha256']
    m1_pr = read(M1 / 'preregistration.json')
    a_pr = read(ROOT / 'runs/m2_source_id_20261031_a/preregistration.json')
    meta = read(ROOT / 'runs/context_retrieval_microbatch1_20261027_b/model_runtime.json')
    # All old application modules happen to be pinned by M2. Snapshot the exact
    # hashes so integration is implemented beside them, never by overwriting.
    protected = {p: v for p, v in a_pr['input_pins'].items()
                 if Path(p).suffix == '.py' and str(ROOT / 'src') in p}
    assert protected and all(sha(p) == v for p, v in protected.items())
    pdfs = {'sawaco_dev': PROJECT / 'landingai_parser/input/SAWACO_Baocaotaichinh_Q3_2025_Congtyme.pdf',
            'acb_dev2': PROJECT / 'heldout_acb_2025_h1/ACB_2025_Q2_6T_Soatxet_Congtyme.pdf',
            'hpg_dev3': Path('D:/HPG_2025_Q2_6T_Soatxet_Congtyme.pdf')}
    labels = {'sawaco_dev': 'SAWACO · Báo cáo riêng Quý 3/2025',
              'acb_dev2': 'ACB · Báo cáo riêng 6 tháng 2025',
              'hpg_dev3': 'HPG · Báo cáo công ty mẹ 6 tháng 2025'}
    docs = {}
    for ds in ('sawaco_dev', 'acb_dev2', 'hpg_dev3'):
        cfg = a_pr['dataset_configs'][ds]
        doc = {k: cfg[k] for k in ('chunks_path', 'registry_path', 'tables_path', 'document_manifest_path')}
        source_pins = {doc[k]: cfg['input_pins'][doc[k]] for k in doc}
        assert all(sha(local(p)) == expected for p, expected in source_pins.items())
        manifest = read(local(doc['document_manifest_path']))
        pdf = pdfs[ds].resolve()
        pdf_sha = sha(pdf)
        assert pdf_sha == manifest['pdf']['sha256']
        assert manifest['source_document_id'] == 'doc_' + pdf_sha[:24]
        source_pins[str(pdf)] = pdf_sha
        cache = ROOT / 'runs/context_retrieval_microbatch1_20261027_b/predictions' / ds / 'control'
        lock = read(cache / 'checkpoint_lock.json')
        vector = cache / 'corpus_embeddings.npy'
        runtime = cache / 'runtime.json'
        vector_sha = sha(vector)
        assert vector_sha == lock['artifact_pins']['corpus_embeddings.npy'] == m1_pr['input_pins'][str(vector)]
        assert sha(cache / 'checkpoint_lock.json') == m1_pr['input_pins'][str(cache / 'checkpoint_lock.json')]
        assert sha(runtime) == lock['artifact_pins']['runtime.json']
        runtime_meta = read(runtime)
        docs[ds] = {**doc, 'document_id': ds, 'display_name': labels[ds],
            'pdf_path': str(pdf), 'pdf_sha256': pdf_sha,
            'source_document_id': manifest['source_document_id'], 'input_pins': source_pins,
            'corpus_cache': {'path': str(vector), 'sha256': vector_sha,
                'runtime_path': str(runtime), 'runtime_sha256': sha(runtime),
                'checkpoint_lock_path': str(cache / 'checkpoint_lock.json'),
                'checkpoint_lock_sha256': sha(cache / 'checkpoint_lock.json'),
                'producer_policy': 'ACCEPTED_M1_CORPUS_MICROBATCH1_REUSE',
                'corpus_texts_sha256': runtime_meta['corpus_texts_sha256'],
                'shape': runtime_meta['corpus_embeddings_shape'], 'model_identity': meta}}
    result = {'schema': 'pilot_source_manifest_v1', 'created_at': datetime.now(timezone.utc).isoformat(),
        'candidate_config_path': str(SELECTED), 'candidate_config_sha256': SELECTED_SHA,
        'M1_prediction_lock_sha256': M1_LOCK_SHA, 'documents': docs,
        'question_inputs': 'FRESH_USER_TEXT_ONLY', 'saved_query_results_read': False,
        'Gold_or_answers_registered_as_inputs': False, 'FPT_opened': False,
        'quality_conclusion': 'NO_GO_M2_QUALITY', 'production_approved': False,
        'all_answers_human_review_required': True}
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf8')
    REG.mkdir(parents=True, exist_ok=True)
    (REG / 'source_registration.json').write_text(json.dumps({'created_at': result['created_at'],
        'status': 'REGISTERED_SOURCE_ONLY_PILOT_INPUTS_NOT_INFERENCE_PASS',
        'manifest_path': str(OUT), 'manifest_sha256': sha(OUT), 'builder_sha256': sha(__file__),
        'protected_existing_application_pins': protected,
        'Gold_content_reads': 0, 'saved_answers_read': 0, 'API_calls': 0,
        'FPT_opened': False, 'production_approved': False}, ensure_ascii=False, indent=2) + '\n', encoding='utf8')
    print(json.dumps({'status': 'PILOT_SOURCE_MANIFEST_REGISTERED', 'documents': list(docs),
                      'manifest_sha256': sha(OUT), 'API_calls': 0}))

if __name__ == '__main__':
    main()
