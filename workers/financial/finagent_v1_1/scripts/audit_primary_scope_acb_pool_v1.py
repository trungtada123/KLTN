"""Audit the actual V10 candidate pools for four registered ACB source misses."""
from datetime import datetime, timezone
import json

from run_primary_scope_live_v1 import (
    OLD, PREREG, ROOT, RUN, canonical_hash, check, exclusive, file_hash, make_payloads,
    read, records, registration, rel, resolve_path,
)


# These targets are from the existing source audit, not an inference input.
TARGETS = {
    'A02_t1': ('c1_table-4', 7, ['table_cell-91']),
    'A03_t1': ('c1_table-5', 8, ['table_cell-292', 'table_cell-293']),
    'A06_t1': ('c1_table-5', 8, ['table_cell-292']),
    'A09_t1': ('c1_table-4', 7, ['table_cell-246']),
}


def id_list(items):
    ids = [item['chunk_id'] for item in items]
    check(len(ids) == len(set(ids)), 'duplicate candidate chunk')
    return ids


def rank(ids, target):
    return ids.index(target) + 1 if target in ids else None


def main():
    payloads = make_payloads()
    registration(payloads)
    metas = {meta['case_id']: meta for meta, _, _ in payloads}
    historical = records(OLD)
    manifest_path = ROOT / 'configs/pilot_source_manifest.json'
    original_prereg = OLD / 'preregistration.json'
    lock = read(OLD / 'manual_predictions_lock.json')
    check(file_hash(original_prereg) == lock['preregistration_sha256'], 'historical config pin drift')
    original = read(original_prereg)
    check(file_hash(manifest_path) == original['source_manifest_sha256'], 'registered source manifest drift')
    doc = read(manifest_path)['documents']['acb_dev2']
    chunks_path = resolve_path(doc['chunks_path'], ROOT)
    source_pins = {resolve_path(path, ROOT): digest for path, digest in doc['input_pins'].items()}
    check(file_hash(chunks_path) == source_pins[chunks_path], 'registered C1 corpus drift')
    chunks = {item['chunk_id']: item for line in chunks_path.read_text(encoding='utf8').splitlines()
              for item in (json.loads(line),)}
    rows = []
    for case, (target, page, cells) in TARGETS.items():
        meta = metas[case]
        case_id, suffix = case.split('_t')
        _, outcome = historical[(case_id, int(suffix))]
        result = outcome['answer']['payload']['result']
        path = ROOT / meta['input_artifact']
        check(file_hash(path) == meta['input_artifact_sha256'], 'fixed-input artifact drift')
        prepared = read(path)
        trace = prepared['retrieval_trace']
        check(canonical_hash(trace) == canonical_hash(result['retrieval_trace']), 'archived answer/retrieval trace drift')
        check(prepared['question'] == result['question'] == meta['resolved_question'], 'resolved query drift')
        check(trace['query_embedding_fresh'] and not trace['saved_query_results_read'], 'not actual per-turn retrieval')
        dense, bm25, union, rerank = [id_list(trace[key]) for key in ('dense_top20', 'bm25_top20', 'pool', 'ranking')]
        check(len(dense) == len(bm25) == trace['dense_top_k'] == trace['bm25_top_k'] == 20,
              'raw lanes incomplete or K changed')
        check(all([x['rank'] for x in trace[key]] == list(range(1, 21)) for key in ('dense_top20', 'bm25_top20')),
              'raw lane rank order drift')
        check(set(dense) | set(bm25) == set(union) == set(rerank), 'raw pool/reranker candidate membership mismatch')
        check(trace['top5_ids'] == meta['top5_ids'] == rerank[:5], 'top5 differs from pinned ranking')
        check(chunks[target]['page'] == page, 'expected source missing from registered C1')
        check(all(sid not in prepared['prepared']['source_catalog'] for sid in cells), 'exact requested cell already in input')
        ranks = {name: rank(ids, target) for name, ids in (('dense_top20', dense), ('bm25_top20', bm25),
                                                         ('raw_rrf_pool', union), ('after_rerank', rerank))}
        stage = ('OUTSIDE_BOTH_RAW_LANES' if ranks['raw_rrf_pool'] is None else
                 'IN_POOL_NOT_TOP5' if ranks['after_rerank'] > 5 else 'IN_TOP5')
        rows.append({'case_id': case, 'question': meta['original_question'], 'user_confirmations': meta['confirmed'],
                     'retrieval_query': meta['resolved_question'], 'detected_scope': trace['query_features']['requested_scope'],
                     'target_chunk_id': target, 'target_pdf_page': page, 'target_cell_ids': cells,
                     'ranks': ranks, 'union_size': len(union), 'top5_ids': rerank[:5], 'failure_stage': stage,
                     'prepared_request_path': rel(path), 'prepared_request_sha256': file_hash(path),
                     'retrieval_trace_sha256': canonical_hash(trace)})
    receipt = {'status': 'AUDITED_ORIGINAL_V10_FOUR_ACB_CANDIDATE_POOLS', 'created_at': datetime.now(timezone.utc).isoformat(),
               'method': 'Read-only audit of the exact V10 turns; Dense20 union BM2520 verified against saved RRF and rerank.',
               'primary_scope_preregistration_sha256': file_hash(PREREG), 'v10_outcomes_sha256': lock['outcomes_sha256'],
               'canonical_c1_sha256': source_pins[chunks_path], 'canonical_chunk_count': len(chunks),
               'retrieval_reexecutions': 0, 'provider_calls': 0, 'Gold_reads': 0, 'FPT_reads': 0, 'records': rows}
    output = RUN / 'acb_v10_pool_audit.json'
    exclusive(output, receipt)
    print(json.dumps({'status': receipt['status'], 'sha256': file_hash(output),
                      'records': [{k: row[k] for k in ('case_id', 'target_chunk_id', 'ranks', 'union_size',
                                                       'detected_scope', 'failure_stage')} for row in rows]}))


if __name__ == '__main__':
    main()
