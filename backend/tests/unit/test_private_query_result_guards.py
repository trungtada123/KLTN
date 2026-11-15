"""Public trace stores must never contain owner-scoped report envelopes."""

from copy import deepcopy
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from app.contexts.query.application.service import QueryService, is_private_query_result
from app.contexts.query.infrastructure.trace_repository import load_result, persist_result
from app.db.models import (
    Base,
    ClaimEvidenceRecord,
    ClaimRecord,
    EvidenceOccurrenceRecord,
    EvidenceSpanRecord,
    QueryTraceRecord,
    UserRecord,
)
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session


def public_result(trace_id="tr_public", **changes):
    return {
        "trace_id": trace_id,
        "status": "success",
        "answer": "Public Market answer",
        "claims": [{
            "id": "claim-public", "ticker": "AAA", "metric": "close", "value": "10.5",
            "available_at": "2026-01-01T00:00:00Z", "source": "SSI FCData",
        }],
        "warnings": [],
        "dataset_snapshot_id": "ssi-fcdata-live",
        **changes,
    }


PRIVATE_VARIANTS = [
    {"trace_id": "aq_private"},
    {"owner_scoped": True},
    {"owner_scoped": "true"},
    {"financial": {}},
    {"dataset_snapshot_id": "financial_report"},
    {"sections": [{"service": "market"}, {"service": "financial", "answer": "PRIVATE"}]},
    {"query_plan": {"tasks": [{"service": "financial", "question": "PRIVATE"}]}},
    {"claims": [{"claim_type": "financial_fact", "statement": "PRIVATE"}]},
    {"claims": [{"source_type": "financial-report", "evidence": [{"quote": "PRIVATE"}]}]},
    {"warnings": ["provider_label:financial_report"]},
]


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


@pytest.mark.parametrize("changes", PRIVATE_VARIANTS)
def test_registration_skips_private_without_evicting_public_cache(changes):
    service = QueryService()
    public = public_result()
    service.register_result(public)
    private = public_result(**{"trace_id": "tr_private", "question": "PRIVATE_QUESTION", **changes})
    assert is_private_query_result(private)
    assert service.register_result(private) is None
    assert service.trace(str(private["trace_id"])) is None
    assert service.trace("tr_public") == public
    assert "PRIVATE" not in repr(service._traces)


@pytest.mark.parametrize("changes", PRIVATE_VARIANTS)
def test_persistence_skips_before_any_database_operation(changes):
    untouched = Mock(spec=Session)
    private = public_result(**{"trace_id": "tr_private", **changes})
    assert persist_result(
        untouched, result=private, question="PRIVATE_QUESTION", user_id="private-owner", as_of=None
    ) is None
    assert untouched.mock_calls == []


@pytest.mark.parametrize("changes", PRIVATE_VARIANTS)
def test_contaminated_old_cache_is_hidden_and_removed(changes):
    service = QueryService()
    private = public_result(**{"trace_id": "tr_private", **changes})
    trace_id = str(private["trace_id"])
    service._traces[trace_id] = private
    assert service.trace(trace_id) is None
    assert trace_id not in service._traces


def test_registering_private_replacement_purges_existing_same_public_id():
    service = QueryService()
    service.register_result(public_result())
    service.register_result(public_result(owner_scoped=True, answer="PRIVATE"))
    assert service.trace("tr_public") is None


def test_cache_detaches_input_and_output_to_block_mutation_leaks():
    service = QueryService()
    original = public_result()
    expected = deepcopy(original)
    service.register_result(original)
    original["claims"][0]["source"] = "financial_report"
    original["answer"] = "PRIVATE"
    returned = service.trace("tr_public")
    assert returned == expected
    returned["claims"][0]["value"] = "PRIVATE"
    assert service.trace("tr_public") == expected


@pytest.mark.parametrize("changes", [
    {"owner_scoped": False},
    {"owner_scoped": None, "financial": None},
    {"answer": "News discusses financial results", "claims": []},
    {"sections": [{"service": "market"}, {"service": "news"}], "claims": []},
    {"claims": [{"claim_type": "news_fact", "statement": "Public financial news"}]},
])
def test_legacy_market_and_news_envelopes_remain_public(changes):
    service = QueryService()
    public = public_result(**changes)
    assert not is_private_query_result(public)
    service.register_result(public)
    assert service.trace("tr_public") == public


def test_aq_retrieval_is_rejected_without_database_access():
    untouched = Mock(spec=Session)
    assert load_result(untouched, "aq_missing") is None
    assert untouched.mock_calls == []


def test_malformed_private_envelope_is_safely_skipped_even_without_trace_id():
    service = QueryService()
    untouched = Mock(spec=Session)
    private = {"owner_scoped": True, "question": "PRIVATE"}
    assert service.register_result(private) is None
    persist_result(untouched, result=private, question="PRIVATE", user_id=None, as_of=None)
    assert service._traces == {}
    assert untouched.mock_calls == []


def test_private_persistence_leaves_no_question_claim_user_or_evidence_rows(db):
    persist_result(
        db, result=public_result("aq_private", owner_scoped=True),
        question="PRIVATE_QUESTION", user_id="private-user", as_of=None,
    )
    for model in (
        QueryTraceRecord, ClaimRecord, UserRecord, EvidenceSpanRecord,
        EvidenceOccurrenceRecord, ClaimEvidenceRecord,
    ):
        assert db.scalar(select(func.count()).select_from(model)) == 0


def seed_trace(db, *, intent="market", warnings=None, snapshot=None, claim=None):
    db.add(QueryTraceRecord(
        id="tr_contaminated", question="PRIVATE_QUESTION", normalized_query="private_question",
        intent=intent, status="success", answer="PRIVATE_ANSWER", warnings=warnings or [],
        dataset_snapshot_id=snapshot, created_at=datetime.now(UTC),
    ))
    db.flush()
    if claim is not None:
        db.add(ClaimRecord(
            id="private-claim", trace_id="tr_contaminated", ordinal=0,
            statement="PRIVATE_CLAIM", claim_type=claim.get("claim_type", "market_metric"),
            support_status="supported", payload=claim.get("payload", {}),
        ))
    db.commit()


@pytest.mark.parametrize("seed_kwargs", [
    {"intent": "financial"},
    {"warnings": ["provider_label:financial_report"]},
    {"claim": {"claim_type": "financial_fact"}},
    {"claim": {"payload": {"owner_scoped": True}}},
    {"claim": {"payload": {"source": "financial_report"}}},
    {"claim": {"payload": {"nested": {"trace_id": "aq_hidden"}}}},
])
def test_contaminated_database_entries_are_not_publicly_retrievable(db, seed_kwargs):
    seed_trace(db, **seed_kwargs)
    assert load_result(db, "tr_contaminated") is None


def test_public_market_database_roundtrip_retains_claims(db):
    public = public_result(owner_scoped=False, financial=None)
    persist_result(db, result=public, question="Public question", user_id=None, as_of=None)
    loaded = load_result(db, "tr_public")
    assert loaded["answer"] == public["answer"]
    assert loaded["claims"][0]["value"] == "10.5"
    assert loaded["claims"][0]["source"] == "SSI FCData"
    assert db.scalar(select(func.count()).select_from(QueryTraceRecord)) == 1


def test_public_news_database_roundtrip_remains_available(db):
    public = public_result(
        "tr_news", answer="Public news", claims=[], dataset_snapshot_id="news-snapshot"
    )
    persist_result(db, result=public, question="Public news question", user_id=None, as_of=None)
    assert load_result(db, "tr_news")["answer"] == "Public news"
    assert db.get(QueryTraceRecord, "tr_news").intent == "news"


def test_answer_method_uses_same_registration_boundary(monkeypatch):
    service = QueryService()
    private = public_result("aq_private", owner_scoped=True)
    monkeypatch.setattr(service, "_answer", lambda request: private)
    assert service.answer(object()) == private
    assert service._traces == {}
