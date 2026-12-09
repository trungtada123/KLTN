"""Stage a verified disclosure as an immutable, separately selectable QA bundle."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from collections.abc import Callable
from datetime import datetime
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
DEFAULT_CATALOG_LIMIT = 16
_EDITION_FIELDS = ("ticker", "fiscal_year", "report_frequency", "fiscal_quarter", "report_scope",
                   "period_end")


class CatalogCapacityError(ValueError):
    def __init__(self, count: int, limit: int) -> None:
        self.count = count
        self.limit = limit
        super().__init__(
            f"financial report catalog has {count} documents (configured limit {limit})"
        )


def check_catalog_capacity(manifest: dict, limit: int) -> None:
    if type(limit) is not int or limit < 1:
        raise ValueError("catalog limit must be a positive integer")
    count = len(manifest["documents"])
    if count >= limit:
        raise CatalogCapacityError(count, limit)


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
    if scope not in {"combined", "consolidated", "parent", "separate", "unknown"}:
        raise ValueError("invalid report scope")
    if frequency == "annual":
        period = f"năm {year}"
    elif frequency == "semiannual":
        period = f"6 tháng {year}"
    elif frequency == "quarterly" and type(quarter) is int and 1 <= quarter <= 4:
        period = f"quý {quarter} {year}"
    else:
        raise ValueError("verified report period required for financial report publication")
    scope_label = {
        "parent": " công ty mẹ", "separate": " riêng", "consolidated": " hợp nhất",
        "combined": " tổng hợp",
    }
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
                **({"identity_evidence": record["identity_evidence"]}
                   if record.get("identity_evidence") else {}),
                "evidence_urls": record.get("evidence_urls"),
                **({"reviewed_at": record.get("reviewed_at"), "review_note": record["review_note"]}
                   if record.get("review_note") else {}),
                **({"replaces_sha256": record["replaces_sha256"]}
                   if record.get("replaces_sha256") else {}),
            }
            if source == "cafef" else {}
        ),
    }


def _verified_replacement(candidate: dict, manifest: list[dict]) -> str | None:
    previous_sha = candidate.get("replaces_sha256")
    if (
        not isinstance(previous_sha, str) or not re.fullmatch(r"[a-f0-9]{64}", previous_sha)
        or previous_sha == candidate["sha256"] or not candidate.get("period_end")
    ):
        return None
    for previous in manifest:
        if (
            previous.get("sha256") != previous_sha or previous.get("current") is not False
            or previous.get("status") != "verified" or previous.get("verification") != "verified"
            or any(previous.get(field) != candidate.get(field) for field in
                   ("source_identity", "attachment_url", *_EDITION_FIELDS))
        ):
            continue
        try:
            older = datetime.fromisoformat(previous["downloaded_at"])
            newer = datetime.fromisoformat(candidate["downloaded_at"])
            if older.tzinfo is not None and newer.tzinfo is not None and older < newer:
                return previous_sha
        except (KeyError, TypeError, ValueError):
            continue
    return None


def _select_cafef_record(records: list[dict], manifest: list[dict]) -> dict:
    current = [row for row in records if row.get("current") is True]
    verified = [
        cafef_publication_record(row)
        for row in current
        if row.get("status") == row.get("verification") == "verified"
    ]
    if not verified:
        raise ValueError("CafeF publication requires a current verified PDF")
    # The web disclosure can attest the fiscal period without giving an exact closing date.
    # When another receipt for the same bytes knows that date, retain the stronger evidence.
    identities = {tuple(row.get(key) for key in _EDITION_FIELDS if key != "period_end")
                  for row in verified}
    closing_dates = {row["period_end"] for row in verified if row.get("period_end")}
    if len(identities) != 1 or len(closing_dates) > 1:
        raise ValueError("CafeF disclosures disagree on verified report metadata")
    replacements = {
        digest for row in current if row.get("status") == row.get("verification") == "verified"
        if (digest := _verified_replacement(row, manifest))
    }
    predecessor = next(iter(replacements)) if len(replacements) == 1 else None
    chosen = max(verified, key=lambda row: bool(row.get("period_end")))
    return {**chosen, "replaces_sha256": predecessor}


def _copy_pinned_file(base: Path, staging: Path, item: dict) -> None:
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


def copy_pinned_bundle(
    base: Path, staging: Path, manifest: dict, *, external_pdfs: dict[str, str] | None = None
) -> None:
    # Copy only the manifest payload. A restore supplies the pinned PDFs separately.
    pdfs = dict(external_pdfs or {})
    for item in manifest["files"]:
        path = item["path"]
        if external_pdfs is not None and path.startswith("assets/pdfs/"):
            if pdfs.pop(path, None) != item["sha256"]:
                raise ValueError("External PDF inventory differs from the bundle")
        else:
            _copy_pinned_file(base, staging, item)
    if pdfs:
        raise ValueError("External PDF is missing from the bundle manifest")
    shutil.copyfile(base / BUNDLE_MANIFEST, staging / BUNDLE_MANIFEST)


def align_build_catalog(base: Path, serving: Path, served: dict, releases: Path) -> Path:
    """Keep the build runtime and add any newer, pinned reports from serving."""
    base_source = read_json(base / SOURCE_MANIFEST)
    documents = base_source["documents"]
    missing = {key: value for key, value in served.items() if key not in documents}
    if any(documents[key]["pdf_sha256"] != served[key]["pdf_sha256"]
           for key in documents.keys() & served.keys()):
        raise ValueError("Conflicting PDF identity in build and serving catalogs")
    if not missing:
        return base

    serving_source = read_json(serving / SOURCE_MANIFEST)
    keys = ("candidate_config_sha256", "M1_prediction_lock_sha256")
    if any(base_source.get(key) != serving_source.get(key) for key in keys):
        raise ValueError("Build and serving catalogs use different retrieval configurations")
    base_manifest = read_json(base / BUNDLE_MANIFEST)
    serving_manifest = read_json(serving / BUNDLE_MANIFEST)
    base_hash = file_hash(base / BUNDLE_MANIFEST)
    serving_hash = file_hash(serving / BUNDLE_MANIFEST)
    digest = hashlib.sha256(f"{base_hash}:{serving_hash}".encode()).hexdigest()
    releases.mkdir(parents=True, exist_ok=True)
    target = releases / f"build-with-serving-{digest}"
    expected = {**base_source, "documents": {**documents, **missing}}

    if not target.exists():
        staged = Path(mkdtemp(prefix=".build-with-serving-", dir=releases))
        try:
            copy_pinned_bundle(base, staged, base_manifest)
            incoming = {item["path"]: item for item in serving_manifest["files"]}
            records = {item["path"]: item for item in base_manifest["files"]}
            workspace = serving / SOURCE_MANIFEST.parent.parent
            for entry in missing.values():
                pins = {**entry["input_pins"]}
                if cache := entry.get("corpus_cache"):
                    pins[cache["path"]] = cache["sha256"]
                if pins.get(entry["pdf_path"]) != entry["pdf_sha256"]:
                    raise ValueError("Serving report PDF differs from its input pin")
                for path, expected_hash in pins.items():
                    resolved = (workspace / path).resolve(strict=True)
                    relative = resolved.relative_to(serving).as_posix()
                    item = incoming.get(relative)
                    if not item or item["sha256"] != expected_hash:
                        raise ValueError("Serving report file differs from its catalog pin")
                    if relative in records and records[relative] != item:
                        raise ValueError("Serving report would overwrite a different build file")
                    if relative not in records:
                        _copy_pinned_file(serving, staged, item)
                        records[relative] = item
            source = staged / SOURCE_MANIFEST
            source.unlink()
            write_json(source, expected)
            records[SOURCE_MANIFEST.as_posix()] = {
                "path": SOURCE_MANIFEST.as_posix(),
                "sha256": file_hash(source),
                "size_bytes": source.stat().st_size,
            }
            manifest = staged / BUNDLE_MANIFEST
            manifest.unlink()
            write_json(manifest, {
                **base_manifest,
                "parent_bundle_manifest_sha256": base_hash,
                "serving_bundle_manifest_sha256": serving_hash,
                "files": sorted(records.values(), key=lambda item: item["path"]),
                "files_count": len(records),
                "total_payload_bytes": sum(item["size_bytes"] for item in records.values()),
            })
            try:
                staged.rename(target)
            except OSError:
                if not target.is_dir():
                    raise
        finally:
            if staged.is_dir() and not staged.is_symlink() and staged.resolve().parent == releases:
                shutil.rmtree(staged)
    manifest = read_json(target / BUNDLE_MANIFEST)
    if (
        target.is_symlink()
        or manifest.get("parent_bundle_manifest_sha256") != base_hash
        or manifest.get("serving_bundle_manifest_sha256") != serving_hash
        or read_json(target / SOURCE_MANIFEST) != expected
    ):
        raise ValueError("Aligned build catalog does not match its inputs")
    return target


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
    catalog_limit: int = DEFAULT_CATALOG_LIMIT,
    on_verified_pdf: Callable[[Path, str], object] | None = None,
) -> dict:
    """Verify bytes, deduplicate by SHA, then publish after the isolated build succeeds."""
    if not re.fullmatch(r"[a-f0-9]{64}", pdf_sha256):
        raise ValueError("expected lowercase PDF SHA-256")
    manifest = [
        json.loads(line)
        for line in verified_manifest.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    records = [record for record in manifest if record.get("sha256") == pdf_sha256]
    if source == "cafef":
        record = _select_cafef_record(records, manifest)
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
    source_manifest_path = base / SOURCE_MANIFEST
    current = read_json(source_manifest_path)
    base_source_hash = file_hash(source_manifest_path)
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
        verified_pdf = store.resolve(artifact.storage_key)
        if on_verified_pdf is not None:
            on_verified_pdf(verified_pdf, artifact.sha256)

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

        check_catalog_capacity(current, catalog_limit)
        copy_pinned_bundle(base, staging, base_manifest)
        evidence = build(staging, verified_pdf, pdf_sha256, metadata)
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
            "base_source_manifest_sha256": base_source_hash,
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
