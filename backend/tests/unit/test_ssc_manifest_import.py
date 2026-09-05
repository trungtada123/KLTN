import hashlib
import json
from pathlib import Path

import pytest
from app.contexts.ingestion.application.import_ssc_manifest import (
    ManifestImportError,
    import_ssc_manifest,
)
from app.contexts.ingestion.infrastructure.filesystem_store import (
    FilesystemRawArtifactStore,
)

PDF = b"%PDF-1.4\n1 0 obj <</Type /Catalog>> endobj\n%%EOF\n"


def test_imports_verified_ssc_pdf_to_content_addressed_store(tmp_path: Path) -> None:
    source = tmp_path / "input.pdf"
    source.write_bytes(PDF)
    digest = hashlib.sha256(PDF).hexdigest()
    manifest = tmp_path / "manifest.jsonl"
    manifest.write_text(
        json.dumps(
            {
                "source_identity": "SSC|FPT|Q2|2026",
                "sha256": digest,
                "file_size": len(PDF),
                "local_path": "input.pdf",
                "retrieved_at": "2026-08-29T12:00:00Z",
                "published_at": "2026-07-30T00:00:00Z",
                "source_page_url": "https://example.test/ssc",
                "ticker": "FPT",
                "report_frequency": "quarterly",
                "fiscal_year": 2026,
                "fiscal_quarter": 2,
            }
        )
        + "\n",
        encoding="utf-8",
    )

    store = FilesystemRawArtifactStore(tmp_path / "artifacts")
    artifacts = import_ssc_manifest(manifest, tmp_path, store)

    assert len(artifacts) == 1
    assert artifacts[0].availability_status == "needs_policy"
    assert store.resolve(artifacts[0].storage_key).read_bytes() == PDF


def test_rejects_ssc_manifest_with_modified_pdf(tmp_path: Path) -> None:
    source = tmp_path / "input.pdf"
    source.write_bytes(PDF)
    manifest = tmp_path / "manifest.jsonl"
    manifest.write_text(
        json.dumps(
            {
                "source_identity": "SSC|FPT|Q2|2026",
                "sha256": "a" * 64,
                "file_size": len(PDF),
                "local_path": "input.pdf",
                "retrieved_at": "2026-08-29T12:00:00Z",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(ManifestImportError, match="checksum mismatch"):
        import_ssc_manifest(manifest, tmp_path, FilesystemRawArtifactStore(tmp_path / "artifacts"))
