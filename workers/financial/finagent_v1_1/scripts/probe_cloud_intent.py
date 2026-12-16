"""One opt-in synthetic compatibility request, never reads documents or Gold."""
from pathlib import Path
import json
import os
import sys
from datetime import datetime, timezone

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from finagent_v11.cloud_intent import GeminiIntentTransport
from finagent_v11.intent_provider import StructuredIntentProvider

secret = os.environ.get("GEMINI_API_KEY") or dotenv_values(ROOT.parent / "finagent_final/.env").get("GEMINI_API_KEY")
attempt = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
transport = GeminiIntentTransport(secret, model="gemini-3.5-flash-lite",
                                 receipt_directory=ROOT / f"runs/cloud_probe/{attempt}", max_calls=1)
provider = StructuredIntentProvider(transport, enabled=True, model="gemini-3.5-flash-lite", max_attempts=1, timeout_seconds=30)
question = "Tong tai san rieng tai 30/6/2025 la bao nhieu Trieu VND?"
try:
    spec = provider.propose(question)
    print(json.dumps({"cloud_calls": transport.calls, "schema_validated": True,
                      "task": spec.task, "clarification_reasons": spec.clarification_reasons,
                      "model": transport.model, "gold_reads": 0}, ensure_ascii=False))
except Exception as exc:
    print(json.dumps({"cloud_calls": transport.calls, "schema_validated": False,
                      "error_type": type(exc).__name__, "gold_reads": 0}))
    raise SystemExit(1)
