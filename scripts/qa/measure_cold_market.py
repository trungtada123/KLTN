"""Observe a fresh database's real cold load, using no synthetic market data."""

import argparse
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--repo", type=Path, required=True)
parser.add_argument("--output", type=Path, required=True)
parser.add_argument("--timeout", type=int, default=1200)
args = parser.parse_args()
repo = args.repo.resolve()
sys.path.insert(0, str(repo / "backend"))
os.chdir(repo / "backend")
from app.core.config import Settings
from app.db.models import (
    MarketEtlRunRecord,
    MarketRuntimeRecord,
    PriceBarRecord,
)

engine = create_engine(Settings().database_url)
with Session(engine) as db:
    initial = db.scalar(select(func.count()).select_from(PriceBarRecord))
assert initial == 0, "Cold-load measurement requires an empty price history"
started = time.monotonic()
samples = []
latencies = []
last_print = 0
args.output.parent.mkdir(parents=True, exist_ok=True)


def percentile(values, p):
    ordered = sorted(values)
    return (
        ordered[min(len(ordered) - 1, int((len(ordered) - 1) * p))] if ordered else None
    )


with httpx.Client(
    base_url="http://127.0.0.1:8000", timeout=5, trust_env=False
) as client:
    while time.monotonic() - started < args.timeout:
        elapsed = time.monotonic() - started
        sample = {"elapsed_seconds": round(elapsed, 3)}
        with Session(engine) as db:
            runtime = db.get(MarketRuntimeRecord, "full-market")
            state = runtime.data if runtime else {}
        sample.update(
            {
                k: state.get(k)
                for k in (
                    "phase",
                    "pid",
                    "ready_count",
                    "no_data_count",
                    "failed_count",
                    "expected_count",
                    "history_rows",
                )
            }
        )
        pid = state.get("pid")
        if pid:
            try:
                memory = Path(f"/proc/{int(pid)}/status").read_text()
                sample["collector_rss_mib"] = (
                    int(
                        next(
                            line.split()[1]
                            for line in memory.splitlines()
                            if line.startswith("VmRSS:")
                        )
                    )
                    / 1024
                )
                stat = (
                    Path(f"/proc/{int(pid)}/stat").read_text().rsplit(")", 1)[1].split()
                )
                sample["collector_cpu_seconds"] = (
                    int(stat[11]) + int(stat[12])
                ) / os.sysconf("SC_CLK_TCK")
            except (OSError, StopIteration):
                pass
        try:
            before = time.perf_counter()
            response = client.get("/api/v1/market/full/status")
            if response.status_code == 200:
                ms = (time.perf_counter() - before) * 1000
                latencies.append(ms)
                sample["status_api_ms"] = round(ms, 3)
        except httpx.HTTPError:
            pass
        samples.append(sample)
        if elapsed - last_print >= 30:
            print(json.dumps(sample), flush=True)
            last_print = elapsed
        if state.get("phase") == "ready" and state.get("expected_count", 0) > 0:
            break
        time.sleep(2)
    else:
        raise RuntimeError("Fresh cold load did not complete within measurement window")
with Session(engine) as db:
    receipt = db.scalar(
        select(MarketEtlRunRecord).order_by(MarketEtlRunRecord.started_at).limit(1)
    )
    rows = db.scalar(select(func.count()).select_from(PriceBarRecord))
    size = db.execute(
        __import__("sqlalchemy").text("SELECT pg_database_size(current_database())")
    ).scalar_one()
    duration = (receipt.finished_at - receipt.started_at).total_seconds()
result = {
    "kind": "real_SSI_empty_database_cold_load",
    "initial_price_rows": initial,
    "started_at": receipt.started_at.isoformat(),
    "finished_at": receipt.finished_at.isoformat(),
    "history_load_seconds": duration,
    "valid_history_rows": rows,
    "coverage": state,
    "collector_peak_rss_mib": max(s.get("collector_rss_mib", 0) for s in samples),
    "collector_cpu_seconds": max(s.get("collector_cpu_seconds", 0) for s in samples),
    "database_size_mib": size / 1024**2,
    "status_api_samples": len(latencies),
    "status_api_ms": {
        "p50": percentile(latencies, 0.5),
        "p95": percentile(latencies, 0.95),
        "max": max(latencies),
    },
    "samples": samples,
    "measured_at": datetime.now(UTC).isoformat(),
}
args.output.write_text(json.dumps(result, indent=2, default=str))
print(
    json.dumps(
        {k: v for k, v in result.items() if k not in {"samples", "coverage"}},
        default=str,
    ),
    flush=True,
)
engine.dispose()
