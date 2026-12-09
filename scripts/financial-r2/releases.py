"""Validate catalog/index releases and replace the selected pair as a unit."""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path

from bootstrap import EXPECTED, digest, safe_name

_BACKEND = Path(__file__).resolve().parents[2] / "backend"
if _BACKEND.is_dir():
    sys.path.append(str(_BACKEND))

from app.contexts.financial.application.serving_identity import (
    catalog_matches_identity,
    make_serving_identity,
    pinned_json,
    validate_pdf_restore,
    validate_vector_manifest,
)

MANIFEST = Path("workspace/finagent_v1_1/configs/pilot_source_manifest.json")
ACTIVE = "financial-releases.json"
_SHA256 = re.compile(r"[0-9a-f]{64}")


def read_json(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("Expected an object in the financial catalog descriptor")
    return value


def write_json(path: Path, value: dict) -> None:
    stream = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}-", delete=False,
    )
    temporary = Path(stream.name)
    try:
        with stream:
            json.dump(value, stream, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        # Windows cannot replace a file while its temporary handle is open.
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def default_release(home: Path) -> dict:
    bundle = home / "catalog"
    return {
        "bundle": str(bundle),
        "exact_index": str(home / "assets/exact-lookup.json"),
        "source_manifest_sha256": digest(bundle / MANIFEST),
        "exact_index_sha256": EXPECTED["exact-lookup.json"],
    }


def selected_releases(home: Path) -> dict:
    path = home / "state" / ACTIVE
    if not path.exists():
        return {"active": None, "previous": None}
    value = read_json(path)
    if set(value) not in ({"active", "previous"}, {"active", "previous", "serving_receipt"}) or any(
        item is not None and not isinstance(item, dict) for item in value.values()
    ):
        raise ValueError("Invalid financial release state")
    return value


def validate_release(value: dict, directory: Path, *, verify_pdfs: bool = False) -> dict:
    try:
        bundle = (directory / value["bundle"]).resolve(strict=True)
        exact = (directory / value["exact_index"]).resolve(strict=True)
        source_sha, index_sha = (value["source_manifest_sha256"], value["exact_index_sha256"])
        if not all(isinstance(sha, str) and _SHA256.fullmatch(sha) for sha in (source_sha, index_sha)):
            raise ValueError("Invalid SHA-256 in the financial release descriptor")
        manifest = (bundle / MANIFEST).resolve(strict=True)
        if not manifest.is_relative_to(bundle) or not (bundle / "integration/client.py").is_file():
            raise ValueError("Incomplete financial catalog release")
        if digest(manifest) != source_sha or digest(exact) != index_sha:
            raise ValueError("Financial release files differ from their SHA-256 pins")
        documents = read_json(manifest)["documents"]
        index = read_json(exact)
        if index["source_manifest_sha256"] != source_sha:
            raise ValueError("Financial release index belongs to another catalog")
        if not documents or documents.keys() != index["documents"].keys():
            raise ValueError("Financial release document sets differ")
        pdf_root = (bundle / "assets/pdfs").resolve(strict=True)
        if not pdf_root.is_relative_to(bundle):
            raise ValueError("Financial release PDF directory is outside its catalog")
        for document_id, document in documents.items():
            row = index["documents"][document_id]
            sha = document["pdf_sha256"]
            if document_id != document["document_id"] or sha != row["sha256"] or not _SHA256.fullmatch(sha):
                raise ValueError("Financial release document pins differ")
            pdf = (bundle / safe_name(row["pdf"])).resolve(strict=True)
            if not pdf.is_relative_to(pdf_root) or not pdf.is_file() or (verify_pdfs and digest(pdf) != sha):
                raise ValueError("Financial release PDF differs from its pin")
        release = {"bundle": str(bundle), "exact_index": str(exact),
                   "source_manifest_sha256": source_sha, "exact_index_sha256": index_sha}
        pdfs = {key: item["pdf_sha256"] for key, item in documents.items()}
        if "serving" in value:
            release["serving"] = _validated_serving(value["serving"], directory, release, pdfs)
        if "pdf_storage" in value:
            release["pdf_storage"] = _validated_storage(
                value["pdf_storage"], directory, release, pdfs
            )
        return release
    except (KeyError, TypeError, AttributeError):
        raise ValueError("Invalid financial release descriptor") from None


def load_release(home: Path, descriptor: Path | None = None) -> dict:
    if descriptor is not None:
        return validate_release(read_json(descriptor), descriptor.parent)
    return validate_release(selected_releases(home)["active"] or default_release(home), home)


def document_pins(release: dict) -> dict[str, str]:
    manifest = read_json(Path(release["bundle"]) / MANIFEST)["documents"]
    return {key: item["pdf_sha256"] for key, item in manifest.items()}


def _validated_serving(value: dict, directory: Path, release: dict, pdfs: dict[str, str]) -> dict:
    allowed = {
        "release_id", "source_manifest_sha256", "pdf_manifest_sha256", "exact_index_sha256",
        "vector_backend", "shadow_backend", "vector_collection", "vector_manifest",
        "vector_manifest_sha256", "serving_sha256",
    }
    if not isinstance(value, dict) or set(value) - allowed:
        raise ValueError("Invalid financial serving configuration")
    manifest = value.get("vector_manifest")
    source_sha, exact_sha = (release["source_manifest_sha256"], release["exact_index_sha256"])
    identity = make_serving_identity(
        source_sha, exact_sha, pdfs,
        release_id=value.get("release_id"), vector_backend=value.get("vector_backend", "faiss"),
        shadow_backend=value.get("shadow_backend"), vector_collection=value.get("vector_collection"),
        vector_manifest_sha256=value.get("vector_manifest_sha256"),
    )
    if any(key in value and value[key] != pin for key, pin in identity.items()):
        raise ValueError("Financial serving identity differs from its descriptor")
    if identity["shadow_backend"] == "qdrant":
        vector_path = (directory / manifest).resolve(strict=True)
        collection = validate_vector_manifest(
            vector_path, identity["vector_manifest_sha256"], Path(release["bundle"]),
            source_sha, exact_sha, pdfs,
        )
        if collection != identity["vector_collection"]:
            raise ValueError("Qdrant collection differs from the verified manifest")
        identity["vector_manifest"] = str(vector_path)
    elif manifest is not None:
        raise ValueError("Unexpected vector manifest for FAISS-only release")
    return identity


def _validated_storage(value: dict, directory: Path, release: dict, pdfs: dict[str, str]) -> dict:
    if not isinstance(value, dict) or value.get("backend") != "minio":
        raise ValueError("Invalid financial PDF storage descriptor")
    data = {}
    normalized = {"backend": "minio"}
    for role in ("inventory", "restore_receipt"):
        path = (directory / value[role]).resolve(strict=True)
        sha = value[f"{role}_sha256"]
        data[role] = pinned_json(path, sha)
        normalized.update({role: str(path), f"{role}_sha256": sha})
    validate_pdf_restore(
        data["inventory"], data["restore_receipt"], normalized["inventory_sha256"],
        release["source_manifest_sha256"], release["exact_index_sha256"], pdfs,
    )
    return normalized


def serving_identity(release: dict) -> dict:
    """Return the public identity of a validated release for a status receipt."""
    if serving := release.get("serving"):
        return {key: value for key, value in serving.items() if key != "vector_manifest"}
    return make_serving_identity(
        release["source_manifest_sha256"], release["exact_index_sha256"], document_pins(release)
    )


def serving_environment(release: dict) -> dict[str, str]:
    identity = serving_identity(release)
    if identity["shadow_backend"] == "qdrant":
        mode = "shadow"
    else:
        mode = "trace" if os.environ.get("BCTC_R2_QDRANT_TRACE") else ""
    return {
        "FINANCIAL_REPORTS_SERVING_RELEASE_ID": identity["release_id"],
        "BCTC_R2_QDRANT_MODE": mode,
        "BCTC_R2_QDRANT_INVENTORY": release.get("serving", {}).get("vector_manifest", ""),
        "BCTC_R2_QDRANT_INVENTORY_SHA256": identity["vector_manifest_sha256"] or "",
    }


def catalog_matches(body: dict, release: dict) -> bool:
    return catalog_matches_identity(
        body, serving_identity(release), document_pins(release), legacy="serving" not in release,
    )
