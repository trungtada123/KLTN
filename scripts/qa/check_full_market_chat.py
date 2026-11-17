"""Two bounded live stock questions using the shared collector cache."""

import argparse
import json
import secrets
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import httpx

repo = Path(__file__).resolve().parents[2]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--output", type=Path, default=Path("artifacts/qa/full-market/chat.json"))
parser.add_argument("--require-synthesis", action="store_true")
parser.add_argument("--base-url", default="http://127.0.0.1:8000")
args = parser.parse_args()
output_path = (repo / args.output).resolve()
assert output_path.is_relative_to((repo / "artifacts/qa").resolve())
output_path.parent.mkdir(parents=True, exist_ok=True)
observations = []
with httpx.Client(
    base_url=args.base_url,
    timeout=110,
    trust_env=False,
    headers={"X-Conversation-Key": secrets.token_urlsafe(32)},
) as client:
    for ticker in ("VGI", "HPG"):
        created = client.post(
            "/api/v1/conversations", json={"title": "QA full market " + ticker}
        )
        created.raise_for_status()
        cid = created.json()["id"]
        try:
            result = client.post(
                "/api/v1/query",
                json={
                    "question": f"Giá đóng cửa gần nhất của {ticker} là bao nhiêu?",
                    "conversation_id": cid,
                    "client_turn_id": str(uuid4()),
                },
            )
            result.raise_for_status()
            body = result.json()
            observations.append({"ticker": ticker, "response": body})
            output_path.write_text(json.dumps(observations, ensure_ascii=False, indent=2,
                                               default=str), encoding="utf-8")
            if args.require_synthesis:
                assert body.get("synthesis"), "Final AI synthesis was not verified"
            sections = body.get("sections", [])
            market = next((s for s in sections if s.get("market_query") or s.get("market")), None)
            assert market and market["source_update"]["mode"] == "collector_cache", "Shared collector source missing"
            if market.get("market_query"):
                assert market["sql_trace"]["sql_origin"] == "model"
                assert market["status"] == "complete"
                table = market["market_query"]
                assert table["row_count"] == 1
                lineage = market["sql_trace"]["column_lineage"]
                price_column = next(name for name, sources in lineage.items() if sources == ["price_bars.close"])
                actual_price = Decimal(str(table["rows"][0][price_column]))
            else:
                assert body.get("claims"), "Legacy result has no source claims"
                actual = [c for c in body["claims"] if c.get("ticker") == ticker
                          and c.get("metric") == "price_bars.close"]
                assert actual, "Close result missing"
                actual_price = Decimal(str(actual[0]["value"]["value"]))
            snapshot = market.get("dataset_snapshot_id")
            history_url = (f"/api/v1/market/snapshots/{snapshot}/history/{ticker}"
                           if snapshot and snapshot.startswith("market-full-v3-")
                           else "/api/v1/market/full/history/" + ticker)
            history = client.get(history_url)
            history.raise_for_status()
            expected = Decimal(str(history.json()["bars"][-1]["close"]))
            assert actual_price == expected, "Model SQL close differs from snapshot source"
            observations[-1]["verified_close"] = str(expected)
        finally:
            response = client.delete("/api/v1/conversations/" + cid)
            response.raise_for_status()
output_path.write_text(
    json.dumps(observations, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
)

print(
    json.dumps(
        {
            "questions": len(observations),
            "verification": "stock_questions_use_shared_collector_cache",
        }
    )
)
