"""Verify deployed Orchestrator -> question-led SQL -> final AI with snapshot gold."""
import json
import secrets
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import httpx

repo = Path(__file__).resolve().parents[2]
output = repo / "artifacts/qa/question-led-market"
output.mkdir(parents=True, exist_ok=True)
path = output / ("chat-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f") + ".json")
record = {}
with httpx.Client(base_url="http://127.0.0.1:8000", timeout=110, trust_env=False,
                  headers={"X-Conversation-Key": secrets.token_urlsafe(32)}) as client:
    created = client.post("/api/v1/conversations", json={"title": "QA question-led SQL"})
    created.raise_for_status()
    cid = created.json()["id"]
    try:
        question = "So sánh giá đóng cửa bình quân, giá cao nhất và tổng khối lượng của HPG và FPT trong 5 phiên gần nhất của từng mã."
        response = client.post("/api/v1/query", json={"conversation_id": cid,
            "client_turn_id": str(uuid4()), "question": question})
        response.raise_for_status()
        body = response.json()
        record.update(question=question, response=body)
        assert body.get("sections"), "No Market result: " + ", ".join(body.get("warnings", []))
        assert len(body["sections"]) == 1, "Market measures were split into predefined tasks"
        section = body["sections"][0]
        assert section["task"]["operation"] == "query"
        assert section["sql_trace"]["sql_origin"] == "model"
        assert section["sql_trace"]["model_review"]["performed"] is True
        assert section["sql_trace"]["raw_sql"]
        table = section["market_query"]
        assert table["row_count"] == 2 and len(table["columns"]) >= 4
        assert body["query_plan"]["original_question"] == question
        lineage = section["sql_trace"]["column_lineage"]
        ticker_column = next(name for name, sources in lineage.items() if sources == ["instruments.ticker"])
        checked = []
        for row in table["rows"]:
            ticker = row[ticker_column]
            assert ticker in {"HPG", "FPT"}
            history = client.get(f"/api/v1/market/snapshots/{section['dataset_snapshot_id']}/history/{ticker}")
            history.raise_for_status()
            bars = history.json()["bars"][-5:]
            assert len(bars) == 5
            expected = {
                "price_bars.close": sum(Decimal(str(bar["close"])) for bar in bars)/5,
                "price_bars.high": max(Decimal(str(bar["high"])) for bar in bars),
                "price_bars.volume": sum(Decimal(str(bar["volume"])) for bar in bars),
            }
            for source, value in expected.items():
                name = next(name for name, sources in lineage.items() if sources == [source])
                assert abs(Decimal(str(row[name]))-value) < Decimal("0.000001"), source
                checked.append({"ticker": ticker, "source": source, "expected": str(value)})
        record["independent_checks"] = checked
        record["sql_verified"] = True
        assert body["status"] == "success", "Question-led chat did not complete"
        assert body.get("synthesis"), "Final AI did not synthesize the SQL table"
        record["verified"] = True
    except Exception as exc:
        record.update(verified=False, error_type=type(exc).__name__)
        if isinstance(exc, AssertionError):
            record["error"] = str(exc)
    finally:
        client.delete("/api/v1/conversations/" + cid).raise_for_status()
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
print(json.dumps({key: record.get(key) for key in ("verified", "error_type", "error")}))
raise SystemExit(int(not record.get("verified")))
