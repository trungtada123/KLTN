"""Broad real-chat cases with independent snapshot gold; retain every failure."""
import argparse
import json
import secrets
import sys
import time
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import sqlglot
from sqlglot import exp
from sqlalchemy import create_engine, select, text
from sqlalchemy import func
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

repo = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(repo / "backend"))
from app.core.config import Settings
from app.db.models import DatasetSnapshotRecord, InstrumentRecord, MarketFullSnapshotRecord, MarketFundamentalRecord, MarketDataRevisionRecord

parser = argparse.ArgumentParser(description=__doc__)
ALL_CASES = ["month_change", "formula", "followup", "screen", "join", "empty", "provenance"]
parser.add_argument("--case", action="append", choices=ALL_CASES)
parser.add_argument("--api-base", default="http://127.0.0.1:8000")
parser.add_argument("--expected-db-port", type=int)
args = parser.parse_args()
api = urlsplit(args.api_base)
if api.scheme != "http" or api.hostname not in {"localhost", "127.0.0.1", "::1"} or api.username:
    parser.error("--api-base must point to a local integration API")
database_url = make_url(Settings().database_url)
if args.expected_db_port is not None and (database_url.port or 5432) != args.expected_db_port:
    parser.error("Configured database does not match --expected-db-port")
chosen = set(args.case or ALL_CASES)
directory = repo / "artifacts/qa/question-led-market"
directory.mkdir(parents=True, exist_ok=True)
path = directory / ("matrix-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f") + ".json")
records = []
engine = create_engine(database_url)


def table_result(body):
    assert body.get("sections"), "No Market result: " + ", ".join(body.get("warnings", []))
    assert len(body["sections"]) == 1, "Expected one Market query"
    section = body["sections"][0]
    assert section.get("status") == "complete", "Market query did not complete"
    assert section["task"]["operation"] == "query"
    assert section["sql_trace"]["sql_origin"] == "model"
    assert section["sql_trace"]["model_review"]["performed"] is True
    assert section.get("market_query"), "No executed SQL result"
    return section, section["market_query"]


def screen_gold(sid):
    # QA-only oracle, independent of model SQL and the production projection builder.
    with Session(engine) as db:
        db.execute(text("SET TRANSACTION READ ONLY"))
        db.execute(text("SET LOCAL TIME ZONE 'Asia/Ho_Chi_Minh'"))
        snap = db.get(DatasetSnapshotRecord, sid)
        full = db.get(MarketFullSnapshotRecord, sid)
        return db.execute(text("""
            WITH ranked AS (
              SELECT i.ticker, p.close, p.volume, p.ts,
                ROW_NUMBER() OVER (PARTITION BY p.instrument_id ORDER BY p.ts DESC,
                  r.retrieved_at DESC, r.id DESC, p.id DESC) AS rn
              FROM price_bars p JOIN instruments i ON i.id=p.instrument_id
              JOIN market_data_revisions r ON r.id=p.revision_id
              JOIN snapshot_market_revisions sm ON sm.revision_id=r.id AND sm.snapshot_id=:sid
              JOIN universe_memberships u ON u.instrument_id=i.id AND u.universe_version_id=:uid
              WHERE p.timeframe='1D' AND p.adjustment_type='unadjusted'
                AND p.available_at<=:cutoff AND p.ts<=:cutoff
            ) SELECT ticker, close*volume AS turnover FROM ranked
              WHERE rn=1 AND close IS NOT NULL AND volume IS NOT NULL
              ORDER BY turnover DESC, ticker LIMIT 5
        """), {"sid": sid, "uid": full.universe_id, "cutoff": snap.as_of}).mappings().all()


with httpx.Client(base_url=args.api_base, timeout=140, trust_env=False,
                  headers={"X-Conversation-Key": secrets.token_urlsafe(32)}) as client:
    created = client.post("/api/v1/conversations", json={"title": "QA general SQL matrix"})
    created.raise_for_status()
    cid = created.json()["id"]
    cases = []
    if "month_change" in chosen:
        cases.append(("month_change", "Giá của HPG hôm nay so với đầu tháng đã biến động bao nhiêu rồi", "HPG"))
    if chosen & {"formula", "followup"}:
        cases.append(("formula", "Tính bình quân tỷ lệ (giá cao nhất - giá thấp nhất) / giá mở cửa * 100 của HPG trong 7 phiên gần nhất. Trả thêm số phiên đã tính.", "HPG"))
    if "followup" in chosen:
        cases.append(("followup", "Còn FPT cũng tính như vậy trong 7 phiên đó thì sao?", "FPT"))
    if "screen" in chosen:
        cases.append(("screen", "Liệt kê 5 mã cổ phiếu có close * volume lớn nhất ở phiên gần nhất của từng mã, kèm mã, ngày phiên và giá trị close * volume. Xếp giảm dần theo giá trị này.", None))
    if "join" in chosen:
        cases.append(("join", "Cho biết giá đóng cửa mới nhất và P/E mới nhất của HPG. Giữ mã HPG kể cả khi chưa có dữ liệu P/E và nói rõ dữ liệu thiếu.", "HPG"))
    if "empty" in chosen:
        cases.append(("empty", "Giá đóng cửa HPG đúng ngày 01/11/2026 là bao nhiêu?", "HPG"))
    if "provenance" in chosen:
        cases.append(("provenance", "Trong dữ liệu Market đang có, liệt kê provider và thời điểm retrieved_at lớn nhất của từng provider.", None))
    try:
        for index, (name, question, ticker) in enumerate(cases):
            if index:
                time.sleep(30)
            record = {"case": name, "question": question,
                      "started_at": datetime.now(UTC).isoformat()}
            records.append(record)
            try:
                response = client.post("/api/v1/query", json={"conversation_id": cid,
                    "client_turn_id": str(uuid4()), "question": question})
                response.raise_for_status()
                body = response.json()
                record["response"] = body
                section, table = table_result(body)
                lineage = section["sql_trace"]["column_lineage"]
                if name == "month_change":
                    history = client.get(f"/api/v1/market/snapshots/{section['dataset_snapshot_id']}/history/HPG")
                    history.raise_for_status()
                    today = datetime.fromisoformat(record["started_at"]).astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).date()
                    bars = [bar for bar in history.json()["bars"]
                            if str(bar["trading_date"]).startswith(today.strftime("%Y-%m-"))
                            and str(bar["trading_date"]) <= today.isoformat()]
                    assert bars and bars[-1]["trading_date"] == today.isoformat(), "No source close today; rerun controlled missing-date case instead"
                    first, last = Decimal(str(bars[0]["close"])), Decimal(str(bars[-1]["close"]))
                    with localcontext() as context:
                        context.prec = 34
                        delta, percent = last-first, (last/first-1)*100
                    # The original wording permits an absolute or relative change.
                    # At least one must be returned from price-column lineage.
                    expressions = {selected.alias_or_name: selected.unalias() for selected in
                        sqlglot.parse_one(section["sql_trace"]["raw_sql"], read="postgres").selects}
                    changes = [(column["name"], Decimal(str(row[column["name"]])))
                        for row in table["rows"] for column in table["columns"]
                        if column["kind"] == "number" and row.get(column["name"]) is not None
                        and "price_bars.close" in lineage.get(column["name"], [])]
                    def matches_change(alias, actual):
                        tolerance = Decimal("0.000001")
                        expression = expressions.get(alias)
                        if isinstance(expression, exp.Round):
                            decimals = expression.args.get("decimals")
                            if isinstance(decimals, exp.Literal) and decimals.is_int and 0 <= int(decimals.this) <= 12:
                                tolerance = max(tolerance, Decimal("0.5").scaleb(-int(decimals.this)))
                        return any(abs(actual-gold) <= tolerance for gold in (delta, percent))
                    assert any(matches_change(alias, actual) for alias, actual in changes), "Month change does not match snapshot endpoints"
                    record["expected"] = {"baseline_date": bars[0]["trading_date"],
                        "target_date": bars[-1]["trading_date"], "baseline_close": str(first),
                        "target_close": str(last), "delta": str(delta), "percent": str(percent)}
                elif name in {"formula", "followup"}:
                    bars_response = client.get(f"/api/v1/market/snapshots/{section['dataset_snapshot_id']}/history/{ticker}")
                    bars_response.raise_for_status()
                    bars = bars_response.json()["bars"][-7:]
                    assert len(bars) == 7 and table["row_count"] == 1
                    with localcontext() as context:
                        context.prec = 34
                        expected = sum((Decimal(str(b["high"]))-Decimal(str(b["low"]))) /
                            Decimal(str(b["open"]))*100 for b in bars)/7
                    # COUNT(expression) inherits its input columns too. Lineage
                    # alone cannot distinguish it from AVG(the same expression).
                    counts = {selected.alias_or_name for selected in
                              sqlglot.parse_one(section["sql_trace"]["raw_sql"], read="postgres").selects
                              if isinstance(selected.unalias(), exp.Count)}
                    column = next(name for name, sources in lineage.items()
                        if name not in counts and {"price_bars.high", "price_bars.low", "price_bars.open"} <= set(sources))
                    actual = Decimal(str(table["rows"][0][column]))
                    assert abs(actual-expected) < Decimal("0.000001"), "Custom formula mismatch"
                    assert any(Decimal(str(table["rows"][0][name])) == 7
                        for name, sources in lineage.items()
                        if name in counts or any(source.endswith(".*") for source in sources)), "Missing seven-session count"
                    record["expected"] = str(expected)
                elif name == "join":
                    history = client.get(f"/api/v1/market/snapshots/{section['dataset_snapshot_id']}/history/HPG")
                    history.raise_for_status()
                    expected_close = Decimal(str(history.json()["bars"][-1]["close"]))
                    cutoff = datetime.fromisoformat(table["source_context"]["observation_as_of"])
                    with Session(engine) as db:
                        db.execute(text("SET TRANSACTION READ ONLY"))
                        expected_pe = db.scalar(select(MarketFundamentalRecord.pe).join(InstrumentRecord,
                            InstrumentRecord.id == MarketFundamentalRecord.instrument_id).where(
                                InstrumentRecord.ticker == "HPG", MarketFundamentalRecord.provider == "ssi-fcdata-v3",
                                MarketFundamentalRecord.as_of <= cutoff, MarketFundamentalRecord.available_at <= cutoff
                            ).order_by(MarketFundamentalRecord.as_of.desc(), MarketFundamentalRecord.revision_hash.desc(),
                                       MarketFundamentalRecord.id.desc()).limit(1))
                    close_col = next(name for name, sources in lineage.items() if sources == ["price_bars.close"])
                    pe_col = next(name for name, sources in lineage.items() if sources == ["market_fundamentals.pe"])
                    assert table["row_count"] == 1
                    assert Decimal(str(table["rows"][0][close_col])) == expected_close
                    observed_pe = table["rows"][0][pe_col]
                    assert (observed_pe is None if expected_pe is None else Decimal(str(observed_pe)) == expected_pe)
                    record["expected"] = {"close": str(expected_close), "pe": str(expected_pe) if expected_pe is not None else None}
                elif name == "empty":
                    history = client.get(f"/api/v1/market/snapshots/{section['dataset_snapshot_id']}/history/HPG")
                    history.raise_for_status()
                    assert not any(bar["trading_date"] == "2026-11-01" for bar in history.json()["bars"])
                    if table["rows"]:
                        close_col = next(name for name, sources in lineage.items() if "price_bars.close" in sources)
                        assert all(row[close_col] is None for row in table["rows"])
                    record["expected"] = "No close on exact requested date"
                elif name == "provenance":
                    cutoff = datetime.fromisoformat(table["source_context"]["observation_as_of"])
                    with Session(engine) as db:
                        db.execute(text("SET TRANSACTION READ ONLY"))
                        expected = dict(db.execute(select(MarketDataRevisionRecord.provider,
                            func.max(MarketDataRevisionRecord.retrieved_at)).where(
                                MarketDataRevisionRecord.provider == "ssi-fcdata-v3",
                                MarketDataRevisionRecord.status == "published",
                                MarketDataRevisionRecord.retrieved_at <= cutoff
                            ).group_by(MarketDataRevisionRecord.provider)).all())
                    provider_col = next(name for name, sources in lineage.items() if sources == ["market_data_revisions.provider"])
                    time_col = next(name for name, sources in lineage.items() if sources == ["market_data_revisions.retrieved_at"])
                    assert table["row_count"] == len(expected)
                    for row in table["rows"]:
                        actual = datetime.fromisoformat(str(row[time_col]).replace("Z", "+00:00"))
                        assert actual.utcoffset() is not None
                        assert actual == expected[row[provider_col]]
                    record["expected"] = {provider: value.isoformat() for provider, value in expected.items()}
                else:
                    assert section["task"]["entities"] == [], "Market-wide query requires no ticker"
                    expected = screen_gold(section["dataset_snapshot_id"])
                    ticker_col = next(name for name, sources in lineage.items() if sources == ["instruments.ticker"])
                    value_col = next(name for name, sources in lineage.items()
                                     if {"price_bars.close", "price_bars.volume"} <= set(sources))
                    assert table["row_count"] == 5
                    assert [row[ticker_col] for row in table["rows"]] == [row["ticker"] for row in expected]
                    for row, gold in zip(table["rows"], expected, strict=True):
                        assert Decimal(str(row[value_col])) == gold["turnover"]
                    record["expected"] = [dict(row) for row in expected]
                # Keep SQL correctness separate from final-model availability.
                # A partial chat still fails end-to-end acceptance below.
                record["sql_verified"] = True
                assert body["status"] == "success", "Chat did not complete"
                assert body.get("synthesis"), "No verified final synthesis"
                if name == "join" and expected_pe is None:
                    assert "NULL" in body["synthesis"]["answer"]
                if name == "empty":
                    assert "không tìm thấy" in body["synthesis"]["answer"] or "NULL" in body["synthesis"]["answer"]
                record["verified"] = True
            except Exception as exc:
                record.update(verified=False, error_type=type(exc).__name__)
                if isinstance(exc, AssertionError):
                    record["error"] = str(exc)
            finally:
                path.write_text(json.dumps(records, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
                print(json.dumps({key: record.get(key) for key in ("case", "sql_verified", "verified", "error_type", "error")}), flush=True)
    finally:
        client.delete("/api/v1/conversations/" + cid).raise_for_status()
        engine.dispose()
raise SystemExit(int(any(not record.get("verified") for record in records)))
