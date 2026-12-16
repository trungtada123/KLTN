"""Twenty fresh API questions: integration proof, never benchmark accuracy.

Completed records are immutable. A started request without a response record
requires reconciliation and is never automatically submitted a second time.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path[:0] = [str(ROOT), str(ROOT / 'src'), str(ROOT / 'scripts')]
OUT = ROOT / 'runs/pilot_a_integration_20261102_a/live20_after_cache_fix'
QUESTIONS = ROOT / 'runs/pilot_a_integration_20261102_a/questions20.json'

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf8') as stream:
        json.dump(obj, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')
        stream.flush()
        __import__('os').fsync(stream.fileno())

def load(path):
    return json.loads(Path(path).read_text(encoding='utf8'))

def now():
    return datetime.now(timezone.utc).isoformat()

def register(questions):
    if (OUT / 'registration.json').exists():
        reg = load(OUT / 'registration.json')
        assert reg['questions_sha256'] == sha(QUESTIONS)
        for path, digest in reg['code_pins'].items():
            assert sha(path) == digest, 'pilot test code drift'
        return
    assert len(questions) == len({q['qa_id'] for q in questions}) == 20
    assert len({q['question'] for q in questions}) == 20
    code = list((ROOT / 'src/finagent_pilot').glob('*.py')) + [Path(__file__)]
    write(OUT / 'registration.json', {'created_at': now(), 'status': 'REGISTERED_LIVE20_INTEGRATION_ONLY',
        'questions_sha256': sha(QUESTIONS), 'questions': questions, 'qa_count': 20,
        'logical_HTTP_answer_requests_max': 20, 'provider_attempts_per_request_max': 2,
        'selective_retries': False, 'prior_DEV_exposure': True, 'new_Gold_authored': False,
        'accuracy_claim_authorized': False, 'human_acceptance': False, 'FPT_opened': False,
        'prior_attempt': 'runs/pilot_a_integration_20261102_a/live20',
        'operating_addendum': 'Complete new 20-question attempt after offline model-cache startup fix; prior HTTP503 retained. Prior attempt made zero provider POSTs; no semantic retry or changed model/prompt/retrieval.',
        'code_pins': {str(p): sha(p) for p in code}})

def verify_result(q, response, documents, session):
    import tiktoken
    from finagent_pilot.retrieval import SourceDocument, canonical_hash, source_helpers
    rid, result = response['request_id'], response['result']
    assert result['question'] == q['question'] and response['document_id'] == q['document_id']
    assert result['request_id'] == rid and result['model'] == 'gemini-3.5-flash-lite'
    assert result['contract_version'] == 'source_id_contract_v1'
    assert response['production_verified'] is False and response['requires_human_review'] is True
    assert result['semantic_answer_verified'] is False and result['automatic_release_authorized'] is False
    assert result['retrieval_trace']['query_embedding_fresh'] is True
    assert result['retrieval_trace']['rrf_k'] == 60
    assert result['retrieval_trace']['dense_top_k'] == result['retrieval_trace']['bm25_top_k'] == 20
    assert len(result['top5']) == 5 and [x['rank'] for x in result['top5']] == [1, 2, 3, 4, 5]
    if q['document_id'] not in documents:
        documents[q['document_id']] = SourceDocument(ROOT, q['document_id'])
    doc = documents[q['document_id']]
    helpers = source_helpers(ROOT)
    # Independent composition of the pinned source algorithm and request
    # builder from the observed live pool. No saved query rankings are inputs.
    pool = result['retrieval_trace']['pool']
    ranking = helpers['reranker'].rerank_partial_period(q['question'], pool=pool, metadata=doc.metadata)
    row = helpers['projection'].project_top5({'qa_id': rid, 'question': q['question']}, ranking['ranking'], doc.chunks)
    assert row['results'] == result['top5'], 'live API Top5 differs from exact pinned M1 projection'
    case = helpers['preparer'].build_case({'qa_id': rid, 'question': q['question']}, row,
        context_proofs=doc.context_proofs, registry=doc.registry, manifest=doc.manifest,
        index=doc.index, cache=doc.context_cache, encoding=tiktoken.get_encoding('cl100k_base'))
    assert case['request_sha256']['source_id'] == result['request_body_sha256']
    assert case['prepared']['context_sha256'] == result['context_sha256']
    assert case['prepared']['source_catalog_sha256'] == result['source_catalog_sha256']
    expected = helpers['contract'].parse_id_answer(result['raw_model_output'], case['prepared'])
    for key in ('status', 'answer_text', 'claims', 'citation_validation'):
        assert result[key] == expected[key], 'live API contract parsing differs: ' + key
    assert result['citations'] == expected['citation_validation']['resolved_citations']
    for citation in result.get('citations', []):
        source = case['prepared']['source_catalog'][citation['source_id']]
        assert citation['quote'] == source['text'] and citation['claim_text'] in result['answer_text']
        assert citation['source_document_id'] == doc.source_document_id
        assert citation['page'] == source['page'] and citation['pdf_page'] == source['pdf_page']
    review = response.get('review')
    assert review and review['human_review_status'] == 'PENDING_HUMAN_REVIEW'
    detail_response = session.get(session.base_url + '/v1/drafts/' + review['draft_id'], timeout=30)
    assert detail_response.status_code == 200
    detail = detail_response.json()
    assert detail['snapshot']['result']['request_body_sha256'] == result['request_body_sha256']
    assert detail['snapshot']['result']['answer_text'] == result['answer_text']
    assert not detail['events'], 'no automatic human approval or edits in pilot smoke'
    return {'status': 'PASS_LIVE_API_PINNED_RETRIEVAL_REQUEST_CITATION_REVIEW_PARITY',
        'request_id': rid, 'qa_id': q['qa_id'], 'document_id': q['document_id'],
        'application_status': result['status'], 'top5_ids': [r['chunk_id'] for r in result['top5']],
        'request_body_sha256': result['request_body_sha256'], 'context_sha256': result['context_sha256'],
        'query_embedding_sha256': result['retrieval_trace']['query_embedding_sha256'],
        'citation_count': len(result.get('citations', [])), 'draft_id': review['draft_id'],
        'human_review_accepted': False, 'semantic_accuracy_scored': False, 'FPT_opened': False}

def main(limit):
    import requests
    qs = load(QUESTIONS)['questions']
    register(qs)
    credential = load(ROOT / '.runtime_cache/pilot_a_v1/demo_access.json')
    session = requests.Session()
    session.trust_env = False
    session.base_url = credential['url']
    session.headers['Authorization'] = 'Bearer ' + credential['api_key']
    assert session.get(session.base_url + '/health', timeout=10).json()['mode'] == 'INTERNAL_PILOT_A'
    visible = session.get(session.base_url + '/v1/documents', timeout=20)
    assert visible.status_code == 200
    assert {d['document_id'] for d in visible.json()['documents']} == {'sawaco_dev', 'acb_dev2', 'hpg_dev3'}
    docs, completed_now = {}, 0
    for q in qs:
        folder = OUT / q['qa_id']
        result_path = folder / 'response.json'
        if result_path.exists():
            saved = load(result_path)
            if saved['http_status'] != 200:
                raise RuntimeError('Prior API failure retained; never requery or count it as PASS')
            if not (folder / 'parity_validation.json').exists():
                write(folder / 'parity_validation.json', verify_result(q, saved['body'], docs, session))
            continue
        if (folder / 'started.json').exists():
            raise RuntimeError('Prior request started without recorded response; reconcile server receipt, never automatically requery')
        write(folder / 'started.json', {'started_at': now(), **q, 'test_scope': 'INTEGRATION_ONLY_NOT_ACCURACY'})
        started = time.time()
        try:
            response = session.post(session.base_url + '/v1/answer', json={k: q[k] for k in ('document_id', 'question')}, timeout=330)
        except requests.RequestException as exc:
            write(folder / 'operational_failure.json', {'error_type': type(exc).__name__, 'request_outcome_unknown': True, 'retry_authorized': False})
            raise RuntimeError('Live request interrupted; server-side reconciliation required') from None
        payload = response.json()
        write(result_path, {'http_status': response.status_code, 'elapsed_seconds': time.time() - started, 'body': payload})
        if response.status_code != 200:
            print(json.dumps({'qa_id': q['qa_id'], 'status': 'API_FAILURE_RETAINED_STOP', 'http_status': response.status_code}), flush=True)
            raise RuntimeError('Live API stopped; inspect redacted provider receipts, no selective retry')
        proof = verify_result(q, payload, docs, session)
        write(folder / 'parity_validation.json', proof)
        print(json.dumps({'qa_id': q['qa_id'], 'request_id': proof['request_id'], 'status': proof['application_status'],
            'parity': 'PASS', 'elapsed_seconds': round(time.time() - started, 2)}), flush=True)
        completed_now += 1
        if completed_now >= limit:
            break
    records = [load(OUT / q['qa_id'] / 'parity_validation.json') for q in qs if (OUT / q['qa_id'] / 'parity_validation.json').exists()]
    print(json.dumps({'status': 'LIVE20_COMPLETE_INTEGRATION_PARITY_NOT_ACCURACY' if len(records) == 20 else 'PARTIAL_LIVE20_NOT_COMPLETE',
                      'completed': len(records), 'new_API_requests': completed_now}), flush=True)

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--limit', type=int, default=20, choices=range(1, 21))
    main(parser.parse_args().limit)
