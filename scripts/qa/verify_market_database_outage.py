"""Restore QA market backup to an owned PG cluster, crash it, verify API recovery.

Linux/root only. Never stops the shared PostgreSQL service or changes source DB.
"""

import argparse
import json
import os
import pwd
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from sqlalchemy.engine import make_url

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--checkout", type=Path, required=True)
parser.add_argument("--output", type=Path, required=True)
args = parser.parse_args()
root = Path(__file__).resolve().parents[2]
checkout = args.checkout.resolve()
assert checkout.is_relative_to(root / ".runtime")
output = args.output.resolve()
assert output.is_relative_to(root / "artifacts/qa")
sys.path.insert(0, str(checkout / "backend"))
from app.core.config import Settings

source = make_url(Settings(_env_file=checkout / ".env").database_url)
pg_bin = max(Path("/usr/lib/postgresql").glob("*/bin/initdb")).parent
owned = Path(tempfile.mkdtemp(prefix="finagent-qa-outage-", dir="/tmp")).resolve()
assert owned.parent == Path("/tmp") and owned.name.startswith("finagent-qa-outage-")
account = pwd.getpwnam("postgres")
os.chown(owned, account.pw_uid, account.pw_gid)
data = owned / "data"
api = None
cluster_started = False


def run(command, **kwargs):
    result = subprocess.run(command, capture_output=True, check=False, **kwargs)
    if result.returncode:
        # No environment or source connection URL is printed.
        raise RuntimeError("QA command failed: " + Path(command[0]).name +
                           " exit=" + str(result.returncode))
    return result


def pg(*arguments):
    assert data.parent == owned
    return run(["runuser", "-u", "postgres", "--", str(pg_bin / "pg_ctl"),
                "-D", str(data), *arguments])


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def progress(value):
    print(json.dumps(value), flush=True)


try:
    run(["runuser", "-u", "postgres", "--", str(pg_bin / "initdb"),
         "-D", str(data), "--auth=trust", "--no-locale", "-E", "UTF8"])
    db_port, api_port = free_port(), free_port()
    assert db_port != api_port
    pg("-l", str(owned / "postgres.log"), "-o",
       f"-h 127.0.0.1 -p {db_port} -k {owned}", "-w", "start")
    cluster_started = True
    backup_env = {**os.environ, "PGHOST": source.host or "localhost",
                  "PGPORT": str(source.port or 5432), "PGUSER": source.username or "",
                  "PGPASSWORD": source.password or "", "PGDATABASE": source.database or ""}
    backup = owned / "market.dump"
    run([str(pg_bin / "pg_dump"), "--format=custom", "--no-owner", "--no-acl",
         "--file", str(backup)], env=backup_env)
    target_env = {**os.environ, "PGHOST": "127.0.0.1", "PGPORT": str(db_port),
                  "PGUSER": "postgres", "PGPASSWORD": "", "PGDATABASE": "postgres"}
    run([str(pg_bin / "pg_restore"), "--no-owner", "--no-acl", "--exit-on-error",
         "--dbname", "postgres", str(backup)], env=target_env)
    progress({"stage": "backup_restored_to_owned_cluster"})
    env = {**os.environ, "DATABASE_URL":
           f"postgresql+psycopg://postgres@127.0.0.1:{db_port}/postgres",
           "PYTHONPATH": str(checkout / "backend"), "FINANCIAL_REPORTS_ENABLED": "false",
           "LLM_ENABLED": "false", "TELEGRAM_ENABLED": "false",
           "ALLOWED_HOSTS": "127.0.0.1,localhost", "MARKET_AUTO_ENABLED": "true"}
    api = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app",
                            "--host", "127.0.0.1", "--port", str(api_port)],
                           cwd=checkout / "backend", env=env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with httpx.Client(base_url=f"http://127.0.0.1:{api_port}", timeout=5,
                      trust_env=False) as client:
        def status():
            try:
                response = client.get("/api/v1/market/full/status")
                return response.status_code, response.json()
            except httpx.HTTPError:
                return 0, {}

        def ready(excluded_pid=None):
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline:
                assert api.poll() is None, "Owned API exited"
                code, state = status()
                if (code == 200 and state.get("phase") == "ready"
                        and state.get("worker_running") and state.get("leader_lock_held")):
                    # Read the actual runtime PID from the owned DB, not a public DTO.
                    from sqlalchemy import create_engine, text
                    with create_engine(env["DATABASE_URL"]).connect() as db:
                        pid = db.scalar(text(
                            "SELECT (data->>'pid')::int FROM market_runtime WHERE id='full-market'"))
                    try:
                        parent = next(line.split()[1] for line in
                                      Path(f"/proc/{pid}/status").read_text().splitlines()
                                      if line.startswith("PPid:"))
                    except (FileNotFoundError, StopIteration):
                        parent = None
                    if pid != excluded_pid and parent == str(api.pid):
                        return state, pid
                time.sleep(0.5)
            raise AssertionError("Owned API did not recover ready collector")

        before, old_pid = ready()
        progress({"stage": "ready_before_outage", "history_rows": before["history_rows"]})
        began = time.monotonic()
        pg("-m", "immediate", "-w", "stop")
        cluster_started = False
        code, _ = status()
        assert code != 200, "API reported healthy cached status while DB was offline"
        time.sleep(8)
        assert not Path(f"/proc/{old_pid}").exists(), "Old collector survived loss of database lease"
        pg("-l", str(owned / "postgres.log"), "-o",
           f"-h 127.0.0.1 -p {db_port} -k {owned}", "-w", "start")
        cluster_started = True
        restarted = time.monotonic()
        after, new_pid = ready(excluded_pid=old_pid)
        for field in ("snapshot_id", "history_rows", "expected_count", "ready_count",
                      "no_data_count", "failed_count", "pending_count"):
            assert after[field] == before[field], field
        result = {"verification": "owned_postgresql_crash_restart_api_auto_recovers_same_snapshot",
                  "backup_restore_verified": True, "offline_http_status": code,
                  "previous_pid": old_pid, "recovered_pid": new_pid,
                  "recovery_after_database_restart_seconds": round(time.monotonic()-restarted, 3),
                  "total_outage_and_recovery_seconds": round(time.monotonic()-began, 3),
                  "snapshot_id": after["snapshot_id"], "history_rows": after["history_rows"]}
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result, indent=2))
        progress(result)
finally:
    if api and api.poll() is None:
        api.terminate()
        try:
            api.wait(timeout=35)
        except subprocess.TimeoutExpired:
            api.kill()
            api.wait(timeout=5)
    if cluster_started:
        pg("-m", "fast", "-w", "stop")
    # Only the directory created by this invocation is eligible for cleanup.
    assert owned.parent == Path("/tmp") and owned.name.startswith("finagent-qa-outage-")
    shutil.rmtree(owned)
