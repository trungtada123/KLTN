"""Import verified financial disclosure artifacts from provenance manifests."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from app.contexts.ingestion.application.ports import RawArtifactStore
from app.contexts.ingestion.domain.artifacts import ArtifactValidationError, RawArtifact


class ManifestImportError(ValueError):
    """Raised when a source manifest record is unsafe or incomplete."""


def import_ssc_manifest(
    manifest_path: Path,
    workspace_root: Path,
    artifact_store: RawArtifactStore,
) -> list[RawArtifact]:
    """Copy verified SSC PDFs into FinAgent's content-addressed store."""
    artifacts: list[RawArtifact] = []
    for record in _read_jsonl(manifest_path):
        if record.get("source") not in (None, "ssc", "SSC"):
            raise ManifestImportError("SSC manifest source mismatch")
        artifact = _to_artifact(record)
        source_path = _resolve_source_path(record, workspace_root)
        _verify_source(source_path, artifact)
        artifacts.append(artifact_store.put_verified_pdf(source_path, artifact))
    return artifacts


def import_hnx_disclosure(
    manifest_path: Path, workspace_root: Path, artifact_store: RawArtifactStore
) -> list[RawArtifact]:
    """Verify a downloaded HNX disclosure without treating it as an SSC report."""
    artifacts = []
    for record in _read_jsonl(manifest_path):
        if record.get("source") != "hnx":
            raise ManifestImportError("HNX disclosure source is required")
        for key in ("source_page_url", "attachment_url"):
            url = urlsplit(str(record.get(key, "")))
            if (
                url.scheme != "https"
                or url.netloc not in {"hnx.vn", "www.hnx.vn", "owa.hnx.vn"}
                or not url.path.startswith("/")
            ):
                raise ManifestImportError("HNX disclosure requires official HTTPS URLs")
        artifact = _to_artifact(record, source="hnx")
        source_path = _resolve_source_path(record, workspace_root)
        _verify_source(source_path, artifact)
        artifacts.append(artifact_store.put_verified_pdf(source_path, artifact))
    return artifacts


def cafef_publication_record(record: dict) -> dict:
    """Translate a verified collector row to the shared import contract."""
    from app.contexts.ingestion.infrastructure.cafef_discovery import (
        DiscoveryError,
        checked_pdf_url,
    )

    if (
        record.get("status") != "verified"
        or record.get("verification") != "verified"
        or record.get("current") is not True
    ):
        raise ManifestImportError("CafeF publication requires a current verified PDF")
    if record.get("report_scope") not in {"combined", "consolidated", "parent", "separate"}:
        raise ManifestImportError("CafeF publication requires a supported verified scope")
    page = urlsplit(_required_text(record, "source_page_url"))
    if page.scheme != "https" or page.netloc not in {"cafef.vn", "www.cafef.vn"} or not page.path:
        raise ManifestImportError("CafeF disclosure requires a public HTTPS source URL")
    try:
        download_url = checked_pdf_url(_required_text(record, "download_url"))
    except DiscoveryError as exc:
        raise ManifestImportError("CafeF disclosure requires an approved PDF URL") from exc
    return {
        **record,
        "source": "cafef",
        "attachment_url": download_url,
        "retrieved_at": _required_text(record, "downloaded_at"),
        "download_status": "success",
        "published_at": None,
    }


def import_cafef_disclosure(
    manifest_path: Path, workspace_root: Path, artifact_store: RawArtifactStore
) -> list[RawArtifact]:
    """Import current verified CafeF PDFs while retaining their own provenance."""
    artifacts = []
    for row in _read_jsonl(manifest_path):
        record = cafef_publication_record(row)
        artifact = _to_artifact(record, source="cafef")
        source_path = _resolve_source_path(record, workspace_root)
        _verify_source(source_path, artifact)
        artifacts.append(artifact_store.put_verified_pdf(source_path, artifact))
    return artifacts


def _read_jsonl(path: Path) -> Iterable[dict[str, object]]:
    if not path.is_file():
        raise ManifestImportError(f"manifest does not exist: {path}")
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ManifestImportError(f"invalid JSON at {path}:{number}") from exc
        if not isinstance(record, dict):
            raise ManifestImportError(f"manifest record {number} must be an object")
        yield record


def _to_artifact(record: dict[str, object], *, source: str = "ssc") -> RawArtifact:
    try:
        published_value = _optional_text(record, "published_at")
        sha256 = _required_text(record, "sha256")
        return RawArtifact(
            source=source,
            source_identity=_required_text(record, "source_identity"),
            sha256=sha256,
            content_type="application/pdf",
            file_size=_required_int(record, "file_size"),
            storage_key=f"raw/financial/{source}/{sha256}.pdf",
            retrieved_at=_parse_datetime(_required_text(record, "retrieved_at"), "retrieved_at"),
            canonical_url=_optional_text(record, "source_page_url"),
            published_at=(
                _parse_datetime(published_value, "published_at") if published_value else None
            ),
            ticker=_optional_text(record, "ticker"),
            report_frequency=_optional_text(record, "report_frequency"),
            fiscal_year=_optional_int(record, "fiscal_year"),
            fiscal_quarter=_optional_int(record, "fiscal_quarter"),
            availability_status="needs_policy",
        )
    except (ArtifactValidationError, TypeError, ValueError) as exc:
        raise ManifestImportError(f"invalid {source.upper()} manifest record: {exc}") from exc


def _resolve_source_path(record: dict[str, object], workspace_root: Path) -> Path:
    local_path = Path(_required_text(record, "local_path"))
    candidate = local_path if local_path.is_absolute() else workspace_root / local_path
    resolved = candidate.resolve()
    try:
        resolved.relative_to(workspace_root.resolve())
    except ValueError as exc:
        raise ManifestImportError("artifact path escapes workspace root") from exc
    return resolved


def _verify_source(source_path: Path, artifact: RawArtifact) -> None:
    if not source_path.is_file():
        raise ManifestImportError(f"artifact does not exist: {source_path}")
    payload = source_path.read_bytes()
    if not payload.startswith(b"%PDF-") or b"%%EOF" not in payload[-2048:]:
        raise ManifestImportError(f"artifact is not a complete PDF: {source_path}")
    if len(payload) != artifact.file_size:
        raise ManifestImportError(f"artifact size mismatch: {source_path}")
    if hashlib.sha256(payload).hexdigest() != artifact.sha256:
        raise ManifestImportError(f"artifact checksum mismatch: {source_path}")


def _required_text(record: dict[str, object], key: str) -> str:
    value = record.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} is required")
    return value.strip()


def _optional_text(record: dict[str, object], key: str) -> str | None:
    value = record.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{key} must be text")
    return value.strip() or None


def _required_int(record: dict[str, object], key: str) -> int:
    value = record.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{key} must be an integer")
    return value


def _optional_int(record: dict[str, object], key: str) -> int | None:
    value = record.get(key)
    return None if value is None else _required_int(record, key)


def _parse_datetime(value: str, key: str) -> datetime:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{key} must be ISO-8601") from exc
