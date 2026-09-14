"""SQL persistence for query traces without duplicating source evidence."""

from datetime import UTC, datetime
from hashlib import sha256

from app.db.models import (
    ClaimEvidenceRecord,
    ClaimRecord,
    EvidenceOccurrenceRecord,
    EvidenceSpanRecord,
    QueryTraceRecord,
    UserRecord,
)
from sqlalchemy import select
from sqlalchemy.orm import Session


def persist_result(
    db: Session,
    *,
    result: dict[str, object],
    question: str,
    user_id: str | None,
    as_of: datetime | None,
) -> None:
    trace_id = str(result["trace_id"])
    if user_id and db.get(UserRecord, user_id) is None:
        db.add(UserRecord(id=user_id, display_name=user_id, created_at=datetime.now(UTC)))
        db.flush()
    snapshot_id = result.get("dataset_snapshot_id")
    trace = QueryTraceRecord(
        id=trace_id,
        user_id=user_id,
        dataset_snapshot_id=str(snapshot_id) if snapshot_id else None,
        question=question,
        normalized_query=question.lower(),
        intent="market",
        as_of=as_of,
        status=str(result.get("status", "error")),
        answer=str(result.get("answer", "")),
        warnings=[str(item) for item in result.get("warnings", []) if isinstance(item, str)],
        created_at=datetime.now(UTC),
    )
    db.add(trace)
    for ordinal, raw_claim in enumerate(result.get("claims", [])):
        claim = raw_claim if isinstance(raw_claim, dict) else {}
        claim_id = str(claim.get("id", f"cl_{trace_id}_{ordinal}"))
        statement = (
            f"{claim.get('ticker', '')} {claim.get('metric', '')} = {claim.get('value', '')}"
        ).strip()
        db.add(
            ClaimRecord(
                id=claim_id,
                trace_id=trace_id,
                ordinal=ordinal,
                statement=statement,
                claim_type="market_metric",
                support_status="supported",
                confidence=None,
            )
        )
        # Market facts have no PDF source document. Use a deterministic
        # canonical locator so the same fact is reusable across traces.
        locator = (
            f"market|{snapshot_id}|{claim.get('ticker')}|{claim.get('metric')}|"
            f"{claim.get('available_at')}"
        )
        locator_hash = sha256(locator.encode()).hexdigest()
        span_id = f"evs_{locator_hash[:40]}"
        existing = db.get(EvidenceSpanRecord, span_id)
        if existing is None:
            existing = EvidenceSpanRecord(
                id=span_id,
                source_document_id=f"market:{snapshot_id}",
                quote=statement,
                locator_hash=locator_hash,
            )
            db.add(existing)
            db.flush()
        occurrence_id = f"evo_{trace_id}_{ordinal}"
        db.add(
            EvidenceOccurrenceRecord(
                id=occurrence_id,
                trace_id=trace_id,
                evidence_span_id=span_id,
                retrieval_rank=ordinal + 1,
                selected_by="rule_router",
            )
        )
        db.add(
            ClaimEvidenceRecord(
                trace_id=trace_id,
                claim_id=claim_id,
                occurrence_id=occurrence_id,
                relation="supports",
                support_score=None,
            )
        )
    db.commit()


def load_result(db: Session, trace_id: str) -> dict[str, object] | None:
    trace = db.get(QueryTraceRecord, trace_id)
    if trace is None:
        return None
    claims: list[dict[str, object]] = []
    rows = db.scalars(
        select(ClaimRecord).where(ClaimRecord.trace_id == trace_id).order_by(ClaimRecord.ordinal)
    ).all()
    for row in rows:
        links = db.scalars(
            select(ClaimEvidenceRecord).where(
                ClaimEvidenceRecord.trace_id == trace_id, ClaimEvidenceRecord.claim_id == row.id
            )
        ).all()
        evidence_ids = [link.occurrence_id for link in links]
        claims.append(
            {
                "id": row.id,
                "statement": row.statement,
                "support_status": row.support_status,
                "evidence_ids": evidence_ids,
            }
        )
    return {
        "trace_id": trace.id,
        "status": trace.status,
        "answer": trace.answer,
        "claims": claims,
        "warnings": list(trace.warnings or []),
        "dataset_snapshot_id": trace.dataset_snapshot_id or "",
    }
