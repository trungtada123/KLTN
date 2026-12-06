"""HTTP coverage for two independent News scopes on a saved test corpus."""

from datetime import UTC, datetime, timedelta

import pytest
from app.api.v1 import news_query, query
from app.contexts.news.domain.models import NewsDocument
from app.contexts.news.infrastructure.repository import SqlAlchemyNewsRepository
from app.contexts.query.application.news_routing import split_news_time_scopes
from app.contexts.query.infrastructure import ai_query_runtime as runtime
from app.db.models import InstrumentRecord
from app.db.session import get_db
from test_ai_query_runtime import ask, client, new_conversation  # noqa: F401 - shared HTTP fixture

AS_OF = datetime(2026, 11, 24, 8, tzinfo=UTC)
WEEK_START = datetime(2026, 11, 22, 17, tzinfo=UTC)


def article(key, ticker, text, published_at, **extra):
    available = extra.pop("available_at", published_at)
    return NewsDocument(
        id=key,
        source_id="cafef",
        source_name="CafeF",
        source_type="media",
        canonical_url=f"https://cafef.vn/orchestration-{key}.html",
        title=extra.pop("title", text),
        text=text,
        published_at=published_at,
        first_seen_at=available,
        ingested_at=available,
        available_at=available,
        tickers=[ticker],
        retention="excerpt",
        **extra,
    )


def evidence_documents(section):
    return {
        evidence["source_document_id"]
        for claim in section["claims"]
        for evidence in claim.get("evidence", ())
    }


@pytest.mark.parametrize(
    ("ticker", "recent_first", "old_case"),
    [
        ("FPT", True, "explicit"), ("HPG", False, "linked"), ("FPT", True, "cancelled"),
        ("FPT", True, "unproven"), ("FPT", True, "outage"), ("HPG", False, "hypothetical"),
        ("FPT", True, "post_cutoff_annotation"),
    ],
)
def test_http_dual_news_keeps_separate_windows_and_verified_sections(
    client, monkeypatch, tmp_path, ticker, recent_first, old_case,
):
    browser, market, model_calls = client
    browser.app.state.ai_calendar_clock = lambda: AS_OF
    monkeypatch.setattr(news_query, "get_settings", lambda: query.get_settings().model_copy(update={
        "news_artifact_dir": str(tmp_path), "news_mode": "live", "news_retrieval": "bm25",
        "news_llm_ranking": False,
    }))

    def no_web(*args, **kwargs):
        pytest.fail("The saved News request must stay in the corpus")

    monkeypatch.setattr(news_query, "collector", no_web)
    counterpart = "HPG" if ticker == "FPT" else "FPT"
    recent = f"{ticker} công bố trung tâm nghiên cứu mới trong tuần này."
    start_proof = f"Chương trình {ticker} có hiệu lực từ 01/10/2026 đến 31/12/2026."
    linked_proof = f"Chương trình {ticker} vẫn đang triển khai vào ngày 24/11/2026."
    unrelated_status = f"{counterpart} đã hủy đăng ký giao dịch."
    documents = [
        article("this-week", ticker, recent, WEEK_START + timedelta(hours=2)),
        article(
            "another-issuer", counterpart, f"{counterpart} công bố nhà máy mới.",
            AS_OF - timedelta(minutes=30),
        ),
        article("outside-week", ticker, f"{ticker} công bố dự án cũ.", WEEK_START - timedelta(hours=1)),
        article("future", ticker, f"{ticker} công bố dự án tương lai.", AS_OF + timedelta(days=1)),
        article(
            "roundup", ticker, f"{ticker} khai trương cơ sở mới. {unrelated_status}",
            AS_OF - timedelta(minutes=10), title=f"Điểm tin {ticker}",
            event_id="roundup-other-issuer-event", event_status="cancelled",
            event_status_quote=unrelated_status,
        ),
    ]
    old_options = {}
    if old_case in {"explicit", "cancelled"}:
        old_options = {
            "event_status": "announced", "event_status_quote": start_proof,
            "effective_from": datetime(2026, 9, 30, 17, tzinfo=UTC),
            "effective_to": datetime(2026, 12, 31, 16, 59, tzinfo=UTC),
        }
    documents.append(article(
        "old-program", ticker,
        start_proof if old_options else f"{ticker} công bố định hướng thực hiện chương trình.",
        WEEK_START - timedelta(days=45), event_id="old-program", **old_options,
    ))
    if old_case in {"linked", "hypothetical", "post_cutoff_annotation"}:
        if old_case == "hypothetical":
            linked_proof = f"{ticker} dự kiến sẽ triển khai chương trình nếu được phê duyệt."
        annotation = (
            {"annotation_known_at": AS_OF + timedelta(minutes=5)}
            if old_case == "post_cutoff_annotation" else {}
        )
        documents.append(article(
            "linked-status", ticker, linked_proof, AS_OF - timedelta(hours=1),
            event_id="old-program", event_status="active", event_status_quote=linked_proof, **annotation,
        ))
    if old_case == "cancelled":
        cancellation = f"{ticker} đã hủy chương trình vào ngày 24/11/2026."
        documents.append(article(
            "cancelled", ticker, cancellation, AS_OF - timedelta(hours=1),
            event_id="old-program", event_status="cancelled", event_status_quote=cancellation,
        ))
    sessions = browser.app.dependency_overrides[get_db]()
    try:
        db = next(sessions)
        db.add_all([
            InstrumentRecord(
                id=f"test-{symbol.lower()}", ticker=symbol, exchange="UPCOM", company_name=name,
                currency="VND", sector="General",
            ) for symbol, name in (("TIN", "Tín Việt"), ("DOC", "Vật tư Đồng Nai"))
        ])
        SqlAlchemyNewsRepository(db, artifact_root=tmp_path).save_documents(documents)
        db.commit()
    finally:
        sessions.close()

    actual_news = news_query.answer_news_request
    seen = []

    async def run_news(
        request,
        db,
        user_id,
        *,
        planned_query,
        force_refresh=False,
        ranking_question=None,
    ):
        seen.append(planned_query)
        if old_case == "outage" and planned_query.prior_publication_cutoff is not None:
            return news_query.unavailable(request, "news_storage_unavailable", stage="news_storage")
        return await actual_news(
            request,
            db,
            user_id,
            planned_query=planned_query,
            force_refresh=force_refresh,
            ranking_question=ranking_question,
        )

    monkeypatch.setattr(news_query, "answer_news_request", run_news)
    recent_request = f"Tóm tắt tin tức {ticker} tuần này"
    old_request = f"Sự kiện cũ nào của {ticker} còn ảnh hưởng?"
    question = (
        f"{recent_request} và cho tui biết sự kiện cũ nào còn ảnh hưởng. Chỉ đọc kho tin đã lưu."
        if recent_first else f"{old_request} Đồng thời, {recent_request}. Chỉ đọc kho tin đã lưu."
    )
    response = ask(browser, new_conversation(browser), question, options={"news_mode": "live"})
    assert response.status_code == 200, response.text
    result = response.json()
    assert not model_calls and not market.calls
    assert len(seen) == 2 and all(item.mode == "snapshot" and item.tickers == [ticker] for item in seen)
    publication = next(item for item in seen if item.prior_publication_cutoff is None)
    older = next(item for item in seen if item.prior_publication_cutoff is not None)
    assert (publication.window_start, publication.window_end) == (WEEK_START, AS_OF)
    assert publication.window_basis == "publication" and not publication.include_background
    assert older.prior_publication_cutoff == WEEK_START and older.as_of == AS_OF
    recent_section, old_section = result["sections"]
    assert recent_section["task_id"] == "news_publications"
    assert recent_section["status"] == "complete" and "this-week" in evidence_documents(recent_section)
    assert evidence_documents(recent_section) <= {"this-week", "linked-status", "cancelled", "roundup"}
    roundup_claims = [
        claim for claim in recent_section["claims"]
        if any(item["source_document_id"] == "roundup" for item in claim.get("evidence", ()))
    ]
    assert roundup_claims and all(
        unrelated_status not in claim["statement"] and claim["event_status"] == "unknown"
        for claim in roundup_claims
    )
    assert old_section["task_id"] == "news_prior_effective"
    assert old_section["title"] == "Sự kiện cũ còn ảnh hưởng"
    if old_case in {"explicit", "linked"}:
        assert old_section["status"] == "complete", result
        assert evidence_documents(old_section) == (
            {"old-program", "linked-status"} if old_case == "linked" else {"old-program"}
        )
        assert (linked_proof if old_case == "linked" else start_proof) in old_section["answer"]
    elif old_case == "outage":
        assert result["status"] == "partial" and old_section["status"] == "unavailable"
        assert "news_storage_unavailable" in old_section["warnings"]
    else:
        assert result["status"] == "partial" and old_section["source_status"] == "insufficient"
        assert not evidence_documents(old_section)
        assert "chưa đủ bằng chứng" in old_section["answer"].lower()


@pytest.mark.parametrize("question", [
    "Tin FPT tuần này và sự kiện cũ nào của HPG còn ảnh hưởng? Chỉ đọc kho tin đã lưu.",
    "Tin FPT tuần này là diễn biến tiếp theo của sự kiện cũ nào còn ảnh hưởng?",
    "Tóm tắt tin tức FPT tuần này, sự kiện cũ nào còn ảnh hưởng, và cho giá đóng cửa?",
    "Tóm tắt tin FPT tuần này và tìm trên web xem sự kiện cũ nào còn ảnh hưởng?",
    "Tìm tin FPT tuần này trên web. Sự kiện cũ nào còn ảnh hưởng? Chỉ đọc kho tin đã lưu.",
])
def test_split_reserves_incompatible_requirements_for_the_full_planner(question):
    assert split_news_time_scopes(question, {"entities": []}, as_of=AS_OF, default_mode="live") is None
