"""Versioned composition of verified raw retrieval and typed-fact retrieval.

The raw functions are imported unchanged from their hash-locked v1 exports.
Typed-fact representation and the additional table contribution are v1.1 rules,
not a claim of historical equivalence to the raw retriever.
"""

from contextlib import contextmanager
import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import types

from .models import Fact, OperandSpec
from .retrieval import compatible_metadata, descriptor


FROZEN_MANIFEST_SHA256 = "d498cb78b5a2f8b4739bb29935a1c580a0264ef2995bad944ec15b81fd246b5f"
ALGORITHM_VERSION = "v11_r2_verified_raw_plus_typed_facts"
EXPORT_NAMES = ("tokenizer", "embedding", "scoring", "raw_loop", "memory_loading", "models", "engine")


def _sha(value):
    return hashlib.sha256(value).hexdigest()


def _object_hash(value):
    return _sha(json.dumps(value, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), allow_nan=False).encode("utf-8"))


def verify_frozen_exports(project_root, *, manifest_sha256=FROZEN_MANIFEST_SHA256):
    """Verify against the accepted manifest, never derive new expected hashes."""
    root = Path(project_root).resolve() / "finagent_final"
    manifest_bytes = (root / "FINAL_PIPELINE_MANIFEST.json").read_bytes()
    if _sha(manifest_bytes) != manifest_sha256:
        raise ValueError("frozen v1 manifest drift")
    manifest = json.loads(manifest_bytes)
    required = [f"src/finagent/retrieval/{name}.py" for name in EXPORT_NAMES]
    required.append("configs/model_revision.json")
    pins = {}
    for relative in required:
        expected = manifest["package_hashes"].get(relative)
        actual = _sha((root / relative).read_bytes())
        if not expected or actual != expected:
            raise ValueError(f"frozen v1 source drift: {relative}")
        pins[relative] = expected
    return root, pins


def _load_exports(root, pins):
    # A private package allows exact relative imports without importing v1's
    # pipeline, evaluation code, CLI, or package-global runtime configuration.
    namespace = "_finagent_v11_verified_raw_" + _object_hash(pins)[:16]
    if namespace not in sys.modules:
        package = types.ModuleType(namespace)
        package.__path__ = [str(root / "src/finagent/retrieval")]
        sys.modules[namespace] = package
    modules = {}
    for name in EXPORT_NAMES:
        qualified = namespace + "." + name
        if qualified not in sys.modules:
            path = root / f"src/finagent/retrieval/{name}.py"
            spec = importlib.util.spec_from_file_location(qualified, path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[qualified] = module
            try:
                spec.loader.exec_module(module)
            except BaseException:
                sys.modules.pop(qualified, None)
                raise
        modules[name] = sys.modules[qualified]
    return modules


@contextmanager
def _offline_hub(enabled):
    old = {name: os.environ.get(name) for name in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE")}
    attributes = []
    if enabled:
        os.environ.update({name: "1" for name in old})
        # Hub/Transformers can cache these flags at import time. Preserve and
        # restore existing module flags as well as the environment.
        for module_name, attribute in (("huggingface_hub.constants", "HF_HUB_OFFLINE"),
                                       ("transformers.utils.hub", "_is_offline_mode")):
            module = sys.modules.get(module_name)
            if module is not None and hasattr(module, attribute):
                attributes.append((module, attribute, getattr(module, attribute)))
                setattr(module, attribute, True)
    try:
        yield
    finally:
        for module, attribute, value in attributes:
            setattr(module, attribute, value)
        for name, value in old.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def typed_content(fact):
    """Source-derived context only: no answers, Gold, or source IDs in vectors."""
    return " | ".join((descriptor(fact), fact.period_start or "", fact.period_end or "",
                       fact.period_kind, fact.sign_convention))


class FrozenHybridSession:
    """One model owner and full-text keyed, in-memory query embedding cache.

    Constructing with ``model=None`` does not load a model. The caller must invoke
    load_model after preregistration or supply its already-loaded shared model.
    No corpus/query embedding files are read from prior experiments.
    """

    def __init__(self, project_root, *, model=None, model_identity=None,
                 allow_empty_token_guard_exception=False,
                 manifest_sha256=FROZEN_MANIFEST_SHA256):
        self.project_root = Path(project_root).resolve()
        self.root, self.source_pins = verify_frozen_exports(
            self.project_root, manifest_sha256=manifest_sha256)
        self.manifest_sha256 = manifest_sha256
        self.modules = None
        self.model = model
        self.model_identity = copy.deepcopy(model_identity) if model_identity else None
        self.allow_empty = bool(allow_empty_token_guard_exception)
        self.raw = None
        self.raw_chunks = None
        self._query_vectors = {}
        self.query_embedding_seconds = 0.0
        self.query_encode_calls = 0
        self.document_encode_calls = 0
        self.document_embedding_seconds = 0.0
        self.model_load_calls = 0
        self.raw_corpus_sha256 = None
        self._active_model_id = None
        self._active_model_identity_sha256 = None

    def _exports(self):
        verify_frozen_exports(self.project_root, manifest_sha256=self.manifest_sha256)
        if self.modules is None:
            self.modules = _load_exports(self.root, self.source_pins)
        return self.modules

    def load_model(self, *, local_files_only=True):
        if self.model is not None:
            return self.model
        modules = self._exports()
        identity = json.loads((self.root / "configs/model_revision.json").read_bytes())
        if local_files_only:
            from huggingface_hub import snapshot_download
            cache_dir = os.environ.get("SENTENCE_TRANSFORMERS_HOME") or os.environ.get("HF_HUB_CACHE")
            snapshot_download(identity["model_name"], revision=identity["model_revision"],
                              cache_dir=cache_dir, local_files_only=True)
        with _offline_hub(local_files_only):
            self.model = modules["models"].load_bge_model(self.root / "configs/model_revision.json")
        self.model_identity = identity
        self.model_load_calls += 1
        return self.model

    def _require_model(self):
        if self.model is None:
            raise ValueError("load or supply shared BGE model after preregistration")
        if self.model_identity is None:
            raise ValueError("supplied model requires explicit model_identity provenance")
        identity_hash = _object_hash(self.model_identity)
        if self._active_model_id is not None and (
                self._active_model_id != id(self.model)
                or self._active_model_identity_sha256 != identity_hash):
            raise ValueError("shared model identity changed; do not mix cached embeddings")
        self._active_model_id = id(self.model)
        self._active_model_identity_sha256 = identity_hash

    def prepare_queries(self, texts):
        """Batch-encode all unique query texts with the verified batch-16 helper."""
        self._require_model()
        texts = list(texts)
        if any(not isinstance(text, str) or not text.strip() for text in texts):
            raise ValueError("query must be a nonempty string")
        missing = list(dict.fromkeys(text for text in texts if text not in self._query_vectors))
        if missing:
            import numpy as np
            vectors, elapsed = self._exports()["embedding"].encode_questions(self.model, missing)
            if vectors.ndim != 2 or len(vectors) != len(missing) or not np.isfinite(vectors).all():
                raise ValueError("invalid query embeddings")
            for text, vector in zip(missing, vectors):
                self._query_vectors[text] = vector.copy()
            self.query_embedding_seconds += elapsed
            self.query_encode_calls += 1
        return [self._query_vectors[text].copy() for text in texts]

    def encode_queries(self, texts):
        """Return normalized float32 vectors, sharing the full-text query cache."""
        import numpy as np
        values = self.prepare_queries(texts)
        if not values:
            raise ValueError("queries empty")
        return np.asarray(values, dtype=np.float32)

    def encode_documents(self, texts):
        """Encode auxiliary source corpora with the unchanged batch-8 helper."""
        self._require_model()
        texts = list(texts)
        if not texts or any(not isinstance(text, str) or not text.strip() for text in texts):
            raise ValueError("documents require nonempty strings")
        helper = self._exports()["embedding"].create_embedding_functions(self.model)
        vectors, elapsed = helper["encode_corpus"](
            [{"content": text} for text in texts], "v11_auxiliary_source")
        self.document_embedding_seconds += elapsed
        self.document_encode_calls += 1
        return vectors

    def build_raw(self, chunks, output_directory):
        self._require_model()
        chunks = copy.deepcopy(list(chunks))
        if not chunks or any(not isinstance(c, dict) or not isinstance(c.get("chunk_id"), str)
                             or not isinstance(c.get("content"), str) for c in chunks):
            raise ValueError("raw corpus requires chunk_id and content")
        if len({c["chunk_id"] for c in chunks}) != len(chunks):
            raise ValueError("duplicate raw chunk_id")
        if any(any(key.startswith("gold_") for key in c) for c in chunks):
            raise ValueError("Gold annotations forbidden in raw corpus")
        self.raw_chunks = chunks
        self.raw_corpus_sha256 = _object_hash(chunks)
        self.raw = self._exports()["engine"].RawRetriever(
            self.model, allow_empty_token_guard_exception=self.allow_empty)
        self.raw.build(chunks, output_directory)
        self._raw_functions = self._exports()["scoring"].create_search_functions(
            self.raw.index, self.raw.bm25, self.raw.mapping, self.raw.mapping)
        return self

    def search_raw(self, text):
        if self.raw is None:
            raise ValueError("raw corpus not built")
        vector = self.prepare_queries([text])[0]
        dense = self._raw_functions["dense_search"](vector, 20)
        lexical = self._raw_functions["bm25_search"](text, 20)
        fused = self._raw_functions["rrf"](dense, lexical, rrf_k=60)
        return {"dense_top20": dense, "bm25_top20": lexical, "rrf_rankings": fused}

    def predict_raw(self, questions):
        """Exact frozen raw loop, using prepared live query vectors."""
        questions = list(questions)
        if any(not isinstance(row, dict) or set(row) != {"qa_id", "question"} for row in questions):
            raise ValueError("raw questions must contain only qa_id and question")
        ids = [row["qa_id"] for row in questions]
        if any(not isinstance(value, str) or not value for value in ids) or len(set(ids)) != len(ids):
            raise ValueError("raw qa_id must be nonempty and unique")
        if self.raw is None:
            raise ValueError("raw corpus not built")
        import numpy as np
        texts = [row["question"].strip() for row in questions]
        if not texts:
            raise ValueError("raw questions empty")
        vectors = np.asarray(self.prepare_queries(texts), dtype=np.float32)
        captured = {"dense_top20": [], "bm25_top20": [], "rrf_rankings": []}

        def observer(function, name):
            def observed(*args, **kwargs):
                value = function(*args, **kwargs)
                captured[name].append(copy.deepcopy(value))
                return value
            return observed

        functions = self._raw_functions
        result = self._exports()["raw_loop"].predict_raw(
            ids, texts, vectors, self.raw.mapping, self.raw.mapping,
            observer(functions["dense_search"], "dense_top20"),
            observer(functions["bm25_search"], "bm25_top20"),
            observer(functions["rrf"], "rrf_rankings"), functions["make_result"])
        for name, rankings in captured.items():
            result[name] = [{"qa_id": qa_id, "results": [
                {**item, "chunk_id": self.raw.mapping[item["position"]]["chunk_id"]}
                for item in ranking]} for qa_id, ranking in zip(ids, rankings)]
        return result

    def provenance(self):
        return {"algorithm_version": ALGORITHM_VERSION, "frozen_manifest_sha256": self.manifest_sha256,
                "frozen_source_pins": copy.deepcopy(self.source_pins),
                "model_identity": copy.deepcopy(self.model_identity),
                "model_identity_sha256": self._active_model_identity_sha256,
                "corpus_batch_size": 8, "query_batch_size": 16,
                "dtype": "float32", "normalize_embeddings": True, "faiss_index": "IndexFlatIP",
                "raw_dense_depth": 20, "raw_bm25_depth": 20, "raw_final_top_k": 5, "rrf_k": 60,
                "raw_corpus_sha256": self.raw_corpus_sha256,
                "query_cache_persistent": False, "query_cache_sha256": _object_hash(list(self._query_vectors)),
                "query_texts_encoded": len(self._query_vectors), "query_encode_calls": self.query_encode_calls,
                "auxiliary_document_encode_calls": self.document_encode_calls,
                "auxiliary_document_embedding_seconds": self.document_embedding_seconds,
                "model_load_calls": self.model_load_calls,
                "raw_input_guard": copy.deepcopy(self.raw.audit) if self.raw else None}


class TypedHybridRetriever:
    """New v1.1 composition, exposing the existing Copilot retriever contract.

    All eligible facts compete in dense/BM25 fusion. Frozen raw Top20+Top20
    rankings add a table-path contribution, without excluding facts whose table
    is absent from raw Top5. Metadata compatibility and binding remain separate.
    """

    def __init__(self, facts: list[Fact], session: FrozenHybridSession, *, candidate_budget=40):
        if type(candidate_budget) is not int or not 1 <= candidate_budget <= 200:
            raise ValueError("candidate_budget outside 1..200")
        session._require_model()
        if session.raw is None:
            raise ValueError("typed hybrid requires the shared raw table path")
        self.facts = sorted(facts, key=lambda fact: fact.fact_id)
        self.by_id = {fact.fact_id: fact for fact in self.facts}
        if len(self.by_id) != len(self.facts):
            raise ValueError("duplicate fact_id")
        if len({fact.source_document_id for fact in self.facts}) > 1:
            raise ValueError("one document per retriever")
        self.documents = {fact.source_document_id for fact in self.facts}
        self.session = session
        self.budget = candidate_budget
        self.facts_sha256 = _object_hash([fact.to_dict() for fact in self.facts])
        self.raw_corpus_sha256 = session.raw_corpus_sha256
        self.content = [typed_content(fact) for fact in self.facts]
        self.corpus_seconds = 0.0
        self.empty_token_ids = []
        self.functions = None
        if self.facts:
            from rank_bm25 import BM25Okapi
            exports = session._exports()
            documents = [exports["tokenizer"].bm25_tokenize(text) for text in self.content]
            self.empty_token_ids = [fact.fact_id for fact, token_doc in zip(self.facts, documents) if not token_doc]
            if not any(documents):
                raise ValueError("typed BM25 corpus has no vocabulary")
            if self.empty_token_ids and not session.allow_empty:
                raise ValueError("typed BM25 empty-token precondition failed")
            self.bm25 = BM25Okapi(documents)
            helpers = exports["embedding"].create_embedding_functions(session.model)
            chunks = [{"chunk_id": fact.fact_id, "content": text}
                      for fact, text in zip(self.facts, self.content)]
            self.vectors, self.corpus_seconds = helpers["encode_corpus"](chunks, "typed_facts_v11_r2")
            self.index = helpers["build_faiss_index"](self.vectors)
            self.functions = exports["scoring"].create_search_functions(self.index, self.bm25, chunks, chunks)

    @staticmethod
    def query_text(operand: OperandSpec):
        return " | ".join(value for value in (operand.metric, operand.table_hint,
                         operand.period_start, operand.period_end, operand.unit,
                         operand.scope if operand.scope != "unknown" else "") if value)

    def prepare_operands(self, operands):
        return self.session.prepare_queries(self.query_text(operand) for operand in operands)

    def retrieve(self, operand: OperandSpec):
        if not isinstance(operand, OperandSpec):
            raise ValueError("typed retrieval requires validated OperandSpec")
        if self.session.raw_corpus_sha256 != self.raw_corpus_sha256:
            raise ValueError("shared raw corpus changed; typed and raw inputs cannot be mixed")
        self.session._require_model()
        query = self.query_text(operand)
        allowed = {i for i, fact in enumerate(self.facts) if compatible_metadata(fact, operand)}
        trace = {"algorithm_version": ALGORITHM_VERSION,
                 "classification": "V1_1_NEW_COMPOSITION_NOT_HISTORICAL_RAW_RETRIEVER",
                 "rrf_k": 60, "budget": self.budget, "corpus": len(self.facts),
                 "eligible_facts": len(allowed), "dense_enabled": bool(self.facts),
                 "raw_top5_dependency": False, "query_text": query,
                 "facts_sha256": self.facts_sha256,
                 "raw_corpus_sha256": self.session.raw_corpus_sha256,
                 "typed_empty_token_ids": self.empty_token_ids}
        if not allowed:
            return {"candidates": [], "trace": trace}
        vector = self.session.prepare_queries([query])[0]
        dense = self.functions["dense_search"](vector, len(self.facts))
        lexical = self.functions["bm25_search"](query, len(self.facts))

        def eligible_ranking(ranking):
            return [{**item, "rank": rank} for rank, item in enumerate(
                (item for item in ranking if item["position"] in allowed), 1)]

        fused = self.functions["rrf"](eligible_ranking(dense), eligible_ranking(lexical), rrf_k=60)
        raw = self.session.search_raw(query)
        table_ranks = {}
        table_chunks = {}
        for item in raw["rrf_rankings"]:
            chunk = self.session.raw.mapping[item["position"]]
            table_id = chunk.get("table_id")
            if chunk.get("source_type") == "table" and table_id:
                table_ranks.setdefault(table_id, len(table_ranks) + 1)
                table_chunks.setdefault(table_id, []).append(chunk["chunk_id"])
        candidates = []
        for item in fused:
            fact = self.facts[item["position"]]
            table_rank = table_ranks.get(fact.table_id)
            table_score = 1 / (60 + table_rank) if table_rank else 0.0
            candidates.append({"fact_id": fact.fact_id, "score": item["rrf_score"] + table_score,
                               "fact_rrf_score": item["rrf_score"], "table_rrf_score": table_score,
                               "bm25_score": item["bm25_score"], "dense_score": item["dense_score"],
                               "lexical_rank": item["bm25_rank"], "dense_rank": item["dense_rank"],
                               "table_rank": table_rank,
                               "raw_chunk_ids": table_chunks.get(fact.table_id, [])})
        candidates.sort(key=lambda row: (-row["score"], row["fact_id"]))
        trace.update(eligible_tables=len({self.facts[i].table_id for i in allowed}),
                     raw_table_candidates=len(table_ranks), typed_dense_depth=len(self.facts),
                     typed_bm25_depth=len(self.facts), raw_dense_depth=20, raw_bm25_depth=20,
                     typed_content_sha256=_object_hash(self.content),
                     raw_rankings=raw)
        return {"candidates": candidates[:self.budget], "trace": trace}
