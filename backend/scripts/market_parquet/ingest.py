"""Bounded SSI Parquet ingestion. Shares all locks and quotas with the scheduler."""

import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def docker(*args, data=b""):
    # The offline decoder and Docker CLI have no need for provider credentials.
    clean = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith(("SSI_", "GEMINI_", "DATABASE_URL", "PGPASSWORD"))
    }
    return subprocess.run(
        ["docker", *args],
        input=data,
        env=clean,
        capture_output=True,
        check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        timeout=120,
    ).stdout.decode("utf8")


def entry(mode):
    import logging
    from datetime import datetime

    # Task Scheduler uses pythonw, which supplies no standard streams.
    try:
        # Old Import actions have no arguments. Use the user-level path in that case.
        arg = sys.argv[1] if len(sys.argv) > 1 else os.environ["SSI_PARQUET_CONFIG"]
        config = Path(arg).resolve(strict=True)
        from dotenv import dotenv_values

        settings = dotenv_values(config, interpolate=False)
        allowed = (
            ("SSI_PARQUET_", "SSI_FCDATA_") if mode in ("download", "pilot") else ("SSI_PARQUET_",)
        )
        os.environ.update({k: v for k, v in settings.items() if k.startswith(allowed) and v})
        cache = Path(os.environ["SSI_PARQUET_CACHE"])
        if not cache.is_absolute() or cache.resolve().is_relative_to(HERE.parents[2]):
            raise ValueError("cache must be outside checkout")
        cache.mkdir(exist_ok=True, parents=True)
        dest = cache / ("worker.log" if mode == "download" else "import.log")
        stream = dest.open("a", encoding="utf8")
    except Exception as exc:
        with (Path.home() / ".astrofi-ssi-startup.log").open("a", encoding="utf8") as f:
            print(datetime.now().isoformat(), mode, type(exc).__name__, file=f)
        raise SystemExit(1) from None
    logging.disable(logging.CRITICAL)
    with stream as handle:
        sys.stdout = sys.stderr = handle
        try:
            sys.path.insert(0, str(HERE.parents[1]))
            from scripts.market_parquet.pipeline import execute

            execute(mode, sys.argv[2:])
        except Exception as exc:
            print(
                datetime.now().isoformat(),
                "failed",
                type(exc).__name__,
                getattr(getattr(exc, "response", None), "status_code", ""),
                flush=True,
            )
            raise SystemExit(1) from None


if __name__ == "__main__":
    entry("pilot")
