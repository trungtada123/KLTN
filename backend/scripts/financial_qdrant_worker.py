"""Opt-in instrumentation outside the sealed R2 bundle. FAISS always feeds RRF."""

from __future__ import annotations

import atexit
import hashlib
import json
import logging
import os
import runpy
import sys
from contextvars import ContextVar
from copy import deepcopy
from pathlib import Path
from time import perf_counter
from uuid import uuid4

SOURCE_MANIFEST = "workspace/finagent_v1_1/configs/pilot_source_manifest.json"
SCORER = "workspace/finagent_final/src/finagent/retrieval/scoring.py"
PINNED_HOOK_FILES = (
    SOURCE_MANIFEST,
    SCORER,
    "workspace/finagent_final/src/finagent/retrieval/engine.py",
    "workspace/finagent_v1_1/src/finagent_pilot/retrieval.py",
)
ENV = "BCTC_R2_QDRANT_"
LOGGER = logging.getLogger(__name__)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _trace_write(path: Path, trace: dict) -> bool:
    try:
        encoded = (json.dumps(trace, allow_nan=False, separators=(",", ":")) + "\n").encode()
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(encoded)
        return True
    except (OSError, ValueError):
        LOGGER.warning("Could not persist financial R2 shadow receipt")
        return False


class _OriginalIndex:
    """Record a baseline or an ineligible shadow call without changing FAISS."""

    def __init__(self, index, sink, trace: dict):
        self.index, self.sink, self.trace = index, sink, trace

    def search(self, query_vector, top_k):
        started = perf_counter()
        result = self.index.search(query_vector, top_k)
        self.sink({**self.trace, "faiss_search_seconds": perf_counter() - started})
        return result


def _counterfactual_top5(retrieval, scoring, instance, question, original, dense):
    """Use the sealed scorer and reranker, without returning counterfactual hits."""
    funcs = scoring(
        instance.raw.index, instance.raw.bm25, instance.raw.mapping, instance.raw.mapping
    )
    bm25 = original["bm25_top20"]
    fusion = funcs["rrf"](dense_ranking=dense, bm25_ranking=bm25, rrf_k=original["rrf_k"])
    pool = [
        {**row, "chunk_id": instance.raw.mapping[row["position"]]["chunk_id"]} for row in fusion
    ]
    helpers = retrieval.source_helpers(instance.document.root)
    ranked = helpers["reranker"].rerank_partial_period(
        question, pool=pool, metadata=deepcopy(instance.document.metadata)
    )
    helpers["projection"].validate_permutation(pool, ranked["ranking"])
    if ranked["policy"] != instance.config["weights"]:
        raise ValueError("Counterfactual rerank policy drift")
    return ranked["top5_ids"]


def install_from_environment(bundle: Path) -> None:
    mode = os.environ.get(ENV + "MODE", "").strip()
    if not mode:
        return
    if mode not in {"trace", "shadow"}:
        LOGGER.warning("Unknown R2 dense comparison mode. Using normal FAISS retrieval")
        return

    bundle = bundle.resolve(strict=True)
    destination = Path(os.getenv(ENV + "TRACE", ""))
    if (
        not destination.is_absolute()
        or not destination.parent.is_dir()
        or destination.resolve().is_relative_to(bundle)
    ):
        LOGGER.warning("Missing safe R2 trace path. Using normal FAISS retrieval")
        return
    bundle_manifest = (bundle / "BUNDLE_MANIFEST.json").read_bytes()
    bundle_manifest_sha = hashlib.sha256(bundle_manifest).hexdigest()
    paths = {item["path"]: item["sha256"] for item in json.loads(bundle_manifest)["files"]}
    if any(paths.get(name) != _sha(bundle / name) for name in PINNED_HOOK_FILES):
        raise ValueError("The R2 dense-search boundary differs from its manifest")
    release = paths[SOURCE_MANIFEST]
    config, client, inventory = None, None, None
    inventory_sha = None
    collection = None
    blocked = None
    if mode == "shadow":
        from financial_dense_shadow import DIMENSION, SCHEMA_VERSION, DenseShadowIndex, ShadowConfig

        try:
            inventory_bytes = Path(os.environ[ENV + "INVENTORY"]).read_bytes()
            inventory_sha = hashlib.sha256(inventory_bytes).hexdigest()
            if inventory_sha != os.environ[ENV + "INVENTORY_SHA256"]:
                raise ValueError("Qdrant inventory changed")
            inventory = json.loads(inventory_bytes)
            collection = inventory["collection"]
            documents = inventory["documents"]
            if (
                inventory["schema_version"] != SCHEMA_VERSION
                or inventory["release_sha256"] != release
                or inventory["bundle_manifest_sha256"] != bundle_manifest_sha
                or inventory["scorer_sha256"] != paths[SCORER]
                or inventory["dimension"] != DIMENSION
                or inventory["metric"] != "Dot"
                or set(documents)
                != set(json.loads((bundle / SOURCE_MANIFEST).read_bytes())["documents"])
                or inventory["point_count"] != sum(row["point_count"] for row in documents.values())
            ):
                raise ValueError("Qdrant inventory does not belong to the active bundle")
            config = ShadowConfig(
                os.environ[ENV + "ENDPOINT"],
                collection,
                release,
                float(os.environ[ENV + "EPSILON"]),
                timeout=float(os.getenv(ENV + "TIMEOUT", "1")),
                api_key=os.getenv(ENV + "READ_API_KEY"),
            )
            client = config.client()
            atexit.register(client.close)
        except (KeyError, OSError, TypeError, ValueError, AttributeError):
            blocked = "qdrant_configuration_or_inventory_mismatch"

    sys.path.insert(0, str(bundle))
    from integration.portability import activate_bundle

    activate_bundle(bundle)
    from finagent_pilot import retrieval

    if Path(retrieval.__file__).resolve() != bundle / PINNED_HOOK_FILES[-1]:
        raise ValueError("Unexpected R2 retrieval module")
    target = retrieval.FrozenRawRetrieval
    if getattr(target, "_astrofi_dense_shadow", False):
        return
    scoring = runpy.run_path(str(bundle / SCORER))["create_search_functions"]
    prepare = target.prepare_index
    retrieve = target.retrieve
    receipts: ContextVar[list[dict] | None] = ContextVar("r2_dense_receipts", default=None)

    def sink(trace):
        if (items := receipts.get()) is not None:
            items.append(trace)

    def traced_prepare(self):
        instance = prepare(self)
        raw = self.raw
        if getattr(raw, "_astrofi_dense_shadow", False):
            return instance
        document = self.document
        ids = [row["chunk_id"] for row in document.chunks]
        scope = {
            "document_id": document.document_id,
            "pdf_sha256": document.document_pdf_sha256,
            "chunks_sha256": document.source_hashes["chunks"],
        }
        row = inventory["documents"].get(document.document_id) if config else None
        aligned = (
            row
            and document.registration_sha256 == release
            and all(
                row.get(key) == expected
                for key, expected in (
                    ("pdf_sha256", scope["pdf_sha256"]),
                    ("chunks_sha256", scope["chunks_sha256"]),
                    ("corpus_sha256", (self.corpus_provenance or {}).get("sha256")),
                    ("point_count", len(ids)),
                )
            )
            and ids == [item["chunk_id"] for item in raw.mapping]
        )
        if aligned:
            raw.index = DenseShadowIndex(
                raw.index, config, **scope, chunk_ids=ids, sink=sink, client=client
            )
        else:
            raw.index = _OriginalIndex(
                raw.index,
                sink,
                {
                    **scope,
                    "schema_version": 1,
                    "release_sha256": release,
                    "collection": collection,
                    "requested_backend": "qdrant_shadow" if mode == "shadow" else "faiss",
                    "rrf_backend": "faiss",
                    "qdrant_called": False,
                    "qdrant_search_called": False,
                    "rank_comparison_eligible": False,
                    "candidate_eligible": False,
                    "fallback_reason": (blocked or "local_document_pin_mismatch")
                    if mode == "shadow"
                    else None,
                },
            )
        raw._astrofi_dense_shadow = True
        return instance

    def traced_retrieve(self, question, request_id):
        rows = []
        token = receipts.set(rows)
        started = perf_counter()
        try:
            result = retrieve(self, question, request_id)
            retrieved_seconds = perf_counter() - started
            original = result["retrieval_trace"]
            for trace in rows:
                trace_id = uuid4().hex
                alternative, counterfactual_error = None, None
                replay_started = perf_counter()
                comparable = trace.get("rank_comparison_eligible")
                if comparable:
                    try:
                        alternative = _counterfactual_top5(
                            retrieval,
                            scoring,
                            self,
                            question,
                            original,
                            trace["qdrant_top21"][:20],
                        )
                    except (
                        AssertionError,
                        AttributeError,
                        KeyError,
                        RuntimeError,
                        TypeError,
                        ValueError,
                    ):
                        counterfactual_error = "counterfactual_rerank_failed"
                reranked_parity = alternative == original["top5_ids"] if alternative else None
                wrote_trace = _trace_write(
                    destination,
                    {
                        **trace,
                        "trace_id": trace_id,
                        "request_id": request_id,
                        "stage": "R2_before_flow_statement_overlay",
                        "scorer_sha256": paths[SCORER],
                        "bundle_manifest_sha256": bundle_manifest_sha,
                        "inventory_sha256": inventory_sha,
                        "embedding_seconds": original["query_embedding_seconds"],
                        "query_embedding_sha256": original["query_embedding_sha256"],
                        "corpus_sha256": original["corpus_embedding_provenance"].get("sha256"),
                        "worker_retrieval_seconds": retrieved_seconds,
                        "faiss_pre_rrf_top20": original["dense_top20"],
                        "faiss_reranked_top5": original["top5_ids"],
                        "qdrant_reranked_top5": alternative,
                        "reranked_top5_parity": reranked_parity,
                        "eligible_through_rerank": bool(
                            trace.get("candidate_eligible") and reranked_parity
                        ),
                        "counterfactual_error": counterfactual_error,
                        "counterfactual_seconds": perf_counter() - replay_started
                        if comparable
                        else None,
                    },
                )
                if wrote_trace:
                    original["astrofi_r2_trace_id"] = trace_id
            return result
        finally:
            receipts.reset(token)

    target.prepare_index = traced_prepare
    target.retrieve = traced_retrieve
    target._astrofi_dense_shadow = True


def main() -> None:
    from argparse import ArgumentParser

    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--revision-worker", type=Path)
    parser.add_argument("worker", type=Path)
    args, forwarded = parser.parse_known_args()
    worker = args.worker.resolve(strict=True)
    bundle = worker.parents[1]
    if worker != bundle / "integration/worker.py":
        raise ValueError("Expected the pinned R2 integration worker")
    install_from_environment(bundle)
    original = args.revision_worker.resolve(strict=True) if args.revision_worker else worker
    extra = [str(worker)] if args.revision_worker else []
    sys.argv = [str(original), *extra, *forwarded]
    runpy.run_path(str(original), run_name="__main__")


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    main()
