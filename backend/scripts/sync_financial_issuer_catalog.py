"""Sync the SSI v3 stock universe for financial-disclosure collection.

Run from the backend with:
    python -m scripts.sync_financial_issuer_catalog --output PATH
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.workers.market import (
    _issue_token,
    _new_market_client,
    _protocol,
    _safe_error,
    _write_status,
)

BOARDS = ("HOSE", "HNX", "UPCOM")
TICKER = re.compile(r"[A-Z0-9]{2,10}")


def _identity(row: dict[str, Any], board: str) -> dict[str, str] | None:
    symbol = row.get("symbol")
    name = row.get("symbolNameVi")
    if not (
        isinstance(symbol, str)
        and TICKER.fullmatch(symbol)
        and row.get("board") == board
        and isinstance(name, str)
        and name.strip()
    ):
        return None
    return {"ticker": symbol, "exchange": board, "company_name": name.strip()}


async def collect_catalog(client: Any) -> dict[str, Any]:
    """Validate all three responses before constructing a replacement snapshot."""
    results = await asyncio.gather(*(client.securities_by_board(board) for board in BOARDS))
    diagnostics = {}
    issuers: dict[str, dict[str, str]] = {}
    unclassified_issuers = []
    for board, rows in zip(BOARDS, results, strict=True):
        if not isinstance(rows, list) or not rows or any(not isinstance(row, dict) for row in rows):
            raise ValueError(f"SSI v3 returned an empty or invalid list for {board}.")
        counts: Counter[str] = Counter()
        for row in rows:
            asset_type = row.get("stockType")
            if asset_type is not None and not isinstance(asset_type, str):
                raise ValueError(f"SSI v3 returned an invalid stockType for {board}.")
            asset_type = (asset_type or "").strip()
            counts[asset_type or "unclassified"] += 1
            if asset_type == "Stock":
                identity = _identity(row, board)
                if identity is None:
                    raise ValueError(f"Missing SSI stock identity for {board}")
                ticker = identity["ticker"]
                if ticker in issuers:
                    raise ValueError(f"SSI v3 returned multiple stock identities for {ticker}.")
                issuers[ticker] = identity
            elif not asset_type and (identity := _identity(row, board)):
                unclassified_issuers.append(identity)
        if counts["Stock"] == 0:
            raise ValueError(f"SSI v3 did not return any classified stocks for {board}.")
        diagnostics[board] = {"provider_rows": len(rows), "stock_types": dict(counts)}

    def sort_key(row: dict[str, str]) -> tuple[str, str]:
        return row["exchange"], row["ticker"]

    return {
        "schema_version": 1,
        "source": "ssi-fcdata-v3",
        "generated_at": datetime.now(UTC).isoformat(),
        "board_counts": {
            board: data["stock_types"]["Stock"] for board, data in diagnostics.items()
        },
        "board_diagnostics": diagnostics,
        "issuers": sorted(issuers.values(), key=sort_key),
        "unclassified_issuers": sorted(unclassified_issuers, key=sort_key),
    }


async def sync_catalog(output: Path, settings: Settings | None = None) -> dict[str, Any]:
    settings = settings or Settings()
    if _protocol(settings) != "v3":
        raise ValueError("Issuer discovery requires SSI FCData v3 stockType metadata.")
    current, token = await _issue_token(settings)
    catalog = await collect_catalog(_new_market_client("v3", current, token))
    _write_status(output, catalog)
    return catalog


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        catalog = asyncio.run(sync_catalog(args.output))
    except Exception as error:
        parser.exit(1, f"Issuer catalog update failed. {_safe_error(error)}\n")
    print(json.dumps({
        "output": str(args.output),
        "board_counts": catalog["board_counts"],
        "unclassified_named_rows": len(catalog["unclassified_issuers"]),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
