"""Run the new question-led model/SQL pipeline against published Market data."""
import argparse
import asyncio
import json
import sys
import httpx
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import create_engine, select, text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.orm import Session

repo = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(repo / "backend"))
from app.contexts.market.application.data_catalog import build_data_catalog, resolve_market_scope
from app.contexts.market.infrastructure.sql_projections import build_market_projection_sql
from app.contexts.query.infrastructure.gemini_text_to_sql import GeminiTextToSql
from app.contexts.query.infrastructure.market_query_execution import execute_market_query
from app.core.config import Settings
from app.db.models import DatasetSnapshotRecord, MarketFullSnapshotRecord

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--question", required=True)
parser.add_argument("--calendar-anchor", help="Aware ISO timestamp for controlled missing-date QA")
args = parser.parse_args()


async def main():
    settings = Settings()
    engine = create_engine(settings.database_url)
    async_engine = create_async_engine(settings.database_url)
    now = datetime.now(UTC)
    anchor = datetime.fromisoformat(args.calendar_anchor) if args.calendar_anchor else now
    if anchor.utcoffset() is None:
        raise ValueError("QA anchor must have a timezone")
    trace = {}
    transport = []
    original_client = httpx.AsyncClient

    async def response_hook(response):
        transport.append(response.status_code)

    def observed_client(*args, **kwargs):
        hooks = kwargs.pop("event_hooks", {})
        hooks["response"] = [*hooks.get("response", []), response_hook]
        return original_client(*args, event_hooks=hooks, **kwargs)

    httpx.AsyncClient = observed_client
    try:
        with Session(engine) as db:
            sid = db.scalar(select(MarketFullSnapshotRecord.snapshot_id).join(DatasetSnapshotRecord,
                DatasetSnapshotRecord.id == MarketFullSnapshotRecord.snapshot_id).where(
                    DatasetSnapshotRecord.status == "published", DatasetSnapshotRecord.as_of <= now
                ).order_by(DatasetSnapshotRecord.as_of.desc()).limit(1))
            if not sid:
                raise ValueError("No published history snapshot")
            scope = resolve_market_scope(db, providers=["ssi-fcdata-v3"], as_of=now, snapshot_id=sid)
            schema = db.scalar(text("SELECT current_schema()"))
        projections = build_market_projection_sql(scope, schema=schema)
        result = await execute_market_query(question=args.question, engine=async_engine,
            projections=projections, catalog=build_data_catalog(), calendar_anchor=anchor,
            gateway=GeminiTextToSql(), user_id="qa-question-led-market", trace=trace)
        output = {"question": args.question, "calendar_anchor": anchor.isoformat(),
                  "snapshot_id": sid, "result": result, "trace": trace,
                  "http_statuses": transport}
        directory = repo / "artifacts/qa/question-led-market"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / (now.strftime("%Y%m%dT%H%M%S%f") + ".json")
        path.write_text(json.dumps(output, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        print(json.dumps({"status": trace["status"], "raw_sql": trace["raw_sql"], "result": result},
                         ensure_ascii=False, default=str))
    except Exception as exc:
        directory = repo / "artifacts/qa/question-led-market"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / (now.strftime("%Y%m%dT%H%M%S%f") + "-failed.json")).write_text(
            json.dumps({"question": args.question, "trace": trace, "error_type": type(exc).__name__,
                        "http_statuses": transport}, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__, "http_statuses": transport}))
        raise SystemExit(1)
    finally:
        httpx.AsyncClient = original_client
        await async_engine.dispose()
        engine.dispose()


asyncio.run(main())
