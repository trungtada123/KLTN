"""Boundary composition of exact raw encoder/search/RRF functions."""

import copy
import gc
import json
from pathlib import Path

from .tokenizer import bm25_tokenize


class RawRetriever:
    def __init__(self, model, allow_empty_token_guard_exception=False):
        self.model = model
        self.allow_empty = allow_empty_token_guard_exception
        self.audit = {}

    def build(self, chunks, output_directory):
        from rank_bm25 import BM25Okapi
        from .embedding import create_embedding_functions
        directory = Path(output_directory)
        directory.mkdir(parents=True, exist_ok=True)
        tokens = [bm25_tokenize(row["content"]) for row in chunks]
        assert len(tokens) == len(chunks)
        empty = [chunks[i]["chunk_id"] for i, value in enumerate(tokens) if not value]
        if empty and not self.allow_empty:
            raise RuntimeError("Frozen BM25 empty-token precondition failed: " + ",".join(empty))
        if not any(tokens):
            raise RuntimeError("BM25 corpus has no vocabulary; no fallback allowed")
        self.audit = {"empty_token_doc_ids": empty, "corpus_documents_retained": len(tokens),
                      "input_guard_exception_applied": bool(empty), "documents_filtered": False,
                      "artificial_tokens_added": False, "historical_exact_input_guard": not bool(empty)}
        self.bm25 = BM25Okapi(tokens)
        assert {k: getattr(self.bm25, k) for k in ("k1", "b", "epsilon")} == {"k1": 1.5, "b": 0.75, "epsilon": 0.25}
        helpers = create_embedding_functions(self.model)
        self.corpus_embeddings, self.corpus_seconds = helpers["encode_corpus"](chunks, "c1")
        self.index = helpers["build_faiss_index"](self.corpus_embeddings)
        mapping_path = directory / "raw_mapping.jsonl"
        assert not mapping_path.exists()
        helpers["save_mapping"](chunks, mapping_path)
        self.mapping = [json.loads(line) for line in mapping_path.read_text(encoding="utf-8").splitlines()]
        return self

    def predict(self, questions):
        from .embedding import encode_questions
        from .scoring import create_search_functions
        from .raw_loop import predict_raw
        assert all(set(row) == {"qa_id", "question"} for row in questions)
        ids = [row["qa_id"] for row in questions]
        assert len(set(ids)) == len(ids)
        texts = [row["question"].strip() for row in questions]
        self.query_embeddings, self.query_seconds = encode_questions(self.model, texts)
        funcs = create_search_functions(self.index, self.bm25, self.mapping, self.mapping)
        captured = {"dense_top20": [], "bm25_top20": [], "rrf_rankings": []}
        def observer(function, name):
            def observed(*args, **kwargs):
                result = function(*args, **kwargs)
                captured[name].append(copy.deepcopy(result))
                return result
            return observed
        result = predict_raw(ids, texts, self.query_embeddings, self.mapping, self.mapping,
                             observer(funcs["dense_search"], "dense_top20"), observer(funcs["bm25_search"], "bm25_top20"),
                             observer(funcs["rrf"], "rrf_rankings"), funcs["make_result"])
        for name, rankings in captured.items():
            result[name] = [{"qa_id": qa_id, "results": [{**item, "chunk_id": self.mapping[item["position"]]["chunk_id"]}
                                                        for item in ranking]} for qa_id, ranking in zip(ids, rankings)]
        return result

    def release_model(self):
        self.model = None
        gc.collect()
