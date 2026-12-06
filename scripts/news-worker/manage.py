"""Own one independent RSS worker; no keys, AI, tunnel or trading activation."""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path[:0] = [str(REPO / "backend"), str(REPO / "scripts/financial-r2")]


def settings():
    os.chdir(REPO / "backend")
    from app.core.config import Settings
    from bootstrap import config
    from launch import linux_artifacts

    current = Settings()
    cfg = config(REPO / "scripts/financial-r2")
    current.news_artifact_dir = linux_artifacts(
        current.news_artifact_dir, cfg["distro"]
    )
    if current.operations_status_dir is None:
        current.operations_status_dir = REPO / ".runtime/operations-status"
    return current, cfg


def identity(pid):
    try:
        proc = Path("/proc") / str(pid)
        parts = (proc / "stat").read_text().rsplit(")", 1)[1].split()
        if parts[0] in {"Z", "X"}:
            return None
        return {
            "pid": pid,
            "start_ticks": parts[19],
            "pgid": os.getpgid(pid),
            "command": (proc / "cmdline").read_bytes().split(b"\0")[:-1],
        }
    except (OSError, ValueError, IndexError):
        return None


def owned(directory):
    path = directory / "process.json"
    if path.is_symlink():
        raise RuntimeError("Worker ownership receipt must not be a symlink")
    if not path.exists():
        return None
    record = json.loads(path.read_text())
    if type(record.get("pid")) is not int or record["pid"] <= 1:
        raise RuntimeError("Worker ownership receipt has an invalid PID")
    live = identity(record["pid"])
    if live is None:
        return None
    if (
        live["start_ticks"] != record.get("start_ticks")
        or live["pgid"] != live["pid"]
        or str(HERE / "manage.py").encode() not in live["command"]
        or b"run" not in live["command"]
    ):
        raise RuntimeError("Worker process ownership cannot be verified")
    return live


def lock(directory, name="worker.lock"):
    import fcntl

    path = directory / name
    if path.is_symlink():
        raise RuntimeError("Worker lock path must not be a symlink")
    handle = path.open("a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise RuntimeError("An RSS worker operation already holds the lock") from None
    return handle


def manage(mode, current, cfg, directory):
    live = owned(directory)
    if mode == "status":
        result = {
            "running": bool(live),
            "pid": live["pid"] if live else None,
            "interval_seconds": current.news_worker_interval_seconds,
        }
        latest = directory / "latest.json"
        if latest.exists():
            result["latest_cycle"] = json.loads(latest.read_text())
        archive = directory / "archive-latest.json"
        if archive.exists():
            result["latest_archive"] = json.loads(archive.read_text())
        print(json.dumps(result, ensure_ascii=False))
        return
    if mode == "stop":
        if not live:
            print("No owned RSS worker is running")
            return
        os.killpg(live["pgid"], signal.SIGTERM)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if not owned(directory):
                (directory / "process.json").unlink(missing_ok=True)
                print("Owned RSS worker stopped; chat/database kept")
                return
            time.sleep(0.1)
        raise RuntimeError(
            "Worker did not stop yet; no unrelated process was signalled"
        )
    if live:
        print("Owned RSS worker is already running")
        return
    with lock(directory):
        pass
    if not current.news_enabled:
        print(json.dumps({"running": False, "status": "disabled"}))
        return
    os.umask(0o077)
    started_path = directory / "started.json"
    started_path.unlink(missing_ok=True)
    with (directory / "worker.log").open("ab") as log:
        process = subprocess.Popen(
            [str(cfg["host_python"]), "-B", str(HERE / "manage.py"), "run"],
            cwd=REPO / "backend",
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    # A preceding worker may have exited without releasing the shared DB lease.
    # The child can wait for that bounded lease without treating its PID as ready.
    startup_deadline = time.monotonic() + 160  # Max cycle 120s, lease margin 20s, startup 20s.
    while time.monotonic() < startup_deadline:
        observed = identity(process.pid)
        if process.poll() is not None:
            raise RuntimeError(
                "RSS worker exited during startup; inspect private worker.log"
            )
        child_started = (
            json.loads(started_path.read_text()) if started_path.exists() else {}
        )
        if (
            observed
            and child_started.get("pid") == process.pid
            and str(HERE / "manage.py").encode() in observed["command"]
        ):
            record = {"pid": process.pid, "start_ticks": observed["start_ticks"]}
            path = directory / "process.json"
            path.write_text(json.dumps(record) + "\n")
            path.chmod(0o600)
            print(
                json.dumps(
                    {
                        "running": True,
                        "pid": process.pid,
                        "interval_seconds": current.news_worker_interval_seconds,
                        "gemini_calls": 0,
                        "rolling_archive_enabled": current.news_worker_archive_enabled,
                    }
                )
            )
            return
        time.sleep(0.1)
    # The process was created by this call, but revalidate identity before
    # cleanup; never signal a reused PID or an unrelated process group.
    observed = identity(process.pid)
    if (
        observed
        and observed["pgid"] == process.pid
        and str(HERE / "manage.py").encode() in observed["command"]
    ):
        os.killpg(process.pid, signal.SIGTERM)
    raise RuntimeError("RSS worker identity was not established")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("start", "stop", "status", "run", "once"))
    args = parser.parse_args()
    if sys.platform != "linux":
        raise RuntimeError("Run this manager in the configured WSL distribution")
    current, cfg = settings()
    from app.workers.news import state_directory

    directory = state_directory(current)
    if args.mode in {"run", "once"}:
        import asyncio

        from app.workers.news import run_news_worker

        asyncio.run(
            run_news_worker(
                current.news_worker_interval_seconds,
                once=args.mode == "once",
                settings=current,
            )
        )
        return
    # Serialize manager start/stop operations, separate from the lifetime lock
    # that the child owns. Two simultaneous Start calls cannot replace receipts.
    with lock(directory, "manager.lock"):
        manage(args.mode, current, cfg, directory)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:  # noqa: BLE001 -- no secret-bearing tracebacks
        print(
            json.dumps({"status": "failed", "error_type": type(error).__name__}),
            file=sys.stderr,
        )
        raise SystemExit(1) from None
