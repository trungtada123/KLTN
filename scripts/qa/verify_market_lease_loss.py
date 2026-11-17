"""Exercise loss of the owned collector lock session in a staged QA database."""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--checkout", type=Path, required=True)
parser.add_argument("--output", type=Path, required=True)
args = parser.parse_args()
root = Path(__file__).resolve().parents[2]
checkout = args.checkout.resolve()
assert checkout.is_relative_to(root / ".runtime") and checkout != root
assert (checkout / ".env").is_file()
output = args.output.resolve()
assert output.is_relative_to(root / "artifacts/qa")
sys.path.insert(0, str(checkout / "backend"))
from app.contexts.market.infrastructure.full_market_store import LOCK_ID
from app.core.config import Settings
from app.db.models import MarketRuntimeRecord
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

engine = create_engine(Settings(_env_file=checkout / ".env").database_url)


def state():
    with Session(engine) as db:
        row = db.get(MarketRuntimeRecord, "full-market")
        return dict(row.data) if row else {}


def launch():
    return subprocess.Popen(
        [sys.executable, "-m", "app.workers", "--market-full"],
        cwd=checkout / "backend",
        env={**os.environ, "PYTHONPATH": str(checkout / "backend")},
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def ready(child):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        assert child.poll() is None, "Owned collector exited before ready"
        current = state()
        if current.get("pid") == child.pid and current.get("phase") == "ready":
            return current
        time.sleep(0.2)
    raise AssertionError("Owned collector did not become ready")


child = None
try:
    # Refuse a database already controlled by another collector.
    with engine.connect() as db:
        available = db.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": LOCK_ID})
        assert available, "Staged database already has a collector; refusing interference"
        db.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": LOCK_ID})
    child = launch()
    before = ready(child)
    with engine.connect() as db:
        holders = db.execute(text("""
            SELECT a.pid FROM pg_locks l JOIN pg_stat_activity a ON a.pid=l.pid
            WHERE l.locktype='advisory' AND l.granted AND l.classid=0
              AND l.objid=:key AND l.objsubid=1
              AND a.datname=current_database()
        """), {"key": LOCK_ID}).scalars().all()
        assert len(holders) == 1
        started = time.monotonic()
        assert db.scalar(text("SELECT pg_terminate_backend(:pid)"), {"pid": holders[0]})
    child.wait(timeout=20)
    stopped_seconds = time.monotonic() - started
    child = launch()
    after = ready(child)
    assert after["snapshot_id"] == before["snapshot_id"]
    assert after["history_rows"] == before["history_rows"]
    assert after["ready_count"] == before["ready_count"]
    assert after["no_data_count"] == before["no_data_count"]
    result = {
        "verification": "lost_lock_session_stops_owner_then_restart_preserves_snapshot",
        "owner_exit_seconds": round(stopped_seconds, 3),
        "snapshot_id": after["snapshot_id"],
        "history_rows": after["history_rows"],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2))
    print(json.dumps(result), flush=True)
finally:
    if child and child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=25)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=5)
    engine.dispose()
