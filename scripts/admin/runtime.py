"""Own only the independent admin API process recorded for this checkout."""

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path


def identity(pid):
    try:
        values = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return None if values[0] in {"Z", "X"} else values[19]
    except (OSError, IndexError):
        return None


def owned(record, repo):
    pid = record.get("pid")
    if type(pid) is not int or identity(pid) != record.get("start_ticks"):
        return False
    try:
        args = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        return (
            b"app.admin_main:app" in args
            and Path(os.readlink(f"/proc/{pid}/cwd")) == repo / "backend"
        )
    except OSError:
        return False


def stop(record, repo):
    if not owned(record, repo):
        if record and identity(record.get("pid")):
            raise RuntimeError("Admin API identity changed; no process was stopped")
        return
    os.kill(record["pid"], signal.SIGTERM)
    for _ in range(40):
        if not owned(record, repo):
            return
        time.sleep(0.25)
    if owned(record, repo):
        os.kill(record["pid"], signal.SIGKILL)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["start", "stop", "status"])
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[2]
    directory = repo / ".runtime/admin-console"
    record_file = directory / "backend.json"
    record = json.loads(record_file.read_text()) if record_file.exists() else {}
    if args.mode == "stop":
        stop(record, repo)
        record_file.unlink(missing_ok=True)
    elif args.mode == "start" and not owned(record, repo):
        with socket.socket() as probe:
            probe.settimeout(1)
            if probe.connect_ex(("127.0.0.1", 8001)) == 0:
                raise RuntimeError(
                    "Port 8001 is occupied by another service; nothing was stopped"
                )
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / "backend.log").open("ab") as log:
            child = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "app.admin_main:app",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "8001",
                ],
                cwd=repo / "backend",
                stdout=log,
                stderr=log,
                start_new_session=True,
            )
        record = {
            "pid": child.pid,
            "start_ticks": identity(child.pid),
            "repo": str(repo),
        }
        record_file.write_text(json.dumps(record))
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            for _ in range(60):
                if child.poll() is not None:
                    raise RuntimeError("Admin API exited; inspect its local log")
                try:
                    if (
                        opener.open(
                            "http://127.0.0.1:8001/api/v1/admin/access", timeout=1
                        ).status
                        == 200
                    ):
                        break
                except OSError:
                    pass
                time.sleep(0.25)
            else:
                raise RuntimeError("Admin API did not become ready")
        except Exception:
            stop(record, repo)
            record_file.unlink(missing_ok=True)
            raise
    print(json.dumps({"owned_backend_running": owned(record, repo), "port": 8001}))


if __name__ == "__main__":
    main()
