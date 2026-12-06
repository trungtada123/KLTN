"""Share RSS worker state and one manual request across Admin and worker hosts."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from app.db.models import NewsWorkerRuntimeRecord
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

RUNTIME_ID = "rss"
POLL_SECONDS = 5
IDLE_LEASE_SECONDS = 20
MIN_CYCLE_SPACING_SECONDS = 60
RUN_OUTCOMES = {"ok", "partial", "failed", "disabled"}


class WorkerUnavailable(RuntimeError):
    pass


class WorkerLeaseHeld(WorkerUnavailable):
    def __init__(self, seconds_remaining: float):
        super().__init__("An RSS worker already holds the shared lease")
        self.seconds_remaining = seconds_remaining


def _utc(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _now(db: Session) -> datetime:
    # The worker and Admin can run on different hosts with different clocks.
    stamp = db.execute(select(func.now())).scalar_one()
    return stamp if stamp.tzinfo is not None else stamp.replace(tzinfo=UTC)


def _locked(db: Session) -> NewsWorkerRuntimeRecord | None:
    if db.get_bind().dialect.name == "sqlite":
        # SQLite has no SELECT FOR UPDATE. Taking its write lock first protects the slot.
        db.execute(
            update(NewsWorkerRuntimeRecord)
            .where(NewsWorkerRuntimeRecord.id == RUNTIME_ID)
            .values(id=RUNTIME_ID)
        )
    return db.get(NewsWorkerRuntimeRecord, RUNTIME_ID, with_for_update=True)


def _available(row: NewsWorkerRuntimeRecord | None, now: datetime) -> bool:
    lease_until = _utc(row.lease_until) if row and row.worker_id else None
    return lease_until is not None and lease_until > now


def read_worker_control(db: Session) -> dict:
    row = db.get(NewsWorkerRuntimeRecord, RUNTIME_ID)
    available = _available(row, _now(db))
    status = "unavailable"
    if row is not None and available:
        status = "running" if row.cycle_started_at else "idle"
    request = None
    if row is not None and row.request_id:
        request = {
            "id": row.request_id,
            "status": row.request_status,
            "queued_at": _utc(row.requested_at),
            "started_at": _utc(row.request_started_at),
            "completed_at": _utc(row.request_completed_at),
            "outcome": row.request_outcome,
        }
    return {
        "status": status,
        "heartbeat_at": _utc(row.heartbeat_at) if row else None,
        "interval_seconds": row.interval_seconds if row else None,
        "next_due_at": _utc(row.next_due_at) if available else None,
        "request": request,
    }


def queue_worker_refresh(db: Session) -> dict:
    row = _locked(db)
    now = _now(db)
    if row is None or not _available(row, now):
        raise WorkerUnavailable
    if row.request_status in {"queued", "running"}:
        return {"status": row.request_status, "request_id": row.request_id, "duplicate": True}
    if row.cycle_started_at:
        return {"status": "running", "request_id": None, "duplicate": True}
    row.request_id = uuid4().hex
    row.request_status = "queued"
    row.requested_at = now
    row.request_started_at = None
    row.request_completed_at = None
    row.request_outcome = None
    return {"status": "queued", "request_id": row.request_id, "duplicate": False}


def _close_request(row: NewsWorkerRuntimeRecord, now: datetime, outcome: str) -> None:
    if row.request_status == "running":
        row.request_status = "interrupted" if outcome == "interrupted" else "completed"
        row.request_completed_at = now
        row.request_outcome = outcome


@dataclass(frozen=True)
class WorkerCycle:
    scheduled: bool
    request_id: str | None
    archive: bool = False


class NewsWorkerControl:
    def __init__(self, factory: sessionmaker, interval_seconds: int, cycle_timeout_seconds: float):
        self.factory = factory
        self.interval_seconds = interval_seconds
        self.cycle_timeout_seconds = cycle_timeout_seconds
        self.cycle_lease_seconds = cycle_timeout_seconds + IDLE_LEASE_SECONDS
        self.worker_id = uuid4().hex

    def tick(self, seconds_until_due: float, archive_due: bool = False) -> WorkerCycle | None:
        """Refresh the lease and claim a compatible periodic or manual cycle."""
        with self.factory.begin() as db:
            row = _locked(db)
            now = _now(db)
            if row is None:
                raise WorkerUnavailable("RSS worker runtime row is missing")
            if row.worker_id != self.worker_id:
                if _available(row, now):
                    remaining = (_utc(row.lease_until) - now).total_seconds()
                    raise WorkerLeaseHeld(remaining)
                _close_request(row, now, "interrupted")
                row.cycle_started_at = None
                row.worker_id = self.worker_id
            row.heartbeat_at = now
            row.interval_seconds = self.interval_seconds

            scheduled = seconds_until_due <= 0
            manual = row.request_status == "queued"
            started_at = _utc(row.last_started_at)
            manual_window = seconds_until_due >= MIN_CYCLE_SPACING_SECONDS
            cooled_down = (
                started_at is None
                or (now - started_at).total_seconds() >= MIN_CYCLE_SPACING_SECONDS
            )
            if not scheduled and not (manual and manual_window and cooled_down):
                row.next_due_at = now + timedelta(seconds=seconds_until_due)
                if archive_due and not manual and seconds_until_due >= min(
                    self.cycle_timeout_seconds, self.interval_seconds / 2
                ):
                    row.lease_until = now + timedelta(seconds=self.cycle_lease_seconds)
                    return WorkerCycle(False, None, archive=True)
                row.lease_until = now + timedelta(seconds=IDLE_LEASE_SECONDS)
                return None

            row.next_due_at = now + timedelta(
                seconds=self.interval_seconds if scheduled else seconds_until_due
            )
            row.lease_until = now + timedelta(seconds=self.cycle_lease_seconds)
            row.cycle_started_at = row.last_started_at = now
            if manual:
                row.request_status = "running"
                row.request_started_at = now
            return WorkerCycle(scheduled, row.request_id if manual else None)

    def finish(self, status: str) -> None:
        with self.factory.begin() as db:
            row = _locked(db)
            if row is not None and row.worker_id == self.worker_id:
                now = _now(db)
                row.heartbeat_at = now
                row.lease_until = now + timedelta(seconds=IDLE_LEASE_SECONDS)
                row.cycle_started_at = None
                outcome = status if isinstance(status, str) and status in RUN_OUTCOMES else "failed"
                _close_request(row, now, outcome)

    def stop(self) -> None:
        with self.factory.begin() as db:
            row = _locked(db)
            if row is not None and row.worker_id == self.worker_id:
                _close_request(row, _now(db), "interrupted")
                row.worker_id = None
                row.lease_until = row.cycle_started_at = row.next_due_at = None
