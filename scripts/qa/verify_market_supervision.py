"""Exercise restart of this checkout's idle collector, preserving market data."""

import argparse
import json
import os
import signal
import sys
import time
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

repo = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(repo / "backend"))
from app.core.config import Settings
from app.db.models import MarketRuntimeRecord

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--exercise-restart", action="store_true", required=True)
parser.parse_args()
engine = create_engine(Settings().database_url)


def state():
    with Session(engine) as db:
        return dict(db.get(MarketRuntimeRecord, "full-market").data)


before = state()
assert before["phase"] == "ready", "Only exercise an idle, completed collector"
pid = int(before["pid"])
assert Path(os.readlink(f"/proc/{pid}/cwd")) == repo / "backend"
args = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
assert args[-3:-1] == [b"app.workers", b"--market-full"] or args[-2:] == [
    b"app.workers",
    b"--market-full",
]
assert b"-m" in args
started = time.monotonic()
os.kill(pid, signal.SIGKILL)
after = None
while time.monotonic() - started < 55:
    time.sleep(0.5)
    candidate = state()
    if candidate.get("pid") != pid and candidate.get("phase") == "ready":
        after = candidate
        break
assert after is not None, "Supervisor did not recover collector within 55 seconds"
assert after["snapshot_id"] == before["snapshot_id"]
for field in ("expected_count", "ready_count", "no_data_count", "history_rows"):
    assert after[field] == before[field], field
assert after["rest"]["requests"] <= 10, "Completed history should not be redownloaded"
result = {
    "previous_pid": pid,
    "recovered_pid": after["pid"],
    "recovered_in_seconds": round(time.monotonic() - started, 2),
    "snapshot_id": after["snapshot_id"],
    "history_rows": after["history_rows"],
    "rest_requests_after_restart": after["rest"]["requests"],
    "verification": "automatic_restart_same_snapshot_and_coverage_without_history_redownload",
}
output = repo / "artifacts/qa/full-market"
output.mkdir(parents=True, exist_ok=True)
(output / "supervision.json").write_text(json.dumps(result, indent=2))
print(json.dumps(result))
engine.dispose()
