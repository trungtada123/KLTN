"""Build source artifacts and the pinned index in an isolated research process."""

from __future__ import annotations

import json
import os
import runpy
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.contexts.financial.application.report_publication import (  # noqa: E402
    BUNDLE_MANIFEST,
    DEFAULT_CATALOG_LIMIT,
    SOURCE_MANIFEST,
    check_catalog_capacity,
    file_hash,
    read_json,
    write_json,
)
from scripts.financial_source_preparation import (  # noqa: E402
    PREPARED,
    PreparationError,
    checked_preparation_receipt,
    resume_preparation,
)


class EmbeddingMemoryError(RuntimeError):
    """The pinned encoder ran out of memory while constructing the index."""


def _check_disclosed_identity(metadata: dict, registry: Path) -> None:
    if metadata.get("source") != "cafef" or metadata.get("verification_method") != "cafef_disclosure":
        return

    from app.contexts.ingestion.infrastructure.cafef_pdf import _read_identity

    company = metadata.get("company_name")
    if not isinstance(company, str) or not company.strip():
        raise PreparationError("PREPARATION_REVIEW", "CAFEF_PDF_IDENTITY_UNCONFIRMED")
    hints = {
        "year": metadata["fiscal_year"], "quarter": metadata["fiscal_quarter"],
        "report_frequency": metadata["report_frequency"], "report_scope": metadata["report_scope"],
    }
    pages: dict[int, list[str]] = {}
    with registry.open(encoding="utf-8") as source:
        for line in source:
            if not line.strip():
                continue
            row = json.loads(line)
            page, text = row.get("page"), row.get("text")
            if row.get("source_type") == "text" and type(page) is int and 1 <= page <= 3:
                if isinstance(text, str) and text.strip():
                    pages.setdefault(page, []).append(text)
    evidence = _read_identity(
        [(number, "\n".join(pages[number])) for number in sorted(pages)], company, hints,
    )
    if evidence["verification"] != "verified" or any(
        evidence.get(field) != metadata[field]
        for field in ("fiscal_year", "fiscal_quarter", "report_frequency", "report_scope")
    ):
        raise PreparationError("PREPARATION_REVIEW", "CAFEF_PDF_IDENTITY_UNCONFIRMED")


def build(request: dict, progress: dict | None = None) -> dict:
    if progress is None:
        progress = {"parser_calls_this_run": 0}
    staging = Path(request["staging"])
    manifest_path = staging / SOURCE_MANIFEST
    manifest = read_json(manifest_path)
    check_catalog_capacity(manifest, request.get("catalog_limit", DEFAULT_CATALOG_LIMIT))
    sys.path.insert(0, str(staging))
    if request.get("parser_packages"):
        sys.path.append(request["parser_packages"])
    from integration.portability import activate_bundle

    root = activate_bundle(staging)
    from finagent_onboarding.bundle import NAMES, inspect_pdf, onboard_bundle
    from finagent_onboarding.prepare import prepare_sources
    from finagent_pilot.retrieval import (
        MODEL_NAME,
        MODEL_REVISION,
        SELECTED_CONFIG_SHA256,
        FrozenModelOwner,
        texts_hash,
    )
    from finagent_pilot_flash31_runtime.engine import Flash31ScopeEngine

    worker_wrapper = Path(__file__).with_name("financial_catalog_worker.py")
    cache_kind = runpy.run_path(str(worker_wrapper))["CACHE_KIND"]

    secret = None
    if request["run_parser"]:
        from dotenv import dotenv_values

        secret = os.environ.get("LANDINGAI_API_KEY")
        if not secret and request.get("credential_env"):
            secret = dotenv_values(request["credential_env"], interpolate=False).get(
                "LANDINGAI_API_KEY"
            )
    prepared_receipt = request.get("prepared_receipt")
    if prepared_receipt or request.get("resume_preparation"):
        from finagent_v11.frozen_reference_r5 import verify_frozen_package

        frozen, _ = verify_frozen_package(root.parent)
        frozen_hash = file_hash(frozen / "FINAL_PIPELINE_MANIFEST.json")
    if prepared_receipt:
        parsed = checked_preparation_receipt(
            Path(prepared_receipt), request["pdf_sha256"], frozen_hash,
        )
    elif request.get("resume_preparation"):
        parsed = resume_preparation(
            request, root.parent, progress, secret=secret,
            prepare_sources=prepare_sources, inspect_pdf=inspect_pdf,
            frozen_manifest_sha256=frozen_hash,
        )
    else:
        parsed = prepare_sources(
            Path(request["pdf"]),
            project_root=root.parent,
            output_root=Path(request["preparation_root"]),
            expected_pdf_sha256=request["pdf_sha256"],
            run_parser=request["run_parser"],
            secret=secret,
        )
        progress["parser_calls_this_run"] = parsed["parser_calls"]
    if parsed["status"] != PREPARED:
        raise PreparationError("PREPARATION_REVIEW", parsed.get("error_code") or parsed["status"])
    progress["source_preparation_receipt"] = str(
        Path(parsed["attempt"]) / "preparation_receipt.json"
    )
    source_paths = parsed["paths"]
    metadata = request["metadata"]
    _check_disclosed_identity(metadata, Path(source_paths["registry_path"]))
    imported = onboard_bundle(
        request["pdf"],
        chunks_path=source_paths["chunks_path"],
        registry_path=source_paths["registry_path"],
        tables_path=source_paths["tables_path"],
        document_manifest_path=source_paths["document_manifest_path"],
        catalog_root=root / "data/report_catalog",
        display_name=metadata["display_name"],
        expected_hashes={
            "pdf": request["pdf_sha256"],
            **{
                role: parsed["output_pins"][Path(source_paths[f"{role}_path"]).name]
                for role in ("chunks", "registry", "tables", "document_manifest")
            },
        },
    )
    document_id = imported["document_id"]
    relative_document = Path("data/report_catalog/reports") / document_id
    directory = root / relative_document
    pdf_destination = staging / "assets/pdfs" / f"{document_id}.pdf"
    pdf_destination.parent.mkdir(parents=True, exist_ok=True)
    (directory / NAMES["pdf"]).rename(pdf_destination)
    entry = dict(imported["document_entry"])
    entry["disclosure"] = metadata
    entry["input_pins"] = {}
    for role, name in NAMES.items():
        relative = (
            os.path.relpath(pdf_destination, root).replace("\\", "/")
            if role == "pdf"
            else (relative_document / name).as_posix()
        )
        entry[f"{role}_path"] = relative
        entry["input_pins"][relative] = imported["input_hashes"][role]

    if document_id in manifest["documents"]:
        raise ValueError("financial report catalog identity conflict")
    manifest["documents"][document_id] = entry
    manifest_path.unlink()
    write_json(manifest_path, manifest)

    # Use the bundle's existing single-passage adapter for ingestion so long
    # tables do not have to share an eight-passage attention allocation.
    import torch
    from corpus_microbatch1_adapter import CorpusMicrobatch1Adapter

    class PublicationModelOwner(FrozenModelOwner):
        def model(self):
            return CorpusMicrobatch1Adapter(super().model())

    owner = PublicationModelOwner(root)
    engine = Flash31ScopeEngine(
        root,
        document_id,
        source_manifest=manifest_path,
        model_owner=owner,
        output_directory=root / ".runtime_cache/etl/inference",
    )
    progress["embedding_device"] = "cuda" if torch.cuda.is_available() else "cpu"
    try:
        engine.retrieval.prepare_index()
    except torch.OutOfMemoryError as error:
        cuda_allocation = progress["embedding_device"] == "cuda" and "cuda" in str(error).lower()
        code = "EMBEDDING_CUDA_OUT_OF_MEMORY" if cuda_allocation else "EMBEDDING_OUT_OF_MEMORY"
        raise EmbeddingMemoryError(code) from None
    model = owner.model()
    if {str(parameter.dtype) for parameter in model.parameters()} != {"torch.float32"}:
        raise ValueError("BGE index requires the pinned FP32 model")
    if model.max_seq_length != 8192 or model.get_sentence_embedding_dimension() != 1024:
        raise ValueError("BGE index dimensions or token window differ from the pinned model")
    import numpy as np

    vector = directory / "corpus_embeddings.npy"
    np.save(vector, engine.retrieval.raw.corpus_embeddings, allow_pickle=False)
    entry["corpus_cache"] = {
        "kind": cache_kind,
        "path": (relative_document / vector.name).as_posix(),
        "sha256": file_hash(vector),
        "document_id": document_id,
        "pdf_sha256": request["pdf_sha256"],
        "c1_sha256": engine.document.source_hashes["chunks"],
        "ordered_corpus_texts_sha256": texts_hash(
            [str(chunk["content"]) for chunk in engine.document.chunks]
        ),
        "model_name": MODEL_NAME,
        "model_revision": MODEL_REVISION,
        "candidate_config_sha256": SELECTED_CONFIG_SHA256,
        "corpus_batch_size": 1,
    }
    manifest_path.unlink()
    write_json(manifest_path, manifest)

    # The source importer writes an absolute-path receipt. The published
    # manifest above uses portable paths and remains valid after atomic rename.
    (directory / "receipt.json").unlink()
    (directory / "source_manifest.json").unlink()
    base_worker = staging / "integration/worker_base.py"
    worker = staging / "integration/worker.py"
    if not base_worker.exists():
        worker.rename(base_worker)
    shutil.copyfile(worker_wrapper, worker)
    runtime_cache = root / ".runtime_cache"
    if runtime_cache.is_symlink() or runtime_cache.resolve().parent != root:
        raise ValueError("staging runtime cache path escaped the research bundle")
    shutil.rmtree(runtime_cache)

    bundle_manifest = staging / BUNDLE_MANIFEST
    bundle = read_json(bundle_manifest)
    new_files = [manifest_path, worker, base_worker, vector, pdf_destination]
    new_files.extend(directory / name for role, name in NAMES.items() if role != "pdf")
    records = {item["path"]: item for item in bundle["files"]}
    for path in new_files:
        relative = path.relative_to(staging).as_posix()
        records[relative] = {
            "path": relative,
            "size_bytes": path.stat().st_size,
            "sha256": file_hash(path),
        }
    bundle["files"] = sorted(records.values(), key=lambda record: record["path"])
    bundle["files_count"] = len(records)
    bundle["total_payload_bytes"] = sum(record["size_bytes"] for record in records.values())
    bundle["parent_bundle_manifest_sha256"] = file_hash(bundle_manifest)
    bundle_manifest.unlink()
    write_json(bundle_manifest, bundle)
    return {
        "status": "INDEX_READY",
        "document_id": document_id,
        "chunk_count": len(engine.document.chunks),
        "source_units": len(engine.document.registry),
        "pages": imported.get("page_count"),
        "model_revision": MODEL_REVISION,
        "corpus_batch_size": entry["corpus_cache"]["corpus_batch_size"],
        "vector_sha256": entry["corpus_cache"]["sha256"],
        "parser_basis": parsed["association_basis"],
        "parser_calls": progress["parser_calls_this_run"],
        **progress,
    }


if __name__ == "__main__":
    request = read_json(Path(sys.argv[1]))
    progress = {"parser_calls_this_run": 0}
    try:
        write_json(Path(sys.argv[2]), build(request, progress))
    except PreparationError as exc:
        write_json(Path(sys.argv[2]), {"status": exc.status, "code": exc.code, **progress})
        raise SystemExit(1) from None
    except EmbeddingMemoryError as exc:
        write_json(Path(sys.argv[2]), {"status": "BUILD_FAILED", "code": str(exc), **progress})
        raise SystemExit(1) from None
    except Exception as exc:
        write_json(
            Path(sys.argv[2]), {"status": "BUILD_FAILED", "type": type(exc).__name__, **progress}
        )
        raise SystemExit(1) from None
