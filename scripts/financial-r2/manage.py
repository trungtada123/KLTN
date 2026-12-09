"""Own only the main-repository backend process started by this runtime."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from uuid import uuid4

from bootstrap import DEFAULTS, config, stage
from release_transition import confirm_release, record_selection, wait_for_catalog
from releases import (
    ACTIVE,
    catalog_matches,
    default_release,
    document_pins,
    load_release,
    read_json,
    selected_releases,
    serving_identity,
    validate_release,
    write_json,
)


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


def busy(port: int) -> bool:
    with socket.socket() as connection:
        connection.settimeout(1)
        return connection.connect_ex(("127.0.0.1", port)) == 0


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


def preflight(repo: Path, runtime: Path, financial: bool, descriptor: Path | None = None) -> None:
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
    subprocess.run(launch_command(cfg, runtime, repo, "check", financial, descriptor),
                   check=True, timeout=30)


def launch_command(cfg: dict, runtime: Path, repo: Path, mode: str, financial: bool,
                   descriptor: Path | None = None) -> list[str]:
    result = [str(cfg["host_python"]), "-B", str(runtime / "launch.py"), mode,
              "--repo", str(repo), "--financial", str(financial).lower()]
    if descriptor is not None:
        result.extend(("--release", str(descriptor)))
    return result


def http_catalog(release: dict, *, ready: bool = False, port: int = DEFAULTS["backend_port"]) -> bool:
    request = urllib.request.Request(f"http://127.0.0.1:{port}/api/v1/financial-reports",
                                     headers={"X-Conversation-Key": uuid4().hex})
    with urllib.request.urlopen(request, timeout=4) as response:
        catalog = json.load(response)
    if not catalog_matches(catalog, release):
        return False
    if not ready:
        return True
    if catalog.get("worker_startup") == "unavailable":
        raise RuntimeError("The financial worker could not load the selected catalog")
    return catalog.get("worker_startup") == "ready"


def wait_for_financial_worker(release: dict, port: int) -> None:
    deadline = time.monotonic() + 210
    while time.monotonic() < deadline:
        if http_catalog(release, ready=True, port=port):
            return
        time.sleep(1)
    raise RuntimeError("The financial worker did not become ready for the selected catalog")


def start_backend(cfg: dict, repo: Path, runtime: Path, financial: bool,
                  descriptor: Path | None = None, release: dict | None = None) -> None:
    state = cfg["home"] / "state"
    record_path = state / "backend.json"
    port = cfg["backend_port"]
    if busy(port):
        raise RuntimeError(f"Port {port} is in use; existing processes were left running")
    with (state / "backend.log").open("ab") as log:
        process = subprocess.Popen(
            launch_command(cfg, runtime, repo, "serve", financial, descriptor),
            cwd=repo / "backend", stdin=subprocess.DEVNULL,
            stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
        )
    record = {"pid": process.pid, "start_ticks": start_ticks(process.pid),
              "repo": str(repo), "financial": financial, "backend_port": port}
    try:
        write_json(record_path, record)
        for _ in range(60):
            if process.poll() is not None:
                raise RuntimeError("Main backend exited; inspect the private runtime backend.log")
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/health", timeout=1) as response:
                    if response.status == 200:
                        if release is not None and not http_catalog(release, port=port):
                            raise RuntimeError("Main API reported a different financial catalog")
                        if release is not None and release != default_release(cfg["home"]):
                            wait_for_financial_worker(release, port)
                        print(f"Main API ready at http://127.0.0.1:{port}")
                        return
            except OSError:
                pass
            time.sleep(0.5)
        raise RuntimeError("Main backend did not become healthy; inspect its private runtime backend.log")
    except BaseException:
        stop_owned(record, repo, runtime)
        record_path.unlink(missing_ok=True)
        raise


def change_release(args, cfg: dict, repo: Path, runtime: Path, record: dict, running: bool) -> None:
    home = cfg["home"]
    state = home / "state"
    pair = selected_releases(home)
    # An active asset may be damaged. Rollback must still be able to validate and start
    # the last selected pair independently of it.
    current = pair["active"] or default_release(home)
    if running and record.get("financial") is not True:
        raise RuntimeError("The managed backend has BCTC disabled; enable it before changing releases")
    if args.mode == "rollback":
        if pair["previous"] is None:
            raise RuntimeError("There is no previous financial release to restore")
        desired = validate_release(pair["previous"], home, verify_pdfs=True)
    else:
        descriptor = args.release.resolve(strict=True)
        desired = validate_release(read_json(descriptor), descriptor.parent, verify_pdfs=True)
        current_pins, desired_pins = document_pins(current), document_pins(desired)
        if current_pins.items() - desired_pins.items():
            raise RuntimeError("Candidate omits or changes a PDF in the current financial catalog")
    previous = pair["previous"] if desired == current else current
    case_path = args.smoke_case.resolve(strict=True)
    port = cfg["backend_port"]
    base_url = f"http://127.0.0.1:{port}/api/v1"
    matches = False
    if running:
        try:
            matches = http_catalog(desired, port=port)
        except (OSError, RuntimeError):
            pass
    record_path = state / "backend.json"
    owns_candidate = matches
    restore_previous = running or pair["active"] is not None
    if not matches:
        # Keep the launch parameters outside ACTIVE until the live smoke passes.
        releases = state / "releases"
        releases.mkdir(exist_ok=True)
        identity = serving_identity(desired)["serving_sha256"]
        descriptor = releases / f"{identity}-{uuid4().hex}.json"
        write_json(descriptor, desired)
        preflight(repo, runtime, True, descriptor)
        if running:
            stop_owned(record, repo, runtime)
            record_path.unlink(missing_ok=True)
    try:
        if not matches:
            start_backend(cfg, repo, runtime, True, descriptor, desired)
            owns_candidate = True
        receipt = confirm_release(desired, base_url, case_path)
        record_selection(state / ACTIVE, desired, previous, receipt)
    except Exception as error:
        if owns_candidate and record_path.is_file():
            stop_owned(read_json(record_path), repo, runtime)
            record_path.unlink(missing_ok=True)
        if restore_previous:
            try:
                start_backend(cfg, repo, runtime, True, release=current)
                wait_for_catalog(current, base_url, allow_cold=True)
            except Exception as restore_error:
                raise RuntimeError("Activation failed and the previous API could not be restarted") from restore_error
        raise RuntimeError("Financial release was not selected; previous selection retained") from error
    print(json.dumps({"status": receipt["status"], "identity": receipt["identity"]}))


def run_operation(args, cfg: dict, repo: Path, runtime: Path) -> None:
    record_path = cfg["home"] / "state/backend.json"
    record = read_json(record_path) if record_path.is_file() else {}
    running = owned(record, repo, runtime)
    port = cfg["backend_port"]
    recorded_port = record.get("backend_port", DEFAULTS["backend_port"])
    recorded_pid = record.get("pid")
    leftover_group = (not running and type(recorded_pid) is int and recorded_pid > 0
                      and bool(live_group(recorded_pid)))
    if args.mode == "status":
        print(json.dumps({"owned_backend_running": running, "port_in_use": busy(port),
                          "backend_port": port, "owned_backend_port": recorded_port if running else None,
                          "unverified_recorded_group_remains": leftover_group,
                          "financial_reports_enabled": record.get("financial") if running else None,
                          "financial_releases": selected_releases(cfg["home"])}))
        return
    if leftover_group:
        raise RuntimeError("Recorded backend leader is gone but a process group remains; inspect it before starting/stopping")
    if args.mode == "stop":
        if not running:
            if busy(port):
                raise RuntimeError(f"Port {port} belongs to another process; it was left running")
            print("No managed main backend is running; database kept")
            return
        stop_owned(record, repo, runtime)
        record_path.unlink(missing_ok=True)
        print("Managed main backend and report worker stopped; database kept")
        return
    if running and recorded_port != port:
        raise RuntimeError("Existing backend has a different port; stop it before changing ports")
    if busy(port) and not running:
        raise RuntimeError(f"Port {port} is in use by another process; it was left running")
    if args.mode in {"activate", "rollback"}:
        change_release(args, cfg, repo, runtime, record, running)
        return
    if args.mode == "confirm":
        if not running or record.get("financial") is not True:
            raise RuntimeError("Start the selected financial release before confirming it")
        pair = selected_releases(cfg["home"])
        release = load_release(cfg["home"])
        base_url = f"http://127.0.0.1:{port}/api/v1"
        receipt = confirm_release(release, base_url, args.smoke_case.resolve(strict=True))
        record_selection(cfg["home"] / "state" / ACTIVE, release, pair["previous"], receipt)
        print(json.dumps({"status": receipt["status"], "identity": receipt["identity"]}))
        return
    financial = args.financial == "true"
    if args.mode == "preflight":
        preflight(repo, runtime, financial)
        return
    if running:
        if record.get("financial") is not financial:
            raise RuntimeError("Existing backend has a different BCTC mode; stop it before changing mode")
        if financial and not http_catalog(load_release(cfg["home"]), port=port):
            raise RuntimeError("API differs from ACTIVE; rerun the release operation with its smoke case")
        print("Main backend is already running in the requested mode")
        return
    preflight(repo, runtime, financial)
    release = load_release(cfg["home"]) if financial else None
    start_backend(cfg, repo, runtime, financial, release=release)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=(
        "status", "preflight", "start", "stop", "confirm", "activate", "rollback",
    ))
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--financial", choices=("true", "false"), default="true")
    parser.add_argument("--release", type=Path)
    parser.add_argument("--smoke-case", type=Path)
    args = parser.parse_args()
    if (args.mode == "activate") != (args.release is not None):
        parser.error("--release is required for activate only")
    if (args.mode in {"confirm", "activate", "rollback"}) != (args.smoke_case is not None):
        parser.error("--smoke-case is required for confirm, activate, and rollback only")
    if args.mode in {"confirm", "activate", "rollback"} and args.financial != "true":
        parser.error("Release operations require financial reports enabled")
    repo = args.repo.resolve(strict=True)
    runtime = Path(__file__).resolve().parent
    cfg = config(runtime)
    state = cfg["home"] / "state"
    if args.mode == "status":
        run_operation(args, cfg, repo, runtime)
        return
    os.umask(0o077)
    state.mkdir(parents=True, exist_ok=True)
    with (state / "backend.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        run_operation(args, cfg, repo, runtime)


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
