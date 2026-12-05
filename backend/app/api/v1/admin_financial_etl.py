"""Admin operations for the configured Prefect financial ETL deployment."""

import hashlib
import json
import re
import sqlite3
from collections.abc import Callable
from contextlib import closing, contextmanager, suppress
from datetime import UTC, date, datetime
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException, Response
from fastapi import Path as PathParam
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from app.contexts.ingestion.infrastructure.cafef_reference import cafef_disclosure_reference
from app.core.admin_security import Admin, Database, audit
from app.core.config import Settings, get_settings

router = APIRouter(prefix="/etl")
TIMEZONE = "Asia/Ho_Chi_Minh"
SCHEDULE_SLUG = "daily-20h-vietnam"
SCAN_TAG = "astrofi-financial-source-scan"
OPERATIONS_TAG = "astrofi-financial-ops-v1"
WRITE_LOCK_ID = 49211235
local_write_lock = Lock()
TERMINAL = ("COMPLETED", "FAILED", "CRASHED", "CANCELLED")
IN_FLIGHT = ("SCHEDULED", "PENDING", "RUNNING", "PAUSED", "CANCELLING")
RECEIPT_STATES = {"verified", "incomplete", "work_pending", "no_new_reports", "coalesced"}
TICKER_PATTERN = r"^[A-Z0-9]{2,10}$"
SHA256_PATTERN = r"^[a-f0-9]{64}$"
CATALOG_DOCUMENT_ID = r"^[a-zA-Z0-9_-]{1,100}$"
PDF_LIMIT = 32 * 1024 * 1024
REVIEW_REASONS = {
    "company, period and scope could not be verified together": "identity_unconfirmed",
    "PDF needs local OCR for identity": "identity_needs_local_ocr",
    "Local OCR did not confirm report identity": "identity_local_ocr_inconclusive",
}
PERIOD_CONFLICT = ("period or frequency disagrees with source", "quarter disagrees with source")


class PrefectUnavailable(RuntimeError):
    """No usable confirmation from Prefect."""


class DailySchedule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    time: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    enabled: bool = Field(strict=True)


def _at(value: object) -> datetime | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    with suppress(ValueError):
        stamp = datetime.fromisoformat(value)
        if stamp.utcoffset() is not None:
            return stamp
    return None


def _timestamp(value: object) -> str | None:
    stamp = _at(value)
    return stamp.isoformat() if stamp is not None else None


def _uuid(value: object) -> str | None:
    if isinstance(value, str):
        with suppress(ValueError):
            return str(UUID(value))
    return None


def _receipt(settings: Settings) -> dict:
    path = (
        settings.admin_financial_etl_state_dir / "latest.json"
        if settings.admin_financial_etl_state_dir is not None
        else settings.admin_financial_update_receipt
    )
    if path is not None:
        with suppress(OSError, ValueError):
            with Path(path).open("rb") as stream:
                raw = stream.read(2_000_001)
            if len(raw) <= 2_000_000:
                receipt = json.loads(raw)
                status = receipt.get("status") if isinstance(receipt, dict) else None
                if isinstance(status, str) and status in RECEIPT_STATES:
                    return receipt
    return {}


def _queued_records(
    settings: Settings, keys: list[tuple[str, str]], stage: str,
) -> dict[tuple[str, str], dict]:
    root = settings.admin_financial_etl_state_dir
    if root is None or not keys:
        return {}
    records = {}
    expected_status = "review" if stage == "waiting_review" else "verified"
    with suppress(OSError, sqlite3.Error):
        uri = (root / "recurring.sqlite3").resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=0.2)) as store:
            for ticker, digest in keys:
                row = store.execute(
                    """SELECT record FROM job WHERE ticker=? AND sha256=?
                       AND stage=? AND length(record)<=65536""",
                    (ticker, digest, stage),
                ).fetchone()
                if row is None or not isinstance(row[0], str):
                    continue
                with suppress(ValueError):
                    record = json.loads(row[0])
                    if (
                        isinstance(record, dict) and record.get("ticker") == ticker
                        and record.get("sha256") == digest and record.get("current") is True
                        and record.get("verification") == record.get("status") == expected_status
                    ):
                        records[(ticker, digest)] = record
    return records


def _period(value: str) -> bool:
    if re.fullmatch(r"20\d{2}(?:-Q[1-4]|-H1)?", value):
        return True
    if re.fullmatch(r"20\d{2}-\d{2}-\d{2}", value):
        with suppress(ValueError):
            return date.fromisoformat(value).isoformat() == value
    return False


def _identity_evidence(record: dict) -> dict:
    evidence = record.get("identity_evidence")
    if not isinstance(evidence, dict):
        if record.get("status") != "verified" or record.get("verification") != "verified":
            return {}
        period = record.get("period_end")
        year, quarter = record.get("fiscal_year"), record.get("fiscal_quarter")
        if not period and record.get("report_frequency") == "quarterly" and (
            type(year) is int and type(quarter) is int
        ):
            period = f"{year}-Q{quarter}"
        evidence = {key: {"value": value, "page": record.get("verification_page")}
                    for key, value in (
                        ("company", record.get("issuer_name")), ("period", period),
                        ("scope", record.get("report_scope")),
                    )}
    result = {}
    for key in ("company", "period", "scope"):
        item = evidence.get(key)
        if not isinstance(item, dict) or not isinstance(item.get("value"), str):
            continue
        value = " ".join(item["value"].split())
        if not value or len(value) > 240:
            continue
        if key == "period" and not _period(value):
            continue
        if key == "scope" and value not in {"separate", "parent", "consolidated", "combined"}:
            continue
        page = item.get("page")
        result[key] = {"value": value, "page": page if type(page) is int and page > 0 else None}
    return result


def _safe_title(value: object) -> str | None:
    return (" ".join(value.split())[:240] or None) if isinstance(value, str) else None


def _verified_period(record: dict) -> dict | None:
    if record.get("status") != "verified" or record.get("verification") != "verified":
        return None
    frequency, year = record.get("report_frequency"), record.get("fiscal_year")
    if frequency not in ("quarterly", "semiannual", "annual") or (
        type(year) is not int or not 1900 <= year <= 2100
    ):
        return None
    quarter = record.get("fiscal_quarter")
    if frequency == "quarterly" and (type(quarter) is not int or not 1 <= quarter <= 4):
        return None
    return {
        "frequency": frequency,
        "year": year,
        "quarter": quarter if frequency == "quarterly" else None,
    }


def _queue_count(receipt: dict, stage: str, default: int | None = 0) -> int | None:
    queue = receipt.get("queue")
    count = queue.get(stage, default) if isinstance(queue, dict) else None
    return count if type(count) is int and count >= 0 else None


def _queued_reports(receipt: dict, settings: Settings, stage: str) -> dict:
    pdf_section = "review" if stage == "waiting_review" else "ready"
    items = []
    rows = receipt.get("pending_pdfs")
    if isinstance(rows, list):
        # Receipts sort oldest first. Show newer discoveries in the ready preview.
        for row in reversed(rows) if stage == "ready" else rows:
            if not isinstance(row, dict) or row.get("stage") != stage:
                continue
            ticker = row.get("ticker")
            if isinstance(ticker, str) and re.fullmatch(TICKER_PATTERN, ticker):
                digest = row.get("sha256")
                if not isinstance(digest, str) or not re.fullmatch(SHA256_PATTERN, digest):
                    digest = None
                items.append({
                    "ticker": ticker, "sha256": digest,
                    "observed_at": _timestamp(row.get("observed_at")),
                })
                if len(items) == 20:
                    break
    records = _queued_records(settings, [
        (item["ticker"], item["sha256"]) for item in items if item["sha256"] is not None
    ], stage)
    for item in items:
        ticker, digest = item["ticker"], item["sha256"]
        record = records.get((ticker, digest), {})
        reason = record.get("verification_reason")
        reason_code = REVIEW_REASONS.get(reason) if isinstance(reason, str) else None
        observations = record.get("observations")
        if reason_code and isinstance(observations, list) and any(
            isinstance(item, str) and item.endswith(PERIOD_CONFLICT) for item in observations[:8]
        ):
            reason_code = "identity_period_conflict"
        disclosure = cafef_disclosure_reference(record.get("source_page_url"), ticker)
        if disclosure is None:
            disclosure = cafef_disclosure_reference(record.get("disclosure_page_url"), ticker)
        item.update(
            title=_safe_title(record.get("title")),
            reason=reason_code,
            source_url=disclosure[0] if disclosure else None,
            pdf_url=(f"/api/v1/admin/financial/etl/{pdf_section}/{ticker}/{digest}/pdf"
                     if record and settings.admin_financial_etl_archive is not None else None),
            identity_evidence=_identity_evidence(record),
        )
        if record.get("verification_method") == "cafef_disclosure" and item["identity_evidence"]:
            item["identity_source"] = "cafef_disclosure"
        if stage == "ready" and (period := _verified_period(record)) is not None:
            item["verified_period"] = period
    return {"count": _queue_count(receipt, stage), "items": items}


def _existing_reports(receipt: dict) -> dict:
    rows = receipt.get("existing_reports")
    if not isinstance(rows, list):
        return {"count": None, "items": []}
    items = []
    for row in rows[:20]:
        if not isinstance(row, dict):
            continue
        ticker, digest = row.get("ticker"), row.get("sha256")
        if not isinstance(ticker, str) or not re.fullmatch(TICKER_PATTERN, ticker):
            continue
        if not isinstance(digest, str) or not re.fullmatch(SHA256_PATTERN, digest):
            continue
        matched_catalog = row.get("matched_catalog")
        if matched_catalog not in ("serving", "approved"):
            continue
        disclosure = cafef_disclosure_reference(row.get("source_page_url"), ticker)
        document_id, manifest = row.get("document_id"), row.get("catalog_manifest_sha256")
        pdf_url = None
        if (
            isinstance(document_id, str) and re.fullmatch(CATALOG_DOCUMENT_ID, document_id)
            and isinstance(manifest, str) and re.fullmatch(SHA256_PATTERN, manifest)
        ):
            pdf_url = (
                f"/api/v1/admin/financial/documents/{document_id}/pdf"
                f"?manifest_sha256={manifest}"
            )
        item = {
            "ticker": ticker, "sha256": digest, "matched_catalog": matched_catalog,
            "observed_at": _timestamp(row.get("observed_at")),
            "title": _safe_title(row.get("title")),
            "source_url": disclosure[0] if disclosure else None, "pdf_url": pdf_url,
            "identity_evidence": _identity_evidence(row),
        }
        if row.get("verification_method") == "cafef_disclosure" and item["identity_evidence"]:
            item["identity_source"] = "cafef_disclosure"
        items.append(item)
    return {"count": _queue_count(receipt, "already_in_catalog"), "items": items}


def _last_collection(receipt: dict) -> dict | None:
    collection = receipt.get("collection")
    if not isinstance(collection, dict):
        return None
    discovery = collection.get("discovery")
    complete = discovery.get("complete") if isinstance(discovery, dict) else None
    tickers = receipt.get("tickers")
    tickers = [
        ticker for ticker in tickers[:100]
        if isinstance(ticker, str) and re.fullmatch(r"[A-Z0-9]{2,12}", ticker)
    ] if isinstance(tickers, list) else []
    new_jobs = receipt.get("new_jobs")
    return {
        "tickers": tickers,
        "complete": complete if isinstance(complete, bool) else None,
        "new_jobs": new_jobs if type(new_jobs) is int and new_jobs >= 0 else None,
        "scan_only": receipt.get("scan_only") is True,
    }


class PrefectETL:
    def __init__(self, client: httpx.Client, deployment_id: UUID) -> None:
        self.client = client
        self.deployment_id = str(deployment_id)
        self.path = f"deployments/{deployment_id}"

    def call(self, method: str, path: str, **kwargs):
        try:
            response = self.client.request(method, path, **kwargs)
            response.raise_for_status()
            payload = None if response.status_code == 204 else response.json()
        except (httpx.HTTPError, ValueError):
            raise PrefectUnavailable from None
        return payload, response.status_code

    def deployment(self) -> dict:
        deployment, _ = self.call("GET", self.path)
        if not isinstance(deployment, dict) or _uuid(deployment.get("id")) != self.deployment_id:
            raise PrefectUnavailable
        return deployment

    def runs(self, filters: dict, *, limit: int = 1, sort: str = "EXPECTED_START_TIME_DESC"):
        runs, _ = self.call(
            "POST", "flow_runs/filter", json={
                "flow_runs": {"deployment_id": {"any_": [self.deployment_id]}, **filters},
                "limit": limit,
                "sort": sort,
            },
        )
        if not isinstance(runs, list) or any(not isinstance(row, dict) for row in runs):
            raise PrefectUnavailable
        return runs

    def active_scan(self) -> dict | None:
        runs = self.runs({
            "state": {"type": {"any_": IN_FLIGHT}},
            "tags": {"all_": [SCAN_TAG]},
        })
        return _scan(runs[0]) if runs else None

    def next_run(self) -> str | None:
        runs = self.runs({
            "state": {"type": {"any_": ["SCHEDULED"]}},
            "expected_start_time": {"after_": datetime.now(UTC).isoformat()},
        }, limit=20, sort="EXPECTED_START_TIME_ASC")
        for run in runs:
            if run.get("auto_scheduled") is True:
                return _timestamp(run.get("expected_start_time"))
        return None

    def latest_run(self, *, include_direct: bool = False) -> dict | None:
        filters = {"state": {"type": {"any_": TERMINAL}}, "end_time": {"is_null_": False}}
        scheduled = self.runs(filters, sort="END_TIME_DESC")
        direct = []
        if include_direct:
            with suppress(PrefectUnavailable):
                rows, _ = self.call("POST", "flow_runs/filter", json={
                    "flows": {"name": {"any_": ["financial-etl"]}},
                    "flow_runs": {"deployment_id": {"is_null_": True}, **filters},
                    "limit": 1, "sort": "END_TIME_DESC",
                })
                if isinstance(rows, list):
                    direct = rows
        candidates = []
        for source, rows in (("deployment", scheduled), ("direct", direct)):
            run = rows[0] if rows else None
            if isinstance(run, dict) and run.get("state_type") in TERMINAL:
                at = _at(run.get("end_time")) or _at(run.get("updated"))
                if at is not None:
                    candidates.append((at, run["state_type"], source))
        if not candidates:
            return None
        at, state, source = max(candidates, key=lambda item: item[0])
        return {"state": state.lower(), "at": at.isoformat(), "source": source}


def _client(settings: Settings) -> httpx.Client:
    url = settings.admin_financial_prefect_api_url
    if not url:
        raise HTTPException(503, "Chưa cấu hình lịch ETL BCTC.")
    try:
        parsed = urlsplit(url)
        valid = (
            parsed.scheme in {"http", "https"} and parsed.hostname and
            parsed.username is None and not parsed.query and not parsed.fragment
        )
        if valid:
            return httpx.Client(base_url=url.rstrip("/") + "/", timeout=3, trust_env=False)
    except ValueError:
        pass
    raise PrefectUnavailable


def _prefect_read(client: httpx.Client, settings: Settings) -> tuple[PrefectETL, dict]:
    deployment_id = settings.admin_financial_prefect_deployment_id
    if deployment_id is not None:
        prefect = PrefectETL(client, deployment_id)
        return prefect, prefect.deployment()
    name = settings.admin_financial_prefect_deployment_name
    if not name or not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_-]+", name):
        raise PrefectUnavailable
    try:
        response = client.get(f"deployments/name/{name}")
        response.raise_for_status()
        deployment = response.json()
    except (httpx.HTTPError, ValueError):
        raise PrefectUnavailable from None
    tags = deployment.get("tags") if isinstance(deployment, dict) else None
    if not isinstance(tags, list) or OPERATIONS_TAG not in tags:
        raise PrefectUnavailable
    if not (resolved := _uuid(deployment.get("id"))):
        raise PrefectUnavailable
    return PrefectETL(client, UUID(resolved)), deployment


def _operator_ready(deployment: dict) -> bool:
    schema = deployment.get("parameter_openapi_schema")
    properties = schema.get("properties") if isinstance(schema, dict) else None
    scan = properties.get("scan_only") if isinstance(properties, dict) else None
    tags = deployment.get("tags")
    return (
        isinstance(tags, list) and OPERATIONS_TAG in tags and
        isinstance(scan, dict) and scan.get("type") == "boolean" and
        deployment.get("paused") is False
    )


def _runner(deployment: dict) -> str:
    status = deployment.get("status")
    if status == "NOT_READY":
        return "offline"
    heartbeat = _at(deployment.get("last_polled"))
    if status == "READY" and heartbeat is not None:
        age = (datetime.now(UTC) - heartbeat).total_seconds()
        return "ready" if -30 <= age <= 180 else "offline"
    return "unconfirmed"


def _schedule(deployment: dict) -> tuple[str, dict] | None:
    rows = deployment.get("schedules")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return None
    item = rows[0]
    schedule = item.get("schedule")
    schedule_id = _uuid(item.get("id"))
    if not schedule_id or item.get("slug") != SCHEDULE_SLUG or not isinstance(schedule, dict):
        return None
    cron = schedule.get("cron")
    if not isinstance(cron, str) or schedule.get("timezone") != TIMEZONE:
        return None
    match = re.fullmatch(r"([0-5]?[0-9]) ([0-2]?[0-9]) \* \* \*", cron)
    if match is None:
        return None
    minute, hour = map(int, match.groups())
    if hour > 23 or type(item.get("active")) is not bool:
        return None
    defaults = deployment.get("parameters") or {}
    parameters = item.get("parameters") or {}
    scan_only = None
    if isinstance(defaults, dict) and isinstance(parameters, dict):
        mode = parameters.get("scan_only", defaults.get("scan_only", False))
        if type(mode) is bool:
            scan_only = mode
    return schedule_id, {
        "enabled": item["active"] and deployment.get("paused") is False,
        "time": f"{hour:02d}:{minute:02d}",
        "timezone": TIMEZONE,
        "next_run_at": None,
        "scan_only": scan_only,
    }


def _scan(run: dict) -> dict:
    state = run.get("state_type")
    run_id = _uuid(run.get("id"))
    if run_id is None or state not in (*IN_FLIGHT, *TERMINAL):
        raise PrefectUnavailable
    return {"id": run_id, "state": state.lower()}


@router.get("")
def financial_etl(current: Admin):
    return read_financial_etl(get_settings())


def read_financial_etl(settings: Settings):
    receipt = _receipt(settings)
    receipt_status = receipt.get("status")
    receipt_at = (
        _timestamp(receipt.get("run_finished_at")) or _timestamp(receipt.get("run_started_at"))
    )
    deployment_id = settings.admin_financial_prefect_deployment_id
    result = {
        "configured": bool(
            settings.admin_financial_prefect_api_url
            and (deployment_id or settings.admin_financial_prefect_deployment_name)
        ),
        "runner": "unconfirmed",
        "last_polled_at": None,
        "schedule": None,
        "latest_run": ({
            "state": "failed" if receipt_status == "incomplete" else "completed",
            "at": receipt_at,
            "source": "receipt",
        } if receipt_status is not None else None),
        "latest_result": receipt_status,
        "latest_result_at": receipt_at,
        "last_collection": _last_collection(receipt),
        "pending_review": _queued_reports(receipt, settings, "waiting_review"),
        "ready_for_processing": _queue_count(receipt, "ready"),
        "ready_reports": _queued_reports(receipt, settings, "ready"),
        "already_in_catalog": _existing_reports(receipt),
        "active_scan": None,
        "can_scan": False,
        "can_edit_schedule": False,
    }
    if not result["configured"]:
        return result
    try:
        with _client(settings) as client:
            prefect, deployment = _prefect_read(client, settings)
            result["runner"] = _runner(deployment)
            result["last_polled_at"] = _timestamp(deployment.get("last_polled"))
            ready = _operator_ready(deployment)
            if setup := _schedule(deployment):
                _, schedule = setup
                result["schedule"] = schedule
                result["can_edit_schedule"] = ready
                if schedule["enabled"]:
                    with suppress(PrefectUnavailable):
                        schedule["next_run_at"] = prefect.next_run()
            with suppress(PrefectUnavailable):
                result["latest_run"] = (
                    prefect.latest_run(include_direct=bool(settings.admin_financial_prefect_deployment_name))
                    or result["latest_run"]
                )
            if ready and result["runner"] == "ready":
                result["active_scan"] = prefect.active_scan()
                result["can_scan"] = result["active_scan"] is None
    except PrefectUnavailable:
        pass
    return result


def _archived_report_pdf(ticker: str, sha256: str, stage: str) -> Response:
    settings = get_settings()
    archive = settings.admin_financial_etl_archive
    key = (ticker, sha256)
    if archive is None or key not in _queued_records(settings, [key], stage):
        raise HTTPException(404, "PDF của hồ sơ hiện không khả dụng.")
    try:
        path = archive.resolve() / "pdfs" / sha256[:2] / f"{sha256}.pdf"
        if path.resolve(strict=True) != path or not path.is_file():
            raise FileNotFoundError
        with path.open("rb") as source:
            data = source.read(PDF_LIMIT + 1)
    except OSError:
        raise HTTPException(404, "PDF của hồ sơ hiện không khả dụng.") from None
    if (
        len(data) > PDF_LIMIT or not data.startswith(b"%PDF-")
        or hashlib.sha256(data).hexdigest() != sha256
    ):
        raise HTTPException(503, "PDF không khớp với hồ sơ đã lưu.")
    return Response(
        data,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{ticker}-{sha256[:12]}.pdf"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/review/{ticker}/{sha256}/pdf", response_class=Response)
def pending_report_pdf(
    current: Admin,
    ticker: str = PathParam(pattern=TICKER_PATTERN),
    sha256: str = PathParam(pattern=SHA256_PATTERN),
) -> Response:
    return _archived_report_pdf(ticker, sha256, "waiting_review")


@router.get("/ready/{ticker}/{sha256}/pdf", response_class=Response)
def ready_report_pdf(
    current: Admin,
    ticker: str = PathParam(pattern=TICKER_PATTERN),
    sha256: str = PathParam(pattern=SHA256_PATTERN),
) -> Response:
    return _archived_report_pdf(ticker, sha256, "ready")


@contextmanager
def _exclusive_write(db: Database):
    if db.get_bind().dialect.name == "postgresql":
        locked = db.scalar(text("SELECT pg_try_advisory_xact_lock(:id)"), {"id": WRITE_LOCK_ID})
        if not locked:
            raise HTTPException(409, "Đang xử lý yêu cầu ETL BCTC khác.")
        yield
    else:
        with local_write_lock:
            yield


def _write(db: Database, action: str, targets: list[str], perform: Callable):
    settings = get_settings()
    if not settings.admin_financial_prefect_api_url or not (
        settings.admin_financial_prefect_deployment_id
        or settings.admin_financial_prefect_deployment_name
    ):
        raise HTTPException(503, "Chưa cấu hình lịch ETL BCTC.")
    actor = settings.admin_username
    # Store intent separately because a remote mutation and the audit write cannot commit together.
    audit(db, action, "requested", actor=actor, targets=targets)
    db.commit()
    try:
        with _exclusive_write(db), _client(settings) as client:
            prefect, deployment = _prefect_read(client, settings)
            if not _operator_ready(deployment):
                raise HTTPException(409, "Deployment ETL BCTC chưa hỗ trợ điều khiển từ Admin.")
            outcome, evidence, result = perform(prefect, deployment)
            audit(db, action, outcome, actor=actor, targets=evidence)
            db.commit()
            return result
    except HTTPException:
        audit(db, action, "rejected", actor=actor, targets=targets)
        db.commit()
        raise
    except PrefectUnavailable:
        audit(db, action, "unconfirmed", actor=actor, targets=targets)
        db.commit()
        raise HTTPException(
            503, "Chưa xác nhận được thao tác với Prefect. Hãy làm mới trạng thái."
        ) from None


@router.post("/scan")
def queue_financial_scan(current: Admin, db: Database):
    def perform(prefect: PrefectETL, deployment: dict):
        if _runner(deployment) != "ready":
            raise HTTPException(409, "Worker ETL BCTC chưa sẵn sàng nhận lượt quét.")
        if existing := prefect.active_scan():
            return "already_queued", [existing["id"]], {**existing, "queued": False}
        # Prefect deduplicates even if the API timed out after receiving the request.
        slot = int(datetime.now(UTC).timestamp()) // 60
        run, status = prefect.call(
            "POST", prefect.path + "/create_flow_run",
            json={
                "parameters": {"scan_only": True},
                "enforce_parameter_schema": True,
                "tags": [SCAN_TAG],
                "idempotency_key": f"{SCAN_TAG}:{prefect.deployment_id}:{slot}",
            },
        )
        if not isinstance(run, dict):
            raise PrefectUnavailable
        scan = _scan(run)
        queued = status == 201
        return "queued" if queued else "already_queued", [scan["id"]], {**scan, "queued": queued}

    return _write(db, "financial_etl_scan", [], perform)


@router.post("/schedule")
def change_financial_schedule(body: DailySchedule, current: Admin, db: Database):
    requested = f"{body.time} {'active' if body.enabled else 'paused'}"

    def perform(prefect: PrefectETL, deployment: dict):
        setup = _schedule(deployment)
        if setup is None:
            raise HTTPException(409, "Chưa xác nhận được lịch BCTC hằng ngày trong Prefect.")
        schedule_id, old = setup
        prior = f"{old['time']} {'active' if old['enabled'] else 'paused'}"
        if prior == requested:
            if old["enabled"]:
                with suppress(PrefectUnavailable):
                    old["next_run_at"] = prefect.next_run()
            return "no_change", [prior], old
        hour, minute = map(int, body.time.split(":"))
        prefect.call(
            "PATCH", f"{prefect.path}/schedules/{schedule_id}",
            json={
                "active": body.enabled,
                "schedule": {"cron": f"{minute} {hour} * * *", "timezone": TIMEZONE},
            },
        )
        confirmed = _schedule(prefect.deployment())
        if (
            confirmed is None or confirmed[0] != schedule_id or
            confirmed[1]["enabled"] != body.enabled or confirmed[1]["time"] != body.time
        ):
            raise PrefectUnavailable
        schedule = confirmed[1]
        if schedule["enabled"]:
            with suppress(PrefectUnavailable):
                schedule["next_run_at"] = prefect.next_run()
        return "applied", [prior, requested], schedule

    return _write(db, "financial_etl_schedule", [requested], perform)
