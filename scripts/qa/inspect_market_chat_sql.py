"""One real read-only Market task; keep generated SQL diagnostics local."""
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import create_engine

repo = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(repo / "backend"))
from app.contexts.query.application.query_plan import QueryTask
from app.contexts.query.infrastructure.gemini_text_to_sql import GeminiTextToSql
from app.contexts.query.infrastructure.market_task_service import MarketTaskService
from app.core.config import Settings


async def main():
    settings = Settings()
    engine = create_engine(settings.database_url)
    gateway = GeminiTextToSql()

    async def no_refresh():
        raise RuntimeError("This probe must use the autonomous collector cache")

    service = MarketTaskService(settings=settings, sync_engine=engine, gateway=gateway,
                                client_provider=no_refresh)
    task = QueryTask.model_validate({
        "task_id": "probe_market", "service": "market", "operation": "quote",
        "interpreted_question": "Giá đóng cửa gần nhất của VGI là bao nhiêu?",
        "entities": [{"mention": "VGI", "ticker": "VGI"}], "metrics": ["price_bars.close"],
        "time_scope": {"kind": "latest_available"}, "quote_kind": "daily_close",
    })
    try:
        try:
            result = await service._execute(task, "qa-market-sql-audit", None, None, {}, {}, False)
        except ValueError as exc:
            import traceback
            result = {"status": "failed", "error_type": type(exc).__name__,
                      "error": str(exc), "stack": [
                          {"file": Path(f.filename).name, "line": f.lineno, "function": f.name}
                          for f in traceback.extract_tb(exc.__traceback__)
                      ]}
        output = repo / "artifacts/qa/chat-orchestrator-audit-20261116"
        output.mkdir(parents=True, exist_ok=True)
        path = output / ("market-sql-"+datetime.now(UTC).strftime("%H%M%S")+".json")
        path.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
        trace = result.get("sql_trace", {})
        print(json.dumps({"status": result.get("status"), "error_type": result.get("error_type"),
                          "error": result.get("error") or trace.get("error"), "raw_sql": trace.get("raw_sql")}))
    finally:
        await service.close()
        engine.dispose()


asyncio.run(main())
