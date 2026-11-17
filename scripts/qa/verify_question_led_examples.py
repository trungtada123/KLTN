"""Independent arithmetic for captured real-model examples, using the same snapshot API."""
import json
import argparse
from decimal import Decimal, localcontext
from pathlib import Path

import httpx
import sqlglot
from sqlglot import exp

repo = Path(__file__).resolve().parents[2]
directory = repo / "artifacts/qa/question-led-market"
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--matrix", type=Path, help="Recheck saved formula/followup rows without calling a model")
args = parser.parse_args()
if args.matrix:
    source = args.matrix.resolve()
    assert source.is_relative_to(directory.resolve()), "Use a public Market QA receipt"
    checks = []
    with httpx.Client(base_url="http://127.0.0.1:8000", timeout=30, trust_env=False) as client:
        for record in json.loads(source.read_text(encoding="utf-8-sig")):
            if record["case"] not in {"formula", "followup"}:
                continue
            body = record["response"]
            section = body["sections"][0]
            assert section["status"] == "complete"
            table, lineage = section["market_query"], section["sql_trace"]["column_lineage"]
            ticker = "HPG" if record["case"] == "formula" else "FPT"
            response = client.get(f"/api/v1/market/snapshots/{section['dataset_snapshot_id']}/history/{ticker}")
            response.raise_for_status()
            bars = response.json()["bars"][-7:]
            assert len(bars) == 7 and table["row_count"] == 1
            counts = {selected.alias_or_name for selected in
                      sqlglot.parse_one(section["sql_trace"]["raw_sql"], read="postgres").selects
                      if isinstance(selected.unalias(), exp.Count)}
            measure = next(name for name, sources in lineage.items() if name not in counts
                and {"price_bars.high", "price_bars.low", "price_bars.open"} <= set(sources))
            row = table["rows"][0]
            with localcontext() as context:
                context.prec = 34
                expected = sum((Decimal(str(bar["high"]))-Decimal(str(bar["low"]))) /
                    Decimal(str(bar["open"]))*100 for bar in bars)/7
            assert abs(Decimal(str(row[measure]))-expected) < Decimal("0.000001")
            assert any(Decimal(str(row[name])) == 7 for name in counts)
            checks.append({"case": record["case"], "ticker": ticker, "expected": str(expected),
                "sql_verified": True, "verified": body["status"] == "success" and bool(body.get("synthesis"))})
    assert checks, "No captured formula/followup results to verify"
    output = directory / (source.stem + "-independent-verification.json")
    output.write_text(json.dumps({"source": source.name, "checks": checks}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(checks, ensure_ascii=False))
    raise SystemExit(int(any(not check["verified"] for check in checks)))
examples = [json.loads(path.read_text(encoding="utf-8"))
            for path in directory.glob("*.json") if not path.name.endswith("-failed.json")]
verified = []
with httpx.Client(base_url="http://127.0.0.1:8000", timeout=30, trust_env=False) as client:
    for example in examples:
        if "snapshot_id" not in example or "result" not in example:
            continue
        sid = example["snapshot_id"]
        if "5 phiên" in example["question"]:
            for row in example["result"]["rows"]:
                response = client.get(f"/api/v1/market/snapshots/{sid}/history/{row['ticker']}")
                response.raise_for_status()
                bars = response.json()["bars"][-5:]
                assert len(bars) == 5
                assert abs(Decimal(str(row["average_close_price"])) - sum(Decimal(str(b["close"])) for b in bars)/5) < Decimal("0.000001")
                assert Decimal(str(row["highest_price"])) == max(Decimal(str(b["high"])) for b in bars)
                assert Decimal(str(row["total_volume"])) == sum(Decimal(str(b["volume"])) for b in bars)
            verified.append({"case": "three_measures_two_tickers_last_five_sessions", "verified": True})
        elif "đầu tháng" in example["question"]:
            response = client.get(f"/api/v1/market/snapshots/{sid}/history/HPG")
            response.raise_for_status()
            if not example["result"]["rows"]:
                target = example["calendar_anchor"][:10]
                assert not any(bar["trading_date"] == target for bar in response.json()["bars"])
                assert example["trace"]["model_review"]["performed"] is True
                verified.append({"case": "missing_today_does_not_substitute_older_session",
                                 "verified": True, "target": target})
                continue
            row = example["result"]["rows"][0]
            end = row["latest_date"][:10]
            bars = [b for b in response.json()["bars"] if end[:8] + "01" <= b["trading_date"] <= end]
            assert row["baseline_date"][:10] == bars[0]["trading_date"]
            assert Decimal(row["baseline_close"]) == Decimal(str(bars[0]["close"]))
            assert Decimal(row["latest_close"]) == Decimal(str(bars[-1]["close"]))
            with localcontext() as context:
                context.prec = 34
                expected = (Decimal(str(bars[-1]["close"]))/Decimal(str(bars[0]["close"]))-1)*100
            assert abs(Decimal(row["percent_change"]) - expected) < Decimal("0.000001")
            verified.append({"case": "month_start_price_change_sql_calculation", "verified": True,
                             "note": "Arithmetic verified for this snapshot; missing-target behavior is checked separately"})
assert len(verified) >= 2, "Both real-model examples must be captured"
(directory / "independent-verification.json").write_text(
    json.dumps(verified, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(verified, ensure_ascii=False))
