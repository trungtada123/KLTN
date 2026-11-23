"""Inspect only public QA Market rows when the final synthesis rejects its draft."""
import asyncio
import json
import sys
from pathlib import Path

repo = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(repo / "backend"))
from app.contexts.query.application.answer_synthesis import _PROMPT, _SCHEMA, _render_draft
from app.contexts.query.application.answer_synthesis_evidence import synthesis_evidence
from app.contexts.query.infrastructure.gemini_text_to_sql import GeminiTextToSql


async def main():
    path = max((repo / "artifacts/qa/question-led-market").glob("chat-*.json"), key=lambda p: p.stat().st_mtime)
    source = json.loads(path.read_text(encoding="utf-8"))
    facts = synthesis_evidence(source["response"]["sections"])
    gateway = GeminiTextToSql()
    gateway._allow("qa-question-led-synthesis", calls=1)
    raw = await gateway._generate(_PROMPT + "\n" + json.dumps({"question": source["question"], "evidence": facts}, ensure_ascii=False),
                                  response_schema=_SCHEMA, max_output_tokens=1200)
    try:
        result = _render_draft(raw, facts)
        print(json.dumps({"status": "accepted", "result": result}, ensure_ascii=False))
    except ValueError as exc:
        print(json.dumps({"status": "rejected", "reason": str(exc), "draft": json.loads(raw)}, ensure_ascii=False))


asyncio.run(main())
