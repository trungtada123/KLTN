"""Inspect a real planner failure using only public context and sanitized diagnostics."""
import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

repo = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(repo / "backend"))
from app.contexts.query.infrastructure.gemini_text_to_sql import (
    GeminiTextToSql,
    GeminiUnavailable,
)
from app.contexts.query.infrastructure.public_query_context import (
    build_public_query_context,
)
from app.contexts.query.infrastructure.query_interpreter import interpret_question
from app.core.config import Settings


class Gateway(GeminiTextToSql):
    async def _generate(self, prompt, **kwargs):
        self.diagnostic = {"prompt_chars": len(prompt), "output_budget": kwargs.get("max_output_tokens")}
        try:
            return await super()._generate(prompt, **kwargs)
        except GeminiUnavailable as exc:
            # This exception contains fixed transport messages, never provider bodies.
            self.diagnostic["provider_failure"] = str(exc)
            raise


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--question", default="Tính SMA 10 phiên gần nhất của HPG.")
    parser.add_argument("--financial", action="store_true")
    args = parser.parse_args()
    reports = None
    if args.financial:
        runtime = repo / "scripts/financial-r2"
        sys.path.insert(0, str(runtime))
        from launch import configure
        configure(repo, runtime, True)
        from app.core.config import get_settings
        get_settings.cache_clear()
        from app.integrations.financial_reports import FinancialReports
        reports = FinancialReports(Settings())
    observed_http_statuses = []
    client_class = httpx.AsyncClient

    async def response_hook(response):
        observed_http_statuses.append(response.status_code)

    def client_factory(*args, **kwargs):
        hooks = kwargs.pop("event_hooks", {})
        hooks["response"] = [*hooks.get("response", []), response_hook]
        return client_class(*args, event_hooks=hooks, **kwargs)

    httpx.AsyncClient = client_factory
    engine = create_engine(Settings().database_url)
    gateway = Gateway()
    with Session(engine) as db:
        context = build_public_query_context(db, now=datetime.now(UTC), reports=reports)
    result = {}
    try:
        plan = await asyncio.wait_for(interpret_question(
            args.question, context, "qa-planner-diagnostic", gateway), 30)
        result["plan"] = plan.model_dump(mode="json")
    except (TimeoutError, ValueError, GeminiUnavailable) as exc:
        result["error_type"] = type(exc).__name__
    finally:
        engine.dispose()
        if reports is not None:
            reports.close()
    result["transport"] = getattr(gateway, "diagnostic", {})
    result["transport"]["http_statuses"] = observed_http_statuses
    output = repo / "artifacts/qa/chat-orchestrator-audit-20261116/planner-diagnostic.json"
    output.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"error_type": result.get("error_type"), "transport": result["transport"]}))


asyncio.run(main())
