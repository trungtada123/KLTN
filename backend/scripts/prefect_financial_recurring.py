"""Discover CafeF statements and publish verified releases on a daily schedule."""

from __future__ import annotations

import argparse
import json
import re
import secrets
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import mkdtemp
from typing import Literal
from zoneinfo import ZoneInfo

import httpx
from app.contexts.financial.application.report_publication import align_build_catalog
from app.contexts.financial.application.serving_identity import (
    catalog_matches_identity,
    make_serving_identity,
    pinned_json,
    validate_pdf_restore,
    validate_vector_manifest,
)
from app.contexts.ingestion.infrastructure.cafef_reference import cafef_disclosure_reference
from app.contexts.ingestion.infrastructure.financial_pdf_store import MinioPdfStore
from prefect import flow, get_run_logger, task
from prefect.cache_policies import NO_CACHE
from prefect.client.orchestration import get_client
from prefect.exceptions import ObjectNotFound
from prefect.runtime import flow_run
from prefect.schedules import Cron
from pydantic import BaseModel, ConfigDict, NonNegativeInt, PositiveInt
from scripts.financial_etl_scope import COLLECTION_PROFILES, load_issuers
from scripts.prefect_financial_etl import (
    SOURCE_MANIFEST,
    _command,
    _exclusive_run,
    _hash,
    _isolated_path,
    _output,
    _read_json,
    _save_json,
    build_exact_index,
    validate_index,
)

VIETNAM = ZoneInfo("Asia/Ho_Chi_Minh")
AUDIT_DAYS = 90
AUDIT_INTERVAL = timedelta(days=7)
ADMIN_OPERATIONS_TAG = "astrofi-financial-ops-v1"
CATALOG_FACTS = (
    "report_scope", "report_frequency", "fiscal_year", "fiscal_quarter", "period_end",
)
FINAL_JOB_STAGES = ("verified", "served", "superseded", "already_in_catalog")
SCHEMA = """
CREATE TABLE IF NOT EXISTS job (
    ticker TEXT NOT NULL, sha256 TEXT NOT NULL, record TEXT NOT NULL,
    stage TEXT NOT NULL DEFAULT 'ready', attempts INTEGER NOT NULL DEFAULT 0,
    retry_after TEXT, reason TEXT, release TEXT,
    PRIMARY KEY (ticker, sha256)
);
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
PRAGMA user_version = 1;
"""


class ExpectedReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    ticker: str
    report_frequency: Literal["quarterly", "semiannual", "annual"]
    fiscal_year: PositiveInt
    fiscal_quarter: Literal[1, 2, 3, 4] | None = None
    report_scope: Literal["combined", "consolidated", "parent", "separate"] | None = None
    check_after: date


class RecurringConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    qa_root: Path
    archive: Path
    issuer_catalog: Path
    base_bundle: Path
    backend_python: Path
    research_python: Path
    web_case: Path
    reference_release: Path | None = None
    profile: Literal["demo", "pilot", "pilot_extended"] = "pilot"
    credential_env: Path | None = None
    parser_packages: Path | None = None
    prepared_receipts: dict[str, Path] = {}
    expected_reports: tuple[ExpectedReport, ...] = ()
    ocr: str | None = None
    scan_local_identity_ocr: bool = False
    max_identity_rechecks: NonNegativeInt = 6
    activate_command: list[str] | None = None
    serving_state: Path | None = None
    main_start_command: list[str] | None = None
    main_catalog_url: str = "http://127.0.0.1:8000/api/v1/financial-reports"
    catalog_capacity: PositiveInt = 16
    max_documents: PositiveInt = 20
    max_new_ocr: NonNegativeInt = 2
    max_publications: PositiveInt = 3
    recheck_budget: NonNegativeInt = 6
    standard_min_pages: PositiveInt = 30
    parser_poll_seconds: PositiveInt = 120
    collection_timeout: PositiveInt = 600
    publication_timeout: PositiveInt = 1900
    index_timeout: PositiveInt = 300
    verification_timeout: PositiveInt = 900
    activation_timeout: PositiveInt = 600

    @property
    def tickers(self) -> tuple[str, ...]:
        return COLLECTION_PROFILES[self.profile]


def read_config(path: Path) -> RecurringConfig:
    config = RecurringConfig.model_validate(_read_json(path))
    if not config.qa_root.is_absolute() or not config.archive.is_absolute():
        raise ValueError("Recurring ETL requires absolute workspace and archive paths")
    root = config.qa_root.resolve()
    archive = _isolated_path(root, config.archive)
    for name in ("runs", "releases", "artifacts", "preparation", "etl.lock", "recurring.sqlite3"):
        output = _isolated_path(root, root / name)
        if output == archive or output.is_relative_to(archive) or archive.is_relative_to(output):
            raise ValueError("Use an archive separate from recurring ETL state and outputs")
    for required in (
        config.issuer_catalog,
        config.backend_python,
        config.research_python,
        config.web_case,
    ):
        if not required.is_absolute() or not required.is_file():
            raise ValueError(f"Recurring ETL requires an absolute existing {required.name}")
    bundle = config.base_bundle
    if not bundle.is_absolute() or not (bundle / SOURCE_MANIFEST).is_file():
        raise ValueError("Recurring ETL requires a base bundle with a source manifest")
    if _read_json(bundle / "BUNDLE_MANIFEST.json").get("worker_input_accounting"):
        raise ValueError("Use the build catalog as the base bundle")
    if config.reference_release is not None and (
        not config.reference_release.is_absolute() or not config.reference_release.is_file()
    ):
        raise ValueError("The read-only reference release requires an absolute descriptor path")
    for command in (config.activate_command, config.main_start_command):
        if command is not None and (not command or not Path(command[0]).is_absolute()):
            raise ValueError("The release runtime commands require absolute executables")
    if config.activate_command and (
        config.serving_state is None or not config.serving_state.is_absolute()
        or config.serving_state.resolve() == root / "last-verified.json"
    ):
        raise ValueError("Activation requires a separate absolute serving-state receipt path")
    for digest, receipt in config.prepared_receipts.items():
        if (
            not re.fullmatch(r"[a-f0-9]{64}", digest)
            or not receipt.is_absolute()
            or not receipt.is_file()
        ):
            raise ValueError("Use absolute checked preparation receipts keyed by PDF SHA-256")
    load_issuers(config.issuer_catalog, list(config.tickers))
    if any(
        item.ticker not in config.tickers
        or ((item.report_frequency == "quarterly") != (item.fiscal_quarter is not None))
        for item in config.expected_reports
    ):
        raise ValueError("Expected reports must specify a tracked issuer and a compatible period")
    return config.model_copy(
        update={"qa_root": root, "archive": archive, "base_bundle": bundle.resolve()}
    )


def open_state(root: Path) -> sqlite3.Connection:
    db = sqlite3.connect(root / "recurring.sqlite3")
    if db.execute("PRAGMA user_version").fetchone()[0] not in (0, 1):
        db.close()
        raise ValueError("Unsupported recurring ETL state version")
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def get_state(db: sqlite3.Connection, key: str) -> str | None:
    row = db.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def set_state(db: sqlite3.Connection, key: str, value: str) -> None:
    with db:
        db.execute("INSERT OR REPLACE INTO state VALUES (?, ?)", (key, value))


@task(name="Scan CafeF disclosures and verify PDFs", cache_policy=NO_CACHE)
def collect(config: RecurringConfig, run_dir: Path, today: date, audit: bool) -> dict:
    start = today - timedelta(days=AUDIT_DAYS - 1)
    command = [
        str(config.backend_python),
        "-m",
        "scripts.download_financial_disclosures",
        "--issuers",
        str(config.issuer_catalog),
        "--archive",
        str(config.archive),
        "--profile",
        config.profile,
        "--mode",
        "incremental",
        "--start",
        start.isoformat(),
        "--end",
        today.isoformat(),
        "--max-documents",
        str(config.max_documents),
        "--recheck-budget",
        str(config.recheck_budget),
    ]
    if audit:
        command.extend(("--audit-start", start.isoformat()))
    if config.ocr:
        command.extend((
            "--ocr", config.ocr, "--max-identity-rechecks", str(config.max_identity_rechecks),
        ))
    result = _command(command, timeout=config.collection_timeout)
    summary = _output(result, "Recurring CafeF collection")
    _save_json(run_dir / "collection.json", summary)
    if result.returncode not in {0, 1} or "counts" not in summary or "problems" not in summary:
        raise RuntimeError(f"CafeF collection failed (exit {result.returncode})")
    get_run_logger().info("CafeF %s through %s, counts=%s", start, today, summary["counts"])
    return summary


def _reference_catalog(path: Path) -> tuple[str, dict]:
    release = _read_json(path)
    bundle = (path.parent / release["bundle"]).resolve(strict=True)
    index_path = (path.parent / release["exact_index"]).resolve(strict=True)
    manifest_path = bundle / SOURCE_MANIFEST
    manifest_sha = _hash(manifest_path)
    if manifest_sha != release["source_manifest_sha256"] or (
        _hash(index_path) != release["exact_index_sha256"]
    ):
        raise ValueError("Reference financial catalog and index must match their SHA-256 pins")
    documents = _read_json(manifest_path)["documents"]
    index = _read_json(index_path)
    if index["source_manifest_sha256"] != manifest_sha or {
        key: row["sha256"] for key, row in index["documents"].items()
    } != {key: row["pdf_sha256"] for key, row in documents.items()}:
        raise ValueError("Reference financial catalog and index must pin the same PDFs")
    return manifest_sha, documents


def _catalog_matches(config: RecurringConfig) -> dict[tuple[str, str], dict]:
    accepted = _previous_bundle(config) / SOURCE_MANIFEST
    catalogs = []
    if accepted.is_file():
        catalogs.append((_hash(accepted), _read_json(accepted)["documents"]))
    if config.reference_release is not None:
        catalogs.append(_reference_catalog(config.reference_release))
    matches = {}
    conflicting = set()
    for manifest_sha, documents in catalogs:
        entries = {}
        ambiguous = set()
        for doc_id, doc in documents.items():
            disclosure = doc.get("disclosure")
            if not isinstance(disclosure, dict) or not isinstance(doc_id, str):
                continue
            ticker, digest = disclosure.get("ticker"), doc.get("pdf_sha256")
            if ticker not in config.tickers or not isinstance(digest, str) or not re.fullmatch(
                r"[a-f0-9]{64}", digest,
            ):
                continue
            scope, year = disclosure.get("report_scope"), disclosure.get("fiscal_year")
            frequency, quarter = disclosure.get("report_frequency"), disclosure.get("fiscal_quarter")
            if scope not in ("combined", "consolidated", "parent", "separate") or (
                type(year) is not int or not 1900 <= year <= 2100
            ) or frequency not in ("quarterly", "semiannual", "annual"):
                continue
            if frequency == "quarterly" and (
                type(quarter) is not int or quarter not in (1, 2, 3, 4)
            ):
                continue
            key = ticker, digest
            if key in entries:
                ambiguous.add(key)
                continue
            entries[key] = {
                "document_id": doc_id, "catalog_manifest_sha256": manifest_sha,
                "matched_catalog": "approved", "disclosure": disclosure,
            }
        for key, entry in entries.items():
            if key in ambiguous or key in conflicting:
                continue
            previous = matches.get(key)
            if previous and any(
                previous["disclosure"].get(field) != entry["disclosure"].get(field)
                for field in CATALOG_FACTS
            ):
                conflicting.add(key)
                matches.pop(key)
            else:
                matches[key] = entry
    return matches


def _registered_job(row: dict, match: dict) -> dict:
    disclosure = match["disclosure"]
    facts = {name: disclosure.get(name) for name in CATALOG_FACTS}
    ticker = row["ticker"]
    reference = cafef_disclosure_reference(disclosure.get("canonical_url"), ticker)
    name = disclosure.get("company_name") or row.get("issuer_name") or ticker
    evidence = {"company": {"value": name, "page": None}}
    if facts["period_end"]:
        evidence["period"] = {"value": facts["period_end"], "page": None}
    elif facts["report_frequency"] == "quarterly":
        evidence["period"] = {
            "value": f"{facts['fiscal_year']}-Q{facts['fiscal_quarter']}", "page": None,
        }
    evidence["scope"] = {"value": facts["report_scope"], "page": None}
    for source in (disclosure, row):
        witnessed = source.get("identity_evidence")
        if not isinstance(witnessed, dict):
            continue
        for key, item in evidence.items():
            proof = witnessed.get(key)
            if isinstance(proof, dict) and proof.get("value") == item["value"] and (
                type(proof.get("page")) is int and proof["page"] > 0
            ):
                item["page"] = proof["page"]
    return {
        **row, **facts,
        **{key: match[key] for key in (
            "document_id", "catalog_manifest_sha256", "matched_catalog",
        )},
        "title": disclosure.get("display_name") or row.get("title"),
        "disclosure_page_url": reference[0] if reference else row.get("disclosure_page_url"),
        "identity_evidence": evidence,
    }


def sync_jobs(db: sqlite3.Connection, config: RecurringConfig) -> int:
    manifest = config.archive / "manifest.jsonl"
    if not manifest.is_file():
        return 0
    selected: dict[tuple[str, str], dict] = {}
    disclosure_pages: dict[tuple[str, str], set[str]] = {}
    for line in manifest.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        ticker, digest = row.get("ticker"), row.get("sha256", "")
        if (
            row.get("current") is not True
            or ticker not in config.tickers
            or not re.fullmatch(r"[a-f0-9]{64}", digest or "")
            or row.get("status") not in {"verified", "review"}
        ):
            continue
        key = ticker, digest
        metadata = row.get("metadata")
        if isinstance(metadata, dict) and metadata.get("channel") == "issuer":
            reference = cafef_disclosure_reference(row.get("source_page_url"), ticker)
            if reference is not None and metadata.get("disclosure_id") == reference[1]:
                disclosure_pages.setdefault(key, set()).add(reference[0])
        previous = selected.get(key)
        verified = row.get("verification") == row["status"] == "verified"
        if previous is None or (verified and (
            previous.get("verification") != "verified"
            or row.get("period_end") or not previous.get("period_end")
        )):
            selected[key] = row
    matches = _catalog_matches(config) if selected else {}
    with db:
        # Unprocessed old revisions are retained in the collector manifest. Only
        # the current verified version is eligible for a new catalog attempt.
        existing = db.execute(
            "SELECT ticker, sha256 FROM job WHERE stage NOT IN ('verified','served','superseded')"
        )
        for job in existing.fetchall():
            if tuple(job) not in selected:
                db.execute(
                    "UPDATE job SET stage='superseded' WHERE ticker=? AND sha256=?", tuple(job)
                )
        added = 0
        for (ticker, digest), row in selected.items():
            pages = disclosure_pages.get((ticker, digest))
            if pages is not None and len(pages) == 1:
                row = {**row, "disclosure_page_url": next(iter(pages))}
            stage = (
                "ready"
                if row.get("verification") == row["status"] == "verified"
                else "waiting_review"
            )
            if match := matches.get((ticker, digest)):
                row = _registered_job(row, match)
                stage = "already_in_catalog"
            saved = db.execute(
                "INSERT OR IGNORE INTO job(ticker,sha256,record,stage) VALUES (?,?,?,?)",
                (ticker, digest, json.dumps(row), stage),
            )
            added += saved.rowcount
            db.execute(
                """UPDATE job SET record=?, stage=CASE
                   WHEN stage IN ('waiting_review','superseded','already_in_catalog')
                   OR ? IN ('waiting_review','already_in_catalog') THEN ?
                   ELSE stage END,
                   reason=CASE WHEN ?='already_in_catalog' THEN NULL ELSE reason END
                   WHERE ticker=? AND sha256=? AND stage NOT IN ('verified','served')""",
                (json.dumps(row), stage, stage, stage, ticker, digest),
            )
    return added


def next_jobs(db: sqlite3.Connection, now: datetime) -> list[sqlite3.Row]:
    return db.execute(
        """SELECT * FROM job
           WHERE stage IN ('ready','pending_capacity','ocr_submitted','prepared','indexed')
           AND (retry_after IS NULL OR retry_after <= ?)
           ORDER BY attempts, json_extract(record,'$.observed_at'), ticker, sha256""",
        (now.isoformat(),),
    ).fetchall()


def publication_jobs(config: RecurringConfig, db: sqlite3.Connection, now: datetime):
    jobs = next_jobs(db, now)
    # Give retained work a chance even if more fresh PDFs are queued than the
    # OCR provider or this machine can process today.
    jobs.sort(
        key=lambda job: (
            job["stage"] not in {"prepared", "indexed", "ocr_submitted"}
            and job["sha256"] not in config.prepared_receipts
        )
    )
    return jobs[: config.max_publications]


def watch_expected_reports(config, db, today, collection):
    if not config.expected_reports:
        return []
    discovered = [
        json.loads(row[0])
        for row in db.execute(
            "SELECT record FROM job WHERE stage NOT IN ('waiting_review','superseded')",
        )
    ]
    recent = collection.get("discovery", {})
    fields = ("ticker", "report_frequency", "fiscal_year", "fiscal_quarter", "report_scope")
    pending = []
    for item in config.expected_reports:
        wanted = item.model_dump(mode="json")
        if item.check_after > today or any(
            all(
                wanted[key] == row.get(key) or (key == "report_scope" and wanted[key] is None)
                for key in fields
            )
            for row in discovered
        ):
            continue
        issuer = recent.get("channels", {}).get(f"issuer:{item.ticker}", {})
        complete = issuer.get("complete") is True
        pending.append(
            {
                **wanted,
                "source": "CafeF",
                "checked_through": issuer.get("cursor_after"),
                "status": "not_found_on_scanned_source" if complete else "scan_incomplete",
            }
        )
    return pending


def defer(db: sqlite3.Connection, job: sqlite3.Row, now: datetime, reason: str) -> None:
    retry = now + timedelta(minutes=min(6 * 60, 15 * 2 ** min(job["attempts"], 5)))
    with db:
        db.execute(
            "UPDATE job SET attempts=attempts+1, retry_after=?, reason=? "
            "WHERE ticker=? AND sha256=?",
            (retry.isoformat(), reason, job["ticker"], job["sha256"]),
        )


def checkpoint(
    db: sqlite3.Connection, job: sqlite3.Row, stage: str, *, reason=None, release=None
) -> None:
    with db:
        db.execute(
            "UPDATE job SET stage=?, reason=?, release=COALESCE(?, release) "
            "WHERE ticker=? AND sha256=?",
            (stage, reason, release, job["ticker"], job["sha256"]),
        )


def _previous_bundle(config: RecurringConfig) -> Path:
    pointer = config.qa_root / "last-verified.json"
    if not pointer.is_file():
        return config.base_bundle
    from scripts.verify_financial_etl_web import validate_pair

    release = _read_json(pointer)
    bundle, _, _ = validate_pair(release)
    if bundle != config.base_bundle:
        _isolated_path(config.qa_root / "releases", bundle, existing=True)
    return bundle


def accepted_bundle(config: RecurringConfig) -> Path:
    base = _previous_bundle(config)
    if config.reference_release is None:
        return base
    _, documents = _reference_catalog(config.reference_release)
    descriptor = _read_json(config.reference_release)
    serving = (config.reference_release.parent / descriptor["bundle"]).resolve(strict=True)
    releases = _isolated_path(config.qa_root, config.qa_root / "releases")
    return align_build_catalog(base, serving, documents, releases)


@task(name="Prepare and publish a financial PDF", cache_policy=NO_CACHE)
def publish(config: RecurringConfig, run_dir: Path, base: Path, row: dict, allow_ocr: bool) -> dict:
    command = [
        str(config.backend_python),
        "-m",
        "scripts.publish_financial_report",
        "--source",
        "cafef",
        "--verified-manifest",
        str(config.archive / "manifest.jsonl"),
        "--workspace-root",
        str(config.archive),
        "--artifact-root",
        str(config.qa_root / "artifacts"),
        "--releases-root",
        str(config.qa_root / "releases"),
        "--base-bundle",
        str(base),
        "--research-python",
        str(config.research_python),
        "--preparation-root",
        str(config.qa_root / "preparation"),
        "--pdf-sha256",
        row["sha256"],
        "--catalog-limit",
        str(config.catalog_capacity),
        "--standard-min-pages",
        str(config.standard_min_pages),
        "--parser-poll-seconds",
        str(config.parser_poll_seconds),
        "--build-timeout-seconds",
        str(max(1, config.publication_timeout - 30)),
    ]
    existing = config.prepared_receipts.get(row["sha256"])
    if existing:
        command.extend(("--prepared-receipt", str(existing)))
    else:
        command.extend(("--resume-preparation", "--run-parser"))
        if not allow_ocr:
            command.append("--reuse-preparation-only")
    for flag, path in (
        ("--credential-env", config.credential_env),
        ("--parser-packages", config.parser_packages),
    ):
        if path:
            command.extend((flag, str(path)))
    result = _command(command, timeout=config.publication_timeout)
    receipt = _output(result, "Recurring catalog publication")
    _save_json(run_dir / "publication.json", receipt)
    get_run_logger().info(
        "%s %s, parser submissions: %s",
        row["ticker"],
        receipt.get("status"),
        receipt.get("parser_calls_this_run"),
    )
    if result.returncode:
        if receipt.get("status") not in {
            "PENDING_CAPACITY",
            "OCR_PENDING",
            "OCR_SUBMISSION_UNKNOWN",
            "OCR_PROVIDER_BILLING",
            "OCR_BUDGET",
            "PREPARATION_REVIEW",
            "BUILD_FAILED",
            "BUILD_TIMEOUT",
            "PUBLISH_FAILED",
        }:
            raise RuntimeError(
                f"Catalog publication failed (exit {result.returncode}); inspect preparation"
            )
    elif receipt.get("pdf_sha256") != row["sha256"] or receipt.get("status") not in {
        "PUBLISHED",
        "REUSED",
    }:
        raise ValueError("Publication receipt does not identify the requested PDF")
    return receipt


def sync_candidate_pdfs(work: Path, index: Path, receipt: dict, pdf_sha256: str) -> None:
    store = MinioPdfStore.from_env()
    if store is None:
        return
    bundle = Path(receipt["bundle"]).resolve(strict=True)
    validate_index(bundle, index, receipt["document_id"], pdf_sha256)
    inventory, receipts = store.sync_release(bundle, index)
    _save_json(work / "minio-sync.json", {"inventory": inventory, "puts": receipts})


def _restore_candidate_pdfs(
    store: MinioPdfStore, config: RecurringConfig, work: Path, release: dict,
) -> None:
    releases = _isolated_path(config.qa_root, config.qa_root / "releases")
    releases.mkdir(parents=True, exist_ok=True)
    staging = Path(mkdtemp(prefix="restored-", dir=releases))
    report = work / "minio-restore.json"
    index = Path(release["exact_index"])
    source_hash = release["source_manifest_sha256"]
    index_hash = release["exact_index_sha256"]
    pins = {"source_manifest_sha256": source_hash, "exact_index_sha256": index_hash}
    try:
        restored_bundle, inventory, receipts = store.restore_release(
            Path(release["bundle"]), index, staging,
        )
        restored_bundle = restored_bundle.resolve(strict=True)
        if not restored_bundle.is_relative_to(staging):
            raise ValueError("Restored PDF bundle escaped its staging directory")
        restored_hash = validate_index(
            restored_bundle, index, release["document_id"], release["pdf_sha256"],
        )
        if restored_hash != source_hash or _hash(index) != index_hash:
            raise ValueError("Financial release changed during MinIO restore")
    except (OSError, ValueError) as error:
        _save_json(report, {
            **pins, "status": "failed", "staging": str(staging), "error": str(error),
        })
        raise
    inventory_path = work / "minio-pdf-inventory.json"
    _save_json(inventory_path, inventory)
    inventory_hash = _hash(inventory_path)
    _save_json(report, {
        **pins, "status": "passed", "bundle": str(restored_bundle),
        "inventory_sha256": inventory_hash, "gets": receipts,
    })
    release["bundle"] = str(restored_bundle)
    release["pdf_storage"] = {
        "backend": "minio",
        "inventory": str(inventory_path),
        "inventory_sha256": inventory_hash,
        "restore_receipt": str(report),
        "restore_receipt_sha256": _hash(report),
    }


@task(name="Check the release and its sources on QA web", cache_policy=NO_CACHE)
def verify_release(
    config: RecurringConfig, work: Path, index: Path, receipt: dict, row: dict, base: Path
) -> dict:
    bundle = Path(receipt["bundle"]).resolve(strict=True)
    if bundle != base:
        _isolated_path(config.qa_root / "releases", bundle, existing=True)
    original = _read_json(base / SOURCE_MANIFEST)["documents"]
    current = _read_json(bundle / SOURCE_MANIFEST)["documents"]
    if any(current.get(key) != entry for key, entry in original.items()):
        raise ValueError("New catalog lost a previously verified document")
    if config.reference_release is not None:
        _, served_documents = _reference_catalog(config.reference_release)
        if any(current.get(key, {}).get("pdf_sha256") != entry["pdf_sha256"]
               for key, entry in served_documents.items()):
            raise ValueError("New catalog lost a PDF from the serving release")
    release = {
        "run_id": str(flow_run.id),
        "bundle": str(bundle),
        "document_id": receipt["document_id"],
        "ticker": row["ticker"],
        "pdf_sha256": row["sha256"],
        "source_manifest_sha256": validate_index(
            bundle, index, receipt["document_id"], row["sha256"]
        ),
        "base_manifest_sha256": _hash(base / SOURCE_MANIFEST),
        "exact_index": str(index),
        "exact_index_sha256": _hash(index),
        "publication_status": receipt["status"],
        "parser_calls_this_run": receipt["parser_calls_this_run"],
        "disclosure": {
            k: row.get(k)
            for k in (
                "ticker",
                "fiscal_year",
                "fiscal_quarter",
                "report_scope",
                "report_frequency",
                "period_end",
            )
        },
    }
    if (store := MinioPdfStore.from_env(read_only=True)) is not None:
        _restore_candidate_pdfs(store, config, work, release)
    descriptor = work / "release.json"
    _save_json(descriptor, release)
    result = _command(
        [
            str(config.backend_python),
            "-m",
            "scripts.verify_financial_etl_web",
            "--case",
            str(config.web_case),
            "--recurring",
            str(descriptor),
        ],
        timeout=config.verification_timeout,
    )
    evidence_path = work / "web-evidence.json"
    if result.returncode or not evidence_path.is_file():
        raise RuntimeError("Isolated web verification failed; inspect web-evidence.json")
    evidence = _read_json(evidence_path)
    keys = ("run_id", "document_id", "pdf_sha256", "source_manifest_sha256", "exact_index_sha256")
    if evidence.get("status") != "passed" or any(evidence.get(key) != release[key] for key in keys):
        raise ValueError("Web verification receipt belongs to a different release")
    if (storage := release.get("pdf_storage")) and (
        evidence.get("bundle") != release["bundle"]
        or evidence.get("pdf_inventory_sha256") != storage["inventory_sha256"]
    ):
        raise ValueError("Web verification receipt must attest the restored MinIO bundle")
    release["web_evidence"] = str(evidence_path)
    if _hash(accepted_bundle(config) / SOURCE_MANIFEST) != release["base_manifest_sha256"]:
        raise ValueError("Verified catalog base changed during publication")
    _save_json(config.qa_root / "last-verified.json", release)
    get_run_logger().info(
        "Verified %s PDF and QA web source for release %s",
        row["ticker"],
        release["source_manifest_sha256"],
    )
    return release


def process_jobs(
    config: RecurringConfig, db: sqlite3.Connection, run_dir: Path, now: datetime, summary: dict
) -> None:
    for job in publication_jobs(config, db, now):
        row = json.loads(job["record"])
        try:
            base = accepted_bundle(config)
            documents = _read_json(base / SOURCE_MANIFEST)["documents"]
            existing = next(
                (key for key, entry in documents.items() if entry["pdf_sha256"] == job["sha256"]),
                None,
            )
            if existing:
                checkpoint(db, job, "verified")
                continue
            if len(documents) >= config.catalog_capacity:
                checkpoint(
                    db, job, "pending_capacity", reason="Catalog capacity reached before OCR"
                )
                continue
            work = run_dir / f"{job['ticker']}-{job['sha256']}"
            work.mkdir()
            # A failed attempt can still have submitted work. Budget its potential
            # submission before running the subprocess, then reconcile a receipt.
            allow_ocr = summary["ocr_budget_used"] < config.max_new_ocr and not summary.get(
                "ocr_new_requests_paused"
            )
            summary["ocr_budget_used"] += int(allow_ocr)
            receipt = publish(config, work, base, row, allow_ocr)
            calls = receipt.get("parser_calls_this_run")
            if calls is None:
                summary["unconfirmed_parser_calls"] += int(allow_ocr)
            else:
                if type(calls) is not int or not 0 <= calls <= int(allow_ocr):
                    raise ValueError(
                        "Publication receipt exceeded the allowed number of OCR submissions"
                    )
                summary["parser_calls_from_receipts"] += calls
                summary["ocr_budget_used"] += calls - int(allow_ocr)
            status = receipt["status"]
            if status == "OCR_BUDGET":
                summary["deferred_ocr"] += 1
                defer(db, job, now, status)
                continue
            if status == "PENDING_CAPACITY":
                checkpoint(db, job, "pending_capacity", reason=status)
                continue
            if status == "OCR_PENDING":
                code = receipt.get("code")
                reason = f"{status}: {code}" if code else status
                checkpoint(
                    db, job, "ocr_submitted", reason=reason, release=str(work / "publication.json")
                )
                defer(db, job, now, reason)
                continue
            if status == "OCR_PROVIDER_BILLING":
                summary["ocr_new_requests_paused"] = "PARSER_HTTP_402"
            if status in {
                "OCR_SUBMISSION_UNKNOWN",
                "OCR_PROVIDER_BILLING",
                "PREPARATION_REVIEW",
                "BUILD_FAILED",
                "BUILD_TIMEOUT",
                "PUBLISH_FAILED",
            }:
                # Keep the publisher's receipt authoritative. A reconciliation or
                # a successful rebuild can unblock the same digest next run.
                detail = receipt.get("code") or receipt.get("type") or "see publication receipt"
                raise RuntimeError(f"{status}: {detail}")
            index = None
            if job["stage"] == "indexed" and job["release"]:
                try:
                    snapshot = json.loads(job["release"])
                    saved_index = _isolated_path(
                        config.qa_root / "runs",
                        Path(snapshot["path"]),
                        existing=True,
                    )
                    if _hash(saved_index) != snapshot["sha256"]:
                        raise ValueError("Saved exact index differs from its recorded hash")
                    validate_index(
                        Path(receipt["bundle"]).resolve(strict=True),
                        saved_index,
                        receipt["document_id"],
                        row["sha256"],
                    )
                except (OSError, ValueError, KeyError, TypeError):
                    pass
                else:
                    index = saved_index
            if index is None:
                checkpoint(db, job, "prepared", release=str(work / "publication.json"))
                index = build_exact_index(config, work, receipt)
                checkpoint(
                    db,
                    job,
                    "indexed",
                    release=json.dumps(
                        {
                            "path": str(index),
                            "sha256": _hash(index),
                        }
                    ),
                )
            sync_candidate_pdfs(work, index, receipt, row["sha256"])
            release = verify_release(config, work, index, receipt, row, base)
            checkpoint(db, job, "verified", release=release["source_manifest_sha256"])
            summary["verified"].append(
                {
                    "ticker": job["ticker"],
                    "sha256": job["sha256"],
                    "document_id": release["document_id"],
                }
            )
        except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as error:
            reason = (
                str(error)
                if isinstance(error, (RuntimeError, ValueError))
                else type(error).__name__
            )
            defer(db, job, now, reason)
            summary["errors"].append(
                {"ticker": job["ticker"], "sha256": job["sha256"], "reason": reason}
            )


def _require_minio_verified_candidate(config: RecurringConfig, release: dict) -> None:
    storage = release.get("pdf_storage") or {}
    if storage.get("backend") != "minio":
        raise ValueError("Selected financial candidate has no verified MinIO restore")
    proofs = {}
    for role in ("inventory", "restore_receipt"):
        path = _isolated_path(config.qa_root, config.qa_root / storage[role], existing=True)
        try:
            proofs[role] = pinned_json(path, storage[f"{role}_sha256"])
        except ValueError as error:
            raise ValueError("Financial candidate MinIO proof hash mismatch") from error
    bundle = Path(release["bundle"])
    restored = proofs["restore_receipt"].get("bundle")
    if not isinstance(restored, str) or (bundle.parent / restored).resolve() != bundle.resolve():
        raise ValueError("Financial candidate MinIO proof belongs to another release")
    documents = _read_json(bundle / SOURCE_MANIFEST)["documents"]
    validate_pdf_restore(
        proofs["inventory"], proofs["restore_receipt"], storage["inventory_sha256"],
        release["source_manifest_sha256"], release["exact_index_sha256"],
        {key: entry["pdf_sha256"] for key, entry in documents.items()},
    )


def activate(config: RecurringConfig, db: sqlite3.Connection, summary: dict) -> None:
    path = config.qa_root / "last-verified.json"
    if not config.activate_command or not path.is_file():
        return
    if config.serving_state is None or config.serving_state.resolve() == path.resolve():
        raise ValueError("Activation requires a separate serving-state receipt")
    release = _read_json(path)
    if release.get("pdf_storage") or MinioPdfStore.from_env(read_only=True) is not None:
        _require_minio_verified_candidate(config, release)
    digest = release["source_manifest_sha256"]
    documents = _read_json(Path(release["bundle"]) / SOURCE_MANIFEST)["documents"]
    pins = {key: entry["pdf_sha256"] for key, entry in documents.items()}
    serving = release.get("serving", {})
    identity = make_serving_identity(
        digest, release["exact_index_sha256"], pins,
        release_id=serving.get("release_id"), vector_backend=serving.get("vector_backend", "faiss"),
        shadow_backend=serving.get("shadow_backend"),
        vector_collection=serving.get("vector_collection"),
        vector_manifest_sha256=serving.get("vector_manifest_sha256"),
    )
    if identity["shadow_backend"]:
        vector_path = path.parent / serving["vector_manifest"]
        actual_collection = validate_vector_manifest(
            vector_path, identity["vector_manifest_sha256"], Path(release["bundle"]),
            digest, release["exact_index_sha256"], pins,
        )
        if actual_collection != identity["vector_collection"]:
            raise ValueError("Candidate vector collection differs from the verified manifest")

    def catalog():
        response = httpx.get(
            config.main_catalog_url,
            headers={"X-Conversation-Key": secrets.token_hex(32)},
            timeout=10,
            trust_env=False,
        )
        response.raise_for_status()
        return response.json()

    try:
        current = catalog()
    except httpx.ConnectError:
        if config.main_start_command is None:
            raise
        start_main(config)
        current = catalog()
    if not catalog_matches_identity(current, identity, pins):
        served = current.get("catalog_release", {})
        for key, field in (
            ("activated_manifest", "source_manifest_sha256"),
            ("activated_exact_index", "exact_index_sha256"),
            ("activated_serving_sha256", "serving_sha256"),
        ):
            if (previous := get_state(db, key)) and served.get(field) != previous:
                raise ValueError(
                    "Main web reverted or changed outside recurring ETL; review before activation"
                )

    # The manager must run the smoke even when a prior activation left this API running.
    started_at = datetime.now(VIETNAM)
    result = _command([*config.activate_command, str(path)], timeout=config.activation_timeout)
    if result.returncode:
        raise RuntimeError(f"Serving activation failed (exit {result.returncode})")
    live = catalog()
    if not catalog_matches_identity(live, identity, pins) or live.get("worker_startup") != "ready":
        raise ValueError("Main API did not confirm the activated financial release")
    serving_receipt = _read_json(config.serving_state).get("serving_receipt") or {}
    instance = live["catalog_release"].get("serving_instance")
    confirmed_at = serving_receipt.get("confirmed_at")
    if (
        not instance or serving_receipt.get("status") != "serving_confirmed"
        or serving_receipt.get("identity") != identity
        or serving_receipt.get("serving_instance") != instance
        or serving_receipt.get("smoke", {}).get("status") != "passed"
        or not confirmed_at or datetime.fromisoformat(confirmed_at) < started_at
    ):
        raise ValueError("Main API has no fresh serving smoke receipt for its current instance")
    with db:
        db.executemany("INSERT OR REPLACE INTO state VALUES (?, ?)", (
            ("activated_manifest", digest),
            ("activated_exact_index", release["exact_index_sha256"]),
            ("activated_serving_sha256", identity["serving_sha256"]),
            ("activated_at", confirmed_at),
        ))
        for entry in documents.values():
            db.execute(
                "UPDATE job SET stage='served' WHERE stage='verified' AND sha256=?",
                (entry["pdf_sha256"],),
            )
    summary["served_manifest"] = digest
    summary["served_identity"] = identity["serving_sha256"]
    summary["served_confirmed_at"] = confirmed_at


def start_main(config: RecurringConfig) -> None:
    if config.main_start_command:
        result = _command(config.main_start_command, timeout=config.activation_timeout)
        if result.returncode:
            raise RuntimeError(f"Managed main backend start failed (exit {result.returncode})")


@flow(name="financial-etl-recurring")
def recurring_etl(config_path: str, scan_only: bool = False) -> dict:
    logger = get_run_logger()
    config = read_config(Path(config_path))
    now = datetime.now(VIETNAM)
    today = now.date()
    with _exclusive_run(config.qa_root), closing(open_state(config.qa_root)) as db:
        run_dir = _isolated_path(config.qa_root, config.qa_root / "runs" / str(flow_run.id))
        if run_dir.exists():
            run_dir = Path(mkdtemp(prefix="attempt-", dir=run_dir))
        else:
            run_dir.mkdir(parents=True)
        last_audit = get_state(db, "last_full_audit")
        audit = last_audit is None or today - date.fromisoformat(last_audit) >= AUDIT_INTERVAL
        summary = {
            "run_date": today.isoformat(),
            "run_started_at": now.isoformat(),
            "tickers": config.tickers,
            "audit_due": audit,
            "scan_only": scan_only,
            "verified": [],
            "errors": [],
            "ocr_budget_used": 0,
            "parser_calls_from_receipts": 0,
            "unconfirmed_parser_calls": 0,
            "deferred_ocr": 0,
        }
        started = time.monotonic()
        try:
            scheduled_day = flow_run.scheduled_start_time.astimezone(VIETNAM).date()
            if (
                not scan_only and scheduled_day < today
                and get_state(db, "last_completed_pipeline") == today.isoformat()
            ):
                summary["coalesced"] = {
                    "scheduled_date": scheduled_day.isoformat(),
                    "covered_through": today.isoformat(),
                }
                return summary
            try:
                # The operator scan can read covers using local OCR when enabled.
                # Paid parsing and activation are handled only after collection.
                collection_config = (
                    config.model_copy(update={"ocr": None})
                    if scan_only and not config.scan_local_identity_ocr else config
                )
                summary["collection"] = collection = collect(
                    collection_config, run_dir, today, audit,
                )
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
                summary["errors"].append({"stage": "collect", "reason": str(error)})
            else:
                if audit and collection.get("discovery", {}).get("audit_complete") is True:
                    set_state(db, "last_full_audit", today.isoformat())
            summary["new_jobs"] = sync_jobs(db, config)
            logger.info("%s new PDF jobs for %s", summary["new_jobs"], ", ".join(config.tickers))
            if not scan_only:
                process_jobs(config, db, run_dir, now, summary)
                activate(config, db, summary)
        except (
            OSError,
            RuntimeError,
            ValueError,
            KeyError,
            subprocess.SubprocessError,
            httpx.HTTPError,
        ) as error:
            summary["errors"].append({"reason": str(error)})
            raise
        finally:
            summary["run_finished_at"] = datetime.now(VIETNAM).isoformat()
            summary["elapsed_seconds"] = round(time.monotonic() - started, 1)
            summary["queue"] = dict(db.execute("SELECT stage, COUNT(*) FROM job GROUP BY stage"))
            pending = db.execute(
                """SELECT ticker, sha256, stage, attempts, retry_after, reason,
                          json_extract(record, '$.observed_at') AS observed_at
                   FROM job WHERE stage NOT IN (?,?,?,?)
                   ORDER BY observed_at, ticker, sha256""",
                FINAL_JOB_STAGES,
            ).fetchall()
            summary["oldest_pending"] = pending[0]["observed_at"] if pending else None
            summary["pending_pdfs"] = [dict(job) for job in pending]
            summary["existing_reports"] = [
                {
                    **{key: row.get(key) for key in (
                        "ticker", "sha256", "title", "observed_at", "document_id", "matched_catalog",
                        "catalog_manifest_sha256", "identity_evidence", "verification_method",
                    )},
                    "source_page_url": row.get("disclosure_page_url") or row.get("source_page_url"),
                }
                for (record,) in db.execute(
                    """SELECT record FROM job WHERE stage='already_in_catalog'
                       ORDER BY json_extract(record, '$.observed_at') DESC, ticker, sha256 LIMIT 20""",
                )
                for row in (json.loads(record),)
            ]
            collection = summary.get("collection", {})
            summary["expected_reports_pending"] = watch_expected_reports(
                config,
                db,
                today,
                collection,
            )
            recheck = collection.get("recheck") or {}
            if summary.get("coalesced"):
                summary["status"] = "coalesced"
            elif (
                summary["errors"]
                or collection.get("problems")
                or collection.get("discovery", {}).get("complete") is not True
            ):
                summary["status"] = "incomplete"
            elif summary["verified"]:
                summary["status"] = "verified"
            elif (
                any(stage not in FINAL_JOB_STAGES for stage in summary["queue"])
                or any(
                    collection.get("inventory", {}).get(key)
                    for key in ("pending", "retry", "invalid_local")
                )
                or any(recheck.get(key) for key in ("waiting", "deferred"))
            ):
                summary["status"] = "work_pending"
            else:
                summary["status"] = "no_new_reports"
            _save_json(run_dir / "summary.json", summary)
            # Readers only see a finished receipt; an interrupted run retains the previous one.
            _save_json(_isolated_path(config.qa_root, config.qa_root / "latest.json"), summary)
            logger.info(
                "Recurring ETL %s. Run summary: %s", summary["status"], run_dir / "summary.json"
            )
        if summary["status"] == "incomplete":
            raise RuntimeError(
                "Some CafeF or publication work remains incomplete; read summary.json"
            )
        if not scan_only:
            set_state(db, "last_completed_pipeline", today.isoformat())
        return summary


def initial_schedules(name: str, enabled: bool) -> list | None:
    if not enabled:
        return None
    with get_client(sync_client=True) as client:
        try:
            deployment = client.read_deployment_by_name(f"{recurring_etl.name}/{name}")
        except ObjectNotFound:
            deployment = None
    # Omit schedules on redeployment so Prefect preserves the operator's changes.
    if deployment is not None and deployment.schedules:
        return None
    return [Cron("0 20 * * *", timezone=str(VIETNAM), slug="daily-20h-vietnam")]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("serve", "run"))
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--name", default="daily")
    parser.add_argument(
        "--schedule", action="store_true", help="Enable the regular 20:00 Vietnam schedule"
    )
    args = parser.parse_args()
    path = args.config.resolve(strict=True)
    config = read_config(path)
    if args.action == "serve":
        try:
            start_main(config)
        except (RuntimeError, OSError, subprocess.SubprocessError):
            print(
                "Main API recovery is pending. The collection runner will still start.",
                file=sys.stderr,
                flush=True,
            )
        recurring_etl.serve(
            name=args.name,
            parameters={"config_path": str(path)},
            schedules=initial_schedules(args.name, args.schedule),
            tags=[ADMIN_OPERATIONS_TAG],
            global_limit=1,
            limit=1,
            pause_on_shutdown=False,
        )
    else:
        recurring_etl(str(path))


if __name__ == "__main__":
    main()
