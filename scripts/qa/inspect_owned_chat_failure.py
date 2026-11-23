"""Inspect only a user-specified trace locally, without identity or credentials."""
import argparse
import json
import re
import sys
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

repo = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(repo / "backend"))
from app.core.config import Settings
from app.db.models import ConversationTurnRecord

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("trace_id")
args = parser.parse_args()
if not re.fullmatch(r"aq_[0-9a-f]{32}", args.trace_id):
    parser.error("Expected an aq_ trace identifier")
engine = create_engine(Settings().database_url)
with Session(engine) as db:
    row = db.scalar(select(ConversationTurnRecord).where(
        ConversationTurnRecord.response["trace_id"].as_string() == args.trace_id))
    if row is None:
        raise SystemExit("Trace not found")
    body = row.response
    safe = {key: body.get(key) for key in (
        "trace_id", "status", "warnings", "query_plan", "sections", "synthesis")}
    target = repo / "artifacts/qa/chat-orchestrator-audit-20261116" / (args.trace_id + ".json")
    target.write_text(json.dumps(safe, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps({"trace_id": args.trace_id, "plan": body.get("query_plan"),
        "sections": [{"status": s.get("status"), "reason": s.get("reason"),
                      "error": s.get("sql_trace", {}).get("error"),
                      "raw_sql": s.get("sql_trace", {}).get("raw_sql")}
                     for s in body.get("sections", [])]}, ensure_ascii=False, default=str))
engine.dispose()
