from __future__ import annotations

import hashlib
import json
import logging
import os
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .models import DownloadedPayload, DownloadResult

LOGGER = logging.getLogger(__name__)


class DownloadValidationError(RuntimeError):
    """Raised when an attachment response is not a valid PDF."""


def validate_pdf(payload: DownloadedPayload) -> None:
    if payload.http_status != 200:
        raise DownloadValidationError(f"unexpected HTTP status {payload.http_status}")
    if not payload.content.startswith(b"%PDF-"):
        raise DownloadValidationError("attachment did not have PDF magic bytes")
    if b"%%EOF" not in payload.content[-2048:]:
        raise DownloadValidationError("attachment did not have a PDF EOF marker")
    if payload.response_content_length is not None:
        if payload.response_content_length != len(payload.content):
            raise DownloadValidationError(
                "Content-Length mismatch: "
                f"header={payload.response_content_length}, bytes={len(payload.content)}"
            )
    response_type = (payload.response_content_type or "").split(";", 1)[0].strip().lower()
    if response_type not in {"application/pdf", "application/octet-stream"}:
        raise DownloadValidationError(
            f"unexpected attachment Content-Type {payload.response_content_type!r}"
        )


def _period_directory(metadata: dict[str, Any]) -> str:
    quarter = metadata.get("fiscal_quarter")
    if quarter is not None:
        return f"Q{quarter}"
    frequency = metadata.get("report_frequency")
    if frequency in {"annual", "semiannual"}:
        return str(frequency)
    return "unknown-period"


def _display_path(path: Path, workspace_root: Path) -> str:
    resolved = path.resolve()
    try:
        return resolved.relative_to(workspace_root.resolve()).as_posix()
    except ValueError:
        return resolved.as_posix()


def _read_manifest(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    records: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise RuntimeError(f"invalid manifest JSON at {path}:{line_number}") from exc
    return records


def save_raw_artifact(
    payload: DownloadedPayload,
    *,
    data_root: Path,
    manifest_path: Path,
    workspace_root: Path,
) -> DownloadResult:
    validate_pdf(payload)
    digest = hashlib.sha256(payload.content).hexdigest()
    metadata = deepcopy(payload.report.to_dict())
    ticker = payload.report.ticker.upper()
    year_dir = str(payload.report.fiscal_year or "unknown-year")
    artifact_dir = data_root / ticker / year_dir / _period_directory(metadata)
    pdf_path = artifact_dir / f"{digest}.pdf"
    metadata_path = artifact_dir / f"{digest}.metadata.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)

    existing_manifest = _read_manifest(manifest_path)
    # Reuse a verified content-addressed file even if another report identity
    # (or another ticker/period directory) previously introduced the same bytes.
    for item in existing_manifest:
        if item.get("sha256") != digest:
            continue
        candidate = Path(item["local_path"])
        if not candidate.is_absolute():
            candidate = workspace_root / candidate
        if candidate.is_file():
            if hashlib.sha256(candidate.read_bytes()).hexdigest() != digest:
                raise RuntimeError(f"hash-addressed artifact is corrupt: {candidate}")
            pdf_path = candidate
            metadata_path = candidate.with_suffix(".metadata.json")
            break
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    same_identity = [
        item
        for item in existing_manifest
        if item.get("source_identity") == payload.report.source_identity
    ]
    if any(item.get("sha256") != digest for item in same_identity):
        LOGGER.warning(
            "SSC attachment identity changed content: ticker=%s identity=%s new_sha256=%s",
            ticker,
            payload.report.source_identity,
            digest,
        )

    status = "success"
    if pdf_path.exists():
        existing_digest = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
        if existing_digest != digest:
            raise RuntimeError(f"hash-addressed artifact is corrupt: {pdf_path}")
        status = "skipped_duplicate"
    else:
        temporary = pdf_path.with_suffix(".pdf.part")
        temporary.write_bytes(payload.content)
        os.replace(temporary, pdf_path)

    retrieved_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    metadata.update(
        {
            "retrieved_at": retrieved_at,
            "available_at": None,
            "availability_status": "needs_policy",
            "original_filename": payload.original_filename,
            "local_path": _display_path(pdf_path, workspace_root),
            "content_type": "application/pdf",
            "file_size": len(payload.content),
            "sha256": digest,
            "download_status": status,
            "parser_status": None,
        }
    )
    metadata["raw_metadata"]["download_response"] = {
        "http_status": payload.http_status,
        "content_type": payload.response_content_type,
        "content_length": payload.response_content_length,
        "pdf_magic_valid": True,
    }

    if not metadata_path.exists():
        metadata_path.write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    manifest_duplicate = any(
        item.get("source_identity") == payload.report.source_identity
        and item.get("sha256") == digest
        for item in existing_manifest
    )
    if not manifest_duplicate:
        manifest_record = deepcopy(metadata)
        manifest_record["download_status"] = "success"
        with manifest_path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(manifest_record, ensure_ascii=False) + "\n")

    LOGGER.info(
        "artifact %s ticker=%s bytes=%d sha256=%s path=%s",
        status,
        ticker,
        len(payload.content),
        digest,
        metadata["local_path"],
    )
    return DownloadResult(
        metadata=metadata,
        local_path=metadata["local_path"],
        sha256=digest,
        content_type="application/pdf",
        file_size=len(payload.content),
        download_status=status,
    )
