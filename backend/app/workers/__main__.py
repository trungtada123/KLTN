"""Run approved live data workers without a separate queue service."""

import argparse
import asyncio
import json
import logging

from app.workers.news import run_news_worker


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--news", action="store_true", help="Refresh approved news RSS")
    group.add_argument(
        "--market-full",
        action="store_true",
        help="Discover, backfill and stream every SSI cash-market symbol",
    )
    group.add_argument(
        "--market", action="store_true", help="Ingest SSI history and consume SSI realtime"
    )
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval-seconds", type=int)
    parser.add_argument("--history-days", type=int, default=1000)
    parser.add_argument("--tickers", nargs="+")
    parser.add_argument("--status-path")
    args = parser.parse_args()
    interval = args.interval_seconds or (1800 if args.news else 30)
    if interval < (60 if args.news else 10):
        parser.error("Refresh interval is too short")
    if not 20 <= args.history_days <= 1000:
        parser.error("History days must be between 20 and 1000")
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if args.market_full:
        from app.workers.full_market import run_full_market

        try:
            result = asyncio.run(run_full_market(once=args.once))
        except (asyncio.CancelledError, KeyboardInterrupt):
            return
        if result:
            print(json.dumps(result, ensure_ascii=False, default=str))
            if args.once and result.get("phase") != "ready":
                raise SystemExit(2)
    elif args.news:
        asyncio.run(run_news_worker(interval, once=args.once))
    else:
        from app.workers.market import run_market_worker

        result = asyncio.run(
            run_market_worker(
                interval,
                once=args.once,
                history_days=args.history_days,
                tickers=args.tickers,
                status_path=args.status_path,
            )
        )
        if args.once and result is not None:
            print(json.dumps(result, ensure_ascii=False, default=str), flush=True)
            if result.get("state") != "ready":
                raise SystemExit(2)


if __name__ == "__main__":
    main()
