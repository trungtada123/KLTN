"""Small, redacted SSI response capture store for local contract debugging.

Captures are deliberately file based: this keeps the debugging path available
before PostgreSQL is installed and makes the exact provider payload inspectable.
The redactor runs recursively so nested SSI envelopes cannot accidentally leak
credentials or bearer tokens.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

_SENSITIVE_KEY = re.compile(
    r"(?:token|secret|password|passwd|authorization|private.?key|public.?key|api.?key|otp|transaction.?id)",
    re.IGNORECASE,
)
_DEFAULT_ROOT = Path(__file__).resolve().parents[4] / "artifacts" / "ssi-captures"


def _root() -> Path:
    configured = os.getenv("SSI_CAPTURE_DIR", "").strip()
    return Path(configured) if configured else _DEFAULT_ROOT


def _fallback_root() -> Path:
    local_app_data = os.getenv("LOCALAPPDATA", "")
    if local_app_data:
        return Path(local_app_data) / "FinAgent" / "ssi-captures"
    return Path(os.getenv("TEMP", ".")) / "FinAgent" / "ssi-captures"


def redact(value: Any, *, key: str = "") -> Any:
    """Return JSON-compatible data with provider credentials removed."""
    if key and _SENSITIVE_KEY.search(key):
        if value is None:
            return None
        return "[REDACTED]"
    if isinstance(value, dict):
        return {str(k): redact(v, key=str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, tuple):
        return [redact(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _digest(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=True, sort_keys=True, default=str).encode()
    return hashlib.sha256(encoded).hexdigest()[:16]


def write_capture(
    *,
    account_no: str,
    requested_account: str,
    responses: dict[str, Any],
    resolved_account: str | None = None,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    """Persist one redacted provider snapshot and return its public metadata."""
    captured_at = datetime.now(UTC).isoformat()
    safe_responses = redact(responses)
    capture_id = f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')}-{secrets.token_hex(4)}"
    record = {
        "capture_id": capture_id,
        "captured_at": captured_at,
        "account_no": account_no,
        "requested_account": requested_account,
        "resolved_account": resolved_account,
        "warnings": list(warnings or []),
        "response_digests": {name: _digest(payload) for name, payload in safe_responses.items()},
        "responses": safe_responses,
    }
    encoded = json.dumps(record, ensure_ascii=False, indent=2, default=str)
    target = None
    for root in (_root(), _fallback_root()):
        try:
            root.mkdir(parents=True, exist_ok=True)
            candidate = root / f"{capture_id}.json"
            candidate.write_text(encoded, encoding="utf-8")
            target = candidate
            break
        except OSError:
            continue
    if target is None:
        raise OSError("SSI capture storage is unavailable")
    return {k: v for k, v in record.items() if k != "responses"}


def _safe_capture_id(capture_id: str) -> str:
    if not re.fullmatch(r"[0-9A-Za-zTZ_-]+", capture_id):
        raise ValueError("invalid capture id")
    return capture_id


def read_capture(capture_id: str) -> dict[str, Any]:
    path = _root() / f"{_safe_capture_id(capture_id)}.json"
    if not path.is_file():
        raise FileNotFoundError(capture_id)
    return json.loads(path.read_text(encoding="utf-8"))


def list_captures(limit: int = 20) -> list[dict[str, Any]]:
    limit = max(1, min(limit, 100))
    files = sorted(_root().glob("*.json"), key=lambda path: path.name, reverse=True)
    result: list[dict[str, Any]] = []
    for path in files[:limit]:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            result.append({k: v for k, v in record.items() if k != "responses"})
        except (OSError, ValueError, json.JSONDecodeError):
            continue
    return result


def compare_captures(left_id: str, right_id: str) -> dict[str, Any]:
    left = read_capture(left_id)
    right = read_capture(right_id)
    left_responses = left.get("responses", {})
    right_responses = right.get("responses", {})
    keys = sorted(set(left_responses) | set(right_responses))
    return {
        "left": {k: left.get(k) for k in ("capture_id", "captured_at", "account_no", "resolved_account")},
        "right": {k: right.get(k) for k in ("capture_id", "captured_at", "account_no", "resolved_account")},
        "changed": {
            key: {"left": left_responses.get(key), "right": right_responses.get(key)}
            for key in keys
            if left_responses.get(key) != right_responses.get(key)
        },
    }


def capture_ssi_snapshot(
    *, account: str, requested_account: str, raw: dict[str, Any], normalized: dict[str, Any]
) -> dict[str, Any]:
    """Compatibility wrapper used by the Portfolio route."""
    responses = dict(raw)
    responses["normalized"] = normalized
    metadata = write_capture(
        account_no=account,
        requested_account=requested_account,
        resolved_account=account,
        responses=responses,
    )
    rows = normalized.get("holdings", []) if isinstance(normalized, dict) else []
    calculated_market_value = sum((Decimal(str(row.get("market_value", 0))) for row in rows), Decimal("0"))
    provider_market_value = normalized.get("lmv_non_marginable") if isinstance(normalized, dict) else None
    comparison = {
        "calculated_market_value": calculated_market_value,
        "provider_lmv_non_marginable": provider_market_value,
        "market_value_difference": (Decimal(str(provider_market_value)) - calculated_market_value) if provider_market_value is not None else None,
        "cash_plus_lmv_minus_debt": (normalized.get("cash") or 0) + (provider_market_value or 0) - (normalized.get("total_debt") or 0),
        "displayed_total_value": normalized.get("total_value") if isinstance(normalized, dict) else None,
        "displayed_unrealized_pnl": normalized.get("unrealized_pnl") if isinstance(normalized, dict) else None,
    }
    return {**metadata, "comparison": comparison}
