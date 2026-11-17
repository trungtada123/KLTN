from datetime import UTC, datetime, timedelta

import pytest

from app.contexts.news.application.planner import plan_news_query
from app.contexts.news.domain.models import NewsDocument
from app.contexts.news.infrastructure.retrieval import retrieve_news
from app.contexts.query.application.domain_requests import news_request_from_task
from app.contexts.query.application.query_plan import QueryTask


AS_OF = datetime.fromisoformat("2026-11-16T20:00:00+07:00")
TARGET = datetime.fromisoformat("2026-11-15T08:00:00+07:00")
TEXT = "FPT đã công bố kết quả kinh doanh với doanh thu 250 tỷ đồng."


def article(key, published, *, updated=None, seen=None, event_id=None, linked=()):
    known = seen or updated or published or TARGET
    return NewsDocument(
        id=key, source_id="test", source_name="Fixture", source_type="media",
        canonical_url=f"https://example.invalid/fixture/{key}",
        title="FPT công bố kết quả kinh doanh", text=TEXT,
        published_at=published, updated_at=updated, first_seen_at=known,
        ingested_at=known, available_at=known, tickers=["FPT"],
        event_id=event_id, related_document_ids=list(linked),
        event_status="completed", event_status_quote=TEXT,
    )


@pytest.mark.parametrize("hours", [12, 48])
def test_rolling_hours_are_a_publication_filter_in_both_planners(hours):
    question = f"Tin FPT trong {hours} giờ qua có gì?"
    rule_query = plan_news_query(question, context_as_of=AS_OF)
    task = QueryTask.model_validate({
        "task_id": "news", "service": "news", "operation": "latest",
        "interpreted_question": question, "constraints": {"source_mode": "live"},
        "entities": [{"mention": "FPT", "ticker": "FPT", "provenance": "explicit_user"}],
        # Reproduce the model's former plan with the right number and wrong unit.
        "time_scope": {"kind": "rolling", "count": hours, "unit": "calendar_days"},
    })
    typed_query = news_request_from_task(task, as_of=AS_OF, literal_question=question)
    boundary = AS_OF - timedelta(hours=hours)
    documents = [
        article("fresh", boundary + timedelta(minutes=1)),
        article("old", boundary - timedelta(minutes=1), updated=boundary + timedelta(minutes=1)),
    ]
    for query in (rule_query, typed_query):
        assert query.window_start == boundary
        assert query.window_basis == "publication"
        assert [source.id for source in retrieve_news(query, documents).documents] == ["fresh"]


def test_publication_and_revision_are_distinct_across_local_midnight():
    midnight = TARGET.replace(hour=0)
    documents = [
        article("old-with-new-edit", midnight - timedelta(seconds=1), updated=TARGET, event_id="linked"),
        article("same-day-edited-later", midnight, updated=TARGET + timedelta(days=1),
                event_id="linked", linked=("old-with-new-edit",)),
        article("newly-ingested-old", midnight - timedelta(hours=1), seen=TARGET),
        article("unknown-publication", None, updated=TARGET),
        article("next-midnight", midnight + timedelta(days=1)),
    ]
    published = plan_news_query(
        "FPT có tin về kết quả kinh doanh đăng đúng ngày 15/11/2026 không?",
        context_as_of=AS_OF,
    )
    revised = plan_news_query(
        "FPT có tin về kết quả kinh doanh được cập nhật ngày 15/11/2026 không?",
        context_as_of=AS_OF,
    )
    assert published.window_start == datetime(2026, 11, 14, 17, tzinfo=UTC)
    assert revised.window_basis == "update"
    assert [result.id for result in retrieve_news(published, documents).documents] == ["same-day-edited-later"]
    assert [result.id for result in retrieve_news(revised, documents).documents] == ["old-with-new-edit"]


def test_date_after_pinned_cutoff_does_not_expand_to_recent_news():
    query = plan_news_query(
        "FPT có tin kết quả kinh doanh đăng đúng ngày 15/11/2026 không?",
        context_as_of=TARGET - timedelta(days=1),
    )
    assert query.window_start == query.window_end == query.as_of
    assert query.requested_day == TARGET.date()
    assert retrieve_news(query, [article("old", query.as_of)]).documents == []


def test_publication_month_does_not_become_an_event_schedule_filter():
    source = plan_news_query("Theo tin ORS trong kho tháng 11/2026, ai làm quyền tổng giám đốc?",
                             context_as_of=AS_OF)
    schedule = plan_news_query("Vinamilk hẹn trả cổ tức cuối tháng 11/2026 ngày nào?",
                               context_as_of=AS_OF)
    assert source.window_start == datetime(2026, 10, 31, 17, tzinfo=UTC)
    assert source.window_end == AS_OF
    assert source.window_basis == "publication"
    assert not schedule.explicit_window
    exact_schedule = plan_news_query("Cổ tức VNM dự kiến trả ngày 26/11/2026, mỗi cổ bao nhiêu?",
                                    context_as_of=AS_OF)
    assert not exact_schedule.explicit_window
    assert exact_schedule.requested_day is None


def test_explicit_knowledge_day_keeps_only_articles_available_by_local_cutoff():
    question = "Tính đến ngày 15/11/2026 kho có tin gì về kết quả kinh doanh của FPT?"
    query = plan_news_query(question, context_as_of=AS_OF, mode="live")
    already_known = article("known", TARGET - timedelta(days=1), seen=TARGET)
    known_later = article("known-later", TARGET, seen=TARGET + timedelta(days=1))
    assert query.as_of == datetime(2026, 11, 15, 16, 59, 59, 999999, tzinfo=UTC)
    assert query.mode == "snapshot"
    assert [item.id for item in retrieve_news(query, [already_known, known_later]).documents] == ["known"]
