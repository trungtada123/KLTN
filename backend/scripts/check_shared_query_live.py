"""Bounded API smoke: public evidence, contextual follow-up, replay and isolation.

Uses its own temporary conversation; never reads another user's history or sends
Telegram messages. Bot delivery must be checked separately by its human user.
"""

from __future__ import annotations

import argparse
import json
import secrets
import time
from pathlib import Path
from uuid import uuid4

import httpx


def stream_query(client, payload, headers):
    events = []
    result = None
    started = time.perf_counter()
    with client.stream("POST", "/api/v1/query/stream", json=payload, headers=headers) as response:
        response.raise_for_status()
        kind = None
        for line in response.iter_lines():
            if line.startswith("event: "):
                kind = line[7:]
            elif line.startswith("data: "):
                value = json.loads(line[6:])
                if kind == "progress":
                    events.append(value)
                elif kind == "result":
                    result = value
                elif kind == "error":
                    raise RuntimeError("API returned a structured query error")
    if result is None:
        raise RuntimeError("Stream ended without a final result")
    return {
        "result": result,
        "events": events,
        "elapsed_seconds": round(time.perf_counter() - started, 3),
    }


def run(base_url):
    headers = {"X-Conversation-Key": secrets.token_urlsafe(32)}
    report = {"purpose": "Shared API smoke; does not prove Telegram delivery", "cases": []}
    with httpx.Client(base_url=base_url, timeout=90) as client:
        created = client.post("/api/v1/conversations", json={}, headers=headers)
        created.raise_for_status()
        conversation_id = created.json()["id"]
        try:
            for question in (
                "Tin tức FPT gần đây và giá đóng cửa mới nhất từ SSI, "
                "phân tích ảnh hưởng cần theo dõi?",
                "Còn VCB thì sao?",
            ):
                payload = {"question": question, "conversation_id": conversation_id,
                           "client_turn_id": str(uuid4()), "channel": "telegram"}
                row = stream_query(client, payload, headers)
                row["question"] = question
                result = row["result"]
                trace = client.get(f"/api/v1/query/traces/{result['trace_id']}")
                trace.raise_for_status()
                row["trace_answer_matches"] = trace.json()["answer"] == result["answer"]
                replay = stream_query(client, payload, headers)
                row["idempotent_result"] = replay["result"] == result
                report["cases"].append(row)
            history = client.get(f"/api/v1/conversations/{conversation_id}", headers=headers)
            history.raise_for_status()
            turns = history.json()["turns"]
            report["durable_turn_count"] = len(turns)
            report["stored_answers_match"] = [t["response"]["answer"] for t in turns] == [
                r["result"]["answer"] for r in report["cases"]]
            report["followup_context"] = {
                "inherited": bool(turns[-1]["request_context"].get("context_source_turn_id")),
                "resolved_question": turns[-1]["resolved_question"],
                "impact_retained": turns[-1]["request_context"].get("followup", {}).get(
                    "impact_requested") is True,
            }
            other = {"X-Conversation-Key": secrets.token_urlsafe(32)}
            report["isolation_status"] = client.get(
                f"/api/v1/conversations/{conversation_id}", headers=other).status_code
        finally:
            deleted = client.delete(f"/api/v1/conversations/{conversation_id}", headers=headers)
            report["temporary_history_deleted"] = deleted.status_code == 200
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        report = run(args.base_url)
    except Exception as exc:
        # Never print transport errors with request headers or private capabilities.
        print(json.dumps({"error_type": type(exc).__name__}))
        raise SystemExit(1) from None
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key:value for key,value in report.items() if key != "cases"}))
