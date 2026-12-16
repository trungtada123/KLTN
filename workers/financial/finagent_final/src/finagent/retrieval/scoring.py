"""Exact AST export from verified Phase5/6 source; no Gold IO."""

import numpy as np
import re
import html

def create_search_functions(DENSE_INDEX, BM25_INDEX, DENSE_MAPPING, BM25_MAPPING):
    FINAL_TOP_K = 5
    CANDIDATE_TOP_K = 20
    RRF_K = 60

    def normalize_for_bm25(text):
        if text is None:
            return ''
        text = str(text)
        text = re.sub('<br\\s*/?>', ' ', text, flags=re.IGNORECASE)
        text = re.sub('<[^>]+>', ' ', text)
        text = html.unescape(text)
        text = text.lower()
        text = re.sub('\\s+', ' ', text)
        return text.strip()

    def bm25_tokenize(text):
        text = normalize_for_bm25(text)
        return re.findall('\n        \\d+(?:[./,-]\\d+)*%?\n        |\n        [^\\W\\d_]+(?:-[^\\W\\d_]+)*\n        ', text, flags=re.UNICODE | re.VERBOSE)

    def make_result(mapping, position, rank, score, score_name):
        item = mapping[int(position)]
        result = {'rank': int(rank), 'score': float(score), 'score_type': score_name, 'position': int(position), 'chunk_id': item.get('chunk_id'), 'source_type': item.get('source_type'), 'page': item.get('page'), 'table_id': item.get('table_id'), 'row': item.get('row'), 'content': item.get('content')}
        return result

    def dense_search(query_vector, top_k):
        scores, positions = DENSE_INDEX.search(query_vector.reshape(1, -1), top_k)
        ranking = []
        for rank, (score, position) in enumerate(zip(scores[0], positions[0]), start=1):
            if position < 0:
                continue
            ranking.append({'rank': rank, 'position': int(position), 'score': float(score)})
        return ranking

    def bm25_search(question, top_k):
        query_tokens = bm25_tokenize(question)
        scores = BM25_INDEX.get_scores(query_tokens)
        scores = np.asarray(scores, dtype=np.float64)
        positions = np.argsort(-scores, kind='stable')[:top_k]
        ranking = []
        for rank, position in enumerate(positions, start=1):
            ranking.append({'rank': rank, 'position': int(position), 'score': float(scores[position])})
        return ranking

    def reciprocal_rank_fusion(dense_ranking, bm25_ranking, rrf_k=60):
        """
    RRF score:

       1 / (k + rank_dense)
       +
       1 / (k + rank_bm25)

    Không cộng raw Dense score
    với raw BM25 score.
    """
        fusion = {}
        for item in dense_ranking:
            position = item['position']
            if position not in fusion:
                fusion[position] = {'rrf_score': 0.0, 'dense_rank': None, 'bm25_rank': None, 'dense_score': None, 'bm25_score': None}
            fusion[position]['rrf_score'] += 1.0 / (rrf_k + item['rank'])
            fusion[position]['dense_rank'] = item['rank']
            fusion[position]['dense_score'] = item['score']
        for item in bm25_ranking:
            position = item['position']
            if position not in fusion:
                fusion[position] = {'rrf_score': 0.0, 'dense_rank': None, 'bm25_rank': None, 'dense_score': None, 'bm25_score': None}
            fusion[position]['rrf_score'] += 1.0 / (rrf_k + item['rank'])
            fusion[position]['bm25_rank'] = item['rank']
            fusion[position]['bm25_score'] = item['score']
        fused = []
        for position, info in fusion.items():
            available_ranks = [rank for rank in [info['dense_rank'], info['bm25_rank']] if rank is not None]
            best_rank = min(available_ranks)
            fused.append({'position': position, 'rrf_score': info['rrf_score'], 'dense_rank': info['dense_rank'], 'bm25_rank': info['bm25_rank'], 'dense_score': info['dense_score'], 'bm25_score': info['bm25_score'], '_best_rank': best_rank})
        fused.sort(key=lambda x: (-x['rrf_score'], x['_best_rank'], x['position']))
        return fused
    return {'dense_search': dense_search, 'bm25_search': bm25_search, 'rrf': reciprocal_rank_fusion, 'make_result': make_result}
