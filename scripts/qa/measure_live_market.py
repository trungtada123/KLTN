"""Read-only live SSI observation; save partial evidence after every poll.

Polling gives an upper bound on receive-to-DB visibility, not exchange/network latency.
"""

import argparse
import json
import sys
import time
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

repo = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(repo / "backend"))
from app.core.config import Settings
from app.db.models import MarketRuntimeRecord, QuoteEventRecord


def is_fresh_session_trade(event_time, observed_at):
    local = event_time.astimezone(ZoneInfo("Asia/Ho_Chi_Minh"))
    minutes = local.hour*60 + local.minute
    return (
        local.weekday() < 5
        and (9*60 <= minutes <= 11*60+30 or 13*60 <= minutes <= 15*60+15)
        and -5 <= (observed_at-event_time).total_seconds() <= 60
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--duration", type=int, default=120)
    parser.add_argument("--wait-for-trade-seconds", type=int, default=0)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    assert 1 <= args.duration <= 86400
    assert 0 <= args.wait_for_trade_seconds <= 86400
    output = (repo / args.output).resolve()
    assert output.is_relative_to((repo / "artifacts/qa").resolve())
    output.parent.mkdir(parents=True, exist_ok=True)
    assert not output.exists(), "Use a new output filename to preserve prior evidence"
    engine = create_engine(Settings().database_url, pool_pre_ping=True,
                           connect_args={"connect_timeout": 5})
    started = datetime.now(UTC)
    began = time.monotonic()
    measurement_started = began if not args.wait_for_trade_seconds else None
    with Session(engine) as db:
        last_id = db.scalar(select(func.max(QuoteEventRecord.id))) or 0
        initial = db.get(MarketRuntimeRecord, "full-market")
        initial_pid = (initial.data if initial else {}).get("pid")
    last_samples = deque(maxlen=60)
    delays = []
    observed_rows = 0
    fresh_rows = 0
    stale_or_off_session_rows = 0
    errors = 0
    seen_pids = set()
    first_quote = None
    result = {}


    def persist(outcome):
        ordered = sorted(delays)

        def percentile(p):
            return ordered[int((len(ordered)-1)*p)] if ordered else None

        result.update(
            kind="real_SSI_receive_to_database_poll_visibility",
            outcome=outcome,
            started_at=started.isoformat(), updated_at=datetime.now(UTC).isoformat(),
            elapsed_seconds=round(time.monotonic()-began, 3),
            measurement_seconds=round(time.monotonic()-measurement_started, 3)
            if measurement_started is not None else 0,
            initial_collector_pid=initial_pid, collector_pids=sorted(seen_pids),
            observed_new_trade_rows=observed_rows, fresh_in_session_trade_rows=fresh_rows,
            stale_or_off_session_rows=stale_or_off_session_rows, first_new_trade=first_quote,
            database_poll_errors=errors, last_samples=list(last_samples),
            visibility_delay_upper_bound_ms={
                "poll_interval_seconds": 2, "samples": len(delays), "sample_cap": 50000,
                "p50": percentile(.5), "p95": percentile(.95),
                "max": max(delays) if delays else None,
                "meaning": "received_at_to_poll_visibility_includes_poll_delay_not_exchange_latency",
            },
        )
        temporary = output.with_suffix(output.suffix + ".tmp")
        temporary.write_text(json.dumps(result, indent=2), encoding="utf-8")
        temporary.replace(output)


    try:
        while True:
            now = datetime.now(UTC)
            sample = {"at": now.isoformat()}
            try:
                with Session(engine) as db:
                    runtime = db.get(MarketRuntimeRecord, "full-market")
                    state = runtime.data if runtime else {}
                    sample.update({key: state.get(key) for key in (
                        "phase", "stream_state", "received_events", "persisted_events",
                        "last_trade_at", "history_rows", "snapshot_id",
                        "quote_queue_to_db_max_ms", "quote_flush_duration_ms",
                    )})
                    if isinstance(state.get("pid"), int):
                        seen_pids.add(state["pid"])
                    rows = db.execute(select(
                        QuoteEventRecord.id, QuoteEventRecord.available_at,
                        QuoteEventRecord.event_time,
                    ).where(QuoteEventRecord.id > last_id,
                            QuoteEventRecord.revision_id.is_(None),
                            QuoteEventRecord.provider == "ssi-fcdata-v3",
                            QuoteEventRecord.channel == "ssi_v3_trade")
                        .order_by(QuoteEventRecord.id).limit(10000)).all()
                visible_at = datetime.now(UTC)
                for row in rows:
                    received = row.available_at
                    if received.tzinfo is None:
                        received = received.replace(tzinfo=UTC)
                    observed_rows += 1
                    last_id = row.id
                    event_time = row.event_time
                    if event_time.tzinfo is None:
                        event_time = event_time.replace(tzinfo=UTC)
                    # Newly archived replay frames are not live-session evidence.
                    if not is_fresh_session_trade(event_time, visible_at):
                        stale_or_off_session_rows += 1
                        continue
                    fresh_rows += 1
                    if len(delays) < 50000:
                        delays.append(round(max(0, (visible_at-received).total_seconds()*1000), 3))
                    if first_quote is None:
                        first_quote = {"received_at": received.isoformat(),
                                       "event_time": row.event_time.isoformat()}
                    last_id = row.id
                if fresh_rows and measurement_started is None:
                    measurement_started = time.monotonic()
            except SQLAlchemyError as exc:
                # Never serialize database exception text or connection strings.
                errors += 1
                sample["error_type"] = type(exc).__name__
            last_samples.append(sample)
            elapsed = time.monotonic()-began
            if measurement_started is None:
                outcome = "waiting_for_real_trade"
                finished = elapsed >= args.wait_for_trade_seconds
            else:
                outcome = "measuring"
                finished = time.monotonic()-measurement_started >= args.duration
            if finished:
                outcome = "observed_live_trades" if fresh_rows else "no_fresh_live_trades_observed"
            persist(outcome)
            if finished:
                print(json.dumps({k: result[k] for k in (
                    "outcome", "fresh_in_session_trade_rows", "database_poll_errors", "elapsed_seconds"
                )}), flush=True)
                break
            time.sleep(2)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
