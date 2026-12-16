"""Exact AST export from verified Phase5/6 source; no Gold IO."""

import time

def predict_raw(qa_ids, questions, QUERY_EMBEDDINGS, DENSE_MAPPING, BM25_MAPPING, dense_search, bm25_search, reciprocal_rank_fusion, make_result):
    FINAL_TOP_K = 5
    CANDIDATE_TOP_K = 20
    RRF_K = 60
    R0_RECORDS = []
    R1_RECORDS = []
    R2_RECORDS = []
    dense_latencies = []
    bm25_latencies = []
    hybrid_latencies = []
    for qa_index, (qa_id, question) in enumerate(zip(qa_ids, questions)):
        query_vector = QUERY_EMBEDDINGS[qa_index]
        dense_start = time.perf_counter()
        dense_top20 = dense_search(query_vector, CANDIDATE_TOP_K)
        dense_elapsed_ms = (time.perf_counter() - dense_start) * 1000
        dense_latencies.append(dense_elapsed_ms)
        dense_top5_results = []
        for rank, item in enumerate(dense_top20[:FINAL_TOP_K], start=1):
            result = make_result(mapping=DENSE_MAPPING, position=item['position'], rank=rank, score=item['score'], score_name='dense_cosine')
            dense_top5_results.append(result)
        R0_RECORDS.append({'qa_id': qa_id, 'question': question, 'retriever': 'R0_dense', 'search_latency_ms': dense_elapsed_ms, 'results': dense_top5_results})
        bm25_start = time.perf_counter()
        bm25_top20 = bm25_search(question, CANDIDATE_TOP_K)
        bm25_elapsed_ms = (time.perf_counter() - bm25_start) * 1000
        bm25_latencies.append(bm25_elapsed_ms)
        bm25_top5_results = []
        for rank, item in enumerate(bm25_top20[:FINAL_TOP_K], start=1):
            result = make_result(mapping=BM25_MAPPING, position=item['position'], rank=rank, score=item['score'], score_name='bm25')
            bm25_top5_results.append(result)
        R1_RECORDS.append({'qa_id': qa_id, 'question': question, 'retriever': 'R1_bm25', 'search_latency_ms': bm25_elapsed_ms, 'results': bm25_top5_results})
        fusion_start = time.perf_counter()
        fused = reciprocal_rank_fusion(dense_ranking=dense_top20, bm25_ranking=bm25_top20, rrf_k=RRF_K)
        fusion_elapsed_ms = (time.perf_counter() - fusion_start) * 1000
        hybrid_elapsed_ms = dense_elapsed_ms + bm25_elapsed_ms + fusion_elapsed_ms
        hybrid_latencies.append(hybrid_elapsed_ms)
        hybrid_results = []
        for rank, item in enumerate(fused[:FINAL_TOP_K], start=1):
            position = item['position']
            mapping_item = DENSE_MAPPING[position]
            hybrid_results.append({'rank': rank, 'score': float(item['rrf_score']), 'score_type': 'rrf', 'position': int(position), 'chunk_id': mapping_item.get('chunk_id'), 'source_type': mapping_item.get('source_type'), 'page': mapping_item.get('page'), 'table_id': mapping_item.get('table_id'), 'row': mapping_item.get('row'), 'dense_rank': item.get('dense_rank'), 'bm25_rank': item.get('bm25_rank'), 'dense_score': item.get('dense_score'), 'bm25_score': item.get('bm25_score'), 'content': mapping_item.get('content')})
        R2_RECORDS.append({'qa_id': qa_id, 'question': question, 'retriever': 'R2_hybrid_rrf', 'search_latency_ms': hybrid_elapsed_ms, 'results': hybrid_results})
    return {'r0': R0_RECORDS, 'r1': R1_RECORDS, 'r2': R2_RECORDS}
