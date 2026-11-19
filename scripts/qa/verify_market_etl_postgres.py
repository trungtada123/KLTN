"""Verify isolated PostgreSQL acceptance and optionally two real five-symbol runs.

Uses Settings without printing connection strings or credentials. Generated QA
schemas contain only synthetic test data; the real collector uses the configured
local database and never sends Telegram/Trading requests.
"""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

repo = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(repo / "backend"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--real", action="store_true")
    args = parser.parse_args()
    from app.core.config import Settings

    settings = Settings()
    assert settings.database_url.startswith("postgresql"), (
        "PostgreSQL configuration required"
    )
    os.environ["FINAGENT_ETL_TEST_DATABASE_URL"] = settings.database_url
    os.environ["FINAGENT_ETL_MEASURE_DIR"] = str(repo / "artifacts/qa/etl-handoff")
    os.environ.update(
        SSI_LIVE_ENABLED="false",
        LLM_ENABLED="false",
        MARKET_DATA_MODE="fixture",
        TELEGRAM_ENABLED="false",
        ALLOWED_HOSTS="localhost,127.0.0.1,testserver",
    )
    import pytest

    output = repo / "artifacts/qa/market-etl-postgres"
    output.mkdir(parents=True, exist_ok=True)
    status = pytest.main(
        [
            str(repo / "backend/tests/integration/test_market_etl_pipeline.py"),
            str(repo / "backend/tests/integration/test_full_market_store.py"),
            str(repo / "backend/tests/integration/test_market_stream_pipeline.py"),
            "--basetemp",
            str(output / "tmp"),
            "--junitxml",
            str(output / "tests.xml"),
            "-q",
        ]
    )
    if status:
        return int(status)
    if args.real:
        # Restore the real configuration for the collector only after isolation tests.
        os.environ["SSI_LIVE_ENABLED"] = str(settings.ssi_live_enabled).lower()
        os.environ["MARKET_DATA_MODE"] = settings.market_data_mode
        os.environ["FINAGENT_ETL_TEST_DATABASE_URL"] = ""
        from app.workers.market import run_market_worker

        async def verify():
            results = []
            for index in range(2):
                result = await run_market_worker(
                    once=True,
                    history_days=400,
                    tickers=["HPG", "FPT", "TCB", "ACB", "VCB"],
                    status_path=output / "status.json",
                )
                results.append(result)
                assert result["state"] == "ready", f"Real run {index + 1} not ready"
            assert (
                results[0]["dataset_snapshot_id"] == results[1]["dataset_snapshot_id"]
            )
            assert (
                results[1]["bars_inserted"] == 0
                and results[1]["features_inserted"] == 0
            )
            (output / "real-runs.json").write_text(
                json.dumps(results, ensure_ascii=False, indent=2, default=str),
                encoding="utf-8",
            )
            print(
                json.dumps(
                    {
                        "state": "verified",
                        "snapshot_id": results[1]["dataset_snapshot_id"],
                        "tickers": results[1]["successful_tickers"],
                        "bars": results[1]["history_bars"],
                        "repeat_bars_inserted": results[1]["bars_inserted"],
                    },
                    ensure_ascii=False,
                )
            )

        asyncio.run(verify())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
