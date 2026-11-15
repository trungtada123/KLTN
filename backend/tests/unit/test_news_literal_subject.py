"""Regression tests for news queries about a named person without a ticker."""

from datetime import UTC, datetime, timedelta

import pytest
from app.contexts.news.application.planner import query_news_focus
from app.contexts.news.application.search_focus import fold_text
from app.contexts.news.application.service import NewsService
from app.contexts.news.domain.models import NewsDocument, NewsQuery
from app.contexts.news.infrastructure.providers import LiveNewsCollector
from app.contexts.news.infrastructure.retrieval import retrieve_news
from app.contexts.query.application.domain_requests import news_request_from_task
from app.contexts.query.application.query_plan import QueryTask

NOW = datetime(2026, 11, 13, 6, tzinfo=UTC)


def _person_query(mention: str) -> NewsQuery:
    question = f"tin tức mới của {mention}"
    task = QueryTask(
        task_id="person",
        service="news",
        operation="latest",
        interpreted_question=question,
        entities=[{"mention": mention, "provenance": "explicit_user"}],
        constraints={"source_mode": "live"},
    )
    return news_request_from_task(task, as_of=NOW, literal_question=question)


def _article(key: str, title: str, body: str) -> NewsDocument:
    return NewsDocument(
        id=key,
        source_id="cafef",
        source_name="Controlled publisher",
        source_type="media",
        canonical_url=f"https://cafef.vn/{key}-123.chn",
        title=title,
        text=body,
        published_at=NOW - timedelta(days=1),
        first_seen_at=NOW - timedelta(hours=1),
        ingested_at=NOW - timedelta(hours=1),
        available_at=NOW - timedelta(hours=1),
        country="INT",
    )


@pytest.mark.parametrize("mention", ["jesen huang", "Jensen Huang", "JENSEN HUANG"])
def test_known_person_query_uses_canonical_name_in_discovery_retrieval_and_quotes(mention):
    query = _person_query(mention)
    focus = query_news_focus(query)
    assert query.mode == "live"
    assert query.tickers == []
    assert any("jensen huang" in map(fold_text, group) for group in focus.subject_groups)
    assert all("nvidia" not in map(fold_text, group) for group in focus.subject_groups)
    assert any(
        "jensen huang" in fold_text(variant)
        for variant in LiveNewsCollector._search_queries(query, query.question, [])
    )
    correct = "Jensen Huang trình bày kế hoạch mở rộng năng lực tính toán tại một sự kiện."
    documents = [
        _article(
            "correct",
            "Jensen Huang nói về định hướng phát triển hạ tầng",
            correct + " Nvidia cũng công bố một sản phẩm mạng mới trong tuần này.",
        ),
        _article(
            "other-huang",
            "Tin về Ming Huang",
            "Ming Huang được bổ nhiệm làm quản lý tại một công ty công nghệ.",
        ),
        _article(
            "company-only",
            "Nvidia công bố dòng sản phẩm mới",
            "Nvidia giới thiệu một dòng sản phẩm mới dành cho khách hàng doanh nghiệp.",
        ),
        _article(
            "related-card",
            "Một công ty công nghệ giới thiệu sản phẩm mới",
            "Đây là một bài viết về dịch vụ phần mềm. "
            "- 12-11-2026 Jensen Huang trình bày kế hoạch mở rộng năng lực tính toán. "
            "Nội dung chính tiếp tục nói về khách hàng doanh nghiệp.",
        ),
    ]
    assert [doc.id for doc in retrieve_news(query, documents).documents] == ["correct"]
    result = NewsService().answer(query, documents)
    assert [claim["statement"] for claim in result["claims"]] == [correct]
    assert result.get("_news_corrected_subject") == (
        "Jensen Huang" if mention == "jesen huang" else None
    )


def test_unknown_person_remains_literal_even_when_they_share_a_surname():
    query = _person_query("Ming Huang")
    documents = [
        _article(
            "ming", "Tin về Ming Huang",
            "Ming Huang được bổ nhiệm làm quản lý tại một công ty công nghệ.",
        ),
        _article(
            "jensen", "Tin về Jensen Huang",
            "Jensen Huang trình bày kế hoạch mở rộng năng lực tính toán tại một sự kiện.",
        ),
    ]
    assert [doc.id for doc in retrieve_news(query, documents).documents] == ["ming"]
