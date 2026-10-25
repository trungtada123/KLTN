"""Export an immutable retained corpus; this command never calls the web."""

import argparse
import hashlib
import json
import sys
from datetime import UTC
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.contexts.news.infrastructure.repository import SqlAlchemyNewsRepository
from app.core.config import get_settings
from app.db.models import DatasetSnapshotRecord
from app.db.session import _session_factory

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

parser = argparse.ArgumentParser()
parser.add_argument("--snapshot", required=True)
parser.add_argument("--out", type=Path, required=True)
args = parser.parse_args()
with _session_factory(get_settings().database_url)() as db:
    docs = SqlAlchemyNewsRepository(db).load_documents(args.snapshot)
    snapshot = db.get(DatasetSnapshotRecord, args.snapshot)
    data = {
        "snapshot_id": args.snapshot,
        "as_of": (
            snapshot.as_of.replace(tzinfo=UTC)
            if snapshot.as_of.utcoffset() is None
            else snapshot.as_of
        ).isoformat(),
        "manifest_hash": snapshot.content_hash,
        "documents": [doc.model_dump(mode="json") for doc in docs],
    }
    canonical = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    data["corpus_hash"] = hashlib.sha256(canonical.encode()).hexdigest()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Exported {len(docs)} retained documents; corpus SHA-256 {data['corpus_hash']}")
