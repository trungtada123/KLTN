"""Exact S0/S1/S2 candidate ranks and frozen tie-break."""
RRF_K = 60
SOURCE_PROVENANCE = {'classification': 'EXACT_VERIFIED_FUNCTIONS_LEXICAL_CONTEXT_PACKAGING', 'artifact': 'phase9_9_reconstruction_audit/colab_runtime_regression/atomic_source_bundle.json', 'artifact_sha256': '0d9056819ee53fb714cffa2590e6f7ec110ecfe2b4a10734bead7306d6a1e685', 'fragments': [{'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 2545, 'source_line_end': 2850, 'name': 'rank_question', 'source_sha256': '47947f4861436706e5ddcf9951c0b777a3ceeafe5ddc318235a59d00a34036e8', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 2859, 'source_line_end': 2869, 'name': 'RANKING_ROWS', 'source_sha256': '59eb65820bc1ea3ff47ade33f0ab6688af5c00bc2e08bd38857be3a5de194ecb', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 2872, 'source_line_end': 2912, 'name': 'For', 'source_sha256': '8090bf8d4903f27f5c86bf81c308fd0fa53af08b3409ac476f970192362a699d', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}], 'transformation': 'AST unparse; identical statements/functions nested in explicit lexical context; no dynamic notebook execution'}

def rank_all(QUESTION_ROWS, INSTANCES_BY_QA, BM25_SCORE, DENSE_SCORE):

    def rank_question(qa_id):
        instances = INSTANCES_BY_QA[qa_id]
        bm25_sorted = sorted(instances, key=lambda row: (-BM25_SCORE.get(row['instance_id'], 0.0), row['best_owner_rank'], row['candidate_id']))
        dense_sorted = sorted(instances, key=lambda row: (-DENSE_SCORE.get(row['instance_id'], -1.0), row['best_owner_rank'], row['candidate_id']))
        bm25_rank = {row['candidate_id']: rank for rank, row in enumerate(bm25_sorted, start=1)}
        dense_rank = {row['candidate_id']: rank for rank, row in enumerate(dense_sorted, start=1)}
        rrf_scores = {}
        for row in instances:
            candidate_id = row['candidate_id']
            rrf_scores[candidate_id] = 1.0 / (RRF_K + bm25_rank[candidate_id]) + 1.0 / (RRF_K + dense_rank[candidate_id])
        hybrid_sorted = sorted(instances, key=lambda row: (-rrf_scores[row['candidate_id']], min(bm25_rank[row['candidate_id']], dense_rank[row['candidate_id']]), row['best_owner_rank'], row['candidate_id']))

        def serialize(rows, strategy):
            output = []
            for rank, row in enumerate(rows, start=1):
                candidate_id = row['candidate_id']
                if strategy == 'S0_BM25':
                    score = BM25_SCORE[row['instance_id']]
                elif strategy == 'S1_BGE_M3':
                    score = DENSE_SCORE[row['instance_id']]
                else:
                    score = rrf_scores[candidate_id]
                output.append({'rank': rank, 'candidate_id': candidate_id, 'candidate_type': row['candidate_type'], 'candidate_role': row['candidate_role'], 'score': float(score), 'bm25_score': float(BM25_SCORE[row['instance_id']]), 'dense_score': float(DENSE_SCORE[row['instance_id']]), 'bm25_rank': int(bm25_rank[candidate_id]), 'dense_rank': int(dense_rank[candidate_id]), 'page': row['page'], 'table_id': row['table_id'], 'row': row['row'], 'col': row['col']})
            return output
        return {'S0_BM25': serialize(bm25_sorted, 'S0_BM25'), 'S1_BGE_M3': serialize(dense_sorted, 'S1_BGE_M3'), 'S2_HYBRID_RRF': serialize(hybrid_sorted, 'S2_HYBRID_RRF')}
    RANKING_ROWS = {'S0_BM25': [], 'S1_BGE_M3': [], 'S2_HYBRID_RRF': []}
    for question_row in QUESTION_ROWS:
        qa_id = question_row['qa_id']
        rankings = rank_question(qa_id)
        for strategy in RANKING_ROWS:
            RANKING_ROWS[strategy].append({'qa_id': qa_id, 'question': question_row['question'], 'strategy': strategy, 'candidate_count': len(INSTANCES_BY_QA[qa_id]), 'ranked_candidates': rankings[strategy]})
    return RANKING_ROWS
