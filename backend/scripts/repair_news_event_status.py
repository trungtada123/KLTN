"""Append corrected current event annotations without rewriting source/snapshot history."""

import argparse
import json
from datetime import UTC, datetime

from app.contexts.news.infrastructure.artifacts import extract_event_annotations
from app.contexts.news.infrastructure.repository import SqlAlchemyNewsRepository
from app.core.config import get_settings
from sqlalchemy import create_engine
from sqlalchemy.orm import Session


def repair(db: Session, *, known_at: datetime) -> list[dict]:
    repository = SqlAlchemyNewsRepository(db)
    changes = []
    for document in repository.load_documents():
        if document.event_status not in {"cancelled", "retracted"}:
            continue
        annotation = extract_event_annotations(document.text)
        if annotation.status == document.event_status:
            continue
        corrected = document.model_copy(
            update={
                "event_status": annotation.status,
                "event_status_quote": annotation.status_quote,
                "annotation_known_at": known_at,
            }
        )
        # Existing event identity keeps even an unknown correction explicit.
        # Source bytes, hashes, dates and artifact files are never edited here.
        repository.save_documents([corrected])
        current = next(item for item in repository.load_documents() if item.id == document.id)
        if current.event_status != annotation.status or current.annotation_known_at != known_at:
            raise ValueError("correction did not append a new current event version")
        changes.append(
            {
                "document_id": document.id,
                "url": document.canonical_url,
                "previous_status": document.event_status,
                "current_status": annotation.status,
                "known_at": known_at.isoformat(),
            }
        )
    return changes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Commit appended annotation versions")
    args = parser.parse_args()
    engine = create_engine(get_settings().database_url)
    with Session(engine) as db:
        changes = repair(db, known_at=datetime.now(UTC))
        if args.apply:
            db.commit()
        else:
            db.rollback()
        print(json.dumps({"applied": args.apply, "corrections": changes}, ensure_ascii=False))
    engine.dispose()


if __name__ == "__main__":
    main()
