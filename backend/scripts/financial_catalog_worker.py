"""Launch the sealed worker with support for verified new-report corpus vectors."""

from __future__ import annotations

import runpy
import sys
from pathlib import Path

CACHE_KIND = "PUBLISHED_FINANCIAL_REPORT_C1_BGE_M3_V1"


def install_catalog_corpus_loader(retrieval) -> None:
    accepted_corpus = retrieval.load_accepted_corpus

    def load_corpus(document, retrieval_config, cache):
        if not isinstance(cache, dict) or cache.get("kind") != CACHE_KIND:
            return accepted_corpus(document, retrieval_config, cache)
        import numpy as np

        corpus = retrieval.resolve_path(cache["path"], document.root)
        document_directory = document.root / "data/report_catalog/reports" / document.document_id
        texts_sha = retrieval.texts_hash([str(chunk["content"]) for chunk in document.chunks])
        if (
            corpus != document_directory / "corpus_embeddings.npy"
            or cache.get("document_id") != document.document_id
            or cache.get("pdf_sha256") != document.document_pdf_sha256
            or cache.get("c1_sha256") != document.source_hashes["chunks"]
            or cache.get("ordered_corpus_texts_sha256") != texts_sha
            or cache.get("model_revision") != retrieval.MODEL_REVISION
            or cache.get("candidate_config_sha256") != retrieval.SELECTED_CONFIG_SHA256
        ):
            raise ValueError("new-report corpus provenance mismatch")
        with corpus.open("rb") as stream:
            import hashlib

            if hashlib.file_digest(stream, "sha256").hexdigest() != cache.get("sha256"):
                raise ValueError("new-report corpus hash mismatch")
            stream.seek(0)
            matrix = np.load(stream, allow_pickle=False)
        if (
            matrix.dtype != np.float32
            or matrix.shape != (len(document.chunks), 1024)
            or not np.isfinite(matrix).all()
            or not np.allclose(np.linalg.norm(matrix, axis=1), 1, atol=0.001)
        ):
            raise ValueError("new-report corpus must be normalized FP32")
        return matrix, {**cache, "policy": CACHE_KIND, "query_embeddings_reused": False}

    retrieval.load_accepted_corpus = load_corpus


def main() -> None:
    entrypoint = Path(__file__).resolve()
    bundle = entrypoint.parents[1]
    sys.path.insert(0, str(bundle))
    from integration.portability import activate_bundle

    activate_bundle(bundle)
    from finagent_pilot import retrieval

    install_catalog_corpus_loader(retrieval)
    runpy.run_path(str(entrypoint.with_name("worker_base.py")), run_name="__main__")


if __name__ == "__main__":
    main()
