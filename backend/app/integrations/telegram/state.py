"""Durable, bounded Telegram polling state backed only by SQLite.

The caller chooses the state file explicitly, for example
``<project-root>/.runtime/telegram/state.sqlite3``. Update execution is
at-least-once only while an update remains in ``received``: records found in
``running`` at startup become terminal failures so a costly handler or an
outgoing message is not blindly replayed after a crash.

The bounded queue reserves two additional pending slots for control
commands. Pollers must persist and acknowledge updates in delivery order and
stop at the first ``QueueFull``; a reserved slot cannot safely acknowledge a
control update behind an earlier unpersisted update.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from .commands import parse_command
from .report_catalog import DOCUMENT_ID

_SCHEMA_VERSION = 3
_DEFAULT_CONTEXT_TTL_SECONDS = 30 * 60
_DEFAULT_UPDATE_RETENTION_SECONDS = 30 * 24 * 60 * 60
_UPDATE_ID_RESET_GRACE_SECONDS = 6 * 24 * 60 * 60
_MAX_UPDATE_BYTES = 2 * 1024 * 1024
_CONTROL_RESERVED_SLOTS = 2
_PENDING_COMMAND_TTL_SECONDS = 10 * 60
_FAILURE_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_CONVERSATION_CAPABILITY_RE = re.compile(r"^[A-Za-z0-9_-]{32,128}$")


class TelegramStateError(RuntimeError):
    """Base for local persistence lifecycle errors."""


class QueueFull(TelegramStateError):
    """Raised without advancing the durable polling cursor when queue is full."""


class InvalidTransition(TelegramStateError):
    """An update was moved through an unsupported lifecycle transition."""


class PollingLockUnavailable(TelegramStateError):
    """Another local process currently owns the polling lock."""


class WatchlistResult(StrEnum):
    ADDED = "added"
    ALREADY_PRESENT = "already_present"
    LIMIT_REACHED = "limit_reached"


@dataclass(frozen=True, slots=True)
class BackendConversation:
    """A chat's private API capability and its current durable conversation."""

    conversation_id: str | None
    capability: str


@dataclass(frozen=True, slots=True)
class StoredUpdate:
    update_id: int
    payload: dict[str, Any]
    status: str
    attempts: int
    created_at: float
    updated_at: float
    failure_code: str | None = None
    priority: bool = False

    def __getitem__(self, key: str) -> Any:
        """Support mapping-style access for lightweight worker adapters."""
        if key not in {
            "update_id",
            "payload",
            "status",
            "attempts",
            "created_at",
            "updated_at",
            "failure_code",
            "priority",
        }:
            raise KeyError(key)
        return getattr(self, key)


def resolve_runtime_path(project_root: str | Path, configured_path: str | Path) -> Path:
    """Resolve an explicit runtime path relative to the supplied project root."""
    root = Path(project_root).expanduser().resolve()
    path = Path(configured_path).expanduser()
    if path.is_absolute():
        return path
    resolved = (root / path).resolve()
    if not resolved.is_relative_to(root):
        raise ValueError("relative Telegram runtime path must stay within project root")
    return resolved


class SQLiteTelegramState:
    """Transactional Telegram update queue and per-user lightweight state."""

    def __init__(
        self,
        path: str | Path,
        *,
        max_queue_size: int = 64,
        watchlist_limit: int = 20,
        context_ttl_seconds: int = _DEFAULT_CONTEXT_TTL_SECONDS,
        update_retention_seconds: int = _DEFAULT_UPDATE_RETENTION_SECONDS,
        busy_timeout_seconds: float = 5.0,
    ) -> None:
        self.path = Path(path).expanduser()
        if max_queue_size < 1:
            raise ValueError("max_queue_size must be at least 1")
        if watchlist_limit < 1:
            raise ValueError("watchlist_limit must be at least 1")
        if context_ttl_seconds < 1:
            raise ValueError("context_ttl_seconds must be at least 1")
        if update_retention_seconds < 1:
            raise ValueError("update_retention_seconds must be at least 1")
        if busy_timeout_seconds <= 0:
            raise ValueError("busy_timeout_seconds must be positive")
        self.max_queue_size = max_queue_size
        self.watchlist_limit = watchlist_limit
        self.context_ttl_seconds = context_ttl_seconds
        self.update_retention_seconds = update_retention_seconds
        self.busy_timeout_seconds = busy_timeout_seconds
        self._init_lock = threading.Lock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.path,
            timeout=self.busy_timeout_seconds,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA synchronous = FULL")
        connection.execute(f"PRAGMA busy_timeout = {int(self.busy_timeout_seconds * 1000)}")
        return connection

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._init_lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            connection = self._connect()
            try:
                connection.execute("PRAGMA journal_mode = WAL")
                version = int(connection.execute("PRAGMA user_version").fetchone()[0])
                if version > _SCHEMA_VERSION:
                    raise TelegramStateError("Telegram state database has a newer schema")
                connection.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS telegram_updates (
                        update_id INTEGER PRIMARY KEY,
                        payload_json TEXT NOT NULL,
                        status TEXT NOT NULL CHECK (
                            status IN ('received', 'running', 'completed', 'failed')
                        ),
                        attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
                        priority INTEGER NOT NULL DEFAULT 0 CHECK (priority IN (0, 1)),
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL,
                        failure_code TEXT
                    );
                    CREATE INDEX IF NOT EXISTS ix_telegram_updates_status_order
                        ON telegram_updates(status, update_id);
                    CREATE TABLE IF NOT EXISTS telegram_meta (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS telegram_context (
                        user_key TEXT PRIMARY KEY,
                        last_ticker TEXT,
                        updated_at REAL NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS telegram_watchlist (
                        user_key TEXT NOT NULL,
                        ticker TEXT NOT NULL,
                        position INTEGER NOT NULL,
                        updated_at REAL NOT NULL,
                        PRIMARY KEY (user_key, ticker),
                        UNIQUE (user_key, position)
                    );
                    CREATE TABLE IF NOT EXISTS telegram_conversations (
                        user_key TEXT PRIMARY KEY,
                        conversation_id TEXT,
                        capability TEXT NOT NULL,
                        updated_at REAL NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS telegram_pdf_sources (
                        user_key TEXT NOT NULL,
                        source_key TEXT NOT NULL,
                        payload TEXT NOT NULL,
                        created_at REAL NOT NULL,
                        PRIMARY KEY (user_key, source_key)
                    );
                    CREATE TABLE IF NOT EXISTS telegram_pending_actions (
                        user_key TEXT PRIMARY KEY,
                        command TEXT NOT NULL,
                        expires_at REAL NOT NULL
                    );
                    INSERT OR IGNORE INTO telegram_meta(key, value) VALUES ('last_update_id', '');
                    INSERT OR IGNORE INTO telegram_meta(key, value) VALUES ('last_update_at', '');
                    """
                )
                columns = {
                    row["name"]
                    for row in connection.execute("PRAGMA table_info(telegram_updates)").fetchall()
                }
                if "priority" not in columns:
                    connection.execute(
                        """ALTER TABLE telegram_updates ADD COLUMN priority INTEGER NOT NULL
                           DEFAULT 0 CHECK (priority IN (0, 1))"""
                    )
                connection.execute(
                    """CREATE INDEX IF NOT EXISTS ix_telegram_updates_claim_order
                       ON telegram_updates(status, priority DESC, update_id)"""
                )
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
            finally:
                connection.close()
            if os.name != "nt":
                try:
                    self.path.chmod(0o600)
                    for suffix in ("-wal", "-shm"):
                        sidecar = Path(f"{self.path}{suffix}")
                        if sidecar.exists():
                            sidecar.chmod(0o600)
                except OSError:
                    # The database still uses SQLite transactions; restrictive
                    # mode bits are defense in depth on POSIX systems.
                    pass

    @staticmethod
    def _validate_update_id(update_id: int) -> None:
        if not isinstance(update_id, int) or isinstance(update_id, bool) or update_id < 0:
            raise ValueError("update_id must be a non-negative integer")

    @staticmethod
    def _timestamp(now: float | None) -> float:
        return time.time() if now is None else float(now)

    @staticmethod
    def _owner_key(user_id: int | str) -> str:
        if isinstance(user_id, bool):
            raise ValueError("user_id must be a positive integer or non-empty string")
        value = str(user_id).strip()
        if not value or len(value) > 128 or (isinstance(user_id, int) and user_id <= 0):
            raise ValueError("user_id must be a positive integer or non-empty string")
        return value

    @staticmethod
    def _ticker(ticker: str) -> str:
        value = ticker.strip().upper()
        if not value or len(value) > 16:
            raise ValueError("ticker must contain 1 to 16 characters")
        return value

    @staticmethod
    def _is_control_update(payload: Mapping[str, Any]) -> bool:
        callback = payload.get("callback_query")
        if isinstance(callback, Mapping):
            data = callback.get("data")
            if isinstance(data, str) and (
                data.startswith("astro:cancel:") or data == "astro:new_question"
            ):
                return True
        message = payload.get("message")
        text = message.get("text") if isinstance(message, Mapping) else None
        if isinstance(text, str) and text.startswith("/"):
            command = text.strip().split(maxsplit=1)[0].split("@", 1)[0].casefold()
            return command in {"/cancel", "/new", "/reset"}
        return False

    @staticmethod
    def _transaction(connection: sqlite3.Connection) -> None:
        connection.execute("BEGIN IMMEDIATE")

    @property
    def next_offset(self) -> int | None:
        """Telegram getUpdates offset for the highest durably accepted update."""
        return self.get_offset()

    def get_offset(self) -> int | None:
        return self.offset_at()

    def offset_at(self, *, now: float | None = None) -> int | None:
        """Return a safe cursor, re-baselining before Telegram's ID reset window.

        Telegram can choose a random update ID after a week without updates. An
        old, larger offset may otherwise confirm a new lower-ID update before
        this process persists it, so no offset is sent after six quiet days.
        """
        timestamp = self._timestamp(now)
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT key, value FROM telegram_meta
                   WHERE key IN ('last_update_id', 'last_update_at')"""
            ).fetchall()
        meta = {row["key"]: row["value"] for row in rows}
        update_id = meta.get("last_update_id", "")
        accepted_at = meta.get("last_update_at", "")
        if not update_id or not accepted_at:
            return None
        try:
            accepted_at_seconds = float(accepted_at)
            if (
                accepted_at_seconds > timestamp
                or timestamp - accepted_at_seconds >= _UPDATE_ID_RESET_GRACE_SECONDS
            ):
                return None
            return int(update_id) + 1
        except (TypeError, ValueError):
            return None

    def enqueue_update(
        self,
        update_id: int,
        payload: Mapping[str, Any],
        *,
        now: float | None = None,
    ) -> bool:
        """Persist an update before cursor advancement; duplicates are ignored.

        ``False`` means this update ID is already known. Queue overflow raises
        :class:`QueueFull` and leaves the cursor unchanged. Control commands
        may use two slots beyond the normal queue limit; callers still must
        stop at the first full update to preserve delivery order.
        """
        self._validate_update_id(update_id)
        if not isinstance(payload, Mapping):
            raise TypeError("update payload must be a mapping")
        payload_json = json.dumps(dict(payload), ensure_ascii=False, separators=(",", ":"))
        if len(payload_json.encode("utf-8")) > _MAX_UPDATE_BYTES:
            raise ValueError("Telegram update payload is too large")
        is_control = self._is_control_update(payload)
        timestamp = self._timestamp(now)

        with self._connection() as connection:
            self._transaction(connection)
            try:
                known = connection.execute(
                    "SELECT 1 FROM telegram_updates WHERE update_id = ?", (update_id,)
                ).fetchone()
                if known:
                    self._set_cursor(connection, update_id, timestamp)
                    connection.execute("COMMIT")
                    return False
                count = connection.execute(
                    "SELECT COUNT(*) FROM telegram_updates WHERE status IN ('received', 'running')"
                ).fetchone()[0]
                capacity = self.max_queue_size + (_CONTROL_RESERVED_SLOTS if is_control else 0)
                if count >= capacity:
                    connection.execute("ROLLBACK")
                    raise QueueFull("Telegram update queue is full")
                connection.execute(
                    """INSERT INTO telegram_updates
                       (update_id, payload_json, status, attempts, priority, created_at, updated_at)
                       VALUES (?, ?, 'received', 0, ?, ?, ?)""",
                    (
                        update_id,
                        payload_json,
                        int(is_control),
                        timestamp,
                        timestamp,
                    ),
                )
                # Keep the last accepted ID in delivery order. Telegram can
                # reset IDs to a random value after a week without updates.
                self._set_cursor(connection, update_id, timestamp)
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
        return True

    def cancel_pending_queries(
        self,
        chat_id: int,
        *,
        before_update_id: int | None = None,
        now: float | None = None,
    ) -> int:
        """Cancel queued query messages for one private chat before a control.

        Only ``received`` non-control message updates are considered. Running
        work cannot be safely interrupted across processes, and callback
        updates are never interpreted as chat commands. The cutoff uses the
        durable creation timestamp because Telegram update IDs can be reset.
        Matching payloads are scrubbed while retaining failed tombstones.
        """
        if type(chat_id) is not int or chat_id <= 0:
            raise ValueError("chat_id must be a positive integer")
        if before_update_id is not None:
            self._validate_update_id(before_update_id)
        timestamp = self._timestamp(now)

        with self._connection() as connection:
            self._transaction(connection)
            try:
                if before_update_id is None:
                    cutoff = timestamp
                else:
                    control = connection.execute(
                        "SELECT created_at FROM telegram_updates WHERE update_id = ?",
                        (before_update_id,),
                    ).fetchone()
                    if control is None:
                        raise TelegramStateError("control update is not persisted")
                    cutoff = float(control["created_at"])

                rows = connection.execute(
                    """SELECT update_id, payload_json FROM telegram_updates
                       WHERE status = 'received' AND priority = 0 AND created_at <= ?
                       ORDER BY created_at, rowid""",
                    (cutoff,),
                ).fetchall()
                cancelled: list[int] = []
                for row in rows:
                    payload = json.loads(row["payload_json"])
                    message = payload.get("message")
                    if not isinstance(message, dict):
                        continue
                    chat = message.get("chat")
                    sender = message.get("from")
                    if (
                        not isinstance(chat, dict)
                        or chat.get("type") != "private"
                        or type(chat.get("id")) is not int
                        or chat["id"] != chat_id
                        or not isinstance(sender, dict)
                        or type(sender.get("id")) is not int
                        or sender["id"] != chat_id
                    ):
                        continue
                    text = message.get("text")
                    if not isinstance(text, str) or parse_command(text).kind != "query":
                        continue
                    cancelled.append(int(row["update_id"]))

                for update_id in cancelled:
                    connection.execute(
                        """UPDATE telegram_updates SET status = 'failed',
                                  payload_json = '{}', failure_code = 'cancelled', updated_at = ?
                           WHERE update_id = ? AND status = 'received'""",
                        (timestamp, update_id),
                    )
                connection.execute("COMMIT")
                return len(cancelled)
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise

    @staticmethod
    def _set_cursor(
        connection: sqlite3.Connection,
        update_id: int,
        timestamp: float,
    ) -> None:
        connection.execute(
            "UPDATE telegram_meta SET value = ? WHERE key = 'last_update_id'",
            (str(update_id),),
        )
        connection.execute(
            "UPDATE telegram_meta SET value = ? WHERE key = 'last_update_at'",
            (str(timestamp),),
        )

    @staticmethod
    def _record(row: sqlite3.Row | None) -> StoredUpdate | None:
        if row is None:
            return None
        return StoredUpdate(
            update_id=int(row["update_id"]),
            payload=json.loads(row["payload_json"]),
            status=str(row["status"]),
            attempts=int(row["attempts"]),
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
            failure_code=row["failure_code"],
            priority=bool(row["priority"]),
        )

    def _claim(
        self,
        connection: sqlite3.Connection,
        update_id: int | None,
        now: float,
        *,
        control_only: bool = False,
    ) -> StoredUpdate | None:
        if update_id is None:
            if control_only:
                row = connection.execute(
                    """SELECT * FROM telegram_updates WHERE status = 'received' AND priority = 1
                       ORDER BY update_id LIMIT 1"""
                ).fetchone()
            else:
                row = connection.execute(
                    """SELECT * FROM telegram_updates WHERE status = 'received'
                       ORDER BY priority DESC, update_id LIMIT 1"""
                ).fetchone()
        else:
            row = connection.execute(
                "SELECT * FROM telegram_updates WHERE update_id = ? AND status = 'received'",
                (update_id,),
            ).fetchone()
        if row is None:
            return None
        connection.execute(
            """UPDATE telegram_updates SET status = 'running', attempts = attempts + 1,
               updated_at = ? WHERE update_id = ? AND status = 'received'""",
            (now, row["update_id"]),
        )
        claimed = connection.execute(
            "SELECT * FROM telegram_updates WHERE update_id = ?", (row["update_id"],)
        ).fetchone()
        return self._record(claimed)

    def claim_next(
        self,
        *,
        now: float | None = None,
        control_only: bool = False,
    ) -> StoredUpdate | None:
        """Claim priority commands first, or only pending control commands."""
        timestamp = self._timestamp(now)
        with self._connection() as connection:
            self._transaction(connection)
            try:
                record = self._claim(connection, None, timestamp, control_only=control_only)
                connection.execute("COMMIT")
                return record
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise

    def claim_control_next(self, *, now: float | None = None) -> StoredUpdate | None:
        """Claim the oldest /cancel, /new, /reset, or control callback update."""
        return self.claim_next(now=now, control_only=True)

    def claim_update(self, update_id: int, *, now: float | None = None) -> StoredUpdate | None:
        """Claim one known queued update, useful for bounded worker scheduling."""
        self._validate_update_id(update_id)
        timestamp = self._timestamp(now)
        with self._connection() as connection:
            self._transaction(connection)
            try:
                record = self._claim(connection, update_id, timestamp)
                connection.execute("COMMIT")
                return record
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise

    def complete_update(self, update_id: int, *, now: float | None = None) -> None:
        self._finish_update(update_id, status="completed", failure_code=None, now=now)

    def fail_update(
        self,
        update_id: int,
        failure_code: str = "handler_error",
        *,
        now: float | None = None,
    ) -> None:
        if not _FAILURE_CODE_RE.fullmatch(failure_code):
            raise ValueError("failure_code must use 1 to 64 letters, digits, '_' or '-'")
        self._finish_update(update_id, status="failed", failure_code=failure_code, now=now)

    def _finish_update(
        self,
        update_id: int,
        *,
        status: str,
        failure_code: str | None,
        now: float | None,
    ) -> None:
        self._validate_update_id(update_id)
        with self._connection() as connection:
            self._transaction(connection)
            try:
                cursor = connection.execute(
                    """UPDATE telegram_updates SET status = ?, failure_code = ?,
                       payload_json = '{}', updated_at = ?
                       WHERE update_id = ? AND status = 'running'""",
                    (status, failure_code, self._timestamp(now), update_id),
                )
                if cursor.rowcount != 1:
                    raise InvalidTransition("Only a running Telegram update can be finalized")
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise

    def recover_interrupted(self, *, now: float | None = None) -> int:
        """Mark old running work terminal instead of risking duplicate side effects."""
        with self._connection() as connection:
            cursor = connection.execute(
                """UPDATE telegram_updates
                   SET status = 'failed', failure_code = 'interrupted_on_restart',
                       payload_json = '{}', updated_at = ?
                   WHERE status = 'running'""",
                (self._timestamp(now),),
            )
            return cursor.rowcount

    def get_update(self, update_id: int) -> StoredUpdate | None:
        self._validate_update_id(update_id)
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM telegram_updates WHERE update_id = ?", (update_id,)
            ).fetchone()
        return self._record(row)

    def pending_count(self) -> int:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT COUNT(*) FROM telegram_updates WHERE status IN ('received', 'running')"
            ).fetchone()
        return int(row[0])

    def failed_count(self) -> int:
        """Count terminal failures in the retained queue history."""
        with self._connection() as connection:
            row = connection.execute(
                "SELECT COUNT(*) FROM telegram_updates WHERE status = 'failed'"
            ).fetchone()
        return int(row[0])

    def set_last_ticker(
        self,
        user_id: int | str,
        ticker: str,
        *,
        now: float | None = None,
    ) -> None:
        user_key = self._owner_key(user_id)
        symbol = self._ticker(ticker)
        timestamp = self._timestamp(now)
        with self._connection() as connection:
            connection.execute(
                """INSERT INTO telegram_context(user_key, last_ticker, updated_at)
                   VALUES (?, ?, ?)
                   ON CONFLICT(user_key) DO UPDATE SET
                     last_ticker = excluded.last_ticker, updated_at = excluded.updated_at""",
                (user_key, symbol, timestamp),
            )

    def get_last_ticker(self, user_id: int | str, *, now: float | None = None) -> str | None:
        user_key = self._owner_key(user_id)
        timestamp = self._timestamp(now)
        with self._connection() as connection:
            self._transaction(connection)
            try:
                row = connection.execute(
                    "SELECT last_ticker, updated_at FROM telegram_context WHERE user_key = ?",
                    (user_key,),
                ).fetchone()
                if row is None:
                    connection.execute("COMMIT")
                    return None
                if timestamp - float(row["updated_at"]) >= self.context_ttl_seconds:
                    connection.execute(
                        "DELETE FROM telegram_context WHERE user_key = ?", (user_key,)
                    )
                    connection.execute("COMMIT")
                    return None
                connection.execute("COMMIT")
                return str(row["last_ticker"]) if row["last_ticker"] else None
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise

    def clear_context(self, user_id: int | str) -> bool:
        user_key = self._owner_key(user_id)
        with self._connection() as connection:
            cursor = connection.execute(
                "DELETE FROM telegram_context WHERE user_key = ?", (user_key,)
            )
        return cursor.rowcount > 0

    @staticmethod
    def _conversation_capability(value: str) -> str:
        if not isinstance(value, str) or _CONVERSATION_CAPABILITY_RE.fullmatch(value) is None:
            raise ValueError("conversation capability must be URL-safe and 32 to 128 characters")
        return value

    @staticmethod
    def _conversation_id(value: str) -> str:
        if not isinstance(value, str) or not value or len(value) > 128:
            raise ValueError("conversation id must contain 1 to 128 characters")
        return value

    @staticmethod
    def _backend_conversation(row: sqlite3.Row | None) -> BackendConversation | None:
        if row is None:
            return None
        capability = str(row["capability"])
        if _CONVERSATION_CAPABILITY_RE.fullmatch(capability) is None:
            raise TelegramStateError("stored Telegram conversation capability is invalid")
        conversation_id = row["conversation_id"]
        return BackendConversation(
            conversation_id=str(conversation_id) if conversation_id else None,
            capability=capability,
        )

    def get_backend_conversation(self, user_id: int | str) -> BackendConversation | None:
        user_key = self._owner_key(user_id)
        with self._connection() as connection:
            row = connection.execute(
                "SELECT conversation_id, capability FROM telegram_conversations WHERE user_key = ?",
                (user_key,),
            ).fetchone()
        return self._backend_conversation(row)

    def ensure_backend_conversation(
        self,
        user_id: int | str,
        capability: str,
        *,
        now: float | None = None,
    ) -> BackendConversation:
        """Persist a generated capability before making a create request.

        If the process stops after the API created the conversation but before
        its response was saved locally, the same capability can list and recover
        that conversation after restart.
        """
        user_key = self._owner_key(user_id)
        clean_capability = self._conversation_capability(capability)
        timestamp = self._timestamp(now)
        with self._connection() as connection:
            self._transaction(connection)
            try:
                exists = connection.execute(
                    "SELECT 1 FROM telegram_conversations WHERE user_key = ?", (user_key,)
                ).fetchone()
                if exists is None:
                    count = int(
                        connection.execute(
                            "SELECT COUNT(*) FROM telegram_conversations"
                        ).fetchone()[0]
                    )
                    if count >= 4096:
                        raise TelegramStateError("Telegram conversation state is full")
                    connection.execute(
                        """INSERT INTO telegram_conversations
                           (user_key, conversation_id, capability, updated_at)
                           VALUES (?, NULL, ?, ?)""",
                        (user_key, clean_capability, timestamp),
                    )
                row = connection.execute(
                    "SELECT conversation_id, capability FROM telegram_conversations "
                    "WHERE user_key = ?",
                    (user_key,),
                ).fetchone()
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
        result = self._backend_conversation(row)
        if result is None:
            raise TelegramStateError("Telegram conversation state could not be read")
        return result

    def set_backend_conversation_id(
        self,
        user_id: int | str,
        conversation_id: str,
        capability: str,
        *,
        now: float | None = None,
    ) -> None:
        user_key = self._owner_key(user_id)
        clean_id = self._conversation_id(conversation_id)
        clean_capability = self._conversation_capability(capability)
        with self._connection() as connection:
            cursor = connection.execute(
                """UPDATE telegram_conversations
                   SET conversation_id = ?, updated_at = ?
                   WHERE user_key = ? AND capability = ?""",
                (clean_id, self._timestamp(now), user_key, clean_capability),
            )
        if cursor.rowcount != 1:
            raise TelegramStateError("Telegram conversation binding changed unexpectedly")

    def clear_backend_conversation(self, user_id: int | str) -> bool:
        user_key = self._owner_key(user_id)
        with self._connection() as connection:
            cursor = connection.execute(
                "DELETE FROM telegram_conversations WHERE user_key = ?", (user_key,)
            )
        return cursor.rowcount > 0

    def save_pdf_source(self, user_id: int | str, source_key: str, payload: dict) -> None:
        """Keep source buttons chat-scoped and readable after a worker restart."""
        with self._connection() as db, db:
            db.execute(
                "DELETE FROM telegram_pdf_sources WHERE created_at < ?",
                (time.time() - self.update_retention_seconds,),
            )
            db.execute(
                "INSERT OR REPLACE INTO telegram_pdf_sources VALUES (?, ?, ?, ?)",
                (str(user_id), source_key, json.dumps(payload), time.time()),
            )
            db.execute(
                "DELETE FROM telegram_pdf_sources WHERE user_key = ? AND source_key NOT IN "
                "(SELECT source_key FROM telegram_pdf_sources WHERE user_key = ? "
                "ORDER BY created_at DESC LIMIT 30)",
                (str(user_id), str(user_id)),
            )

    def pdf_source(self, user_id: int | str, source_key: str) -> dict | None:
        with self._connection() as db:
            row = db.execute(
                "SELECT payload FROM telegram_pdf_sources WHERE user_key = ? "
                "AND source_key = ? AND created_at >= ?",
                (str(user_id), source_key, time.time() - self.update_retention_seconds),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def set_pending_command(
        self, user_id: int | str, command: str, *, now: float | None = None,
    ) -> None:
        """Remember only the selected action, never its future user-supplied input."""
        if parse_command(command).kind != "prompt":
            raise ValueError("Pending command must be an argument-free guided action")
        self._set_pending_action(user_id, command, now=now)

    def set_pending_report(
        self, user_id: int | str, document_id: str, *, now: float | None = None,
    ) -> None:
        """Apply the selected report to the next free question only."""
        if DOCUMENT_ID.fullmatch(document_id) is None:
            raise ValueError("Invalid selected report identifier")
        self._set_pending_action(user_id, f"report:{document_id}", now=now)

    def _set_pending_action(
        self, user_id: int | str, command: str, *, now: float | None = None,
    ) -> None:
        user_key = self._owner_key(user_id)
        with self._connection() as connection:
            connection.execute(
                "INSERT INTO telegram_pending_actions VALUES (?, ?, ?) "
                "ON CONFLICT(user_key) DO UPDATE SET command=excluded.command, "
                "expires_at=excluded.expires_at",
                (user_key, command, self._timestamp(now) + _PENDING_COMMAND_TTL_SECONDS),
            )

    def take_pending_command(
        self, user_id: int | str, *, now: float | None = None,
    ) -> str | None:
        """Consume at most one unexpired action for this chat, across worker restarts."""
        user_key = self._owner_key(user_id)
        timestamp = self._timestamp(now)
        with self._connection() as connection:
            self._transaction(connection)
            try:
                row = connection.execute(
                    "SELECT command, expires_at FROM telegram_pending_actions WHERE user_key=?",
                    (user_key,),
                ).fetchone()
                connection.execute(
                    "DELETE FROM telegram_pending_actions WHERE user_key=?", (user_key,),
                )
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
        if row is None or float(row["expires_at"]) <= timestamp:
            return None
        return str(row["command"])

    def clear_pending_command(self, user_id: int | str) -> bool:
        with self._connection() as connection:
            result = connection.execute(
                "DELETE FROM telegram_pending_actions WHERE user_key=?",
                (self._owner_key(user_id),),
            )
        return result.rowcount > 0

    def list_watchlist(self, user_id: int | str) -> tuple[str, ...]:
        user_key = self._owner_key(user_id)
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT ticker FROM telegram_watchlist WHERE user_key = ? ORDER BY position",
                (user_key,),
            ).fetchall()
        return tuple(str(row["ticker"]) for row in rows)

    def add_watchlist_ticker(
        self,
        user_id: int | str,
        ticker: str,
        *,
        now: float | None = None,
    ) -> WatchlistResult:
        user_key = self._owner_key(user_id)
        symbol = self._ticker(ticker)
        timestamp = self._timestamp(now)
        with self._connection() as connection:
            self._transaction(connection)
            try:
                existing = connection.execute(
                    "SELECT 1 FROM telegram_watchlist WHERE user_key = ? AND ticker = ?",
                    (user_key, symbol),
                ).fetchone()
                if existing:
                    connection.execute("COMMIT")
                    return WatchlistResult.ALREADY_PRESENT
                rows = connection.execute(
                    """SELECT COUNT(*), COALESCE(MAX(position), -1)
                       FROM telegram_watchlist WHERE user_key = ?""",
                    (user_key,),
                ).fetchone()
                count, max_position = int(rows[0]), int(rows[1])
                if count >= self.watchlist_limit:
                    connection.execute("COMMIT")
                    return WatchlistResult.LIMIT_REACHED
                connection.execute(
                    """INSERT INTO telegram_watchlist(user_key, ticker, position, updated_at)
                       VALUES (?, ?, ?, ?)""",
                    (user_key, symbol, max_position + 1, timestamp),
                )
                connection.execute("COMMIT")
                return WatchlistResult.ADDED
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise

    def remove_watchlist_ticker(self, user_id: int | str, ticker: str) -> bool:
        user_key = self._owner_key(user_id)
        symbol = self._ticker(ticker)
        with self._connection() as connection:
            self._transaction(connection)
            try:
                cursor = connection.execute(
                    "DELETE FROM telegram_watchlist WHERE user_key = ? AND ticker = ?",
                    (user_key, symbol),
                )
                rows = connection.execute(
                    "SELECT ticker FROM telegram_watchlist WHERE user_key = ? ORDER BY position",
                    (user_key,),
                ).fetchall()
                connection.execute("DELETE FROM telegram_watchlist WHERE user_key = ?", (user_key,))
                connection.executemany(
                    """INSERT INTO telegram_watchlist(user_key, ticker, position, updated_at)
                       VALUES (?, ?, ?, ?)""",
                    [
                        (user_key, row["ticker"], index, time.time())
                        for index, row in enumerate(rows)
                    ],
                )
                connection.execute("COMMIT")
                return cursor.rowcount > 0
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise

    def clear_watchlist(self, user_id: int | str) -> int:
        user_key = self._owner_key(user_id)
        with self._connection() as connection:
            cursor = connection.execute(
                "DELETE FROM telegram_watchlist WHERE user_key = ?", (user_key,)
            )
        return cursor.rowcount

    def prune(self, *, now: float | None = None) -> dict[str, int]:
        """Remove terminal queue history and expired conversation context."""
        timestamp = self._timestamp(now)
        update_cutoff = timestamp - self.update_retention_seconds
        context_cutoff = timestamp - self.context_ttl_seconds
        with self._connection() as connection:
            self._transaction(connection)
            try:
                old_updates = connection.execute(
                    """DELETE FROM telegram_updates
                       WHERE status IN ('completed', 'failed') AND updated_at < ?""",
                    (update_cutoff,),
                ).rowcount
                old_contexts = connection.execute(
                    "DELETE FROM telegram_context WHERE updated_at < ?", (context_cutoff,)
                ).rowcount
                connection.execute(
                    "DELETE FROM telegram_pending_actions WHERE expires_at <= ?", (timestamp,)
                )
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
        return {"updates": old_updates, "contexts": old_contexts}

    @property
    def lock_path(self) -> Path:
        return self.path.with_suffix(".lock")

    def close(self) -> None:
        """Compatibility hook; connections are opened and closed per operation."""
        return None


class PollingLock:
    """Cross-process advisory lock for one local long-polling owner.

    The lock file stores no token or state. OS lock release on process exit
    avoids stale-file ownership after a crash on both Windows and POSIX.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser()
        self._descriptor: int | None = None

    def acquire(self) -> bool:
        if self._descriptor is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if os.name == "nt":
                import msvcrt

                if os.fstat(descriptor).st_size == 0:
                    os.write(descriptor, b"0")
                    os.fsync(descriptor)
                os.lseek(descriptor, 0, os.SEEK_SET)
                try:
                    msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
                except OSError:
                    os.close(descriptor)
                    return False
            else:
                import fcntl

                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    os.close(descriptor)
                    return False
            self._descriptor = descriptor
            return True
        except BaseException:
            if self._descriptor is None:
                try:
                    os.close(descriptor)
                except OSError:
                    pass
            raise

    def release(self) -> None:
        descriptor = self._descriptor
        if descriptor is None:
            return
        self._descriptor = None
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(descriptor, 0, os.SEEK_SET)
                msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)

    def __enter__(self) -> PollingLock:
        if not self.acquire():
            raise PollingLockUnavailable("Telegram polling is already active on this host")
        return self

    def __exit__(self, *_: object) -> None:
        self.release()


__all__ = [
    "InvalidTransition",
    "PollingLock",
    "PollingLockUnavailable",
    "QueueFull",
    "SQLiteTelegramState",
    "StoredUpdate",
    "TelegramStateError",
    "WatchlistResult",
    "resolve_runtime_path",
]
