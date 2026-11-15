"""Stage a verified disclosure as an immutable, separately selectable QA bundle."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from collections.abc import Callable
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

from app.contexts.financial.domain.reports import report_from_artifact
from app.contexts.ingestion.application.import_ssc_manifest import (
    cafef_publication_record,
    import_cafef_disclosure,
    import_hnx_disclosure,
    import_ssc_manifest,
)
from app.contexts.ingestion.infrastructure.filesystem_store import FilesystemRawArtifactStore

SOURCE_MANIFEST = Path("workspace/finagent_v1_1/configs/pilot_source_manifest.json")
BUNDLE_MANIFEST = Path("BUNDLE_MANIFEST.json")
RELEASE_RECEIPT = Path("REPORT_RELEASE.json")


def file_hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: Any) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def _entry_for_hash(manifest: dict, pdf_sha256: str) -> str | None:
    for identity, entry in manifest["documents"].items():
        if entry["pdf_sha256"] == pdf_sha256:
            return identity
    return None


def _metadata(record: dict, *, source: str) -> dict:
    ticker = record.get("ticker")
    year = record.get("fiscal_year")
    frequency = record.get("report_frequency")
    quarter = record.get("fiscal_quarter")
    scope = record.get("report_scope", "unknown")
    if not isinstance(ticker, str) or not re.fullmatch(r"[A-Z0-9]{2,10}", ticker):
        raise ValueError("verified ticker required for financial report publication")
    if type(year) is not int or not 1900 <= year <= 2100:
        raise ValueError("verified fiscal year required for financial report publication")
    if scope not in {"consolidated", "parent", "separate", "unknown"}:
        raise ValueError("invalid report scope")
    if frequency == "annual":
        period = f"năm {year}"
    elif frequency == "semiannual":
        period = f"6 tháng {year}"
    elif frequency == "quarterly" and type(quarter) is int and 1 <= quarter <= 4:
        period = f"quý {quarter} {year}"
    else:
        raise ValueError("verified report period required for financial report publication")
    scope_label = {"parent": " công ty mẹ", "separate": " riêng", "consolidated": " hợp nhất"}
    return {
        "display_name": f"{ticker} · Báo cáo{scope_label.get(scope, '')} {period}",
        "source": source,
        "source_identity": record["source_identity"],
        "canonical_url": record.get("source_page_url"),
        "attachment_url": record.get("attachment_url"),
        "ticker": ticker,
        "company_name": record.get("company_name"),
        "report_scope": scope,
        "report_frequency": frequency,
        "fiscal_year": year,
        "fiscal_quarter": quarter,
        "period_end": record.get("period_end"),
        "available_at": None,
        **(
            {
                "observed_at": record.get("observed_at"),
                "downloaded_at": record.get("downloaded_at"),
                "verification_method": record.get("verification_method"),
                "verification_page": record.get("verification_page"),
                "evidence_urls": record.get("evidence_urls"),
            }
            if source == "cafef" else {}
        ),
    }


def _select_cafef_record(records: list[dict]) -> dict:
    current = [row for row in records if row.get("current") is True]
    verified = [
        cafef_publication_record(row)
        for row in current
        if row.get("status") == row.get("verification") == "verified"
    ]
    if not verified:
        raise ValueError("CafeF publication requires a current verified PDF")
    fields = (
        "ticker", "fiscal_year", "report_frequency", "fiscal_quarter", "report_scope", "period_end",
    )
    identity = tuple(verified[0].get(key) for key in fields)
    if any(tuple(row.get(key) for key in fields) != identity for row in verified[1:]):
        raise ValueError("CafeF disclosures disagree on verified report metadata")
    return verified[0]


def _copy_bundle(base: Path, staging: Path, manifest: dict) -> None:
    # Copy the checked release payload, excluding credentials, logs and prior
    # worker runtime state even if they happen to exist next to the bundle.
    for item in manifest["files"]:
        relative = Path(item["path"])
        source = (base / relative).resolve(strict=True)
        destination = (staging / relative).resolve()
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or not source.is_relative_to(base)
            or not destination.is_relative_to(staging)
            or relative.name == ".env"
            or source.stat().st_size != item["size_bytes"]
            or file_hash(source) != item["sha256"]
        ):
            raise ValueError("base research bundle hash or path mismatch")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        if file_hash(destination) != item["sha256"]:
            raise ValueError("base research bundle changed while copying")
    shutil.copyfile(base / BUNDLE_MANIFEST, staging / BUNDLE_MANIFEST)


def publish_report_version(
    *,
    source: str,
    verified_manifest: Path,
    workspace_root: Path,
    artifact_root: Path,
    base_bundle: Path,
    releases_root: Path,
    pdf_sha256: str,
    build: Callable[[Path, Path, str, dict], dict],
) -> dict:
    """Verify bytes, deduplicate by SHA, then publish after the isolated build succeeds."""
    if not re.fullmatch(r"[a-f0-9]{64}", pdf_sha256):
        raise ValueError("expected lowercase PDF SHA-256")
    records = [
        json.loads(line)
        for line in verified_manifest.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    records = [record for record in records if record.get("sha256") == pdf_sha256]
    if source == "cafef":
        record = _select_cafef_record(records)
    else:
        if not records or any(record.get("download_status") != "success" for record in records):
            raise ValueError("PDF requires a successful verified download manifest entry")
        record = records[0]
        if any(row.get("source_identity") != record.get("source_identity") for row in records):
            raise ValueError("PDF has multiple disclosure identities in this import")
    metadata = _metadata(record, source=source)
    importer = {
        "ssc": import_ssc_manifest,
        "hnx": import_hnx_disclosure,
        "cafef": import_cafef_disclosure,
    }[source]
    store = FilesystemRawArtifactStore(artifact_root)

    base = base_bundle.resolve(strict=True)
    base_manifest = read_json(base / BUNDLE_MANIFEST)
    if base_manifest.get("worker_input_accounting"):
        raise ValueError("Publish reports from the underlying catalog before staging worker usage")
    current = read_json(base / SOURCE_MANIFEST)
    release_root = releases_root.resolve()
    release_root.mkdir(parents=True, exist_ok=True)
    staging = Path(mkdtemp(prefix=".financial-report-", dir=release_root))
    try:
        # Existing manifests can describe more than one successful download. An
        # explicit digest selects this one immutable artifact for publication.
        selected = staging / "verified.jsonl"
        selected.write_text(json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8")
        (artifact,) = importer(selected, workspace_root, store)
        if report_from_artifact(artifact).source_document.available_at is not None:
            raise ValueError("QA publication must not grant historical data availability")
        selected.unlink()

        existing_id = _entry_for_hash(current, pdf_sha256)
        if existing_id:
            return {
                "status": "REUSED",
                "bundle": str(base),
                "document_id": existing_id,
                "pdf_sha256": pdf_sha256,
            }
        base_hash = file_hash(base / BUNDLE_MANIFEST)
        target = release_root / f"catalog-{base_hash[:20]}-{pdf_sha256[:24]}"
        if target.exists():
            receipt = _validate_existing(target, base_hash, pdf_sha256)
            return {**receipt, "status": "REUSED", "bundle": str(target)}

        _copy_bundle(base, staging, base_manifest)
        evidence = build(staging, store.resolve(artifact.storage_key), pdf_sha256, metadata)
        if evidence.get("status") != "INDEX_READY":
            raise ValueError("financial report index verification did not pass")
        updated = read_json(staging / SOURCE_MANIFEST)
        added = _entry_for_hash(updated, pdf_sha256)
        if (
            not added
            or added in current["documents"]
            or added != evidence.get("document_id")
            or {key: value for key, value in updated["documents"].items() if key != added}
            != current["documents"]
        ):
            raise ValueError("the staged release must append only the verified report")
        receipt = {
            "status": "PUBLISHED",
            "document_id": added,
            "pdf_sha256": pdf_sha256,
            "base_bundle_manifest_sha256": base_hash,
            "source_manifest_sha256": file_hash(staging / SOURCE_MANIFEST),
            "bundle_manifest_sha256": file_hash(staging / BUNDLE_MANIFEST),
            "disclosure": metadata,
            "index": evidence,
        }
        write_json(staging / RELEASE_RECEIPT, receipt)
        _validate_existing(staging, base_hash, pdf_sha256)
        try:
            os.rename(staging, target)
        except OSError:
            # A concurrent process can win publication, but a distinct or
            # incomplete release must never be accepted as our result.
            if not target.is_dir():
                raise
            receipt = _validate_existing(target, base_hash, pdf_sha256)
            return {**receipt, "status": "REUSED", "bundle": str(target)}
        return {**receipt, "bundle": str(target)}
    finally:
        if (
            staging.is_dir()
            and not staging.is_symlink()
            and staging.resolve().parent == release_root
        ):
            shutil.rmtree(staging)


def _validate_existing(target: Path, base_hash: str, pdf_hash: str) -> dict:
    receipt = read_json(target / RELEASE_RECEIPT)
    if (
        target.is_symlink()
        or receipt.get("status") != "PUBLISHED"
        or receipt.get("base_bundle_manifest_sha256") != base_hash
        or receipt.get("pdf_sha256") != pdf_hash
        or receipt.get("source_manifest_sha256") != file_hash(target / SOURCE_MANIFEST)
        or receipt.get("bundle_manifest_sha256") != file_hash(target / BUNDLE_MANIFEST)
    ):
        raise ValueError("existing release does not match its publication receipt")
    for item in read_json(target / BUNDLE_MANIFEST)["files"]:
        path = (target / item["path"]).resolve(strict=True)
        if not path.is_relative_to(target) or file_hash(path) != item["sha256"]:
            raise ValueError("existing release content changed")
    return receipt
