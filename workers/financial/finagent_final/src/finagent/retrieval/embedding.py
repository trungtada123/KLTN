"""Exact AST export from verified Phase5/6 source; no Gold IO."""

import numpy as np
import faiss
import json
import time

def create_embedding_functions(model):
    BATCH_SIZE = 8

    def encode_corpus(chunks, strategy):
        """
    Embed ONLY chunk['content'].

    Không embed:
      page
      table_id
      row
      chunk_id
      gold answer

    Điều này đảm bảo fairness.
    """
        texts = [str(chunk['content']) for chunk in chunks]
        assert texts, f'{strategy}: empty corpus'
        assert all((text.strip() for text in texts)), f'{strategy}: empty content'
        print()
        print('=' * 60)
        print(f'Embedding {strategy.upper()}')
        print('=' * 60)
        print('Chunks:', len(texts))
        start_time = time.perf_counter()
        embeddings = model.encode(texts, batch_size=BATCH_SIZE, show_progress_bar=True, convert_to_numpy=True, normalize_embeddings=True)
        elapsed = time.perf_counter() - start_time
        embeddings = np.asarray(embeddings, dtype=np.float32)
        print('Shape:', embeddings.shape)
        print('Embedding time:', round(elapsed, 2), 'seconds')
        norms = np.linalg.norm(embeddings, axis=1)
        print('Mean L2 norm:', round(float(norms.mean()), 6))
        assert np.allclose(norms, 1.0, atol=0.001), f'❌ {strategy}: embeddings chưa normalize.'
        return (embeddings, elapsed)

    def build_faiss_index(embeddings):
        """
    Embeddings đã normalize.

    IndexFlatIP:
        exact inner product search.

    Với normalized vectors:
        inner product == cosine similarity.
    """
        dimension = embeddings.shape[1]
        index = faiss.IndexFlatIP(dimension)
        index.add(embeddings)
        assert index.ntotal == embeddings.shape[0]
        return index

    def save_mapping(chunks, path):
        """
    FAISS chỉ lưu vectors.

    Mapping này giúp:

      faiss position 0
          ↓
      chunk metadata tương ứng

    Phase 5.3 sẽ cần mapping này.
    """
        with path.open('w', encoding='utf-8') as f:
            for position, chunk in enumerate(chunks):
                record = {'position': position, 'chunk_id': chunk.get('chunk_id'), 'source_type': chunk.get('source_type'), 'page': chunk.get('page'), 'table_id': chunk.get('table_id') or chunk.get('block_id'), 'row': chunk.get('row'), 'content': chunk.get('content')}
                f.write(json.dumps(record, ensure_ascii=False))
                f.write('\n')
    return {'encode_corpus': encode_corpus, 'build_faiss_index': build_faiss_index, 'save_mapping': save_mapping}

def encode_questions(model, questions):
    QUERY_BATCH_SIZE = 16
    query_embed_start = time.perf_counter()
    QUERY_EMBEDDINGS = model.encode(questions, batch_size=QUERY_BATCH_SIZE, show_progress_bar=True, convert_to_numpy=True, normalize_embeddings=True)
    QUERY_EMBEDDINGS = np.asarray(QUERY_EMBEDDINGS, dtype=np.float32)
    query_embed_elapsed = time.perf_counter() - query_embed_start
    query_norms = np.linalg.norm(QUERY_EMBEDDINGS, axis=1)
    assert np.allclose(query_norms, 1.0, atol=0.001), '❌ Query embeddings chưa L2 normalized.'
    return (QUERY_EMBEDDINGS, query_embed_elapsed)
