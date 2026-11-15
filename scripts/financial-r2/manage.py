"""Own only the main-repository backend process started by this runtime."""
from __future__ import annotations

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

from bootstrap import config, stage


def process_info(pid: int) -> dict | None:
    try:
        values = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return {"state": values[0], "pgid": int(values[2]),
                "session": int(values[3]), "start_ticks": values[19]}
    except (OSError, IndexError, ValueError):
        return None


def start_ticks(pid: int) -> str | None:
    info = process_info(pid)
    return info["start_ticks"] if info else None


def owned(record: dict, repo: Path, runtime: Path) -> bool:
    pid = record.get("pid")
    if type(pid) is not int or start_ticks(pid) != record.get("start_ticks"):
        return False
    try:
        args = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        return (str(runtime / "launch.py").encode() in args and b"serve" in args
                and Path(os.readlink(f"/proc/{pid}/cwd")) == repo / "backend")
    except OSError:
        return False


def busy() -> bool:
    with socket.socket() as connection:
        connection.settimeout(1)
        return connection.connect_ex(("127.0.0.1", 8000)) == 0


def live_group(pgid: int) -> dict[int, dict]:
    """Read process identities, ignoring exited zombies rather than waiting on init."""
    members = {}
    for item in Path("/proc").iterdir():
        if not item.name.isdigit():
            continue
        info = process_info(int(item.name))
        if not info or info["pgid"] != pgid or info["state"] in {"Z", "X"}:
            continue
        if info["session"] != pgid:
            raise RuntimeError("Process group ownership changed; stop it manually")
        members[int(item.name)] = info
    return members


def stop_owned(record: dict, repo: Path, runtime: Path, *,
               grace_seconds: float = 20, kill_seconds: float = 2) -> None:
    if not owned(record, repo, runtime):
        recorded_pid = record.get("pid")
        if type(recorded_pid) is int and recorded_pid > 0 and live_group(recorded_pid):
            raise RuntimeError("Recorded leader identity is unavailable but its group remains; no signal sent")
        return
    pid = record["pid"]
    leader = process_info(pid)
    if not leader or leader["pgid"] != pid or leader["session"] != pid:
        raise RuntimeError("Unexpected process group; stop this backend manually")
    initial = live_group(pid)
    if pid not in initial or initial[pid]["start_ticks"] != record["start_ticks"]:
        raise RuntimeError("Backend process changed before stop; it was left running")
    anchors = {member: info["start_ticks"] for member, info in initial.items()}

    def remaining() -> dict[int, dict]:
        members = live_group(pid)
        if not members:
            return {}
        # A leader may exit before its worker. Keep the group's original process
        # identities as anchors; never trust a reused numeric PID/PGID alone.
        if pid in members and members[pid]["start_ticks"] != record["start_ticks"]:
            raise RuntimeError("Backend PID was reused; the new process was left running")
        if not any(anchors.get(member) == info["start_ticks"] for member, info in members.items()):
            raise RuntimeError("No verified member remains in the process group; stop manually")
        anchors.update({member: info["start_ticks"] for member, info in members.items()})
        return members

    remaining()  # Revalidate immediately before signalling the dedicated group.
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        if not live_group(pid):
            return
        raise RuntimeError("Managed group changed during stop") from None
    deadline = time.monotonic() + grace_seconds
    while time.monotonic() < deadline:
        if not remaining():
            return
        time.sleep(0.05)
    if not remaining():
        return
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        if not live_group(pid):
            return
        raise RuntimeError("Managed group changed during forced stop") from None
    deadline = time.monotonic() + kill_seconds
    while time.monotonic() < deadline:
        if not remaining():
            return
        time.sleep(0.05)
    if remaining():
        raise RuntimeError("The managed backend or worker did not stop")


def preflight(repo: Path, runtime: Path, financial: bool) -> None:
    cfg = config(runtime)
    if sys.version_info[:2] != (3, 12):
        raise ValueError("Use the configured Python 3.12 host environment")
    if financial:
        stage(runtime)
        version = subprocess.check_output(
            [str(cfg["worker_python"]), "-I", "-B", "-c",
             "import sys; print(str(sys.version_info[0])+'.'+str(sys.version_info[1]))"],
            text=True, timeout=10,
        ).strip()
        if version != "3.11":
            raise ValueError("R2 requires its isolated Python 3.11 worker")
    subprocess.run([str(cfg["host_python"]), "-B", str(runtime / "launch.py"), "check",
                    "--repo", str(repo), "--financial", str(financial).lower()],
                   check=True, timeout=30)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("status", "preflight", "start", "stop"))
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--financial", choices=("true", "false"), default="true")
    args = parser.parse_args()
    repo = args.repo.resolve(strict=True)
    runtime = Path(__file__).resolve().parent
    cfg = config(runtime)
    state = cfg["home"] / "state"
    record_path = state / "backend.json"
    record = json.loads(record_path.read_text()) if record_path.is_file() else {}
    running = owned(record, repo, runtime)
    recorded_pid = record.get("pid")
    leftover_group = (not running and type(recorded_pid) is int and recorded_pid > 0
                      and bool(live_group(recorded_pid)))
    if args.mode == "status":
        print(json.dumps({"owned_backend_running": running, "port_in_use": busy(),
                          "unverified_recorded_group_remains": leftover_group,
                          "financial_reports_enabled": record.get("financial") if running else None}))
        return
    if leftover_group:
        raise RuntimeError("Recorded backend leader is gone but a process group remains; inspect it before starting/stopping")
    if args.mode == "stop":
        if not running:
            if busy():
                raise RuntimeError("Port 8000 belongs to another process; it was left running")
            print("No managed main backend is running; database kept")
            return
        stop_owned(record, repo, runtime)
        record_path.unlink(missing_ok=True)
        print("Managed main backend and report worker stopped; database kept")
        return
    if busy() and not running:
        raise RuntimeError("Port 8000 is in use by another process; it was left running")
    financial = args.financial == "true"
    if args.mode == "preflight":
        preflight(repo, runtime, financial)
        return
    if running:
        if record.get("financial") is not financial:
            raise RuntimeError("Existing backend has a different BCTC mode; stop it before changing mode")
        print("Main backend is already running in the requested mode")
        return
    os.umask(0o077)
    preflight(repo, runtime, financial)
    state.mkdir(parents=True, exist_ok=True)
    with (state / "backend.log").open("ab") as log:
        process = subprocess.Popen(
            [str(cfg["host_python"]), "-B", str(runtime / "launch.py"), "serve",
             "--repo", str(repo), "--financial", str(financial).lower()],
            cwd=repo / "backend", stdin=subprocess.DEVNULL,
            stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
        )
    record = {"pid": process.pid, "start_ticks": start_ticks(process.pid),
              "repo": str(repo), "financial": financial}
    record_path.write_text(json.dumps(record) + "\n")
    try:
        for _ in range(60):
            if process.poll() is not None:
                raise RuntimeError("Main backend exited; inspect the private runtime backend.log")
            try:
                with urllib.request.urlopen("http://127.0.0.1:8000/api/v1/health", timeout=1) as response:
                    if response.status == 200:
                        print("Main API ready at http://127.0.0.1:8000; BCTC warms separately")
                        return
            except OSError:
                pass
            time.sleep(0.5)
        raise RuntimeError("Main backend did not become healthy; inspect its private runtime backend.log")
    except BaseException:
        stop_owned(record, repo, runtime)
        record_path.unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Validation/database exceptions may include secret values.
        if isinstance(error, (RuntimeError, ValueError)):
            print(str(error), file=sys.stderr)
        else:
            print("Main runtime operation failed (" + type(error).__name__
                  + "); inspect local setup without publishing credentials.", file=sys.stderr)
        raise SystemExit(1) from None
