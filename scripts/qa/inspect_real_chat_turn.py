"""Real HTTP/DB/model diagnostic in process; record no keys or raw prompts."""
import argparse
import asyncio
import json
import secrets
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx

repo = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(repo / "scripts/financial-r2"))
from launch import configure

configure(repo, repo / "scripts/financial-r2", True)
from app.core.config import get_settings

get_settings.cache_clear()
from app.workers import market_supervisor


async def external_collector():
    await asyncio.Event().wait()


market_supervisor.supervise_market = external_collector
from app.api.v1 import query
from app.main import app
from fastapi.testclient import TestClient

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--question", required=True)
args = parser.parse_args()
observed = []
client_class = httpx.AsyncClient


async def response_hook(response):
    observed.append({"http_status": response.status_code,
                     "retry_after": response.headers.get("retry-after")})


def client_factory(*a, **kwargs):
    hooks = kwargs.pop("event_hooks", {})
    hooks["response"] = [*hooks.get("response", []), response_hook]
    return client_class(*a, event_hooks=hooks, **kwargs)


httpx.AsyncClient = client_factory
original = query.gemini_text_to_sql._generate


async def generate(prompt, **kwargs):
    item = {"prompt_chars": len(prompt), "output_tokens": kwargs.get("max_output_tokens"),
            "response_fields": sorted(kwargs.get("response_schema", {}).get("properties", {}))}
    observed.append(item)
    try:
        return await original(prompt, **kwargs)
    except Exception as exc:
        item["error_type"] = type(exc).__name__
        if type(exc).__name__ == "GeminiUnavailable":
            item["reason"] = str(exc)
        raise


query.gemini_text_to_sql._generate = generate
with TestClient(app, base_url="http://127.0.0.1") as client:
    headers = {"X-Conversation-Key": secrets.token_urlsafe(32)}
    created = client.post("/api/v1/conversations", headers=headers, json={"title": "QA real flow"})
    created.raise_for_status()
    cid = created.json()["id"]
    try:
        response = client.post("/api/v1/query", headers=headers,
                               json={"conversation_id": cid, "question": args.question})
        body = response.json()
        output = repo / "artifacts/qa/chat-orchestrator-audit-20261116"
        path = output / ("real-http-diagnostic-"+datetime.now(UTC).strftime("%H%M%S")+".json")
        path.write_text(json.dumps({"response": body, "transport": observed}, ensure_ascii=False,
                                    indent=2, default=str), encoding="utf-8")
        print(json.dumps({"status": body.get("status"), "warnings": body.get("warnings"),
                          "transport": observed}))
    finally:
        client.delete("/api/v1/conversations/"+cid, headers=headers).raise_for_status()
