"""Durable daily-OHLCV attempt receipts, independent of caller transactions."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from app.db.models import MarketEtlRunRecord, MarketRuntimeRecord
from sqlalchemy.orm import Session


def begin_run(
    engine, *, provider: str, tickers, history_days: int, runtime_id: str | None = None
) -> str:
    started = datetime.now(UTC)
    run_id = str(uuid4())
    with Session(engine) as db:
        db.add(
            MarketEtlRunRecord(
                id=run_id,
                provider=provider,
                status="running",
                started_at=started,
                requested_start=started - timedelta(days=history_days),
                requested_end=started,
                requested_tickers=list(tickers),
                quality={},
            )
        )
        if runtime_id:
            runtime = db.get(MarketRuntimeRecord, runtime_id, with_for_update=True)
            if runtime is None:
                runtime = MarketRuntimeRecord(id=runtime_id, heartbeat_at=started, data={})
                db.add(runtime)
            runtime.data = {**runtime.data, "active_run_id": run_id}
        db.commit()
    return run_id


def finish_run(engine, run_id: str, *, result=None, quality=None, error_code=None):
    quality = quality or {}
    with Session(engine) as db:
        run = db.get(MarketEtlRunRecord, run_id)
        if run is None or run.status != "running":
            return
        run.finished_at = datetime.now(UTC)
        run.quality = quality
        for column in ["received_count", "accepted_count", "rejected_count", "duplicate_count"]:
            setattr(run, column, sum(int(row.get(column, 0)) for row in quality.values()))
        run.error_code = error_code
        if result is not None:
            run.status = "complete" if result["coverage_complete"] else "partial"
            run.bars_inserted = result["bars_inserted"]
            run.revision_id = result["revision_id"]
            run.snapshot_id = result["dataset_snapshot_id"]
        else:
            run.status = "failed"
        db.commit()
