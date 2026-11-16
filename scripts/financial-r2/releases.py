"""Validate catalog/index releases and replace the selected pair as a unit."""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path

from bootstrap import EXPECTED, digest, safe_name


MANIFEST = Path("workspace/finagent_v1_1/configs/pilot_source_manifest.json")
ACTIVE = "financial-releases.json"
_SHA256 = re.compile(r"[0-9a-f]{64}")


def read_json(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("Expected an object in the financial catalog descriptor")
    return value


def write_json(path: Path, value: dict) -> None:
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=f".{path.name}-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(value, stream, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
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
    if set(value) != {"active", "previous"} or any(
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
        return {"bundle": str(bundle), "exact_index": str(exact),
                "source_manifest_sha256": source_sha, "exact_index_sha256": index_sha}
    except (KeyError, TypeError, AttributeError):
        raise ValueError("Invalid financial release descriptor") from None


def load_release(home: Path, descriptor: Path | None = None) -> dict:
    if descriptor is not None:
        return validate_release(read_json(descriptor), descriptor.parent)
    return validate_release(selected_releases(home)["active"] or default_release(home), home)


def document_pins(release: dict) -> dict[str, str]:
    manifest = read_json(Path(release["bundle"]) / MANIFEST)["documents"]
    return {key: item["pdf_sha256"] for key, item in manifest.items()}


def catalog_matches(body: dict, release: dict) -> bool:
    pins = body.get("catalog_release", {})
    if any(pins.get(key) != release[key] for key in ("source_manifest_sha256", "exact_index_sha256")):
        return False
    expected = document_pins(release)
    documents = body.get("documents", [])
    return len(documents) == len(expected) and {
        item["document_id"]: item["sha256"] for item in documents
    } == expected
