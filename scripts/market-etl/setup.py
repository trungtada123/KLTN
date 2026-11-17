"""Prepare the WSL host without replacing an existing machine or .env file."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import shutil
import subprocess
from pathlib import Path


def run(*args, **kwargs):
    subprocess.run([str(a) for a in args], check=True, **kwargs)


def start_database(repo):
    marker = repo / ".runtime/managed-postgres.json"
    if marker.is_file():
        # Only a database explicitly provisioned by this setup is auto-started.
        run("service", "postgresql", "start")


def setup(repo, distro):
    config_path = repo / "scripts/financial-r2/local/machine.json"
    env_path = repo / ".env"
    checkout = hashlib.sha256(str(repo).encode()).hexdigest()[:12]
    runtime = Path.home() / ".local/share/finagent-r2/checkouts" / checkout
    host = runtime / "backend-venv"
    if config_path.exists():
        configured = json.loads(config_path.read_text(encoding="utf-8-sig"))
        host = Path(configured["host_python"]).parent.parent
        if not (host / "pyvenv.cfg").is_file():
            raise ValueError(
                "Configured host_python must belong to a dedicated virtual environment"
            )
    uv = shutil.which("uv")
    if not uv:
        candidate = Path.home() / ".local/bin/uv"
        uv = str(candidate) if candidate.is_file() else None
    if not uv:
        run("apt-get", "update")
        run("apt-get", "install", "-y", "python3-venv")
        bootstrap = runtime / "bootstrap-venv"
        run("python3", "-m", "venv", bootstrap)
        run(bootstrap / "bin/python", "-m", "pip", "install", "uv")
        uv = str(bootstrap / "bin/uv")
    # uv installs the Python version required by the committed lockfile.
    run(
        uv,
        "sync",
        "--frozen",
        "--extra",
        "news",
        "--extra",
        "dev",
        "--project",
        repo / "backend",
        env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(host)},
    )
    if not config_path.exists():
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(
            json.dumps(
                {
                    "distro": distro,
                    "host_python": str(host / "bin/python"),
                    "home": str(runtime / "runtime"),
                },
                indent=2,
            )
            + "\n"
        )
    if not env_path.exists():
        run("apt-get", "update")
        run("apt-get", "install", "-y", "postgresql")
        run("service", "postgresql", "start")
        role = "finagent_" + checkout
        password = secrets.token_hex(24)
        # Generated identifiers and password contain only fixed prefixes / hex.
        # No credentials are passed on the command line or printed.
        sql = (
            f"CREATE ROLE {role} LOGIN PASSWORD '{password}';\n"
            f"CREATE DATABASE {role} OWNER {role};\n"
        )
        run(
            "runuser",
            "-u",
            "postgres",
            "--",
            "psql",
            "-v",
            "ON_ERROR_STOP=1",
            input=sql,
            text=True,
            stdout=subprocess.DEVNULL,
        )
        content = (repo / ".env.example").read_text()
        replacements = {
            "DATABASE_URL": f"postgresql+psycopg://{role}:{password}@127.0.0.1:5432/{role}",
            "MARKET_DATA_MODE": "live",
            "SSI_LIVE_ENABLED": "true",
        }
        content = (
            "\n".join(
                key + "=" + replacements[key]
                if (key := line.partition("=")[0]) in replacements
                else line
                for line in content.splitlines()
            )
            + "\n"
        )
        env_path.write_text(content)
        env_path.chmod(0o600)
        marker = repo / ".runtime/managed-postgres.json"
        marker.parent.mkdir(exist_ok=True)
        marker.write_text(json.dumps({"database": role, "managed_by": "Setup.ps1"}))
    print("Locked backend installed. Existing .env and machine settings preserved.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--distro", required=True)
    parser.add_argument("--start-database", action="store_true")
    args = parser.parse_args()
    if args.start_database:
        start_database(args.repo.resolve())
    else:
        setup(args.repo.resolve(), args.distro)
