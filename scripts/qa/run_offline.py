"""Run the existing suites with explicit offline settings, without editing .env."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("artifacts/qa/offline"))
    parser.add_argument("--backend-only", action="store_true")
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[2]
    output = (repo / args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    temporary = output / ("tmp-" + uuid.uuid4().hex)
    env = dict(
        os.environ,
        SSI_LIVE_ENABLED="false",
        LLM_ENABLED="false",
        MARKET_DATA_MODE="fixture",
        CREDENTIAL_STORAGE_MODE="memory",
        QUERY_TRACE_MODE="fixture",
        QUERY_ROUTER_MODE="legacy",
        MARKET_QUERY_ENGINE="legacy",
        GEMINI_POOL_ENABLED="false",
        FINANCIAL_REPORTS_ENABLED="false",
        TELEGRAM_ENABLED="false",
        ALLOWED_HOSTS="localhost,127.0.0.1,testserver",
        NEWS_MODE="snapshot",
        NEWS_USE_QDRANT="false",
        NEWS_ARTIFACT_DIR=str(output / "news"),
        PYTHONIOENCODING="utf-8",
    )
    commands = {
        "backend": [
            sys.executable,
            "-m",
            "pytest",
            "--basetemp",
            str(temporary),
            "--junitxml",
            str(output / "backend.xml"),
            "--tb=short",
        ],
    }
    pnpm = shutil.which("pnpm.cmd" if os.name == "nt" else "pnpm")
    if pnpm and not args.backend_only:
        commands["frontend"] = [pnpm, "--dir", "frontend", "test"]
        commands["build"] = [pnpm, "--dir", "frontend", "build"]
        commands["admin_frontend"] = [pnpm, "--dir", "admin-frontend", "test"]
        commands["admin_build"] = [pnpm, "--dir", "admin-frontend", "build"]
    results = {}
    for name, command in commands.items():
        started = time.monotonic()
        with (output / f"{name}.log").open("w", encoding="utf-8") as log:
            result = subprocess.run(
                command,
                cwd=repo / "backend" if name == "backend" else repo,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                check=False,
            )
        results[name] = {
            "exit_code": result.returncode,
            "seconds": round(time.monotonic() - started, 2),
        }
        print(name, results[name], flush=True)
    (output / "summary.json").write_text(
        json.dumps(results, indent=2), encoding="utf-8"
    )
    return int(any(row["exit_code"] for row in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
