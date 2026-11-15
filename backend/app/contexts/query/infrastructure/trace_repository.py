"""Persist per-claim verification and reusable exact source spans."""

from datetime import UTC, datetime
from hashlib import sha256

from app.contexts.news.infrastructure.models import SourceDocumentRecord
from app.contexts.query.application.service import is_private_query_result
from app.db.models import (
    ClaimEvidenceRecord,
    ClaimRecord,
    DatasetSnapshotRecord,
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
    # This repository is the public Market/News store. A supplied user_id does
    # not turn it into an owner-authorized report store. Skip before touching
    # users, questions, claims, source spans or any other public table.
    if is_private_query_result(result):
        return
    trace_id = str(result["trace_id"])
    if db.get(QueryTraceRecord, trace_id) is not None:
        return
    if user_id and db.get(UserRecord, user_id) is None:
        db.add(UserRecord(id=user_id, display_name=user_id, created_at=datetime.now(UTC)))
        db.flush()
    snapshot_id = str(result.get("dataset_snapshot_id") or "")
    # A live provider label is not an immutable database snapshot.
    snapshot = snapshot_id if db.get(DatasetSnapshotRecord, snapshot_id) else None
    claims = [c for c in result.get("claims", []) if isinstance(c, dict)]
    kinds = {str(c.get("claim_type", "market_metric")) for c in claims}
    news = bool(
        kinds & {"news_fact", "impact_hypothesis", "fact", "hypothesis"}
    ) or snapshot_id.startswith("news-")
    intent = "multi_source" if news and "market_metric" in kinds else "news" if news else "market"
    trace_warnings = [str(w) for w in result.get("warnings", [])]
    if snapshot is None and snapshot_id:
        trace_warnings = list(dict.fromkeys([*trace_warnings, f"provider_label:{snapshot_id}"]))
    db.add(
        QueryTraceRecord(
            id=trace_id,
            user_id=user_id,
            dataset_snapshot_id=snapshot,
            question=question,
            normalized_query=question.casefold(),
            intent=intent,
            as_of=as_of or (db.get(DatasetSnapshotRecord, snapshot).as_of if snapshot else None),
            status=str(result.get("status", "error")),
            answer=str(result.get("answer", "")),
            warnings=trace_warnings,
            created_at=datetime.now(UTC),
        )
    )
    db.flush()
    for ordinal, claim in enumerate(claims):
        claim_id = str(claim.get("id") or f"cl_{trace_id}_{ordinal}")
        kind = str(claim.get("claim_type", "market_metric"))
        statement = str(
            claim.get("statement")
            or f"{claim.get('ticker', '')} {claim.get('metric', '')} = {claim.get('value', '')}"
        ).strip()
        payload = {
            k: v
            for k, v in claim.items()
            if k not in {"statement", "support_status", "claim_type", "evidence", "evidence_ids"}
        }
        db.add(
            ClaimRecord(
                id=claim_id,
                trace_id=trace_id,
                ordinal=ordinal,
                statement=statement,
                claim_type=kind,
                support_status=str(
                    claim.get(
                        "support_status", "supported" if kind == "market_metric" else "reported"
                    )
                ),
                confidence=None,
                payload=payload,
            )
        )
        db.flush()
        spans = [e for e in claim.get("evidence", []) if isinstance(e, dict)]
        if not spans and kind == "market_metric":
            locator = (
                f"market|{snapshot_id}|{claim.get('ticker')}|"
                f"{claim.get('metric')}|{claim.get('available_at')}"
            )
            spans = [
                {
                    "source_document_id": f"market:{snapshot_id}",
                    "quote": statement,
                    "locator_hash": sha256(locator.encode()).hexdigest(),
                    "source": claim.get("source"),
                    "available_at": claim.get("available_at"),
                }
            ]
        for rank, evidence in enumerate(spans):
            document_id = str(evidence.get("source_document_id", ""))
            quote = str(evidence.get("quote", ""))
            if not document_id or not quote:
                continue
            start, end = evidence.get("char_start"), evidence.get("char_end")
            if kind != "market_metric" and (
                not isinstance(start, int) or not isinstance(end, int) or end - start != len(quote)
            ):
                raise ValueError("News evidence must have exact source offsets")
            if kind != "market_metric":
                document = db.get(SourceDocumentRecord, document_id)
                if (
                    document is None
                    or document.text[start:end] != quote
                    or document.content_hash != evidence.get("source_hash")
                ):
                    raise ValueError(
                        "News citation must resolve to exact persisted source text and hash"
                    )
                source_url = evidence.get("source_url") or evidence.get("url")
                if source_url != document.canonical_url:
                    raise ValueError("News citation URL does not match its source document")
            locator = f"{document_id}|{evidence.get('source_hash')}|{start}|{end}|{quote}"
            digest = str(evidence.get("locator_hash") or sha256(locator.encode()).hexdigest())
            span_id = f"evs_{digest[:40]}"
            metadata = {
                k: v
                for k, v in evidence.items()
                if k
                not in {"quote", "char_start", "char_end", "evidence_ids", "source_document_id"}
            }
            if db.get(EvidenceSpanRecord, span_id) is None:
                db.add(
                    EvidenceSpanRecord(
                        id=span_id,
                        source_document_id=document_id,
                        quote=quote,
                        char_start=start,
                        char_end=end,
                        locator_hash=digest,
                        source_metadata=metadata,
                    )
                )
                db.flush()
            occurrence_id = f"evo_{trace_id}_{ordinal}_{rank}"
            db.add(
                EvidenceOccurrenceRecord(
                    id=occurrence_id,
                    trace_id=trace_id,
                    evidence_span_id=span_id,
                    retrieval_rank=ordinal * 100 + rank + 1,
                    selected_by="news_pipeline" if kind != "market_metric" else "rule_router",
                    verification_metadata=metadata,
                )
            )
            db.flush()
            relation = str(
                evidence.get("relation")
                or (
                    "context"
                    if kind in {"hypothesis", "impact_hypothesis"}
                    else "reports"
                    if kind != "market_metric"
                    else "supports"
                )
            )
            db.add(
                ClaimEvidenceRecord(
                    trace_id=trace_id,
                    claim_id=claim_id,
                    occurrence_id=occurrence_id,
                    relation=relation,
                    support_score=None,
                )
            )
    db.commit()


def load_result(db: Session, trace_id: str) -> dict[str, object] | None:
    if trace_id.startswith("aq_"):
        return None
    trace = db.get(QueryTraceRecord, trace_id)
    if trace is None:
        return None
    if is_private_query_result({
        "trace_id": trace.id,
        "intent": trace.intent,
        "dataset_snapshot_id": trace.dataset_snapshot_id,
        "warnings": trace.warnings,
    }):
        return None
    claims = []
    rows = db.scalars(
        select(ClaimRecord).where(ClaimRecord.trace_id == trace_id).order_by(ClaimRecord.ordinal)
    ).all()
    # Legacy/contaminated rows can predate the persistence guard. Check all
    # claim payloads before loading their evidence or returning any answer.
    if any(is_private_query_result({
        "claim_type": row.claim_type, "payload": row.payload or {},
    }) for row in rows):
        return None
    for row in rows:
        claim = dict(row.payload or {})
        claim.update(
            id=row.id,
            statement=row.statement,
            claim_type=row.claim_type,
            support_status=row.support_status,
            evidence=[],
            evidence_ids=[],
        )
        links = db.scalars(
            select(ClaimEvidenceRecord).where(
                ClaimEvidenceRecord.trace_id == trace_id, ClaimEvidenceRecord.claim_id == row.id
            )
        ).all()
        for link in links:
            occurrence = db.get(EvidenceOccurrenceRecord, link.occurrence_id)
            span = db.get(EvidenceSpanRecord, occurrence.evidence_span_id) if occurrence else None
            if span is None:
                continue
            evidence = dict(span.source_metadata or {})
            evidence.update(occurrence.verification_metadata or {})
            evidence.update(
                source_document_id=span.source_document_id,
                quote=span.quote,
                char_start=span.char_start,
                char_end=span.char_end,
                relation=link.relation,
                evidence_ids=[link.occurrence_id],
            )
            claim["evidence"].append(evidence)
            claim["evidence_ids"].append(link.occurrence_id)
        claims.append(claim)
    provider = next(
        (
            w.removeprefix("provider_label:")
            for w in trace.warnings
            if w.startswith("provider_label:")
        ),
        "",
    )
    result: dict[str, object] = {
        "trace_id": trace.id,
        "status": trace.status,
        "answer": trace.answer,
        "claims": claims,
        "warnings": [w for w in trace.warnings if not w.startswith("provider_label:")],
        "dataset_snapshot_id": trace.dataset_snapshot_id or provider,
    }
    if trace.conversation_id is not None:
        result["conversation_id"] = trace.conversation_id
    if trace.conversation_turn_id is not None:
        result["turn_id"] = trace.conversation_turn_id
    if is_private_query_result(result):
        return None
    return result


def associate_conversation(
    db: Session, *, trace_id: str, conversation_id: str, turn_id: str
) -> None:
    """Attach a completed history turn to its audit trace without copying evidence."""
    trace = db.get(QueryTraceRecord, trace_id)
    if trace is None:
        return
    trace.conversation_id = conversation_id
    trace.conversation_turn_id = turn_id
    db.commit()
