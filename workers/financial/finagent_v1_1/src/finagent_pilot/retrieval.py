"""Source-only boundary around the immutable, accepted candidate-A retriever.

No old question, answer, Gold or saved ranking is an inference input.  The only
optional historical numerical input is a corpus matrix whose accepted lineage,
ordered source text, model identity and normalized FP32 bytes are verified.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import importlib
import json
import os
from pathlib import Path
import re
import sys
import threading
import time


SELECTED_CONFIG = "runs/m1_m2_handoff_20261101_a/selected_candidate_config.json"
SELECTED_CONFIG_SHA256 = "0d488bb54a433b0465ac74a2a902515f92485117d9fbf8e78c20b485c28ae30f"
MODEL_NAME = "BAAI/bge-m3"
MODEL_REVISION = "5617a9f61b028005a4858fdac845db406aefb181"
SOURCE_ROLES = ("chunks", "registry", "tables", "document_manifest")
RETRIEVAL_VERSION = "candidate_A_header_role_fixed_v4_live_v1"


def canonical_hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode("utf8")).hexdigest()


def texts_hash(texts):
    # Exact producer corpus receipt serialization (not the general object hash).
    return hashlib.sha256(json.dumps(texts, ensure_ascii=False,
        separators=(",", ":")).encode("utf8")).hexdigest()


def file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for part in iter(lambda: stream.read(1 << 20), b""):
            digest.update(part)
    return digest.hexdigest()


def resolve_path(value, root):
    root = Path(root).resolve()
    name = str(value).replace("\\", "/")
    if os.name == "nt" and re.match(r"^/mnt/[a-zA-Z]/", name):
        name = name[5] + ":/" + name[7:]
    elif os.name != "nt" and re.match(r"^[A-Za-z]:/", name):
        name = "/mnt/" + name[0].lower() + name[2:]
    path = Path(name)
    if path.is_absolute():
        return path.resolve()
    return ((root.parent if name.startswith(root.name + "/") else root) / path).resolve()


def require(condition, message):
    if not condition:
        raise ValueError("PILOT_A: " + message)


def _source_path(path):
    path = Path(path)
    parts = {part.casefold() for part in path.parts}
    lower = str(path).casefold()
    require("fpt" not in lower and "gold" not in path.name.casefold()
        and "question" not in path.name.casefold() and path.name != ".env"
        and not parts.intersection({"evaluation", "diagnosis", "predictions"}),
        "forbidden source input")


def _read_json(path, *, jsonl=False):
    text = Path(path).read_text(encoding="utf-8-sig")
    return [json.loads(line) for line in text.splitlines() if line.strip()] if jsonl else json.loads(text)


def load_selected_config(root):
    """Decode approved configuration only; do not follow output/Gold paths."""
    root = Path(root).resolve()
    selected_path = root / SELECTED_CONFIG
    require(file_hash(selected_path) == SELECTED_CONFIG_SHA256, "selected A configuration drift")
    selected = _read_json(selected_path)
    require(selected.get("selection") == "A"
        and selected["answer"]["contract"] == "source_id_contract_v1"
        and selected["answer"]["model"] == "gemini-3.5-flash-lite", "candidate A identity drift")
    retrieval_path = resolve_path(selected["retrieval"]["config_path"], root)
    require(file_hash(retrieval_path) == selected["retrieval"]["config_sha256"], "M1 configuration drift")
    retrieval = _read_json(retrieval_path)
    require(retrieval.get("selected_arm") == "header_role_fixed_v4", "M1 arm drift")
    pins = {**selected["answer"]["source_code_pins"],
        **retrieval["implementation_sha256"]}
    for name, expected in pins.items():
        require(file_hash(resolve_path(name, root)) == expected, "accepted implementation drift: " + name)
    return selected, retrieval, pins


def source_manifest(root, value=None):
    path = resolve_path(value or "configs/pilot_source_manifest.json", root)
    _source_path(path)
    payload = _read_json(path)
    require(type(payload) is dict and type(payload.get("documents")) is dict,
        "source-only document registration required")
    if "candidate_config_sha256" in payload:
        require(payload["candidate_config_sha256"] == SELECTED_CONFIG_SHA256,
            "source registration candidate identity drift")
    return payload, path, file_hash(path)


class SourceDocument:
    """Four explicitly registered canonical source artifacts; no runtime model."""
    def __init__(self, root, document_id, *, manifest=None, selection=None):
        self.root = Path(root).resolve()
        require(isinstance(document_id, str) and re.fullmatch(r"[A-Za-z0-9_-]+", document_id)
            and "fpt" not in document_id.casefold(), "invalid document registration ID")
        payload, path, digest = source_manifest(self.root, manifest)
        require(document_id in payload["documents"], "unregistered document")
        self.document_id, self.registration_path, self.registration_sha256 = document_id, path, digest
        self.config = deepcopy(payload["documents"][document_id])
        require(type(self.config) is dict and type(self.config.get("input_pins")) is dict,
            "canonical source pins required")
        forbidden_fields = {key for key in self.config if any(word in key.casefold()
            for word in ("gold", "question", "answer", "prediction", "evaluation"))}
        require(not forbidden_fields, "registration contains non-source fields")
        self.input_pins = {}
        self.access_log = []
        expected = {resolve_path(name, self.root): value for name, value in self.config["input_pins"].items()}
        self.source_paths, self.source_hashes = {}, {}
        for role in SOURCE_ROLES:
            name = resolve_path(self.config[role + "_path"], self.root)
            _source_path(name)
            require(name in expected and re.fullmatch(r"[a-f0-9]{64}", expected[name]) is not None,
                "registered SHA256 required for " + role)
            actual = file_hash(name)
            require(actual == expected[name], "canonical " + role + " hash drift")
            self.source_paths[role], self.source_hashes[role] = name, actual
            self.input_pins[str(name)] = actual
            self.access_log.append({"path": str(name), "role": role, "sha256": actual, "access": "SOURCE_JSON_DECODE"})
        self.chunks = _read_json(self.source_paths["chunks"], jsonl=True)
        self.registry = _read_json(self.source_paths["registry"], jsonl=True)
        self.tables = _read_json(self.source_paths["tables"])
        self.manifest = _read_json(self.source_paths["document_manifest"])
        self.source_document_id = self.manifest.get("source_document_id")
        require(isinstance(self.source_document_id, str) and self.source_document_id,
            "manifest document ID missing")
        require(self.config.get("source_document_id", self.source_document_id) == self.source_document_id,
            "registered/canonical source document ID differs")
        require(len(self.chunks) >= 20 and len({c["chunk_id"] for c in self.chunks}) == len(self.chunks),
            "canonical C1 count or duplicate identity")
        # Reuse established question/annotation rejection and proof algorithms.
        helpers = source_helpers(self.root)
        helpers["context"]._reject_annotations((self.chunks, self.registry, self.tables, self.manifest))
        contextual = helpers["context"].build_contextual_corpus(self.chunks, self.registry, self.manifest)
        self.context_proofs = contextual["proofs"]  # contextual rows are never indexed
        self.index = helpers["resolver"].build_context_index(self.tables, self.registry, self.manifest)
        arguments = {"tables": self.tables, "source_registry": self.registry,
            "document_manifest": self.manifest}
        metadata = helpers["period"].build_period_metadata(self.chunks, **arguments)
        metadata = helpers["presentation"].enrich_presentation_metadata(metadata, **arguments, labels=True, headings=True)
        self.metadata = helpers["roles"].filter_header_role_features(metadata)
        self.context_cache = {}
        self.document_pdf_sha256 = (self.manifest.get("pdf") or {}).get("sha256")
        require(isinstance(self.document_pdf_sha256, str)
            and re.fullmatch(r"[a-f0-9]{64}", self.document_pdf_sha256), "PDF identity missing")
        require(self.config.get("pdf_sha256", self.document_pdf_sha256) == self.document_pdf_sha256,
            "registered/canonical PDF identity differs")
        pdf_value = self.config.get("pdf_path") or (self.manifest.get("pdf") or {}).get("path")
        require(pdf_value, "registered PDF path required")
        self.document_pdf_path = resolve_path(pdf_value, self.root)
        _source_path(self.document_pdf_path)
        require(self.document_pdf_path.suffix.casefold() == ".pdf"
            and file_hash(self.document_pdf_path) == self.document_pdf_sha256, "PDF source hash drift")
        self.input_pins[str(self.document_pdf_path)] = self.document_pdf_sha256
        self.catalog_identity = {"source_document_id": self.source_document_id,
            "canonical_c1_sha256": self.source_hashes["chunks"],
            "source_registry_sha256": self.source_hashes["registry"],
            "tables_sha256": self.source_hashes["tables"],
            "document_manifest_sha256": self.source_hashes["document_manifest"],
            "source_catalog_sha256": self.metadata["catalog_sha256"],
            "source_registration_sha256": digest, "candidate_config_sha256": SELECTED_CONFIG_SHA256}
        self.verify()

    def verify(self):
        require(file_hash(self.registration_path) == self.registration_sha256, "source registration changed")
        for name, expected in self.input_pins.items():
            require(file_hash(name) == expected, "source content changed after registration")


def source_helpers(root):
    # Existing scripts use both `scripts.x` and direct-script imports.  They have
    # no module-level source/Gold/API execution.  Candidate pins are checked first.
    for folder in (Path(root), Path(root) / "src", Path(root) / "scripts"):
        if str(folder) not in sys.path:
            sys.path.insert(0, str(folder))
    names = {"context": "retrieval_context_representation_v1", "resolver": "source_context_resolver_v1",
        "period": "source_witness_period_catalog_v2", "presentation": "source_presentation_features_v3",
        "roles": "source_header_role_filter_v4", "reranker": "source_partial_period_relation_v3",
        "projection": "run_pool_rerank_experiment", "preparer": "prepare_m2_candidate_inputs_v1",
        "contract": "source_id_contract_v1"}
    return {key: importlib.import_module(value) for key, value in names.items()}


class FrozenModelOwner:
    """One lazy pinned model shared by document engines; never cache queries."""
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.session = None
        self.lock = threading.RLock()

    def exports(self):
        from finagent_v11.hybrid import FrozenHybridSession
        if self.session is None:
            self.session = FrozenHybridSession(self.root.parent, allow_empty_token_guard_exception=True)
        return self.session._exports()

    def model(self):
        self.exports()
        return self.session.load_model(local_files_only=True)


class _VerifiedCorpusEncoder:
    """Feed proven corpus vectors through the unchanged RawRetriever.build."""
    def __init__(self, chunks, matrix):
        self.texts, self.matrix = [str(c["content"]) for c in chunks], matrix
        self.calls = 0

    def encode(self, texts, **kwargs):
        require(texts == self.texts and kwargs == {"batch_size": 8, "show_progress_bar": True,
            "convert_to_numpy": True, "normalize_embeddings": True}, "corpus reuse call differs from frozen encoder")
        require(self.calls == 0, "corpus matrix reused for a second encode")
        self.calls += 1
        return self.matrix.copy()


def _accepted_m1_pins(root, retrieval_config):
    """Read hash/config metadata, never the historical prediction payloads."""
    names = [name for name in retrieval_config["source_prediction_locks"]
        if "retrieval_header_role_20261031_a" in name]
    require(len(names) == 1, "accepted M1 pin authority missing")
    path = resolve_path(names[0], root)
    require(file_hash(path) == retrieval_config["source_prediction_locks"][names[0]], "accepted M1 metadata lock drift")
    lock = _read_json(path)
    prereg_path = path.with_name("preregistration.json")
    require(file_hash(prereg_path) == lock["preregistration_sha256"], "accepted M1 pin metadata drift")
    prereg = _read_json(prereg_path)
    return {resolve_path(name, root): expected for name, expected in prereg["input_pins"].items()}


def load_accepted_corpus(document, retrieval_config, cache):
    """Prove existing corpus matrix provenance without opening saved queries."""
    import numpy as np
    root = document.root
    require(type(cache) is dict, "corpus cache registration required")
    vector_path = resolve_path(cache["path"], root)
    require(vector_path.name == "corpus_embeddings.npy" and "fpt" not in str(vector_path).casefold(),
        "only a corpus matrix may be reused")
    runtime_path = vector_path.with_name("runtime.json")
    producer_root = vector_path.parents[3]
    producer_prereg = producer_root / "preregistration.json"
    producer_runtime = producer_root / "model_runtime.json"
    pins = _accepted_m1_pins(root, retrieval_config)
    for path in (vector_path, runtime_path, producer_prereg, producer_runtime):
        require(path in pins and file_hash(path) == pins[path], "unproven accepted corpus cache lineage")
    require(cache.get("sha256", pins[vector_path]) == pins[vector_path]
        and cache.get("runtime_sha256", pins[runtime_path]) == pins[runtime_path],
        "registered corpus cache identity drift")
    runtime = _read_json(runtime_path)
    producer = _read_json(producer_prereg)
    model = _read_json(producer_runtime)
    policy = producer["policy"]
    require(runtime["dataset"] == document.document_id and runtime["arm"] == "control"
        and runtime["c1_chunk_count"] == len(document.chunks)
        and runtime["corpus_texts_sha256"] == texts_hash([str(c["content"]) for c in document.chunks]),
        "cached corpus ordered content differs from current canonical C1")
    require(policy["dtype"] == "float32" and policy["normalize_embeddings"] is True
        and policy["max_seq_length"] == 8192 and policy["query_batch"] == 16
        and policy["index"] == "FAISS_IndexFlatIP" and policy["frozen_factory"] is True,
        "cached corpus producer precision/normalization pipeline drift")
    require(producer["frozen_package_pins"]["configs/model_revision.json"]
        == file_hash(root.parent / "finagent_final/configs/model_revision.json"), "cached model revision drift")
    require(model["actual_parameter_dtypes"] == ["torch.float32"]
        and model["actual_max_seq_length"] == 8192 and model["actual_embedding_dimension"] == 1024,
        "cached corpus model identity drift")
    cfg = producer["dataset_configs"][document.document_id]
    corpus_source = resolve_path(cfg["chunks_path"], root)
    producer_input_pins = {resolve_path(name, root): value for name, value in cfg["input_pins"].items()}
    require(producer_input_pins.get(corpus_source) == document.source_hashes["chunks"],
        "cached corpus canonical C1 provenance differs")
    matrix = np.load(vector_path, allow_pickle=False)
    require(matrix.dtype == np.float32 and matrix.shape == (len(document.chunks), 1024)
        and np.isfinite(matrix).all() and np.allclose(np.linalg.norm(matrix, axis=1), 1, atol=.001),
        "cached corpus is not normalized FP32")
    provenance = {"policy": "ACCEPTED_M1_CANONICAL_CORPUS_MATRIX_REUSE",
        "path": str(vector_path), "sha256": pins[vector_path],
        "ordered_corpus_texts_sha256": runtime["corpus_texts_sha256"],
        "producer_classification": policy["classification"],
        "producer_corpus_batch": policy["corpus_batch"], "requested_frozen_corpus_batch": 8,
        "model_name": MODEL_NAME, "model_revision": MODEL_REVISION,
        "dtype": "float32", "normalize_embeddings": True,
        "query_embeddings_reused": False, "saved_predictions_read": False,
        "proof_pins": {str(path): pins[path] for path in (vector_path, runtime_path, producer_prereg, producer_runtime)}}
    return matrix, provenance


class FrozenRawRetrieval:
    """Fresh query embedding, exact raw union/RRF, then the unchanged V4 rerank."""
    def __init__(self, document, retrieval_config, *, model_owner=None, output_directory=None):
        self.document, self.config = document, retrieval_config
        self.owner = model_owner or FrozenModelOwner(document.root)
        self.output = Path(output_directory or document.root / ".runtime_cache/pilot_a/indexes" /
            (document.document_id + "_" + document.source_hashes["chunks"][:12]))
        self.raw = None
        self.corpus_provenance = None

    def prepare_index(self):
        if self.raw is not None:
            return self
        self.document.verify()
        exports = self.owner.exports()
        cache = self.document.config.get("corpus_cache")
        if cache:
            matrix, self.corpus_provenance = load_accepted_corpus(self.document, self.config, cache)
            encoder = _VerifiedCorpusEncoder(self.document.chunks, matrix)
        else:
            encoder = self.owner.model()
            self.corpus_provenance = {"policy": "FRESH_EXACT_FROZEN_CORPUS_ENCODE",
                "corpus_batch": 8, "query_embeddings_reused": False, "dtype": "float32",
                "normalize_embeddings": True, "model_name": MODEL_NAME, "model_revision": MODEL_REVISION}
        # Each session uses a new mapping directory; it never reads an old map.
        directory = self.output / ("session_" + str(time.time_ns()))
        raw = exports["engine"].RawRetriever(encoder, allow_empty_token_guard_exception=True)
        raw.build(self.document.chunks, directory)
        if cache:
            require(encoder.calls == 1, "cached corpus not consumed by unchanged build")
        raw.model = None  # Model is attached only for fresh query execution.
        self.raw = raw
        self.document.verify()
        return self

    def retrieve(self, question, request_id):
        with self.owner.lock:
            self.prepare_index()
            self.document.verify()
            self.raw.model = self.owner.model()
            # Exact RawRetriever.predict strips only raw retrieval query input.
            # The factual question/body still preserve the caller's exact text.
            raw = self.raw.predict([{"qa_id": request_id, "question": question}])
            self.raw.model = None
            helpers = source_helpers(self.document.root)
            pool = raw["rrf_rankings"][0]["results"]
            before_pool, before_catalog = deepcopy(pool), canonical_hash(self.document.metadata)
            ranked = helpers["reranker"].rerank_partial_period(question, pool=pool, metadata=self.document.metadata)
            helpers["projection"].validate_permutation(before_pool, ranked["ranking"])
            require(pool == before_pool and canonical_hash(self.document.metadata) == before_catalog,
                "candidate rerank mutated inputs")
            require(ranked["policy"] == self.config["weights"], "candidate weights drift")
            row = helpers["projection"].project_top5({"qa_id": request_id, "question": question},
                ranked["ranking"], self.document.chunks)
            self.document.verify()
            return {"retrieval_row": row, "retrieval_trace": {
                "version": RETRIEVAL_VERSION, "dense_top20": raw["dense_top20"][0]["results"],
                "bm25_top20": raw["bm25_top20"][0]["results"], "pool": before_pool,
                "ranking": ranked["ranking"], "trace": ranked["trace"],
                "top5_ids": ranked["top5_ids"], "query_features": ranked.get("query_features"),
                "query_embedding_fresh": True, "query_embedding_seconds": self.raw.query_seconds,
                "query_embedding_sha256": hashlib.sha256(self.raw.query_embeddings.tobytes()).hexdigest(),
                "query_batch": 16, "dense_top_k": 20, "bm25_top_k": 20, "rrf_k": 60,
                "catalog_sha256": self.document.metadata["catalog_sha256"],
                "corpus_embedding_provenance": deepcopy(self.corpus_provenance),
                "raw_input_guard": deepcopy(self.raw.audit), "saved_query_results_read": False}}
