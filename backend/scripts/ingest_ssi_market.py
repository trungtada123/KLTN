"""Run the SSI FCData v2 historical and realtime market ingestion worker."""

from __future__ import annotations

import asyncio
import json
import sys
from argparse import ArgumentParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.workers.market import run_market_worker


def main() -> None:
    parser = ArgumentParser(
        description="Ingest real SSI FCData v2 daily history and X-Trade stream data"
    )
    parser.add_argument("--once", action="store_true", help="sync once without opening the stream")
    parser.add_argument("--interval-seconds", type=int, default=30)
    parser.add_argument("--history-days", type=int, default=1000, choices=range(1, 1001))
    parser.add_argument("--ticker", action="append", dest="tickers")
    parser.add_argument("--status-path", help="optional path for secret-free worker status JSON")
    args = parser.parse_args()
    result = asyncio.run(
        run_market_worker(
            args.interval_seconds,
            once=args.once,
            history_days=args.history_days,
            tickers=args.tickers,
            status_path=args.status_path,
        )
    )
    if result is not None:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, default=str))
        if result.get("state") == "waiting_for_configuration":
            raise SystemExit(2)


if __name__ == "__main__":
    main()
