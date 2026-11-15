"""Fetch a bounded real SSI daily cache for the first Chat pilot symbols.

The output contains normalized OHLCV only. Credentials and access tokens are
read from the local environment and are never written to disk.
"""
from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

from app.api.v1.credentials import _global_fcdata_credentials, _ssi_mapping
from app.contexts.market.infrastructure.ssi_client import SsiAuthClient, SsiFcDataClient, extract_token_response
from app.contexts.market.infrastructure.ssi_normalizers import normalize_daily_summary

SYMBOLS = ("VCB", "HPG", "ACB")
OUT = Path(__file__).resolve().parents[2] / "data" / "fixtures" / "market" / "real_chat_symbols.json"


async def main() -> None:
    credentials = _global_fcdata_credentials()
    if credentials is None:
        raise RuntimeError("SSI FCData credentials are not configured")
    token_payload = await SsiAuthClient().issue_token(credentials, mapping=_ssi_mapping())
    token, _ = extract_token_response(token_payload)
    client = SsiFcDataClient(token)
    start = datetime(2000, 1, 1, tzinfo=UTC)
    end = datetime.now(UTC)
    output: dict[str, object] = {"provider": "ssi-fcdata", "as_of": end.isoformat(), "symbols": {}}
    for symbol in SYMBOLS:
        rows: list[dict[str, object]] = []
        for page in range(1, 13):
            payload = await client.securities_summary(symbol, start, end, page_index=page, page_size=1000)
            normalized = normalize_daily_summary(payload, ticker=symbol)
            rows.extend(normalized)
            if len(normalized) < 1000:
                break
        unique = {str(row.get("trading_date")): row for row in rows}
        output["symbols"][symbol] = sorted(unique.values(), key=lambda row: str(row.get("trading_date", "")))  # type: ignore[index]
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(output, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps({symbol: len(output["symbols"][symbol]) for symbol in SYMBOLS}))  # type: ignore[index]


if __name__ == "__main__":
    asyncio.run(main())
