"""Seed and verify a Qdrant shadow collection from the pinned financial R2 corpus."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile

import httpx
import numpy as np
from app.contexts.ingestion.infrastructure.financial_pdf_store import collect_pdf_manifest
from scripts.financial_dense_shadow import DIMENSION, SCHEMA_VERSION, point_id

SCOPE_FIELDS = ("release_sha256", "document_id", "pdf_sha256", "chunks_sha256")
BATCH_SIZE = 64
BUNDLE_MANIFEST = "BUNDLE_MANIFEST.json"


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_json(path: Path) -> dict:
    return json.loads(path.read_bytes())


def verify_bundle(bundle: Path, manifest_sha: str) -> dict[str, str]:
    manifest = bundle / BUNDLE_MANIFEST
    if manifest.is_symlink() or sha256(manifest) != manifest_sha:
        raise ValueError("Bundle manifest differs from the supplied R2 pin")
    files = {}
    for item in read_json(manifest)["files"]:
        name = item["path"]
        relative = PurePosixPath(name)
        path = bundle / relative
        if (
            not relative.parts
            or relative.is_absolute()
            or ".." in relative.parts
            or any(char in name for char in "\\:\x00")
            or name in files
            or path.is_symlink()
            or not path.resolve(strict=True).is_relative_to(bundle)
            or not path.is_file()
            or path.stat().st_size != item["size_bytes"]
            or sha256(path) != item["sha256"]
        ):
            raise ValueError(f"Unverified R2 bundle file: {name}")
        files[name] = item["sha256"]
    return files


@dataclass(frozen=True)
class DocumentVectors:
    document_id: str
    pdf_sha256: str
    chunks_sha256: str
    corpus_sha256: str
    chunk_ids: tuple[str, ...]
    vectors: np.ndarray

    def scope(self, release_sha: str) -> dict:
        return {
            "release_sha256": release_sha,
            "document_id": self.document_id,
            "pdf_sha256": self.pdf_sha256,
            "chunks_sha256": self.chunks_sha256,
        }

    def receipt(self) -> dict:
        return {
            "pdf_sha256": self.pdf_sha256,
            "chunks_sha256": self.chunks_sha256,
            "corpus_sha256": self.corpus_sha256,
            "point_count": len(self.chunk_ids),
            "identical_vector_rows": len(self.chunk_ids) - len(np.unique(self.vectors, axis=0)),
        }


def load_release(descriptor: Path, bundle_manifest_sha: str) -> tuple[dict, list[DocumentVectors]]:
    release = read_json(descriptor)
    bundle = (descriptor.parent / release["bundle"]).resolve(strict=True)
    exact_index = descriptor.parent / release["exact_index"]
    pdfs = collect_pdf_manifest(bundle, exact_index)
    for field in ("source_manifest_sha256", "exact_index_sha256"):
        if release[field] != pdfs[field]:
            raise ValueError(f"Release descriptor differs from {field}")
    files = verify_bundle(bundle, bundle_manifest_sha)

    # Reuse the worker's portable path resolution, frozen config and corpus validators.
    sys.path.insert(0, str(bundle))
    from integration.portability import activate_bundle

    workspace = activate_bundle(bundle)
    from finagent_pilot import retrieval
    from scripts.financial_catalog_worker import install_catalog_corpus_loader

    install_catalog_corpus_loader(retrieval)
    _, retrieval_config, _ = retrieval.load_selected_config(workspace)
    documents = []
    for row in pdfs["documents"]:
        local = retrieval.SourceDocument(workspace, row["document_id"])
        if (
            local.registration_sha256 != release["source_manifest_sha256"]
            or local.document_pdf_sha256 != row["sha256"]
            or local.document_pdf_path != (bundle / row["pdf"]).resolve(strict=True)
        ):
            raise ValueError(f"R2 and exact index PDF identities differ for {row['document_id']}")
        cache = local.config.get("corpus_cache")
        if not isinstance(cache, dict):
            raise ValueError(f"No pinned BGE-M3 FP32 corpus for {local.document_id}")
        matrix, provenance = retrieval.load_accepted_corpus(local, retrieval_config, cache)
        corpus_path = (
            retrieval.resolve_path(cache["path"], workspace).relative_to(bundle).as_posix()
        )
        if (
            files.get(corpus_path) != provenance["sha256"]
            or matrix.dtype != np.float32
            or matrix.shape != (len(local.chunks), DIMENSION)
        ):
            raise ValueError(
                f"Corpus is outside the verified release payload for {local.document_id}"
            )
        documents.append(
            DocumentVectors(
                local.document_id,
                local.document_pdf_sha256,
                local.source_hashes["chunks"],
                provenance["sha256"],
                tuple(chunk["chunk_id"] for chunk in local.chunks),
                matrix,
            )
        )
    receipts = {
        "bundle_manifest_sha256": bundle_manifest_sha,
        "release_sha256": release["source_manifest_sha256"],
        "exact_index_sha256": release["exact_index_sha256"],
        "scorer_sha256": files["workspace/finagent_final/src/finagent/retrieval/scoring.py"],
        "candidate_config_sha256": retrieval.SELECTED_CONFIG_SHA256,
        "model_name": retrieval.MODEL_NAME,
        "model_revision": retrieval.MODEL_REVISION,
    }
    return receipts, documents


def api_result(response: httpx.Response):
    response.raise_for_status()
    body = response.json()
    if body["status"] != "ok":
        raise ValueError("Qdrant did not acknowledge the collection operation")
    return body["result"]


def exact_count(client: httpx.Client, path: str, scope: dict | None = None) -> int:
    query = {"exact": True}
    if scope is not None:
        query["filter"] = {
            "must": [{"key": key, "match": {"value": value}} for key, value in scope.items()]
        }
    count = api_result(client.post(f"{path}/points/count", json=query))["count"]
    if type(count) is not int or count < 0:
        raise ValueError("Qdrant returned an invalid point count")
    return count


def collection_config(client: httpx.Client, path: str, *, verify_only: bool) -> dict:
    response = client.get(path)
    if response.status_code == 404 and not verify_only:
        api_result(
            client.put(
                path,
                json={
                    "vectors": {"size": DIMENSION, "distance": "Dot", "datatype": "float32"},
                },
            )
        )
        response = client.get(path)
    config = api_result(response)
    vectors = config["config"]["params"]["vectors"]
    if (
        vectors.get("size") != DIMENSION
        or vectors.get("distance") != "Dot"
        or vectors.get("datatype", "float32") != "float32"
        or config["config"].get("quantization_config") is not None
        or vectors.get("quantization_config") is not None
    ):
        raise ValueError("Collection must use unquantized 1024-dimensional FP32 Dot vectors")
    return config


def seed_and_verify(
    client: httpx.Client,
    collection: str,
    release_sha: str,
    documents: list[DocumentVectors],
    *,
    verify_only: bool = False,
) -> dict:
    path = f"collections/{collection}"
    expected_count = sum(len(doc.chunk_ids) for doc in documents)
    config = collection_config(client, path, verify_only=verify_only)
    if exact_count(client, path) > expected_count:
        raise ValueError("Collection contains points outside the release inventory")
    for field in SCOPE_FIELDS:
        existing = config["payload_schema"].get(field)
        if existing is None and not verify_only:
            api_result(
                client.put(
                    f"{path}/index",
                    params={"wait": "true"},
                    json={
                        "field_name": field,
                        "field_schema": "keyword",
                    },
                )
            )
        elif not existing or existing["data_type"] != "keyword":
            raise ValueError(f"Collection field {field} must have a keyword index")

    for doc in documents:
        scope = doc.scope(release_sha)
        for start in range(0, len(doc.chunk_ids), BATCH_SIZE):
            positions = range(start, min(start + BATCH_SIZE, len(doc.chunk_ids)))
            payloads = {
                point_id(release_sha, doc.document_id, doc.pdf_sha256, doc.chunks_sha256, pos): {
                    **scope,
                    "position": pos,
                    "chunk_id": doc.chunk_ids[pos],
                }
                for pos in positions
            }
            if not verify_only:
                points = [
                    {
                        "id": uuid,
                        "payload": payload,
                        "vector": doc.vectors[payload["position"]].tolist(),
                    }
                    for uuid, payload in payloads.items()
                ]
                api_result(
                    client.put(f"{path}/points", params={"wait": "true"}, json={"points": points})
                )
            got = api_result(
                client.post(
                    f"{path}/points",
                    json={
                        "ids": list(payloads),
                        "with_payload": True,
                        "with_vector": True,
                    },
                )
            )
            if len(got) != len(payloads) or {point["id"] for point in got} != payloads.keys():
                raise ValueError(f"Incomplete Qdrant point inventory for {doc.document_id}")
            for point in got:
                expected = payloads[point["id"]]
                returned = np.asarray(point["vector"], dtype=np.float32)
                if point["payload"] != expected or not np.array_equal(
                    returned.view(np.uint32), doc.vectors[expected["position"]].view(np.uint32)
                ):
                    raise ValueError(
                        f"Qdrant FP32 vector or payload differs for point {point['id']}"
                    )
        if exact_count(client, path, scope) != len(doc.chunk_ids):
            raise ValueError(f"Scoped point count differs for {doc.document_id}")
    if exact_count(client, path) != expected_count:
        raise ValueError("Collection point count differs from manifest")
    return {
        "schema_version": SCHEMA_VERSION,
        "release_sha256": release_sha,
        "collection": collection,
        "dimension": DIMENSION,
        "metric": "Dot",
        "point_count": expected_count,
        "documents": {doc.document_id: doc.receipt() for doc in documents},
        "verified_vectors": expected_count,
    }


def write_manifest(output: Path, manifest: dict) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=output.parent, delete=False
        ) as file:
            temporary = Path(file.name)
            json.dump(manifest, file, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False)
            file.write("\n")
        temporary.replace(output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True, type=Path)
    parser.add_argument("--bundle-manifest-sha256", required=True)
    parser.add_argument("--url", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-f0-9]{64}", args.bundle_manifest_sha256):
        parser.error("--bundle-manifest-sha256 must be a lowercase SHA-256")
    descriptor = args.release.resolve(strict=True)
    release_paths = read_json(descriptor)
    bundle = (descriptor.parent / release_paths["bundle"]).resolve(strict=True)
    exact_index = (descriptor.parent / release_paths["exact_index"]).resolve(strict=True)
    output = args.output.resolve()
    if output in (descriptor, exact_index) or output.is_relative_to(bundle):
        parser.error("--output must be outside the pinned release files")
    print("Verifying the pinned BCTC release and local corpus matrices.", flush=True)
    release, documents = load_release(descriptor, args.bundle_manifest_sha256)
    release_sha = release["release_sha256"]
    collection = f"astrofi_bctc_r2_v1_{release_sha}"
    print(f"Checking {len(documents)} BCTC documents in Qdrant.", flush=True)
    key = os.environ.get("BCTC_QDRANT_ADMIN_API_KEY")
    headers = {"api-key": key} if key else {}
    with httpx.Client(base_url=args.url, headers=headers, timeout=30, trust_env=False) as client:
        server = client.get("/")
        server.raise_for_status()
        manifest = seed_and_verify(
            client, collection, release_sha, documents, verify_only=args.verify_only
        )
    manifest.update(release, qdrant_version=server.json()["version"])
    write_manifest(output, manifest)
    print(
        f"{collection}: verified {manifest['point_count']} FP32 vectors. "
        f"Manifest SHA-256 {sha256(output)}"
    )


if __name__ == "__main__":
    main()
