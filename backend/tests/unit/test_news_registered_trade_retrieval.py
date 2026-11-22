"""Insider order discovery and point-in-time issuer evidence."""

from datetime import UTC, datetime, timedelta

import pytest

from app.contexts.news.application.service import _select_quotes
from app.contexts.news.domain.models import NewsDocument
from app.contexts.news.infrastructure.retrieval import retrieve_news
from app.contexts.query.application.domain_requests import news_request_from_task
from app.contexts.query.application.query_plan import QueryTask

AS_OF = datetime(2026, 11, 22, 6, tzinfo=UTC)


def article(key: str, title: str, text: str) -> NewsDocument:
    return NewsDocument(
        id=key,
        source_id="fixture",
        source_name="Fixture",
        source_type="media",
        canonical_url=f"https://example.test/{key}",
        title=title,
        text=text,
        published_at=AS_OF - timedelta(hours=4),
        first_seen_at=AS_OF - timedelta(hours=3),
        ingested_at=AS_OF - timedelta(hours=3),
        available_at=AS_OF - timedelta(hours=3),
    )


def query(question: str, event: str | None = None):
    task = QueryTask(
        task_id="insider",
        service="news",
        operation="latest",
        interpreted_question=question,
        entities=[{"mention": "QXH", "ticker": "QXH"}],
        time_scope={"kind": "rolling", "count": 24, "unit": "hours"},
        constraints={"source_mode": "live", "event": event},
    )
    return news_request_from_task(task, as_of=AS_OF, literal_question=question)


@pytest.mark.parametrize(("side", "matching_action", "other_action"), [
    ("mua", "nhận chuyển nhượng", "chuyển nhượng"),
    ("bán", "chuyển nhượng", "nhận chuyển nhượng"),
])
def test_registered_trade_retrieves_right_direction_and_stage(side, matching_action, other_action):
    request = query(
        f"Trong 24 giờ qua, chủ tịch QXH đăng ký {side} bao nhiêu cổ phiếu?",
        f"đăng ký {side} cổ phiếu",
    )
    evidence = article(
        "order", "Chủ tịch QXH đăng ký giao dịch quyền mua",
        f"Chủ tịch QXH đăng ký {matching_action} 2 triệu quyền mua cổ phiếu QXH, "
        "tương đương 1 triệu cổ phiếu.",
    )
    wrong_side = article(
        "other-side", "Chủ tịch QXH đăng ký giao dịch quyền mua",
        f"Chủ tịch QXH đăng ký {other_action} 2 triệu quyền mua cổ phiếu QXH.",
    )
    completed = article(
        "completed", "Chủ tịch QXH công bố kết quả giao dịch",
        f"Chủ tịch QXH đã hoàn tất {side} 1 triệu cổ phiếu QXH.",
    )
    other_issuer = article(
        "other-issuer", "Chủ tịch XYZ đăng ký giao dịch quyền mua",
        f"Chủ tịch XYZ đăng ký {matching_action} 2 triệu quyền mua cổ phiếu XYZ.",
    )
    result = retrieve_news(request, [wrong_side, completed, other_issuer, evidence])
    assert [doc.id for doc in result.documents] == [evidence.id]


def test_unknown_issuer_digest_requires_excerpts_about_its_own_instrument():
    request = query("Trong 24 giờ qua, QXH có tin gì mới? Tìm trên web.")
    issuer = "Chủ tịch đăng ký nhận quyền mua cổ phiếu QXH từ cổ đông hiện hữu."
    other = "Chủ tịch VCB đã mua thêm 500.000 cổ phiếu VCB."
    stray_reference = "Trước đây, ông ấy từng là thành viên ban điều hành QXH."
    document = article(
        "roundup", "Chủ tịch QXH đăng ký giao dịch",
        f"{issuer} {other} {stray_reference}",
    )
    mismatched_title = document.model_copy(update={"title": "Chủ tịch VCB đăng ký giao dịch"})

    assert [span[2] for span in _select_quotes(document, request)] == [issuer]
    assert not _select_quotes(mismatched_title, request)
