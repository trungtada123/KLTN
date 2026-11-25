"""Discover and verify new CafeF financial PDFs into a local raw archive."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import time
from collections import Counter
from collections.abc import Callable
from contextlib import closing, contextmanager
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx
import pymupdf
from app.contexts.ingestion.infrastructure.cafef_discovery import CafeFDiscovery, checked_pdf_url
from app.contexts.ingestion.infrastructure.cafef_http import RequestPacing, retry_after, retry_get
from app.contexts.ingestion.infrastructure.cafef_pdf import (
    IDENTITY_VERSION,
    LOCAL_OCR_METHOD,
    fold,
    inspect_report,
)
from app.contexts.ingestion.infrastructure.cafef_reference import cafef_disclosure_reference
from scripts.financial_etl_scope import COLLECTION_PROFILES, load_issuers

VIETNAM = ZoneInfo("Asia/Ho_Chi_Minh")
DISCLOSURE_METHOD = "cafef_disclosure"
SCHEMA = """
CREATE TABLE IF NOT EXISTS cursor (
    channel TEXT PRIMARY KEY, through TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS candidate (
    identity TEXT PRIMARY KEY, ticker TEXT NOT NULL, provenance TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', sha256 TEXT, facts TEXT, error TEXT
);
CREATE TABLE IF NOT EXISTS retry (
    identity TEXT PRIMARY KEY REFERENCES candidate(identity),
    attempts INTEGER NOT NULL, after TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS issuer_attempt (
    ticker TEXT PRIMARY KEY, attempted_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS issuer_enrollment (
    ticker TEXT PRIMARY KEY, scan_from TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS revision (
    identity TEXT NOT NULL, sha256 TEXT NOT NULL, snapshot TEXT NOT NULL,
    PRIMARY KEY(identity, sha256)
);
CREATE TABLE IF NOT EXISTS source_observation (
    id INTEGER PRIMARY KEY, identity TEXT NOT NULL REFERENCES candidate(identity),
    observed_at TEXT, provenance TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS source_observation_identity_id
    ON source_observation(identity, id DESC);
CREATE TABLE IF NOT EXISTS recheck_attempt (
    url TEXT PRIMARY KEY, attempted_at TEXT NOT NULL
);
"""


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, default=str, sort_keys=True)


def _discover(db, channel, start, end, fetch, issuers, advance):
    for result in fetch(start, end):
        if result.ticker not in issuers:
            continue
        record = asdict(result)
        identity = hashlib.sha256(_encoded(
            [result.source_identity, result.attachment_url]
        ).encode()).hexdigest()
        provenance = _encoded(record)
        inserted = db.execute(
            """INSERT OR IGNORE INTO candidate(identity,ticker,provenance)
               VALUES (?,?,?)""",
            (identity, result.ticker, provenance),
        ).rowcount
        if inserted:
            _record_observation(db, identity, datetime.now(VIETNAM).isoformat(), provenance)
        else:
            original = db.execute(
                "SELECT ticker, provenance FROM candidate WHERE identity=?", (identity,),
            ).fetchone()
            if original["ticker"] != result.ticker:
                continue
            latest = _latest_observation(db, identity)
            previous = latest["provenance"] if latest else original["provenance"]
            if provenance != previous and _source_facts(provenance) != _source_facts(previous):
                if not latest:
                    _record_observation(db, identity, None, previous)
                _record_observation(db, identity, datetime.now(VIETNAM).isoformat(), provenance)
    if advance:
        db.execute(
            """INSERT INTO cursor VALUES (?,?)
               ON CONFLICT(channel) DO UPDATE SET through=max(through,excluded.through)""",
            (channel, end.isoformat()),
        )


def _interval(db, channel, batch_start, batch_end, mode, overlap):
    if mode == "backfill":
        return batch_start, batch_end
    row = db.execute("SELECT through FROM cursor WHERE channel=?", (channel,)).fetchone()
    if channel.startswith("issuer:"):
        enrolled = db.execute(
            "SELECT scan_from FROM issuer_enrollment WHERE ticker=?",
            (channel.removeprefix("issuer:"),),
        ).fetchone()
        if enrolled and not row:
            return min(batch_start, date.fromisoformat(enrolled[0])), batch_end
    first = batch_start
    if row:
        previous = date.fromisoformat(row[0])
        replay = previous - timedelta(days=overlap)
        first = min(batch_start, replay) if batch_start > previous else max(batch_start, replay)
    return first, batch_end


def _latest_observation(db, identity):
    return db.execute(
        """SELECT observed_at,provenance FROM source_observation
           WHERE identity=? ORDER BY id DESC LIMIT 1""",
        (identity,),
    ).fetchone()


def _source_facts(provenance):
    # Moving to another search window or listing page is not a change to a disclosure.
    record = json.loads(provenance)
    metadata = {key: value for key, value in record["metadata"].items()
                if key not in {"discovery_page", "discovery_url"}}
    facts = {**record, "metadata": metadata}
    if metadata.get("channel") == "aggregate":
        facts.pop("source_page_url", None)
    return facts


def _record_observation(db, identity, observed_at, provenance):
    db.execute(
        "INSERT INTO source_observation(identity,observed_at,provenance) VALUES (?,?,?)",
        (identity, observed_at, provenance),
    )


def _scan_windows(db, channel, start, end, fetch, issuers, advance, delay):
    windows = 0
    while start <= end:
        through = min(start + timedelta(days=6), end)
        try:
            with db:
                _discover(db, channel, start, through, fetch, issuers, advance)
        except (httpx.HTTPError, RuntimeError, ValueError) as exc:
            return windows, _failure(exc)
        windows += 1
        start = through + timedelta(days=1)
        time.sleep(delay)
    return windows, None


@contextmanager
def _download(client, url, max_bytes, staging: Path):
    staging.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=staging, suffix=".part", delete=False) as stream:
        path = Path(stream.name)
    try:
        digest, size, final_url = retry_get(
            lambda: _stream_pdf(client, url, max_bytes, path),
        )
        yield path, digest, size, final_url
    finally:
        path.unlink(missing_ok=True)


def _stream_pdf(client, url, max_bytes, path):
    origin = urlsplit(url)
    if origin.netloc == "cafefnew.mediacdn.vn":
        fallback = origin._replace(netloc="cafef1.mediacdn.vn").geturl()
    else:
        fallback = None
    for _ in range(4):
        with client.stream("GET", checked_pdf_url(url), follow_redirects=False) as response:
            if response.is_redirect:
                location = response.headers.get("location")
                if not location:
                    raise ValueError("CafeF redirect has no location")
                url = str(response.url.join(location))
                continue
            if response.status_code in {404, 410} and fallback and url == origin.geturl():
                # Both hosts serve CafeF attachments. Some historical paths exist on only one.
                url, fallback = fallback, None
                continue
            response.raise_for_status()
            if response.headers.get("content-type", "").split(";")[0].strip().lower() not in {
                "application/pdf", "application/octet-stream",
            }:
                raise ValueError("Unexpected PDF content type")
            length = response.headers.get("content-length")
            expected = (
                int(length) if length and not response.headers.get("content-encoding") else None
            )
            if expected is not None and expected > max_bytes:
                raise ValueError("PDF exceeds the configured download size")
            digest = hashlib.sha256()
            size = 0
            with path.open("wb") as output:
                for block in response.iter_bytes(chunk_size=65536):
                    if size == 0 and not block.startswith(b"%PDF-"):
                        raise ValueError("Invalid PDF header")
                    size += len(block)
                    if size > max_bytes:
                        raise ValueError("PDF exceeds the configured download size")
                    output.write(block)
                    digest.update(block)
                if not size or (expected is not None and expected != size):
                    raise ValueError("Incomplete PDF body")
                output.flush()
                os.fsync(output.fileno())
            return digest.hexdigest(), size, str(response.url)
    raise ValueError("Too many redirects for PDF")


def _raw_path(root, digest):
    return root / "pdfs" / digest[:2] / f"{digest}.pdf"


def _check_file(path, digest):
    with path.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != digest:
            raise ValueError("Existing PDF failed SHA-256 verification")


def _save_pdf(root, digest, temporary):
    path = _raw_path(root, digest)
    if path.is_file():
        _check_file(path, digest)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary.replace(path)


def _fetch_candidate(db, client, root, row, issuer, max_bytes, ocr):
    url = json.loads(row["provenance"])["attachment_url"]
    with _download(client, url, max_bytes, root / ".staging") as artifact:
        return _store_candidate_pdf(db, root, row, issuer, artifact, ocr)


def _disclosure_identity(record: dict, issuer: dict) -> dict | None:
    metadata = record["metadata"]
    reference = cafef_disclosure_reference(record["source_page_url"], record["ticker"])
    if (
        metadata.get("channel") != "issuer" or reference is None
        or metadata.get("disclosure_id") != reference[1]
        or metadata.get("attachment_role") != "statement"
        or metadata.get("disclosure_statement_count") != 1
        or metadata.get("metadata_conflicts")
    ):
        return None
    company = metadata.get("disclosure_company_name")
    year, quarter = metadata.get("disclosure_year"), metadata.get("disclosure_quarter")
    frequency = metadata.get("disclosure_frequency")
    scope = metadata.get("disclosure_scope")
    if (
        not isinstance(company, str) or fold(company) != fold(issuer["company_name"])
        or type(year) is not int or not 1900 <= year <= 2100
        or scope not in {"parent", "separate", "consolidated", "combined"}
    ):
        return None
    if frequency == "quarterly" and type(quarter) is int and 1 <= quarter <= 4:
        period = f"{year}-Q{quarter}"
    elif frequency == "semiannual" and quarter is None:
        period = f"{year}-H1"
    elif frequency == "annual" and quarter is None:
        period = str(year)
    else:
        return None
    return {
        "verification": "verified", "verification_method": DISCLOSURE_METHOD,
        "report_scope": scope, "report_frequency": frequency,
        "fiscal_year": year, "fiscal_quarter": quarter, "period_end": None,
        "identity_evidence": {
            key: {"value": value, "page": None}
            for key, value in (("company", company), ("period", period), ("scope", scope))
        },
    }


def _store_candidate_pdf(db, root, row, issuer, artifact, ocr):
    latest = _latest_observation(db, row["identity"])
    provenance = latest["provenance"] if latest else row["provenance"]
    temporary, digest, size, download_url = artifact
    record = json.loads(provenance)
    disclosure = _disclosure_identity(record, issuer)
    unchanged = row["status"] == "verified" or (row["status"] == "review" and disclosure is None)
    if digest == row["sha256"] and unchanged:
        _check_file(_raw_path(root, digest), digest)
        with db:
            db.execute("DELETE FROM retry WHERE identity=?", (row["identity"],))
        return "rechecked_unchanged"
    pdf = temporary if temporary.is_file() else _raw_path(root, digest)
    facts = inspect_report(
        pdf, issuer["company_name"], record["metadata"], ocr=ocr,
        disclosure_identity=disclosure,
    )
    _save_pdf(root, digest, temporary)
    status = facts["verification"]
    facts.update(
        downloaded_at=datetime.now(VIETNAM).isoformat(), download_url=download_url,
        local_path=_raw_path(root, digest).relative_to(root).as_posix(), file_size=size,
        issuer_name=issuer["company_name"], exchange=issuer.get("exchange"),
    )
    previous = row["sha256"]
    if previous == digest:
        previous = json.loads(row["facts"] or "{}").get("_previous_sha256")
    if previous:
        facts["_previous_sha256"] = previous
    with db:
        if row["sha256"] and row["sha256"] != digest:
            snapshot = dict(row)
            snapshot.pop("attempts", None)
            snapshot.pop("after", None)
            db.execute(
                "INSERT OR IGNORE INTO revision VALUES (?,?,?)",
                (row["identity"], row["sha256"], _encoded(snapshot)),
            )
        db.execute(
            "UPDATE candidate SET status=?,sha256=?,facts=?,provenance=?,error=NULL WHERE identity=?",
            (status, digest, _encoded(facts), provenance, row["identity"]),
        )
        db.execute("DELETE FROM retry WHERE identity=?", (row["identity"],))
    return status


def _verified_predecessor(db, row, provenance, facts, digest):
    if not digest or row["status"] != "verified" or facts.get("verification") != "verified":
        return None
    prior = db.execute(
        "SELECT snapshot FROM revision WHERE identity=? AND sha256=?", (row["identity"], digest),
    ).fetchone()
    if not prior:
        return None
    previous = json.loads(prior["snapshot"])
    previous_source = json.loads(previous["provenance"])
    previous_facts = json.loads(previous["facts"] or "{}")
    if (
        previous["ticker"] == row["ticker"]
        and previous_source["attachment_url"] == provenance["attachment_url"]
        and previous["status"] == previous_facts.get("verification") == "verified"
        and all(facts.get(field) and facts[field] == previous_facts.get(field)
                for field in ("report_scope", "report_frequency", "period_end"))
    ):
        return digest
    return None


def _write_manifest(db, root):
    target = root / "manifest.jsonl"
    temporary = target.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        def write_row(row, current):
            provenance = json.loads(row.pop("provenance"))
            facts = json.loads(row.pop("facts") or "{}")
            predecessor = facts.pop("_previous_sha256", None)
            item = {**provenance, **row, **facts, "current": current}
            if current:
                replaces = _verified_predecessor(db, row, provenance, facts, predecessor)
                if replaces:
                    item["replaces_sha256"] = replaces
                latest = _latest_observation(db, row["identity"])
                if latest and latest["provenance"] != _encoded(provenance):
                    item["latest_source_observation"] = {
                        "observed_at": latest["observed_at"],
                        "provenance": json.loads(latest["provenance"]),
                    }
            stream.write(_encoded(item) + "\n")

        for item in db.execute("SELECT * FROM candidate ORDER BY ticker, identity"):
            write_row(dict(item), True)
        for item in db.execute("SELECT snapshot FROM revision ORDER BY identity, sha256"):
            write_row(json.loads(item[0]), False)
    temporary.replace(target)


def _verify_saved_candidate(db, path, row, issuer, ocr, *, source_proof=None):
    provenance, disclosure = source_proof or (row["provenance"], None)
    record = json.loads(provenance)
    facts = json.loads(row["facts"])
    result = inspect_report(
        path, issuer["company_name"], record["metadata"], ocr=ocr,
        disclosure_identity=disclosure,
    )
    if row["status"] == "verified" and result["verification"] != "verified":
        return row
    for key in ("verification_reason", "observations", "verification_method", "verification_page",
                "identity_evidence"):
        facts.pop(key, None)
    facts.update(result)
    encoded = _encoded(facts)
    with db:
        db.execute(
            "UPDATE candidate SET status=?,facts=?,provenance=? WHERE identity=?",
            (facts["verification"], encoded, provenance, row["identity"]),
        )
    return {**dict(row), "status": facts["verification"], "facts": encoded,
            "provenance": provenance}


def _failure(exc):
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    return f"{type(exc).__name__}: {exc}"


def _defer_retry(db, identity, attempts, delay_seconds, source_wait=0.0):
    cooldown = max(delay_seconds * 2 ** min(attempts, 8), source_wait)
    expires = datetime.now(UTC) + timedelta(seconds=cooldown)
    db.execute(
        """INSERT INTO retry VALUES (?,?,?)
           ON CONFLICT(identity) DO UPDATE SET attempts=excluded.attempts,after=excluded.after""",
        (identity, attempts + 1, expires.isoformat()),
    )


PDF_ERRORS = (httpx.HTTPError, OSError, subprocess.SubprocessError, ValueError,
              RuntimeError, pymupdf.FileDataError)


def _record_recheck_failure(db, row, problems, error, retry_delay):
    problems[row["identity"]] = _failure(error)
    with db:
        _defer_retry(db, row["identity"], row["attempts"] or 0, retry_delay, retry_after(error))


def _recheck_urls(
    db, client, root, issuers, groups, max_bytes, ocr, budget, interval_days,
    retry_delay, delay, problems, counts,
):
    now = datetime.now(UTC)
    attempts = {
        url: datetime.fromisoformat(attempted_at)
        for url, attempted_at in db.execute("SELECT url, attempted_at FROM recheck_attempt")
    }
    last_checked = {}
    for url, rows in groups.items():
        # Archives created before URL rotation can use the last successful download as a baseline.
        saved_dates = [json.loads(row["facts"] or "{}").get("downloaded_at") for row in rows]
        last_download = max(
            (datetime.fromisoformat(saved) for saved in saved_dates if saved),
            default=datetime.min.replace(tzinfo=UTC),
        )
        last_checked[url] = max(attempts.get(url, last_download), last_download)

    def status(url):
        retry_dates = [datetime.fromisoformat(row["after"]) for row in groups[url] if row["after"]]
        if retry_dates:
            return "waiting" if max(retry_dates) > now else "due"
        return "due" if last_checked[url] <= now - timedelta(days=interval_days) else "recent"

    ordered = sorted(groups, key=lambda url: (last_checked[url], url))
    statuses = {url: status(url) for url in ordered}
    due = [url for url, state in statuses.items() if state == "due"]
    counts["rechecks_waiting"] = sum(state == "waiting" for state in statuses.values())
    counts["rechecks_deferred"] = max(0, len(due) - budget)
    for url in due[:budget]:
        counts["rechecks_attempted"] += 1
        attempted_at = datetime.now(UTC)
        with db:
            db.execute(
                "INSERT OR REPLACE INTO recheck_attempt VALUES (?,?)", (url, attempted_at.isoformat()),
            )
        last_checked[url] = attempted_at
        outcomes = []
        failed = False
        try:
            with _download(client, url, max_bytes, root / ".staging") as artifact:
                for row in groups[url]:
                    try:
                        outcomes.append(_store_candidate_pdf(
                            db, root, row, issuers[row["ticker"]], artifact, ocr,
                        ))
                    except PDF_ERRORS as error:
                        failed = True
                        _record_recheck_failure(db, row, problems, error, retry_delay)
        except PDF_ERRORS as error:
            failed = True
            for row in groups[url]:
                _record_recheck_failure(db, row, problems, error, retry_delay)
        if failed:
            counts["recheck_failures"] += 1
        if any(outcome in {"verified", "review"} for outcome in outcomes):
            counts["rechecked_changed"] += 1
        elif not failed:
            counts["rechecked_unchanged"] += 1
        time.sleep(delay)

    last_check = min(last_checked.values(), default=None)
    oldest = None if last_check == datetime.min.replace(tzinfo=UTC) else last_check
    return {
        "budget": budget, "interval_days": interval_days, "urls": len(groups), "due": len(due),
        "waiting": counts["rechecks_waiting"], "deferred": counts["rechecks_deferred"],
        "attempted": counts["rechecks_attempted"],
        "oldest_check_at": oldest.isoformat() if oldest else None,
        "oldest_check_age_seconds": max(0, int((now - oldest).total_seconds())) if oldest else None,
    }


def run_collection(
    client, root: Path, issuers: dict[str, dict], *, start: date, end: date,
    mode: str, ocr: str | None, max_documents: int, max_bytes: int, overlap: int,
    discovery=None, delay: float = 0.0, max_issuer_scans: int = 100,
    retry_delay: int = 60, recheck: bool = False, reverify_local: bool = False,
    audit_start: date | None = None, recheck_budget: int = 0, recheck_interval_days: int = 7,
    max_identity_rechecks: int = 0,
):
    import fcntl

    discovery = discovery or CafeFDiscovery(client)
    root.mkdir(parents=True, exist_ok=True)
    counts = Counter()
    problems = {}
    channel_results = {}
    url_groups = {}
    recheck_summary = None
    scope = hashlib.sha256(_encoded(sorted(issuers)).encode()).hexdigest()[:16]
    with (root / "run.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("A collection run already owns this archive") from exc
        with closing(sqlite3.connect(root / "state.sqlite3")) as db:
            db.row_factory = sqlite3.Row
            db.executescript(SCHEMA)
            if mode == "incremental":
                with db:
                    db.executemany(
                        "INSERT OR IGNORE INTO issuer_enrollment VALUES (?,?)",
                        ((ticker, start.isoformat()) for ticker in issuers),
                    )
            aggregate = discovery.aggregate
            if isinstance(discovery, CafeFDiscovery):
                codes = frozenset(issuers)
                selection = {"ticker": next(iter(codes))} if len(codes) == 1 else {"tickers": codes}

                def aggregate(a, b):
                    return discovery.aggregate(a, b, **selection)

            channels: list[tuple[str, Callable]] = [(f"aggregate:{scope}", aggregate)]
            attempts = dict(db.execute("SELECT ticker, attempted_at FROM issuer_attempt"))
            ordered_tickers = sorted(issuers, key=lambda code: (
                attempts.get(code, ""), code,
            ))
            selected_tickers = ordered_tickers[:max_issuer_scans]
            counts["issuer_scans_deferred"] = len(ordered_tickers) - len(selected_tickers)
            for ticker in selected_tickers:
                channels.append((
                    f"issuer:{ticker}", lambda a, b, ticker=ticker: discovery.issuer(ticker, a, b),
                ))
            for channel, fetch in channels:
                if channel.startswith("issuer:"):
                    with db:
                        db.execute(
                            "INSERT OR REPLACE INTO issuer_attempt VALUES (?,?)",
                            (channel.removeprefix("issuer:"), datetime.now(UTC).isoformat()),
                        )
                before = db.execute("SELECT through FROM cursor WHERE channel=?", (channel,)).fetchone()
                first, last = _interval(db, channel, start, end, mode, overlap)
                windows, problem = _scan_windows(
                    db, channel, first, last, fetch, issuers, mode == "incremental", delay,
                )
                counts["windows_completed"] += windows
                if problem:
                    problems[channel] = problem
                after = db.execute("SELECT through FROM cursor WHERE channel=?", (channel,)).fetchone()
                result = channel_results[channel] = {
                    "start": first.isoformat(), "end": last.isoformat(), "complete": problem is None,
                    "cursor_before": before[0] if before else None,
                    "cursor_after": after[0] if after else None,
                    "windows_completed": windows,
                }
                if audit_start is not None:
                    audit_end = min(last, first - timedelta(days=1))
                    windows, audit_problem = _scan_windows(
                        db, channel, audit_start, audit_end, fetch, issuers, False, delay,
                    )
                    counts["audit_windows_completed"] += windows
                    if audit_problem:
                        problems[f"audit:{channel}"] = audit_problem
                    result["audit_complete"] = audit_problem is None and (audit_end == last or problem is None)
                    result["audit_backfill_start"] = audit_start.isoformat() if audit_start <= audit_end else None
                    result["audit_backfill_end"] = audit_end.isoformat() if audit_start <= audit_end else None

            rows = db.execute(
                """SELECT candidate.*, retry.attempts, retry.after
                   FROM candidate LEFT JOIN retry USING(identity)
                   ORDER BY
                     CASE candidate.status
                       WHEN 'retry' THEN 0
                       WHEN 'pending' THEN 1
                       ELSE 2
                     END, candidate.rowid"""
            ).fetchall()
            for row in rows:
                if row["ticker"] not in issuers:
                    continue
                path = _raw_path(root, row["sha256"]) if row["sha256"] else None
                preserve_current = path is not None and row["status"] in {"verified", "review"}
                if preserve_current:
                    try:
                        _check_file(path, row["sha256"])
                    except FileNotFoundError:
                        preserve_current = False
                    except ValueError:
                        quarantine = root / "quarantine"
                        quarantine.mkdir(exist_ok=True)
                        path.replace(quarantine / f"{path.stem}-{time.time_ns()}.pdf")
                        preserve_current = False
                        counts["invalid_local_quarantined"] += 1
                    except OSError as exc:
                        problems[row["identity"]] = _failure(exc)
                        continue
                    if not preserve_current:
                        with db:
                            db.execute(
                                """UPDATE candidate SET status='pending',error=NULL
                                   WHERE identity=?""",
                                (row["identity"],),
                            )
                        row = {**dict(row), "status": "pending"}
                    else:
                        if not recheck:
                            facts = json.loads(row["facts"] or "{}")
                            source_proof = None
                            if row["status"] == "review":
                                latest = _latest_observation(db, row["identity"])
                                provenance = latest["provenance"] if latest else row["provenance"]
                                proof = _disclosure_identity(
                                    json.loads(provenance), issuers[row["ticker"]],
                                )
                                if proof is not None:
                                    source_proof = (provenance, proof)
                            manual_recheck = reverify_local and (
                                row["status"] == "review" or not facts.get("period_end")
                            )
                            retry_scan = (
                                max_identity_rechecks and ocr and row["status"] == "review"
                                and (facts.get("verification_method") != LOCAL_OCR_METHOD
                                     or facts.get("identity_version") != IDENTITY_VERSION)
                            )
                            budget = max_documents if reverify_local else max_identity_rechecks
                            remaining_budget = counts["reverified"] < budget
                            if source_proof is not None or (remaining_budget and (
                                manual_recheck or retry_scan
                            )):
                                if source_proof is None:
                                    counts["reverified"] += 1
                                try:
                                    row = _verify_saved_candidate(
                                        db, path, row, issuers[row["ticker"]], ocr,
                                        source_proof=source_proof,
                                    )
                                except (OSError, ValueError, RuntimeError) as exc:
                                    problems[row["identity"]] = _failure(exc)
                                else:
                                    if source_proof is not None:
                                        counts["verified_from_disclosure"] += 1
                                    else:
                                        counts[f"reverified_{row['status']}"] += 1
                            if recheck_budget:
                                url = json.loads(row["provenance"])["attachment_url"]
                                url_groups.setdefault(url, []).append(row)
                            counts["reused"] += 1
                            continue
                if row["status"] == "invalid_local":
                    problems[row["identity"]] = row["error"]
                    continue
                retry_due = datetime.fromisoformat(row["after"]) if row["after"] else None
                if retry_delay and retry_due and retry_due > datetime.now(UTC):
                    counts["retry_waiting"] += 1
                    continue
                if counts["downloads_attempted"] >= max_documents:
                    counts["deferred_by_limit"] += 1
                    continue
                counts["downloads_attempted"] += 1
                try:
                    status = _fetch_candidate(
                        db, client, root, row, issuers[row["ticker"]], max_bytes, ocr,
                    )
                    counts[status] += 1
                except PDF_ERRORS as exc:
                    problems[row["identity"]] = _failure(exc)
                    if preserve_current:
                        continue
                    with db:
                        db.execute(
                            "UPDATE candidate SET status='retry',error=? WHERE identity=?",
                            (problems[row["identity"]], row["identity"]),
                        )
                        _defer_retry(
                            db, row["identity"], row["attempts"] or 0, retry_delay,
                            retry_after(exc),
                        )
                time.sleep(delay)
            if recheck_budget:
                recheck_summary = _recheck_urls(
                    db, client, root, issuers, url_groups, max_bytes, ocr, recheck_budget,
                    recheck_interval_days, retry_delay, delay, problems, counts,
                )
            _write_manifest(db, root)
            inventory = Counter(
                status for ticker, status in db.execute("SELECT ticker,status FROM candidate")
                if ticker in issuers
            )
            summary = {
                "finished_at": datetime.now(VIETNAM).isoformat(), "mode": mode,
                "start": start.isoformat(), "end": end.isoformat(), "issuers": len(issuers),
                "counts": dict(counts), "inventory": dict(inventory), "problems": problems,
                "state": dict(db.execute("SELECT channel, through FROM cursor")),
                "discovery": {
                    "complete": not counts["issuer_scans_deferred"] and all(
                        result["complete"] for result in channel_results.values()
                    ),
                    "audit_complete": None if audit_start is None else (
                        not counts["issuer_scans_deferred"] and all(
                            result["audit_complete"] for result in channel_results.values()
                        )
                    ),
                    "channels": channel_results,
                },
                "recheck": recheck_summary,
            }
            with (root / "runs.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(_encoded(summary) + "\n")
    return summary


def apply_review(root: Path, approval_file: Path) -> int:
    """Record a human scope assessment against the held document's exact bytes."""
    import fcntl

    accepted = json.loads(approval_file.read_text(encoding="utf-8-sig"))
    if not isinstance(accepted, list) or not accepted:
        raise ValueError("Expected at least one verified report review")
    required = {"ticker", "sha256", "report_scope", "report_frequency", "fiscal_year",
                "fiscal_quarter", "period_end", "evidence_urls", "review_note"}
    with (root / "run.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with closing(sqlite3.connect(root / "state.sqlite3")) as db:
            db.row_factory = sqlite3.Row
            db.executescript(SCHEMA)
            applied = 0
            with db:
                for assessment in accepted:
                    if not isinstance(assessment, dict) or set(assessment) != required:
                        raise ValueError("Review is missing required provenance or period fields")
                    digest = assessment["sha256"]
                    period_end = date.fromisoformat(assessment["period_end"])
                    if (
                        not re.fullmatch(r"[a-f0-9]{64}", digest)
                        or assessment["report_scope"] not in {
                            "combined", "consolidated", "parent", "separate",
                        }
                        or assessment["report_frequency"] not in {
                            "quarterly", "semiannual", "annual",
                        }
                        or period_end.year != assessment["fiscal_year"]
                        or (
                            assessment["report_frequency"] == "quarterly"
                            and assessment["fiscal_quarter"] not in {1, 2, 3, 4}
                        )
                        or not isinstance(assessment["review_note"], str)
                        or not assessment["review_note"].strip()
                        or not isinstance(assessment["evidence_urls"], list)
                        or not assessment["evidence_urls"]
                        or not all(
                            isinstance(url, str) and urlsplit(url).scheme == "https"
                            and urlsplit(url).hostname for url in assessment["evidence_urls"]
                        )
                    ):
                        raise ValueError("Invalid reviewed PDF facts")
                    rows = db.execute(
                        "SELECT * FROM candidate WHERE ticker=? AND sha256=? AND status='review'",
                        (assessment["ticker"], digest),
                    ).fetchall()
                    if not rows:
                        raise ValueError(f"No held PDF with matching ticker and digest: {digest}")
                    _check_file(_raw_path(root, digest), digest)
                    for row in rows:
                        hints = json.loads(row["provenance"])["metadata"]
                        if hints.get("year") and hints["year"] != assessment["fiscal_year"]:
                            raise ValueError("Reviewed accounting year conflicts with source")
                        quarter = hints.get("quarter")
                        if quarter and quarter != assessment["fiscal_quarter"]:
                            raise ValueError("Reviewed quarter conflicts with source")
                        facts = json.loads(row["facts"])
                        facts.update(
                            assessment, verification="verified", verification_method="review",
                            reviewed_at=datetime.now(UTC).isoformat(),
                        )
                        db.execute(
                            "UPDATE candidate SET status='verified',facts=? WHERE identity=?",
                            (_encoded(facts), row["identity"]),
                        )
                        applied += 1
            _write_manifest(db, root)
    return applied


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--issuers", type=Path)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument(
        "--ticker", action="append", default=[], help="Collect one issuer; repeat for more",
    )
    scope.add_argument(
        "--profile", choices=COLLECTION_PROFILES, help="Use a named collection scope",
    )
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--start", type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat, default=datetime.now(VIETNAM).date())
    parser.add_argument("--mode", choices=("backfill", "incremental"), default="backfill")
    parser.add_argument("--ocr")
    parser.add_argument("--max-documents", type=int, default=30)
    parser.add_argument("--max-issuer-scans", type=int, default=100)
    parser.add_argument("--delay", type=float, default=0.3)
    parser.add_argument("--apply-review", type=Path)
    parser.add_argument("--recheck", action="store_true")
    parser.add_argument("--recheck-budget", type=int, default=0)
    parser.add_argument("--recheck-interval-days", type=int, default=7)
    parser.add_argument("--audit-start", type=date.fromisoformat)
    parser.add_argument("--reverify-local", action="store_true")
    parser.add_argument("--max-identity-rechecks", type=int, default=0)
    args = parser.parse_args()
    if args.apply_review:
        print(_encoded({"reviewed_disclosures": apply_review(
            args.archive.resolve(), args.apply_review,
        )}))
        return 0
    if not args.issuers or not args.start:
        parser.error("Collection requires --issuers and --start")
    if sum(bool(option) for option in (args.recheck, args.recheck_budget, args.reverify_local)) > 1:
        parser.error("Choose one of --recheck, --recheck-budget and --reverify-local")
    if args.max_identity_rechecks and (not args.ocr or args.recheck or args.reverify_local):
        parser.error("--max-identity-rechecks needs local --ocr and its own verification mode")
    if args.audit_start and (args.mode != "incremental" or args.audit_start > args.end):
        parser.error("--audit-start requires incremental collection and a start no later than --end")
    if (
        args.start > args.end
        or min(args.max_documents, args.max_issuer_scans) < 1
        or min(args.delay, args.recheck_budget, args.recheck_interval_days, args.max_identity_rechecks) < 0
    ):
        parser.error("Invalid date range, document budget or request delay")
    tickers = COLLECTION_PROFILES[args.profile] if args.profile else args.ticker
    issuers = load_issuers(args.issuers, [ticker.upper() for ticker in tickers])
    with httpx.Client(
        timeout=25, follow_redirects=False, event_hooks={"request": [RequestPacing(args.delay)]},
        headers={"User-Agent": "FinAgent-DisclosureCollector/1.0"},
    ) as client:
        result = run_collection(
            client, args.archive.resolve(), issuers, start=args.start, end=args.end,
            mode=args.mode, ocr=args.ocr, max_documents=args.max_documents,
            max_bytes=32 * 1024 * 1024, overlap=7,
            max_issuer_scans=args.max_issuer_scans, recheck=args.recheck,
            reverify_local=args.reverify_local, audit_start=args.audit_start,
            recheck_budget=args.recheck_budget, recheck_interval_days=args.recheck_interval_days,
            max_identity_rechecks=args.max_identity_rechecks,
        )
    print(_encoded(result))
    return int(
        bool(result["problems"])
        or any(result["inventory"].get(state) for state in ("pending", "retry", "invalid_local"))
    )


if __name__ == "__main__":
    raise SystemExit(main())
