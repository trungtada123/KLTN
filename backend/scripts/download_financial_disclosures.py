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
from app.contexts.ingestion.infrastructure.cafef_pdf import inspect_report

VIETNAM = ZoneInfo("Asia/Ho_Chi_Minh")
COLLECTION_PROFILES = {
    "demo": ("PMS",),
    "pilot": ("PMS", "FPT", "PTX"),
}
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
"""


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, default=str, sort_keys=True)


def load_issuers(path: Path, tickers: list[str]) -> dict[str, dict]:
    records = json.loads(path.read_text(encoding="utf-8-sig"))["issuers"]
    issuers = {}
    seen = set()
    for record in records:
        ticker = record["ticker"].upper()
        if not re.fullmatch(r"[A-Z0-9]{2,12}", ticker) or not record["company_name"].strip():
            raise ValueError("Issuer catalog has an invalid ticker or company name")
        if ticker in seen:
            raise ValueError(f"Duplicate issuer in catalog: {ticker}")
        seen.add(ticker)
        if not tickers or ticker in tickers:
            issuers[ticker] = record
    if not issuers or set(tickers) - issuers.keys():
        raise ValueError("The requested scope is empty or missing from the issuer catalog")
    return issuers


def _discover(db, channel, start, end, fetch, issuers, advance):
    for result in fetch(start, end):
        if result.ticker not in issuers:
            continue
        record = asdict(result)
        identity = hashlib.sha256(_encoded(
            [result.source_identity, result.attachment_url]
        ).encode()).hexdigest()
        db.execute(
            """INSERT OR IGNORE INTO candidate(identity,ticker,provenance)
               VALUES (?,?,?)""",
            (identity, result.ticker, _encoded(record)),
        )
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
    record = json.loads(row["provenance"])
    with _download(client, record["attachment_url"], max_bytes, root / ".staging") as artifact:
        temporary, digest, size, download_url = artifact
        if digest == row["sha256"] and row["status"] in {"verified", "review"}:
            _check_file(_raw_path(root, digest), digest)
            return "rechecked_unchanged"
        facts = inspect_report(temporary, issuer["company_name"], record["metadata"], ocr=ocr)
        _save_pdf(root, digest, temporary)
    status = facts["verification"]
    facts.update(
        downloaded_at=datetime.now(VIETNAM).isoformat(), download_url=download_url,
        local_path=_raw_path(root, digest).relative_to(root).as_posix(), file_size=size,
        issuer_name=issuer["company_name"], exchange=issuer.get("exchange"),
    )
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
            "UPDATE candidate SET status=?,sha256=?,facts=?,error=NULL WHERE identity=?",
            (status, digest, _encoded(facts), row["identity"]),
        )
        db.execute("DELETE FROM retry WHERE identity=?", (row["identity"],))
    return status


def _write_manifest(db, root):
    target = root / "manifest.jsonl"
    temporary = target.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        def write_row(row, current):
            provenance = json.loads(row.pop("provenance"))
            facts = json.loads(row.pop("facts") or "{}")
            stream.write(_encoded({**provenance, **row, **facts, "current": current}) + "\n")

        for item in db.execute("SELECT * FROM candidate ORDER BY ticker, identity"):
            write_row(dict(item), True)
        for item in db.execute("SELECT snapshot FROM revision ORDER BY identity, sha256"):
            write_row(json.loads(item[0]), False)
    temporary.replace(target)


def _verify_saved_candidate(db, path, row, issuer, ocr):
    record = json.loads(row["provenance"])
    facts = json.loads(row["facts"])
    result = inspect_report(
        path, issuer["company_name"], record["metadata"], ocr=ocr,
    )
    if row["status"] == "verified" and result["verification"] != "verified":
        return "verified"
    for key in ("verification_reason", "observations", "verification_method"):
        facts.pop(key, None)
    facts.update(result)
    with db:
        db.execute(
            "UPDATE candidate SET status=?,facts=? WHERE identity=?",
            (facts["verification"], _encoded(facts), row["identity"]),
        )
    return facts["verification"]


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


def run_collection(
    client, root: Path, issuers: dict[str, dict], *, start: date, end: date,
    mode: str, ocr: str | None, max_documents: int, max_bytes: int, overlap: int,
    discovery=None, delay: float = 0.0, max_issuer_scans: int = 100,
    retry_delay: int = 60, recheck: bool = False, reverify_local: bool = False,
):
    import fcntl

    discovery = discovery or CafeFDiscovery(client)
    root.mkdir(parents=True, exist_ok=True)
    counts = Counter()
    problems = {}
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
            if len(issuers) == 1 and isinstance(discovery, CafeFDiscovery):
                ticker = next(iter(issuers))

                def aggregate(a, b, ticker=ticker):
                    return discovery.aggregate(a, b, ticker=ticker)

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
                first, last = _interval(db, channel, start, end, mode, overlap)
                # Keep each request and committed cursor window bounded.
                while first <= last:
                    through = min(first + timedelta(days=6), last)
                    try:
                        with db:
                            _discover(
                                db, channel, first, through, fetch, issuers, mode == "incremental",
                            )
                    except (httpx.HTTPError, RuntimeError, ValueError) as exc:
                        problems[channel] = _failure(exc)
                        break
                    counts["windows_completed"] += 1
                    first = through + timedelta(days=1)
                    time.sleep(delay)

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
                            if (
                                reverify_local and (
                                    row["status"] == "review"
                                    or not json.loads(row["facts"] or "{}").get("period_end")
                                )
                                and counts["reverified"] < max_documents
                            ):
                                counts["reverified"] += 1
                                try:
                                    status = _verify_saved_candidate(
                                        db, path, row, issuers[row["ticker"]], ocr,
                                    )
                                except (OSError, ValueError, RuntimeError) as exc:
                                    problems[row["identity"]] = _failure(exc)
                                else:
                                    counts[f"reverified_{status}"] += 1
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
                except (httpx.HTTPError, OSError, subprocess.SubprocessError, ValueError,
                        RuntimeError, pymupdf.FileDataError) as exc:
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
    parser.add_argument("--reverify-local", action="store_true")
    args = parser.parse_args()
    if args.apply_review:
        print(_encoded({"reviewed_disclosures": apply_review(
            args.archive.resolve(), args.apply_review,
        )}))
        return 0
    if not args.issuers or not args.start:
        parser.error("Collection requires --issuers and --start")
    if args.recheck and args.reverify_local:
        parser.error("Choose either --recheck or --reverify-local")
    if (
        args.start > args.end
        or min(args.max_documents, args.max_issuer_scans) < 1
        or args.delay < 0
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
            reverify_local=args.reverify_local,
        )
    print(_encoded(result))
    return int(
        bool(result["problems"])
        or any(result["inventory"].get(state) for state in ("pending", "retry", "invalid_local"))
    )


if __name__ == "__main__":
    raise SystemExit(main())
