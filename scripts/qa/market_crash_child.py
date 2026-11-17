"""Owned subprocess for an isolated-schema, mid-ETL process-crash acceptance test."""

import argparse
import asyncio
import os
import re
import sys
from datetime import timedelta
from pathlib import Path

repo = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(repo / "backend"))
from app.core.config import Settings
from app.workers.full_market import FullMarketCollector
from sqlalchemy import create_engine


class ControlledSource:
    def __init__(self, marker=None):
        self.marker = marker
        self.calls = []
        self.stats = {}

    async def securities_by_board(self, board):
        return {
            "data": [
                {
                    "symbol": {"HOSE": "AAA", "HNX": "BBB", "UPCOM": "CCC"}[board],
                    "stockType": "Stock",
                    "board": board,
                }
            ]
        }

    async def ohlc(self, ticker, start, end, timeframe):
        self.calls.append(ticker)
        if self.marker and ticker == "BBB":
            self.marker.write_text(
                "AAA checkpoint committed; BBB provider request is blocked"
            )
            await asyncio.Event().wait()
        days = [end.replace(hour=0, minute=0, second=0, microsecond=0)]
        previous = days[0] - timedelta(days=1)
        while previous.weekday() >= 5:
            previous -= timedelta(days=1)
        days.insert(0, previous)
        return {
            "data": [
                {
                    "symbol": ticker,
                    "timestamp": day.isoformat(),
                    "open": 100,
                    "high": 101,
                    "low": 99,
                    "close": 100,
                    "volume": 1000,
                }
                for day in days
            ]
        }

    async def close(self):
        pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schema", required=True)
    parser.add_argument("--marker", type=Path, required=True)
    args = parser.parse_args()
    assert re.fullmatch(r"qa_full_[a-f0-9]{32}", args.schema)
    engine = create_engine(
        os.environ["FINAGENT_CRASH_DB_URL"],
        connect_args={"options": f"-csearch_path={args.schema}"},
    )
    collector = FullMarketCollector(
        engine, Settings(market_concurrency=1), client=ControlledSource(args.marker)
    )
    asyncio.run(collector.run(once=True))
