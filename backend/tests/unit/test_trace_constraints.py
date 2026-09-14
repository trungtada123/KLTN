from datetime import UTC, datetime

import pytest
from app.db.models import (
    Base,
    ClaimEvidenceRecord,
    ClaimRecord,
    EvidenceOccurrenceRecord,
    EvidenceSpanRecord,
    QueryTraceRecord,
)
from sqlalchemy import create_engine, event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker


def _sqlite_factory():
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def _enable_foreign_keys(dbapi_connection, _connection_record) -> None:
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def _trace(trace_id: str) -> QueryTraceRecord:
    return QueryTraceRecord(
        id=trace_id,
        question="Giá FPT?",
        status="success",
        answer="100",
        created_at=datetime(2026, 9, 12, tzinfo=UTC),
    )


def test_claim_evidence_cannot_cross_trace() -> None:
    factory = _sqlite_factory()
    with factory() as db:
        db.add_all([_trace("trace-1"), _trace("trace-2")])
        db.commit()
        db.add_all(
            [
                ClaimRecord(
                    id="claim-1",
                    trace_id="trace-1",
                    ordinal=0,
                    statement="FPT = 100",
                    claim_type="market",
                    support_status="supported",
                ),
                EvidenceSpanRecord(
                    id="span-1",
                    source_document_id="market-snapshot",
                    locator_hash="a" * 64,
                    quote="FPT = 100",
                ),
            ]
        )
        db.commit()
        db.add(
            EvidenceOccurrenceRecord(
                id="occ-2",
                trace_id="trace-2",
                evidence_span_id="span-1",
                retrieval_rank=0,
            )
        )
        db.commit()

        db.add(
            ClaimEvidenceRecord(
                trace_id="trace-1",
                claim_id="claim-1",
                occurrence_id="occ-2",
                relation="supports",
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()


def test_canonical_evidence_span_is_not_duplicated() -> None:
    factory = _sqlite_factory()
    with factory() as db:
        db.add(
            EvidenceSpanRecord(
                id="span-1",
                source_document_id="market-snapshot",
                locator_hash="b" * 64,
                quote="FPT = 100",
            )
        )
        db.commit()
        db.add(
            EvidenceSpanRecord(
                id="span-2",
                source_document_id="market-snapshot",
                locator_hash="b" * 64,
                quote="FPT = 100",
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
