"""Process-shared Gemini credential scheduling; no HTTP and no stored API keys.

Reserve immediately before each actual provider attempt, then finish in a
finally-safe transport boundary. Limits here are configured safeguards, not a
claim that Google has granted those limits. Unknown project labels share one
conservative quota group. This module also runs in the isolated Python 3.11
financial worker via runpy.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import time
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_WORKLOADS = frozenset({"main", "financial"})
_QUOTA_REASONS = frozenset({"daily_quota", "rate_limit"})
_CREDENTIAL_ACCESS_REASONS = frozenset({
    "API_KEY_SERVICE_BLOCKED",
    "API_KEY_IP_ADDRESS_BLOCKED",
    "API_KEY_HTTP_REFERRER_BLOCKED",
    "API_KEY_ANDROID_APP_BLOCKED",
    "API_KEY_IOS_APP_BLOCKED",
})


@dataclass(frozen=True)
class Credential:
    alias: str
    key: str = field(repr=False)
    project: str = ""
    workloads: tuple[str, ...] = ("main", "financial")
    rpm: int = 15
    rpd: int = 500
    tpm: int = 180000

    def __post_init__(self) -> None:
        if not isinstance(self.alias, str) or not _LABEL.fullmatch(self.alias):
            raise ValueError("Credential alias must be a short non-secret identifier")
        if not isinstance(self.key, str) or not self.key.strip():
            raise ValueError("Credential key is missing")
        if any(character.isspace() for character in self.key):
            raise ValueError("Credential key must not contain whitespace")
        if not isinstance(self.project, str) or (
            self.project and not _LABEL.fullmatch(self.project)
        ):
            raise ValueError("Credential project must be a non-secret identifier")
        if (
            not isinstance(self.workloads, (tuple, list))
            or not self.workloads
            or any(value not in _WORKLOADS for value in self.workloads)
        ):
            raise ValueError("Credential workloads must be main and/or financial")
        for value in (self.rpm, self.rpd, self.tpm):
            if type(value) is not int or value < 1:
                raise ValueError("Credential limits must be positive integers")

    @property
    def identity(self) -> str:
        # Only the digest is stored. Rotating a key under the same alias gets a
        # fresh invalid-key state without resetting its project quota history.
        return hashlib.sha256(self.key.encode("utf-8")).hexdigest()

    @property
    def group(self) -> str:
        return self.project or "__unknown_project__"


def parse_credentials(config: str) -> list[Credential]:
    """Parse secret JSON without including its contents in validation errors."""
    try:
        records = json.loads(config)
        if not isinstance(records, list) or not 1 <= len(records) <= 32:
            raise ValueError
        allowed = {"alias", "key", "project", "workloads", "rpm", "rpd", "tpm"}
        credentials = []
        for record in records:
            if not isinstance(record, dict) or set(record) - allowed:
                raise ValueError
            item = dict(record)
            if "workloads" in item:
                if not isinstance(item["workloads"], list):
                    raise ValueError
                item["workloads"] = tuple(item["workloads"])
            credentials.append(Credential(**item))
        if len({value.alias for value in credentials}) != len(credentials):
            raise ValueError
        if len({value.identity for value in credentials}) != len(credentials):
            raise ValueError
        return credentials
    except (ValueError, TypeError, KeyError, OverflowError):
        raise ValueError("Invalid Gemini credential-pool configuration") from None


class PoolUnavailable(RuntimeError):
    def __init__(self, retry_after_seconds: float = 0, *, credential_busy: bool = False) -> None:
        super().__init__("No Gemini credential is currently available")
        self.retry_after_seconds = max(0.0, retry_after_seconds)
        self.credential_busy = credential_busy


@dataclass(frozen=True)
class Lease:
    token: str
    alias: str
    key: str = field(repr=False)
    credential_id: str = field(repr=False)
    group: str
    model: str
    attempt_id: int = field(default=0, repr=False)


@dataclass(frozen=True)
class Outcome:
    retryable: bool
    reason: str
    retry_after_seconds: float = 0

    @property
    def credential_failover(self) -> bool:
        return self.retryable and (
            self.reason in _QUOTA_REASONS
            or self.reason in {"invalid_credential", "credential_access_denied"}
        )


class PoolAttempts:
    """Select distinct credentials on rejection and bound service retries."""

    def __init__(self, provider_retries: int = 1) -> None:
        self.last_reason: str | None = None
        self._excluded: set[str] = set()
        self._transient_keys: set[str] = set()
        self._provider_retries = provider_retries

    @property
    def quota_rejected(self) -> bool:
        return self.last_reason in _QUOTA_REASONS

    def acquire(self, pool: CredentialPool, **arguments: Any) -> Lease:
        if self._transient_keys:
            try:
                return pool.acquire(exclude=self._excluded | self._transient_keys, **arguments)
            except PoolUnavailable:
                # A transient failure can be retried with the only usable key.
                pass
        return pool.acquire(exclude=self._excluded, **arguments)

    def retry_delay(self, lease: Lease, outcome: Outcome) -> float | None:
        self.last_reason = outcome.reason
        if outcome.reason == "provider_unavailable":
            if self._provider_retries <= 0:
                return None
            self._provider_retries -= 1
            self._transient_keys.add(lease.credential_id)
            return max(0.5, outcome.retry_after_seconds)
        if outcome.credential_failover:
            self._excluded.add(lease.credential_id)
            return 0.0
        return None


def _retry_delay(headers: Mapping[str, Any], payload: Any, now: float) -> float:
    delay = 0.0
    value = next((value for key, value in headers.items() if key.lower() == "retry-after"), None)
    if value is not None:
        try:
            delay = max(delay, float(value))
        except (ValueError, TypeError):
            try:
                delay = max(delay, parsedate_to_datetime(str(value)).timestamp() - now)
            except (ValueError, TypeError, OverflowError):
                pass
    if isinstance(payload, dict):
        error = payload.get("error", payload)
        details = error.get("details", []) if isinstance(error, dict) else []
        if isinstance(details, list):
            for detail in details:
                if not isinstance(detail, dict):
                    continue
                duration = detail.get("retryDelay")
                try:
                    if isinstance(duration, str) and duration.endswith("s"):
                        delay = max(delay, float(duration[:-1]))
                    elif isinstance(duration, dict):
                        delay = max(
                            delay,
                            float(duration.get("seconds", 0))
                            + float(duration.get("nanos", 0)) / 1_000_000_000,
                        )
                except (TypeError, ValueError, OverflowError):
                    pass
    return min(31 * 86400.0, max(0.0, delay)) if math.isfinite(delay) else 0.0


def _error_text(payload: Any) -> str:
    # Used only in memory to classify known provider reasons; never persisted.
    try:
        return json.dumps(payload, ensure_ascii=True).lower() if payload else ""
    except (TypeError, ValueError):
        return ""


def _credential_access_blocked(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    error = payload.get("error", payload)
    details = error.get("details") if isinstance(error, dict) else None
    return isinstance(details, list) and any(
        isinstance(detail, dict)
        and detail.get("@type") == "type.googleapis.com/google.rpc.ErrorInfo"
        and detail.get("domain") == "googleapis.com"
        and isinstance(detail.get("reason"), str)
        and detail["reason"] in _CREDENTIAL_ACCESS_REASONS
        for detail in details
    )


def _next_daily_reset(now: float) -> float:
    try:
        pacific = ZoneInfo("America/Los_Angeles")
        current = datetime.fromtimestamp(now, pacific)
        tomorrow = current.date() + timedelta(days=1)
        reset = datetime.combine(tomorrow, datetime.min.time(), tzinfo=pacific)
        return max(1.0, reset.timestamp() - now)
    except ZoneInfoNotFoundError:
        # Conservative on hosts without tzdata; Linux demo workers have it.
        return 86400.0


class CredentialPool:
    """Atomic cross-process reservations with durable project/model cooldowns."""

    def __init__(
        self,
        credentials: Iterable[Credential],
        state_path: str | Path,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.credentials = tuple(credentials)
        if (
            not self.credentials
            or len({item.alias for item in self.credentials}) != len(self.credentials)
            or len({item.identity for item in self.credentials}) != len(self.credentials)
        ):
            raise ValueError("Credential pool must contain unique nonempty credentials")
        self.path = Path(state_path)
        if not self.path.is_absolute() or self.path.is_symlink():
            raise ValueError("Credential-pool state must be an absolute local file path")
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # sqlite's default file mode can be broader than the intended secret
        # runtime directory. The database contains no keys, but is private.
        descriptor = os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600)
        os.close(descriptor)
        self.clock = clock
        with self._connection() as db:
            db.executescript(
                "CREATE TABLE IF NOT EXISTS credential_state ("
                "id TEXT PRIMARY KEY, disabled TEXT NOT NULL DEFAULT '');"
                "CREATE TABLE IF NOT EXISTS pool_cursor ("
                "scope TEXT PRIMARY KEY, value INTEGER NOT NULL);"
                "CREATE TABLE IF NOT EXISTS attempts ("
                "id INTEGER PRIMARY KEY, group_id TEXT NOT NULL, model TEXT NOT NULL,"
                "at REAL NOT NULL, tokens INTEGER NOT NULL);"
                "CREATE INDEX IF NOT EXISTS attempts_quota ON attempts(group_id,model,at);"
                "CREATE TABLE IF NOT EXISTS leases ("
                "token TEXT PRIMARY KEY, credential_id TEXT NOT NULL, expires REAL NOT NULL);"
                "CREATE INDEX IF NOT EXISTS active_credential ON leases(credential_id,expires);"
                "CREATE TABLE IF NOT EXISTS cooldowns ("
                "group_id TEXT NOT NULL, model TEXT NOT NULL, until REAL NOT NULL,"
                "reason TEXT NOT NULL, PRIMARY KEY(group_id,model));"
                "CREATE TABLE IF NOT EXISTS key_cooldowns ("
                "credential_id TEXT NOT NULL, model TEXT NOT NULL, until REAL NOT NULL,"
                "PRIMARY KEY(credential_id,model));"
            )

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(str(self.path), timeout=2)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=2000")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _limits(self, group: str) -> tuple[int, int, int]:
        members = [item for item in self.credentials if item.group == group]
        return (
            min(item.rpm for item in members),
            min(item.rpd for item in members),
            min(item.tpm for item in members),
        )

    def attempts(self, *, provider_retries: int = 1) -> PoolAttempts:
        return PoolAttempts(provider_retries)

    def acquire(
        self,
        *,
        model: str,
        workload: str,
        estimated_tokens: int = 0,
        exclude: Iterable[str] = (),
        lease_seconds: float = 30,
    ) -> Lease:
        if not isinstance(model, str) or not _LABEL.fullmatch(model):
            raise ValueError("Invalid Gemini model identifier")
        if workload not in _WORKLOADS:
            raise ValueError("Invalid Gemini workload")
        if type(estimated_tokens) is not int or estimated_tokens < 0:
            raise ValueError("Token estimate must be a nonnegative integer")
        if not math.isfinite(lease_seconds) or not 0 < lease_seconds <= 600:
            raise ValueError("Lease duration must be between zero and 600 seconds")
        now = self.clock()
        omitted = set(exclude)
        candidates = [item for item in self.credentials if workload in item.workloads]
        waits: list[float] = []
        busy_waits: list[float] = []
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM leases WHERE expires<=?", (now,))
            # This rolling safeguard persists across restarts. The provider's
            # daily rejection separately waits until its Pacific reset.
            db.execute("DELETE FROM attempts WHERE at<=?", (now - 86400,))
            scope = workload + ":" + model
            row = db.execute("SELECT value FROM pool_cursor WHERE scope=?", (scope,)).fetchone()
            cursor = row[0] if row else 0
            for offset in range(len(candidates)):
                index = (cursor + offset) % len(candidates)
                item = candidates[index]
                if item.alias in omitted or item.identity in omitted:
                    continue
                identity = item.identity
                disabled = db.execute(
                    "SELECT disabled FROM credential_state WHERE id=?", (identity,)
                ).fetchone()
                if disabled and disabled[0]:
                    continue
                busy = db.execute(
                    "SELECT MAX(expires) FROM leases WHERE credential_id=?", (identity,)
                ).fetchone()[0]
                group_pause = db.execute(
                    "SELECT until FROM cooldowns WHERE group_id=? AND model=?",
                    (item.group, model),
                ).fetchone()
                key_pause = db.execute(
                    "SELECT until FROM key_cooldowns WHERE credential_id=? AND model=?",
                    (identity, model),
                ).fetchone()
                until = max(
                    float(group_pause[0] if group_pause else 0),
                    float(key_pause[0] if key_pause else 0),
                )
                if until > now:
                    waits.append(until - now)
                    continue
                rpm, rpd, tpm = self._limits(item.group)
                recent = db.execute(
                    "SELECT at,tokens FROM attempts WHERE group_id=? AND model=? ORDER BY at",
                    (item.group, model),
                ).fetchall()
                minute = [event for event in recent if event[0] > now - 60]
                if len(recent) >= rpd:
                    waits.append(max(0.01, recent[0][0] + 86400 - now))
                    continue
                if len(minute) >= rpm or sum(event[1] for event in minute) + estimated_tokens > tpm:
                    waits.append(max(0.01, minute[0][0] + 60 - now) if minute else 60)
                    continue
                if busy is not None and busy > now:
                    busy_waits.append(busy - now)
                    continue
                token = uuid.uuid4().hex
                db.execute(
                    "INSERT INTO leases(token,credential_id,expires) VALUES(?,?,?)",
                    (token, identity, now + lease_seconds),
                )
                attempt = db.execute(
                    "INSERT INTO attempts(group_id,model,at,tokens) VALUES(?,?,?,?)",
                    (item.group, model, now, estimated_tokens),
                )
                db.execute(
                    "INSERT INTO pool_cursor(scope,value) VALUES(?,?) "
                    "ON CONFLICT(scope) DO UPDATE SET value=excluded.value",
                    (scope, (index + 1) % len(candidates)),
                )
                return Lease(
                    token,
                    item.alias,
                    item.key,
                    identity,
                    item.group,
                    model,
                    int(attempt.lastrowid or 0),
                )
        if busy_waits:
            raise PoolUnavailable(min(busy_waits), credential_busy=True)
        raise PoolUnavailable(min(waits) if waits else 0)

    def finish(
        self,
        lease: Lease,
        *,
        status_code: int | None = None,
        headers: Mapping[str, Any] | None = None,
        error_payload: Any = None,
    ) -> Outcome:
        now = self.clock()
        error = _error_text(error_payload)
        delay = _retry_delay(headers or {}, error_payload, now)
        invalid_key = status_code == 401 or (
            status_code in {400, 403}
            and any(
                marker in error
                for marker in (
                    "api_key_invalid",
                    "api key not valid",
                    "api key expired",
                    "api_key_expired",
                    "key was reported as leaked",
                )
            )
        )
        credential_access_blocked = status_code in {400, 403} and _credential_access_blocked(
            error_payload
        )
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            # Idempotent completion: a repeated cleanup cannot extend a pause.
            deleted = db.execute("DELETE FROM leases WHERE token=?", (lease.token,)).rowcount
            if not deleted:
                return Outcome(False, "lease_already_finished")
            usage = error_payload.get("usageMetadata") if isinstance(error_payload, dict) else None
            actual_input = usage.get("promptTokenCount") if isinstance(usage, dict) else None
            if type(actual_input) is int and actual_input >= 0:
                db.execute(
                    "UPDATE attempts SET tokens=? WHERE id=? AND group_id=? AND model=?",
                    (actual_input, lease.attempt_id, lease.group, lease.model),
                )
            if invalid_key:
                db.execute(
                    "INSERT INTO credential_state(id,disabled) VALUES(?,?) "
                    "ON CONFLICT(id) DO UPDATE SET disabled=excluded.disabled",
                    (lease.credential_id, "invalid_credential"),
                )
                return Outcome(True, "invalid_credential")
            if status_code == 429:
                daily = any(
                    marker in error
                    for marker in ("perday", "per_day", "daily", "requests/day")
                )
                delay = max(delay, _next_daily_reset(now)) if daily else delay or 60.0
                reason = "daily_quota" if daily else "rate_limit"
                db.execute(
                    "INSERT INTO cooldowns(group_id,model,until,reason) VALUES(?,?,?,?) "
                    "ON CONFLICT(group_id,model) DO UPDATE SET "
                    "until=MAX(cooldowns.until,excluded.until),reason=excluded.reason",
                    (lease.group, lease.model, now + delay, reason),
                )
                return Outcome(True, reason, delay)
            if credential_access_blocked or status_code in {None, 408, 500, 502, 503, 504}:
                # Restrictions can be edited. Pause only this key and model.
                reason = "credential_access_denied" if credential_access_blocked else (
                    "provider_unavailable"
                )
                delay = max(delay, 300.0 if credential_access_blocked else 0.5)
                db.execute(
                    "INSERT INTO key_cooldowns(credential_id,model,until) VALUES(?,?,?) "
                    "ON CONFLICT(credential_id,model) DO UPDATE SET "
                    "until=MAX(key_cooldowns.until,excluded.until)",
                    (lease.credential_id, lease.model, now + delay),
                )
                return Outcome(True, reason, delay)
            if 200 <= status_code < 300:
                return Outcome(False, "success")
            return Outcome(False, "request_rejected")

    def snapshot(self) -> dict[str, Any]:
        """Return aliases and state only, never values or credential digests."""
        now = self.clock()
        records = []
        with self._connection() as db:
            for item in self.credentials:
                row = db.execute(
                    "SELECT disabled FROM credential_state WHERE id=?", (item.identity,)
                ).fetchone()
                attempts = db.execute(
                    "SELECT COUNT(*) FROM attempts WHERE group_id=? AND at>?",
                    (item.group, now - 86400),
                ).fetchone()[0]
                records.append(
                    {
                        "alias": item.alias,
                        "project": item.project or "unknown",
                        "workloads": list(item.workloads),
                        "disabled": bool(row and row[0]),
                        "group_attempts_last_24h": attempts,
                    }
                )
        return {"credentials": records}
