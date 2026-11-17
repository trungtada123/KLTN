"""Read-only, bounded market observation across sessions; persist every sample."""

import argparse
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

repo = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(repo / "backend"))
from app.core.config import Settings
from app.db.models import MarketRuntimeRecord


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--duration-seconds", type=int, default=86400)
    parser.add_argument("--interval-seconds", type=int, default=60)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    assert 1 <= args.duration_seconds <= 604800
    assert 1 <= args.interval_seconds <= 60
    output = (repo / args.output).resolve()
    assert output.is_relative_to((repo / "artifacts/qa").resolve())
    assert not output.exists(), "Preserve existing observations; use a new filename"
    output.parent.mkdir(parents=True, exist_ok=True)
    journal = output.with_suffix(".jsonl")
    assert not journal.exists()
    engine = create_engine(Settings().database_url, pool_pre_ping=True,
                           connect_args={"connect_timeout": 5})
    started = datetime.now(UTC)
    began = time.monotonic()
    count = db_errors = api_errors = 0
    first_size = last_size = None
    peak_rss = 0
    snapshots = set()
    cpu_by_pid = {}
    first_sample = None
    with httpx.Client(base_url="http://127.0.0.1:8000", timeout=5, trust_env=False) as client:
        try:
            with journal.open("x", encoding="utf-8") as log:
                while True:
                    now = datetime.now(UTC)
                    sample = {"at": now.isoformat(), "elapsed_seconds": round(time.monotonic()-began, 3)}
                    try:
                        with Session(engine) as db:
                            row = db.get(MarketRuntimeRecord, "full-market")
                            state = row.data if row else {}
                            sample.update({key: state.get(key) for key in (
                                "pid", "phase", "stream_state", "expected_count", "ready_count",
                                "no_data_count", "failed_count", "pending_count", "history_rows",
                                "history_end", "snapshot_id", "last_trade_at", "received_events",
                                "persisted_events", "stream_reconnects", "stream_gaps",
                            )})
                            sample["heartbeat_at"] = row.heartbeat_at.isoformat() if row else None
                            last_size = db.scalar(text("SELECT pg_database_size(current_database())"))
                            sample["database_bytes"] = last_size
                            if first_size is None:
                                first_size = last_size
                        if state.get("snapshot_id"):
                            snapshots.add(state["snapshot_id"])
                        pid = state.get("pid")
                        if isinstance(pid, int):
                            try:
                                command = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
                                if b"app.workers" not in command or b"--market-full" not in command:
                                    raise ValueError("runtime PID is not a market collector")
                                status = Path(f"/proc/{pid}/status").read_text()
                                rss = int(next(line.split()[1] for line in status.splitlines()
                                               if line.startswith("VmRSS:")))/1024
                                sample["collector_rss_mib"] = rss
                                peak_rss = max(peak_rss, rss)
                                fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
                                cpu = (int(fields[11])+int(fields[12]))/os.sysconf("SC_CLK_TCK")
                                sample["collector_cpu_seconds"] = cpu
                                limits = cpu_by_pid.setdefault(str(pid), [cpu, cpu])
                                limits[1] = max(limits[1], cpu)
                            except (OSError, StopIteration, ValueError):
                                sample["process_sample_available"] = False
                    except SQLAlchemyError as exc:
                        db_errors += 1
                        sample["database_error_type"] = type(exc).__name__
                    try:
                        before = time.perf_counter()
                        response = client.get("/api/v1/market/full/status")
                        sample["api_status"] = response.status_code
                        sample["api_ms"] = round((time.perf_counter()-before)*1000, 3)
                        if response.status_code != 200:
                            api_errors += 1
                        else:
                            public = response.json()
                            sample["api_snapshot_id"] = public.get("snapshot_id")
                            sample["api_expected_count"] = public.get("expected_count")
                            sample["worker_running"] = public.get("worker_running")
                            sample["leader_lock_held"] = public.get("leader_lock_held")
                    except (httpx.HTTPError, ValueError) as exc:
                        api_errors += 1
                        sample["api_error_type"] = type(exc).__name__
                    count += 1
                    if first_sample is None:
                        first_sample = sample
                    log.write(json.dumps(sample)+"\n")
                    log.flush()
                    elapsed = time.monotonic()-began
                    result = {
                        "kind": "real_market_bounded_soak_observation",
                        "outcome": "finished" if elapsed >= args.duration_seconds else "observing",
                        "started_at": started.isoformat(), "updated_at": now.isoformat(),
                        "requested_seconds": args.duration_seconds, "elapsed_seconds": round(elapsed, 3),
                        "samples": count, "interval_seconds": args.interval_seconds,
                        "database_errors": db_errors, "api_errors": api_errors,
                        "initial_database_bytes": first_size, "latest_database_bytes": last_size,
                        "database_growth_bytes": last_size-first_size
                        if first_size is not None and last_size is not None else None,
                        "collector_peak_sampled_rss_mib": peak_rss,
                        "cpu_counter_delta_seconds_by_pid": {
                            pid: round(values[1]-values[0], 3) for pid, values in cpu_by_pid.items()
                        },
                        "observed_snapshot_ids": sorted(snapshots),
                        "first_sample": first_sample, "last_sample": sample,
                        "interpretation": "observations_only_not_an_automatic_pass_or_long_term_guarantee",
                    }
                    temporary = output.with_suffix(output.suffix+".tmp")
                    temporary.write_text(json.dumps(result, indent=2), encoding="utf-8")
                    temporary.replace(output)
                    if elapsed >= args.duration_seconds:
                        print(json.dumps({key: result[key] for key in (
                            "outcome", "samples", "database_errors", "api_errors", "elapsed_seconds"
                        )}), flush=True)
                        break
                    time.sleep(min(args.interval_seconds, args.duration_seconds-elapsed))
        finally:
            engine.dispose()


if __name__ == "__main__":
    main()
