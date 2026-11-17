"""Real chat arithmetic/indicator checks against the published stock snapshot."""
import argparse
import json
import secrets
import time
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx

repo = Path(__file__).resolve().parents[2]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--case", action="append")
parser.add_argument("--base-url", default="http://127.0.0.1:8000")
parser.add_argument("--output", type=Path, default=Path("artifacts/qa/chat-reasoning"))
args = parser.parse_args()
output = (repo / args.output).resolve()
assert output.is_relative_to((repo / "artifacts/qa").resolve())
output.mkdir(parents=True, exist_ok=True)
path = output / ("live-reasoning-"+datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")+".json")
records = []
with httpx.Client(base_url=args.base_url, timeout=110, trust_env=False,
                  headers={"X-Conversation-Key": secrets.token_urlsafe(32)}) as client:
    hpg = client.get("/api/v1/market/full/history/HPG").json()["bars"]
    fpt = client.get("/api/v1/market/full/history/FPT").json()["bars"]
    closes = [Decimal(str(row["close"])) for row in hpg]
    def day(row):
        return str(row.get("trading_date") or row.get("timestamp") or row.get("date"))[:10]
    with localcontext() as context:
        context.prec = 34
        sma = sum(closes[-10:])/10
        change = (closes[-1]/closes[-2]-1)*100
        changes = [b-a for a, b in zip(closes[-15:-1], closes[-14:], strict=True)]
        gain = sum(max(x, Decimal(0)) for x in changes)
        loss = sum(max(-x, Decimal(0)) for x in changes)
        rsi = 100-100/(1+gain/loss) if loss else Decimal(100)
    cases = [
        ("sma10", "Tính SMA 10 phiên gần nhất của HPG.", [("HPG", "sma", sma)]),
        ("return", (f"Giá đóng cửa HPG thay đổi bao nhiêu phần trăm từ ngày {day(hpg[-2])} "
                    f"đến ngày {day(hpg[-1])}?"), [("HPG", None, change)]),
        ("compare", "So sánh giá đóng cửa gần nhất của HPG và FPT.",
         [("HPG", "close", closes[-1]), ("FPT", "close", Decimal(str(fpt[-1]["close"])))]),
        ("parallel_indicators", "Giá đóng cửa gần nhất và RSI 14 phiên gần nhất của HPG là bao nhiêu?",
         [("HPG", "close", closes[-1]), ("HPG", "rsi", rsi)]),
    ]
    if args.case and "month_to_date" in args.case:
        today = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date().isoformat()
        month_start = today[:8] + "01"
        monthly = [bar for bar in hpg if month_start <= day(bar) <= today]
        assert len(monthly) >= 2 and day(monthly[-1]) == today, "Today's closed bar is not available"
        with localcontext() as context:
            context.prec = 34
            monthly_return = (Decimal(str(monthly[-1]["close"])) /
                              Decimal(str(monthly[0]["close"])) - 1) * 100
        cases.append(("month_to_date",
                      "Giá của HPG hôm nay so với đầu tháng đã biến động bao nhiêu rồi",
                      [("HPG", None, monthly_return)]))
    cases.extend([
        ("concept", "Giải thích SMA bằng lời dễ hiểu, không cần giá hiện tại.", []),
        ("greeting", "Xin chào bạn!", []),
    ])
    if args.case:
        cases = [case for case in cases if case[0] in args.case]
        assert len(cases) == len(set(args.case)), "Unknown case name"
    for index, (name, question, expected) in enumerate(cases):
        if index:
            time.sleep(22)  # Stay within the configured provider request budget.
        created = client.post("/api/v1/conversations", json={"title": "QA reasoning "+name})
        created.raise_for_status()
        cid = created.json()["id"]
        record = {"case": name, "question": question,
                  "expected": [(t, m, str(v)) for t, m, v in expected]}
        records.append(record)
        try:
            response = client.post("/api/v1/query", json={"question": question,
                "conversation_id": cid, "client_turn_id": str(uuid4())})
            response.raise_for_status()
            body = response.json()
            record["response"] = body
            assert body.get("status") == "success", "chat did not complete all requested tasks"
            assert body.get("synthesis"), "final AI synthesis was not verified"
            if not expected:
                assert body.get("claims") == [], "Conceptual response invented verified data claims"
                assert all(section["service"] == "general" for section in body["sections"])
            for ticker, metric, value in expected:
                candidates = [claim for claim in body.get("claims", [])
                              if claim.get("ticker") == ticker
                              and (metric is None or metric in claim.get("metric", "").lower())]
                assert any(abs(Decimal(str(c["value"]["value"]))-value) < Decimal("0.000001")
                           for c in candidates), f"source calculation mismatch: {ticker}/{metric}"
            if name == "month_to_date":
                claim = next(c for c in body["claims"] if c.get("ticker") == "HPG")
                inputs = claim["value"]["inputs"]
                assert [str(row["date"])[:10] for row in inputs] == [day(monthly[0]), today]
                assert "%%" not in body["answer"], "Duplicated percent sign in rendered answer"
            record["verified"] = True
        except (AssertionError, httpx.HTTPError, ValueError, KeyError) as exc:
            record.update(verified=False, error=str(exc)[:300])
        finally:
            client.delete("/api/v1/conversations/"+cid).raise_for_status()
            path.write_text(json.dumps(records, ensure_ascii=False, indent=2, default=str),
                            encoding="utf-8")
            print(json.dumps({"case": name, "verified": record.get("verified"),
                              "error": record.get("error")}), flush=True)
raise SystemExit(int(any(not record.get("verified") for record in records)))
