"""Capture actual child exit/signal and kernel evidence before WSL idle shutdown."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time


ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("dev-regression", "acb-predict", "verbalize", "evaluate"))
    parser.add_argument("--dataset", choices=("dev", "acb"))
    parser.add_argument("--output")
    args = parser.parse_args()
    command = [sys.executable, "-B", "-X", "utf8", "-X", "faulthandler", "-m", "finagent", args.command]
    if args.dataset:
        command.extend(["--dataset", args.dataset])
    if args.output:
        command.extend(["--output", args.output])
    out = ROOT / "runs/supervision"
    out.mkdir(exist_ok=True)
    stamp = str(time.time_ns())
    started = datetime.now(timezone.utc).isoformat()
    process = subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
    with (out / ("started_" + stamp + ".json")).open("x", encoding="utf-8") as stream:
        json.dump({"status": "CHILD_STARTED_NOT_PASS", "pid": process.pid, "command": args.command, "started": started}, stream)
    buffers = {"stdout": [], "stderr": []}
    def forward(name, source, target):
        for line in iter(source.readline, ""):
            buffers[name].append(line)
            target.write(line)
            target.flush()
    threads = [threading.Thread(target=forward, args=(name, getattr(process, name), getattr(sys, name))) for name in buffers]
    for thread in threads:
        thread.start()
    code = process.wait()
    for thread in threads:
        thread.join()
    kernel = ""
    if code and sys.platform.startswith("linux"):
        result = subprocess.run(["dmesg", "--level=err,warn"], capture_output=True, text=True)
        kernel = result.stdout
    record = {"status": "CHILD_COMPLETE" if code == 0 else "CHILD_FAILED", "returncode": code,
              "signal": -code if code < 0 else None, "pid": process.pid, "command": args.command,
              "started": started, "finished": datetime.now(timezone.utc).isoformat(),
              "stdout": "".join(buffers["stdout"]), "stderr": "".join(buffers["stderr"]), "kernel_errors": kernel}
    with (out / ("completed_" + stamp + ".json")).open("x", encoding="utf-8") as stream:
        json.dump(record, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print("Supervised child returncode:", code, flush=True)
    raise SystemExit(0 if code == 0 else 1)


if __name__ == "__main__":
    main()
