"""Bounded, privacy-safe observations shared by Main and the independent operator API."""

import asyncio
import json
import logging
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from stat import S_ISREG
from tempfile import NamedTemporaryFile
from threading import Lock

from app.core.config import get_settings
from app.core.gemini_pool_config import pool_requested

logger = logging.getLogger(__name__)
STAGES = ("routing", "sql_generation", "sql_review", "sql_repair", "synthesis")
_STAGE_STATUS = {"ok", "failed", "rate_limited", "timeout", "rejected"}
_ERRORS = {
    "provider_unavailable", "rate_limited", "timeout", "invalid_output", "configuration",
    "request_rejected", "invalid_response", "output_budget", "empty_response",
    "credential_access_denied", "no_eligible_credential",
    "credential_busy", "local_admission_limit", "rate_limit", "daily_quota",
}
_READER_STATUS = {"disabled", "cold", "warming", "ready", "unavailable"}
_HEARTBEAT = "main.json"
_READ_LIMIT = 4096
_PERIOD_SECONDS = 15
_HEARTBEAT_TTL = timedelta(seconds=60)
_GEMINI_TTL = timedelta(hours=1)
_SHA256 = re.compile(r"[a-f0-9]{64}")
_MODEL = re.compile(r"gemini-[a-z0-9][a-z0-9_.-]{0,119}", re.IGNORECASE)
_pending: dict[str, dict] = {}
_pending_lock = Lock()


def observed_time(value) -> datetime | None:
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(value)
        return parsed.astimezone(UTC) if parsed.tzinfo is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def _sha(value) -> str | None:
    return value if isinstance(value, str) and _SHA256.fullmatch(value) else None


def _model(value) -> str | None:
    return value if isinstance(value, str) and _MODEL.fullmatch(value) else None


def _http_code(value) -> int | None:
    return value if type(value) is int and 400 <= value <= 599 else None


def _word(value, allowed: set) -> str | None:
    return value if isinstance(value, str) and value in allowed else None


def _read(directory: Path | None, name: str) -> dict:
    if directory is None:
        return {}
    path = directory / name
    try:
        stat = path.lstat()
        if not S_ISREG(stat.st_mode) or stat.st_size > _READ_LIMIT:
            return {}
        with path.open("rb") as stream:
            raw = stream.read(_READ_LIMIT + 1)
        value = json.loads(raw) if len(raw) <= _READ_LIMIT else None
        return value if isinstance(value, dict) and value.get("version") == 1 else {}
    except (OSError, ValueError, RecursionError):
        return {}


def _replace(directory: Path, name: str, data: dict) -> None:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(dir=directory, prefix=".status-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(json.dumps({"version": 1, **data}, separators=(",", ":")).encode())
        temporary.replace(directory / name)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _observation_time(payload: dict, now: datetime) -> datetime | None:
    timestamp = observed_time(payload.get("observed_at"))
    return timestamp if timestamp is not None and timestamp <= now else None


def financial_observation(directory: Path | None, now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)
    heartbeat = _read(directory, _HEARTBEAT)
    timestamp = _observation_time(heartbeat, now)
    previous = _word(heartbeat.get("financial_status"), _READER_STATUS) if timestamp else None
    confirmed = timestamp is not None and now - timestamp <= _HEARTBEAT_TTL
    source_manifest = _sha(heartbeat.get("source_manifest_sha256")) if confirmed else None
    index = _sha(heartbeat.get("exact_index_sha256")) if confirmed else None
    return {
        "status": previous if confirmed and previous else "unknown",
        "last_status": previous,
        "observed_at": timestamp,
        "source": "main_api" if timestamp else None,
        "startup_status": _word(heartbeat.get("financial_startup_status"), _READER_STATUS) if timestamp else None,
        "catalog_release": (
            {"source_manifest_sha256": source_manifest, "exact_index_sha256": index}
            if source_manifest and index else None
        ),
    }


def gemini_observation(directory: Path | None, now: datetime) -> dict:
    heartbeat = _read(directory, _HEARTBEAT)
    config_time = _observation_time(heartbeat, now)
    config_fresh = config_time is not None and now - config_time <= _HEARTBEAT_TTL
    configured = heartbeat.get("gemini_configured") if config_fresh else None
    if type(configured) is not bool:
        configured = None
    stages = []
    for stage in STAGES:
        payload = _read(directory, f"gemini-{stage}.json")
        timestamp = _observation_time(payload, now)
        previous = _word(payload.get("status"), _STAGE_STATUS) if timestamp else None
        fresh = timestamp is not None and now - timestamp <= _GEMINI_TTL
        stages.append({
            "stage": stage,
            "status": previous if fresh and previous else "unknown",
            "last_status": previous,
            "observed_at": timestamp,
            "error_code": _word(payload.get("error_code"), _ERRORS) if previous else None,
            "http_status": _http_code(payload.get("http_status")) if previous else None,
            "model": _model(payload.get("model")) if previous else None,
        })
    last_event = max(
        (stage["observed_at"] for stage in stages if stage["observed_at"]), default=None
    )
    status = "unknown"
    if configured is False:
        status = "disabled"
    elif configured:
        observed = any(stage["status"] != "unknown" for stage in stages)
        status = "observed" if observed else "configured"
    return {
        "status": status, "configured": configured,
        "model": _model(heartbeat.get("gemini_model")) if configured is not None else None,
        "fallback_model": (
            _model(heartbeat.get("gemini_fallback_model")) if configured is not None else None
        ),
        "config_observed_at": config_time,
        "observed_at": last_event,
        "stages": stages,
    }


def record_gemini_stage(
    stage: str, status: str, *, error: Exception | None = None, error_code: str | None = None,
    model: str | None = None,
) -> None:
    """Keep one allowlisted result per stage until the heartbeat publishes it."""
    if (
        get_settings().operations_status_dir is None or stage not in STAGES
        or status not in _STAGE_STATUS
    ):
        return
    code = _word(error_code or getattr(error, "reason", None), _ERRORS)
    if code is None:
        code = {"rate_limited": "rate_limited",
                "timeout": "timeout", "rejected": "invalid_output"}.get(status)
    observed = {
        "status": status,
        "error_code": code,
        "http_status": _http_code(getattr(error, "status_code", None)),
        "model": _model(model),
        "observed_at": datetime.now(UTC).isoformat(),
    }
    with _pending_lock:
        _pending[stage] = observed


def _publish_heartbeat(directory: Path, settings, reports) -> None:
    # Read the metadata projection of the actual Main instance. Neither this
    # call nor an operator polling the receipt starts a worker or calls Gemini.
    try:
        catalog = reports.operations_catalog()
    except Exception as exc:
        logger.debug("Admin financial status unavailable (%s)", type(exc).__name__)
        catalog = {}
    release = catalog.get("catalog_release") or {}
    reader = _word(catalog.get("worker_status"), _READER_STATUS) if reports.enabled else "disabled"
    gemini = bool(
        settings.llm_enabled and (settings.gemini_api_key.strip() or pool_requested(settings))
    )
    _replace(directory, _HEARTBEAT, {
        "observed_at": datetime.now(UTC).isoformat(),
        "financial_status": reader,
        "financial_startup_status": _word(catalog.get("worker_startup"), _READER_STATUS),
        "source_manifest_sha256": _sha(release.get("source_manifest_sha256")),
        "exact_index_sha256": _sha(release.get("exact_index_sha256")),
        "gemini_configured": gemini,
        "gemini_model": _model(settings.gemini_model),
        "gemini_fallback_model": _model(getattr(settings, "gemini_market_fallback_model", None)),
    })
    with _pending_lock:
        stages = dict(_pending)
    for stage, payload in stages.items():
        _replace(directory, f"gemini-{stage}.json", payload)
        with _pending_lock:
            if _pending.get(stage) is payload:
                _pending.pop(stage)


async def publish_operations_status(settings, reports) -> None:
    directory = settings.operations_status_dir
    if directory is None:
        return
    while True:
        try:
            await asyncio.to_thread(_publish_heartbeat, directory, settings, reports)
        except OSError as exc:
            logger.debug("Admin status receipt unavailable (%s)", type(exc).__name__)
        await asyncio.sleep(_PERIOD_SECONDS)
