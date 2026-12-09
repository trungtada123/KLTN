"""Stable, path-independent identity for the BCTC configuration actually served."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

SHA256 = re.compile(r"[0-9a-f]{64}")
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
SCORER = Path("workspace/finagent_final/src/finagent/retrieval/scoring.py")


def canonical_digest(value: object) -> str:
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def make_serving_identity(
    source_sha: str, exact_sha: str, documents: dict[str, str], *,
    release_id: str | None = None, vector_backend: str = "faiss",
    shadow_backend: str | None = None, vector_collection: str | None = None,
    vector_manifest_sha256: str | None = None,
) -> dict:
    if not documents or not all(
        isinstance(sha, str) and SHA256.fullmatch(sha)
        for sha in (source_sha, exact_sha, *documents.values())
    ):
        raise ValueError("Missing financial release or PDF pins")
    if vector_backend != "faiss":
        raise ValueError("Only FAISS serving is enabled")
    if shadow_backend is None:
        if vector_collection is not None or vector_manifest_sha256 is not None:
            raise ValueError("An inactive shadow collection cannot identify a serving release")
    elif (
        shadow_backend != "qdrant"
        or not isinstance(vector_collection, str)
        or not IDENTIFIER.fullmatch(vector_collection)
        or not isinstance(vector_manifest_sha256, str)
        or not SHA256.fullmatch(vector_manifest_sha256)
    ):
        raise ValueError("Qdrant shadow requires a pinned vector collection and manifest")
    pdf_sha = canonical_digest(documents)
    if release_id is None:
        release_id = "legacy-" + canonical_digest([source_sha, exact_sha, pdf_sha])
    if not isinstance(release_id, str) or not IDENTIFIER.fullmatch(release_id):
        raise ValueError("Invalid financial serving release ID")
    identity = {
        "release_id": release_id,
        "source_manifest_sha256": source_sha,
        "pdf_manifest_sha256": pdf_sha,
        "exact_index_sha256": exact_sha,
        "vector_backend": vector_backend,
        "shadow_backend": shadow_backend,
        "vector_collection": vector_collection,
        "vector_manifest_sha256": vector_manifest_sha256,
    }
    return {**identity, "serving_sha256": canonical_digest(identity)}


def pinned_json(path: Path, expected_sha: str) -> dict:
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_sha:
        raise ValueError("Financial proof differs from its SHA-256 pin")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("Financial proof must be a JSON object")
    return value


def validate_vector_manifest(
    path: Path, manifest_sha: str, bundle: Path, source_sha: str, exact_sha: str,
    documents: dict[str, str],
) -> str:
    inventory = pinned_json(path, manifest_sha)
    try:
        config_hash = hashlib.sha256((bundle / "BUNDLE_MANIFEST.json").read_bytes()).hexdigest()
        scorer_hash = hashlib.sha256((bundle / SCORER).read_bytes()).hexdigest()
        rows = inventory["documents"]
        if (
            inventory["schema_version"] != 1
            or inventory["release_sha256"] != source_sha
            or inventory["exact_index_sha256"] != exact_sha
            or inventory["bundle_manifest_sha256"] != config_hash
            or inventory["scorer_sha256"] != scorer_hash
            or inventory["dimension"] != 1024
            or inventory["metric"] != "Dot"
            or type(inventory["point_count"]) is not int
            or inventory["point_count"] != inventory["verified_vectors"]
            or documents.keys() != rows.keys()
            or any(
                rows[key]["pdf_sha256"] != sha
                or not SHA256.fullmatch(rows[key]["chunks_sha256"])
                or not SHA256.fullmatch(rows[key]["corpus_sha256"])
                or type(rows[key]["point_count"]) is not int
                or rows[key]["point_count"] < 1
                for key, sha in documents.items()
            )
            or inventory["point_count"] != sum(row["point_count"] for row in rows.values())
        ):
            raise ValueError("Vector manifest differs from the financial release")
        return inventory["collection"]
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Invalid verified financial vector manifest") from exc


def validate_pdf_restore(
    inventory: dict, receipt: dict, inventory_sha: str, source_sha: str, exact_sha: str,
    documents: dict[str, str],
) -> None:
    def matches_all(rows: list[dict], *, downloaded: bool) -> bool:
        if not isinstance(rows, list) or len(rows) != len(documents):
            return False
        seen = set()
        for row in rows:
            identity, sha = row["document_id"], row["sha256"]
            if (
                identity in seen or documents.get(identity) != sha
                or row["object_key"] != f"bctc/pdfs/{sha}.pdf"
                or (downloaded and (
                    type(row["bytes"]) is not int or row["bytes"] <= 0
                    or row["get_sha256"] != "verified"
                ))
            ):
                return False
            seen.add(identity)
        return True

    release_pins = {"source_manifest_sha256": source_sha, "exact_index_sha256": exact_sha}
    try:
        if (
            inventory["version"] != 1
            or receipt["status"] != "passed"
            or receipt["inventory_sha256"] != inventory_sha
            or any(
                item.get(key) != pin
                for item in (inventory, receipt)
                for key, pin in release_pins.items()
            )
            or not matches_all(inventory["documents"], downloaded=False)
            or not matches_all(receipt["gets"], downloaded=True)
        ):
            raise ValueError("MinIO restore proof differs from the financial release")
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Invalid MinIO restore proof") from exc


def catalog_matches_identity(
    body: dict, identity: dict, documents: dict[str, str], *, legacy: bool = False,
) -> bool:
    pins = body.get("catalog_release")
    if not isinstance(pins, dict):
        return False
    expected = identity
    if legacy and "serving_sha256" not in pins:
        expected = {key: identity[key] for key in ("source_manifest_sha256", "exact_index_sha256")}
    rows = body.get("documents")
    if not isinstance(rows, list) or len(rows) != len(documents):
        return False
    try:
        return (
            all(key in pins and pins[key] == value for key, value in expected.items())
            and {item["document_id"]: item["sha256"] for item in rows} == documents
        )
    except (KeyError, TypeError):
        return False
