"""Thin live candidate-A source-ID answer drafts; no financial decisions.

The scientific request builder, catalog restrictions and response validator are
the accepted immutable M2/A functions.  This module only supplies a new question
and newly retrieved candidate-A Top5, and records their source-only provenance.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import threading
import uuid

from .retrieval import (FrozenModelOwner, FrozenRawRetrieval, SELECTED_CONFIG_SHA256,
    SourceDocument, canonical_hash, file_hash, load_selected_config, require, resolve_path,
    source_helpers)


MODEL = "gemini-3.5-flash-lite"
CONTRACT_VERSION = "source_id_contract_v1"
PILOT_VERSION = "candidate_A_thin_pilot_v1"


class ProviderUnavailable(RuntimeError):
    """Operational failure; never mislabel it a model abstention."""


def _write_new(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


class CandidateAEngine:
    """One registered source document and one fixed A configuration.

    Construction builds source metadata only.  Corpus/index/model initialization
    is lazy; a shared ``FrozenModelOwner`` keeps one pinned BGE model for all
    document engines.  Injected retrieval/provider objects are explicit test
    seams, and returned provenance identifies them.
    """
    top_k = 5
    candidate_budget = 40

    def __init__(self, root, document_id, *, source_manifest=None, retrieval=None,
                 provider=None, model_owner=None, output_directory=None, encoding=None,
                 test_double=False):
        self.root = Path(root).resolve()
        self.selected_config, self.retrieval_config, self.implementation_pins = load_selected_config(self.root)
        require(retrieval is None or test_double, "injected retrieval requires test_double=True")
        self.document_id = document_id
        self.document = SourceDocument(self.root, document_id, manifest=source_manifest,
            selection=self.selected_config)
        self.source_document_id = self.document.source_document_id
        self.document_pdf_path = self.document.document_pdf_path
        self.document_pdf_sha256 = self.document.document_pdf_sha256
        self.catalog_identity = deepcopy(self.document.catalog_identity)
        self.title = self.document.config.get("display_name", self.document_id)
        self.helpers = source_helpers(self.root)
        self.provider = provider
        self._encoding = encoding
        self.test_double = bool(test_double)
        self.retrieval = retrieval or FrozenRawRetrieval(self.document, self.retrieval_config,
            model_owner=model_owner or FrozenModelOwner(self.root))
        self.output = resolve_path(output_directory or ".runtime_cache/pilot_a/requests", self.root)
        require(self.output.is_relative_to(self.root) and self.output != self.root,
            "pilot request output must stay within workspace")
        self._lock = threading.RLock()
        self._canonical_sources = self._make_canonical_sources()
        self.verify()

    def _make_canonical_sources(self):
        import citation_contract_v1 as citation
        manifest_pdf = self.document.manifest.get("pdf") or {}
        output = {}
        for row in self.document.registry:
            if row["text"].strip():
                record = citation._source_record(row, origin_chunk_ids=[], manifest_pdf=manifest_pdf)
                output[record["source_id"]] = record
        proofs = {p["chunk_id"]: p for p in self.document.context_proofs}
        for chunk in self.document.chunks:
            identity = chunk["chunk_id"]
            require(identity not in output, "canonical chunk/source ID collision")
            blocks = proofs[identity]["canonical_block_ids"]
            # Preserve the accepted result projection's field convention even
            # for narrative chunks (it carries block_id in the table_id slot).
            table_id = chunk.get("table_id") or chunk.get("block_id")
            output[identity] = {"source_id": identity, "source_document_id": self.source_document_id,
                "source_type": chunk["source_type"], "text": chunk["content"],
                "page": chunk["page"], "pdf_page": chunk["page"], "table_id": table_id,
                "row": None, "col": None, "cell_id": None,
                "block_id": table_id or (blocks[0] if len(blocks) == 1 else None),
                "locator_precision": "CHUNK_PAGE"}
        return output

    def verify(self):
        self.document.verify()
        for name, expected in self.implementation_pins.items():
            require(file_hash(resolve_path(name, self.root)) == expected,
                "accepted implementation changed after construction")

    def registered_documents(self):
        return [{"document_id": self.document_id, "source_document_id": self.source_document_id,
            "display_name": self.document.config.get("display_name", self.document_id),
            "pdf_sha256": self.document_pdf_sha256, "chunk_count": len(self.document.chunks),
            "source_unit_count": len(self.document.registry), "catalog_identity": deepcopy(self.catalog_identity),
            "candidate_id": self.selected_config["candidate_id"], "top_k": 5}]

    def validate_citation(self, citation):
        """Exact full canonical text/locator membership, never entailment."""
        if not isinstance(citation, dict):
            return False
        expected = self._canonical_sources.get(citation.get("source_id"))
        if expected is None or citation.get("quote") != expected["text"]:
            return False
        keys = ("source_id", "source_document_id", "source_type", "page", "pdf_page",
            "table_id", "row", "col", "cell_id", "block_id", "locator_precision")
        return all(type(citation.get(key)) is type(expected.get(key))
            and citation.get(key) == expected.get(key) for key in keys)

    def validate_search_result(self, hit):
        if not isinstance(hit, dict):
            return False
        expected = self._canonical_sources.get(hit.get("chunk_id"))
        return bool(expected and expected["locator_precision"] == "CHUNK_PAGE"
            and hit.get("source_document_id") == self.source_document_id
            and hit.get("document_id") == self.document_id
            and hit.get("content") == expected["text"]
            and type(hit.get("page")) is int and hit["page"] == expected["page"]
            and hit.get("source_type") == expected["source_type"]
            and hit.get("table_id") == expected["table_id"])

    @staticmethod
    def _question(question):
        require(type(question) is str and 0 < len(question) <= 12000 and bool(question.strip()),
            "question must contain 1..12000 characters")
        return question

    def search(self, query, max_results=5):
        require(type(max_results) is int and 1 <= max_results <= 5,
            "search exposes only the selected Top5")
        query = self._question(query)
        request_id = "search_" + uuid.uuid4().hex
        with self._lock:
            self.verify()
            result = self.retrieval.retrieve(query, request_id)
            row = result["retrieval_row"]
            require(row["question"] == query and row["qa_id"] == request_id,
                "retrieval question identity drift")
            self.verify()
            hits = [{**deepcopy(hit), "document_id": self.document_id,
                "source_document_id": self.source_document_id} for hit in row["results"]]
            return {"document_id": self.document_id, "source_document_id": self.source_document_id,
                "question": query, "results": hits[:max_results],
                "top5": hits, "retrieval_trace": deepcopy(result["retrieval_trace"]),
                "catalog_identity": deepcopy(self.catalog_identity), "model": MODEL,
                "contract_version": CONTRACT_VERSION, "answer_generated": False,
                "human_review_required": True, "automatic_release_authorized": False}

    def _token_encoding(self):
        if self._encoding is None:
            import tiktoken
            self._encoding = tiktoken.get_encoding("cl100k_base")
        return self._encoding

    def answer(self, question, request_id=None, actor=None):
        question = self._question(question)
        request_id = request_id or "pilot_a_" + uuid.uuid4().hex
        require(type(request_id) is str and re.fullmatch(r"[A-Za-z0-9_-]{1,120}", request_id),
            "invalid request ID")
        require(actor is None or type(actor) is dict and set(actor).issubset({"principal_id", "tenant_id"})
            and all(type(value) is str and 0 < len(value) <= 128 for value in actor.values()),
            "invalid actor audit metadata")
        require(self.provider is not None, "Gemini provider is not configured")
        directory = self.output / request_id
        with self._lock:
            # Request records are append-only. Transport has its own durable
            # crash/resume semantics; new user questions never read old answers.
            require(not directory.exists(), "request ID already used")
            self.verify()
            retrieved = self.retrieval.retrieve(question, request_id)
            row = retrieved["retrieval_row"]
            q = {"qa_id": request_id, "question": question}
            case = self.helpers["preparer"].build_case(q, row,
                context_proofs=self.document.context_proofs,
                registry=self.document.registry, manifest=self.document.manifest,
                index=self.document.index, cache=self.document.context_cache,
                encoding=self._token_encoding())
            prepared = case["prepared"]
            body = case["request_bodies"]["source_id"]
            body_hash = case["request_sha256"]["source_id"]
            require(body_hash == canonical_hash(body), "prepared request hash drift")
            self.verify()
            provenance = {"pilot_version": PILOT_VERSION, "request_id": request_id,
                "actor": deepcopy(actor),
                "document_id": self.document_id, "source_document_id": self.source_document_id,
                "question": question, "candidate_id": self.selected_config["candidate_id"],
                "candidate_config_sha256": SELECTED_CONFIG_SHA256,
                "retrieval_candidate_id": self.retrieval_config["candidate_id"],
                "model": MODEL, "contract_version": CONTRACT_VERSION,
                "temperature": 0, "maxOutputTokens": 2048,
                "request_body_sha256": body_hash,
                "input_token_estimate": case["input_token_estimates"]["source_id"],
                "catalog_identity": deepcopy(self.catalog_identity),
                "source_pins": deepcopy(self.document.input_pins),
                "implementation_pins": deepcopy(self.implementation_pins),
                "context_sha256": prepared["context_sha256"],
                "source_catalog_sha256": prepared["source_catalog_sha256"],
                "retrieval_trace": deepcopy(retrieved["retrieval_trace"]),
                "test_double": self.test_double, "Gold_content_reads": 0,
                "saved_predictions_read": False, "semantic_answer_verified": False,
                "human_review_required": True, "automatic_release_authorized": False,
                "created_at": datetime.now(timezone.utc).isoformat()}
            _write_new(directory / "prepared_request.json", {**provenance,
                "request_body": body, "prepared": prepared, "top5": case["hits"]})
            try:
                terminal = self.provider.generate(body, request_id, provenance["input_token_estimate"])
            except Exception as exc:
                # Provider exceptions may carry credentials. Persist class only;
                # the existing transport owns its redacted HTTP journal.
                _write_new(directory / "operational_failure.json", {"request_id": request_id,
                    "request_body_sha256": body_hash, "status": "OPERATIONAL_FAILURE",
                    "error_type": type(exc).__name__, "answer_generated": False})
                raise ProviderUnavailable("provider request failed: " + type(exc).__name__) from None
            require(type(terminal) is dict, "provider transport returned invalid terminal")
            if not terminal.get("api_ok") or terminal.get("status") != "RESPONSE_COMPLETE":
                _write_new(directory / "operational_failure.json", {"request_id": request_id,
                    "request_body_sha256": body_hash, "status": "OPERATIONAL_FAILURE",
                    "terminal_status": terminal.get("terminal_status"), "answer_generated": False})
                raise ProviderUnavailable("provider response incomplete or unavailable")
            if "request_sha256" in terminal:
                require(terminal["request_sha256"] == body_hash, "provider request identity drift")
            parsed = self.helpers["contract"].parse_id_answer(terminal.get("raw_text", terminal.get("text", "")), prepared)
            result = {**provenance, **parsed, "top5": deepcopy(case["hits"]),
                "context": deepcopy(prepared["evidence_payload"]),
                "source_catalog": deepcopy(prepared["source_catalog"]),
                "source_context_states": deepcopy(prepared.get("source_context_states", {})),
                "citations": deepcopy(parsed["citation_validation"]["resolved_citations"]),
                "requested_model": MODEL, "actual_model_version": terminal.get("actual_model_version"),
                "provider_metadata": {key: deepcopy(terminal.get(key)) for key in
                    ("finish_reason", "http_status", "attempts_total", "usage_metadata", "terminal_status")},
                "request_artifact": str(directory / "prepared_request.json"),
                "result_artifact": str(directory / "answer_draft.json")}
            require(all(self.validate_citation(citation) for citation in result["citations"]),
                "resolved citation differs from canonical source")
            self.verify()
            _write_new(directory / "answer_draft.json", result)
            return result
