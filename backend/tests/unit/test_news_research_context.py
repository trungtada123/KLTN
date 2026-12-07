"""Research intent and comparison time derive from owned source history."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from app.api.v1.query import QueryRequest, _owned_news_comparison_baseline
from app.contexts.news.application.research_intent import news_research_intent
from app.contexts.news.application.service import _claim_type
from app.contexts.query.application.conversation_history import (
    ConversationNotFound,
    ConversationOwner,
    owner_hash,
    resolve_followup,
)
from app.db.models import ConversationRecord, ConversationTurnRecord, DatasetSnapshotRecord
from sqlalchemy.orm import Session
from test_conversation_history import history_client as history_client


def prior_news(db, key, *, ticker="FPT", known=None):
    known = known or datetime(2026, 11, 7, 12, tzinfo=UTC)
    cid = str(uuid4())
    snapshot = "news-" + str(uuid4())
    turn_id = str(uuid4())
    db.add(
        DatasetSnapshotRecord(
            id=snapshot,
            slug="news",
            status="published",
            as_of=known,
            created_at=known,
            content_hash="a" * 64,
            version=1,
        )
    )
    db.add(
        ConversationRecord(
            id=cid,
            owner_hash=owner_hash(key),
            title="Controlled",
            created_at=known,
            updated_at=known,
        )
    )
    db.flush()
    db.add(
        ConversationTurnRecord(
            id=turn_id,
            client_turn_id=turn_id,
            conversation_id=cid,
            question=f"Tin {ticker}",
            resolved_question=f"Tin {ticker}",
            status="success",
            started_at=known,
            finished_at=known + timedelta(seconds=1),
            response={
                "status": "success",
                "dataset_snapshot_id": snapshot,
                "claims": [{"ticker": ticker, "evidence": [{"source_document_id": "known-doc"}]}],
            },
            request_context={
                "followup": {"task": "news", "tickers": [ticker]},
                "effective_dataset_snapshot_id": snapshot,
            },
            request_options={},
        )
    )
    db.commit()
    return cid, snapshot


def test_previous_read_uses_owned_snapshot_time_and_not_another_issuer(history_client):
    _, engine = history_client
    with Session(engine) as db:
        cid, snapshot = prior_news(db, "a" * 64)
        request = QueryRequest(question="So với lần xem trước, FPT có gì mới?")
        baseline = _owned_news_comparison_baseline(
            db, request, cid, ConversationOwner(owner_hash("a" * 64))
        )
        assert baseline["snapshot_id"] == snapshot
        assert baseline["as_of"] == "2026-11-07T12:00:00+00:00"
        assert baseline["document_ids"] == ["known-doc"]
        assert (
            _owned_news_comparison_baseline(
                db,
                QueryRequest(question="So với lần xem trước, HPG có gì mới?"),
                cid,
                ConversationOwner(owner_hash("a" * 64)),
            )
            is None
        )
        with pytest.raises(ConversationNotFound):
            _owned_news_comparison_baseline(
                db, request, cid, ConversationOwner(owner_hash("b" * 64))
            )


def test_previous_read_does_not_cross_historical_cutoff(history_client):
    _, engine = history_client
    with Session(engine) as db:
        cid, _ = prior_news(db, "c" * 64)
        request = QueryRequest(
            question="So với lần xem trước, FPT có gì mới?",
            context={"as_of": "2026-11-01T00:00:00Z"},
        )
        assert (
            _owned_news_comparison_baseline(
                db, request, cid, ConversationOwner(owner_hash("c" * 64))
            )
            is None
        )


def test_previous_read_followup_retains_task_and_entity_without_pinning_old_snapshot(
    history_client,
):
    _, engine = history_client
    with Session(engine) as db:
        cid, snapshot = prior_news(db, "d" * 64)
        question = "So với lần xem trước có gì mới?"
        resolution = resolve_followup(db, cid, question, {}, snapshot, {})
        assert resolution.resolved_question == question
        assert resolution.context["context"]["ticker"] == "FPT"
        assert resolution.dataset_snapshot_id is None


def test_modal_detection_does_not_treat_vietnamese_cloud_as_english_may():
    assert _claim_type("FPT cung cấp điện toán đám mây cho doanh nghiệp.") == "fact"
    assert _claim_type("FPT may expand its operations.") == "hypothesis"
    assert _claim_type("FPT dự kiến mở rộng hoạt động.") == "hypothesis"


@pytest.mark.parametrize(
    ("quote", "kind"),
    [
        ("Ông chia sẻ rằng không phải cứ mở cửa hàng là có thể gọi đó là khởi nghiệp.", "fact"),
        ("Chuyên gia cho rằng khoản này có thể được xem là chi phí vận hành.", "fact"),
        ("Không phải cứ đầu tư thêm thì có thể thành công.", "fact"),
        ("Doanh nghiệp có thể gọi vốn trong quý tới.", "hypothesis"),
        ("Chuyên gia nhận định giá có khả năng tăng.", "hypothesis"),
        ("Quy định này có thể hiểu là một ngoại lệ, nhưng giá có thể tăng.", "hypothesis"),
    ],
)
def test_vietnamese_modal_distinguishes_description_from_prediction(quote, kind):
    assert _claim_type(quote) == kind


@pytest.mark.parametrize("question", ["Lịch sử giá HPG", "Diễn biến giá FPT"])
def test_price_history_keeps_market_intent(question):
    assert news_research_intent(question).mode == "latest"
