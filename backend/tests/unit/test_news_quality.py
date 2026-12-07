"""Fail-closed publication, source revision and event-reference regressions."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from app.contexts.news.application.service import _quote_spans
from app.contexts.news.domain.models import NewsDocument
from app.contexts.news.infrastructure.artifacts import extract_event_annotations
from app.contexts.news.infrastructure.providers import (
    DiscoveryResult,
    LiveNewsCollector,
    _BoundedSourceFetcher,
    _event_lineage,
    _policy_reference,
    _publisher_dates,
)
from app.contexts.news.infrastructure.sources import is_article_url

NOW = datetime(2026, 10, 2, 12, tzinfo=UTC)


def document(**updates):
    values = dict(
        id="news-original",
        source_id="cafef",
        source_name="CafeF",
        source_type="media",
        canonical_url="https://cafef.vn/policy-original.chn",
        title="Thông tư 12/2026/TT-NHNN về lãi suất ngân hàng",
        text="Thông tư 12/2026/TT-NHNN có hiệu lực từ ngày 01/04/2026 đến ngày 31/12/2026.",
        published_at=NOW - timedelta(days=180),
        first_seen_at=NOW - timedelta(days=180),
        ingested_at=NOW - timedelta(days=180),
        available_at=NOW - timedelta(days=180),
    )
    values.update(updates)
    return NewsDocument(**values)


def test_source_date_requires_explicit_article_metadata_and_retains_precise_time():
    assert _publisher_dates("<footer>Copyright 2026. Updated 02/10/2026</footer>") == (None, None)
    published, updated = _publisher_dates(
        '<meta property="article:published_time" content="2026-10-02T14:45:00+07:00">'
        '<script type="application/ld+json">'
        '{"@type":"NewsArticle","dateModified":"2026-10-02T15:02:00+07:00"}</script>'
    )
    assert published == datetime(2026, 10, 2, 7, 45, tzinfo=UTC)
    assert updated == datetime(2026, 10, 2, 8, 2, tzinfo=UTC)


def test_topic_and_search_listing_urls_are_not_articles():
    assert not is_article_url("https://vnexpress.net/chu-de/fpt-1440")
    assert not is_article_url("https://cafef.vn/tags/fpt")
    assert not is_article_url("https://cafef.vn/")
    assert is_article_url("https://cafef.vn/fpt-cong-bo-ket-qua.chn")


@pytest.mark.asyncio
async def test_rss_time_wins_and_metadata_only_edit_creates_new_revision():
    clock = [NOW]
    modified = ["2026-10-02T10:01:00Z"]
    body_text = "FPT công bố kết quả hoạt động với doanh thu 100 tỷ đồng. " * 10

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        body = (
            "<html><head><title>FPT công bố kết quả</title>"
            '<meta property="article:published_time" content="2026-10-02T00:00:00+07:00">'
            f'<meta property="article:modified_time" content="{modified[0]}"></head>'
            f"<body><article><h1>FPT công bố kết quả</h1><p>{body_text}</p></article></body></html>"
        )
        return httpx.Response(200, text=body, headers={"content-type": "text/html"})

    collector = LiveNewsCollector(
        transport=httpx.MockTransport(handler),
        dns_resolver=lambda _: ["93.184.216.34"],
        now_factory=lambda: clock[0],
    )
    discovery = DiscoveryResult(
        "cafef",
        "https://cafef.vn/fpt-cong-bo.chn",
        "FPT công bố",
        published_at=datetime(2026, 10, 2, 7, 45, tzinfo=UTC),
    )
    async with _BoundedSourceFetcher(
        timeout_seconds=5,
        max_concurrent=1,
        transport=collector.transport,
        dns_resolver=collector.dns_resolver,
    ) as fetcher:
        first = await collector._download_candidate(fetcher, discovery, [])
        assert first.published_at == discovery.published_at
        modified[0] = "2026-10-02T11:01:00Z"
        clock[0] = NOW + timedelta(minutes=1)
        second = await collector._download_candidate(fetcher, discovery, [first])
    assert first.content_hash == second.content_hash
    assert first.source_content_hash != second.source_content_hash
    assert first.id != second.id
    assert second.supersedes == [first.id]
    assert first.first_seen_at == second.first_seen_at


def test_policy_identifier_links_cancelled_followup_without_topic_guessing():
    old = document()
    cancellation = "Ngân hàng công bố hủy bỏ Thông tư 12/2026/TT-NHNN kể từ hôm nay."
    event_id, related = _event_lineage(
        "https://cafef.vn/policy-cancel.chn", cancellation, b"<article></article>", [old], []
    )
    original_id, _ = _event_lineage(old.canonical_url, old.text, b"<article></article>", [], [])
    assert event_id == original_id
    assert related == [old.id]
    other = "Thông tư 13/2026/TT-NHNN về lãi suất ngân hàng."
    unrelated, _ = _event_lineage("https://cafef.vn/other.chn", other, b"", [old], [])
    assert unrelated != original_id
    assert _policy_reference(old.text + " Thông tư 13/2026/TT-NHNN") is None


def test_article_reference_requires_read_original_and_exact_informative_anchor():
    old = document(
        text="FPT công bố kế hoạch đầu tư dài hạn tại thị trường Việt Nam.",
        title="FPT công bố kế hoạch đầu tư dài hạn",
    )
    anchor = old.title
    text = f"Hủy kế hoạch đã công bố: {anchor}."
    body = f'<article><a href="{old.canonical_url}">{anchor}</a></article>'.encode()
    _, related = _event_lineage("https://cafef.vn/cancel.chn", text, body, [old], [])
    assert related == [old.id]
    body = f'<nav><a href="{old.canonical_url}">{anchor}</a></nav>'.encode()
    _, related = _event_lineage("https://cafef.vn/cancel.chn", text, body, [old], [])
    assert related == []


@pytest.mark.parametrize(
    "text",
    [
        "Chưa hủy Thông tư 12/2026/TT-NHNN.",
        "Dự kiến hủy bỏ Thông tư 12/2026/TT-NHNN.",
        "Đề nghị hủy bỏ Thông tư 12/2026/TT-NHNN.",
    ],
)
def test_conditional_cancellation_is_not_terminal(text):
    assert extract_event_annotations(text).status == "unknown"


def test_announcement_with_explicit_cancellation_is_terminal():
    text = "Ngân hàng công bố đã hủy bỏ Thông tư 12/2026/TT-NHNN."
    annotation = extract_event_annotations(text)
    assert annotation.status == "cancelled"
    assert annotation.status_quote in text


def test_fractional_share_rounding_does_not_cancel_the_issuance():
    text = (
        "FPT công bố phát hành hơn 171,4 triệu cổ phiếu thưởng. "
        "Số lượng cổ phiếu mới phát hành sẽ được làm tròn xuống đến hàng đơn vị. "
        "Phần lẻ thập phân phát sinh (nếu có) sẽ bị hủy bỏ."
    )
    annotation = extract_event_annotations(text)
    assert annotation.event_type == "share_issuance"
    assert annotation.status == "announced"
    assert annotation.status_quote in text
    assert "Phần lẻ thập phân" not in annotation.status_quote


def test_phat_huy_in_an_agreement_article_is_not_a_cancellation():
    text = (
        "Agribank và Vietnam Airlines ký kết Thỏa thuận hợp tác toàn diện. "
        "Thỏa thuận tạo khuôn khổ để phát huy lợi thế và nâng cao trải nghiệm khách hàng."
    )
    annotation = extract_event_annotations(text)
    assert annotation.status == "unknown"
    assert annotation.status_quote is None


def test_accent_folded_status_quote_keeps_exact_original_sentence_offsets():
    text = (
        "Bối cảnh: Chương trình tài chính đang được rà soát. "
        "Ngân hàng công bố đã hủy bỏ Thông tư 12/2026/TT-NHNN kể từ hôm nay."
    )
    annotation = extract_event_annotations(text)
    assert annotation.status == "cancelled"
    assert annotation.status_quote == (
        "Ngân hàng công bố đã hủy bỏ Thông tư 12/2026/TT-NHNN kể từ hôm nay."
    )


def test_quote_sentence_boundary_does_not_truncate_grouped_amount():
    text = (
        "PNJ dự kiến lợi nhuận sau thuế có thể âm 6. 271 tỷ đồng nếu tính đủ dự phòng. "
        "Doanh nghiệp sẽ trình phương án tại cuộc họp."
    )
    spans = _quote_spans(text)
    assert len(spans) == 2
    assert "âm 6. 271 tỷ đồng" in spans[0][2]
    assert text[spans[0][0] : spans[0][1]] == spans[0][2]


def test_vietnam_index_and_uncued_geography_do_not_depend_on_language():
    assert LiveNewsCollector._country_from_text("VN-Index tăng điểm tại sàn UPCoM", []) == "VN"
    assert (
        LiveNewsCollector._country_from_text("Doanh nghiệp nước ngoài ra mắt sản phẩm mới", [])
        == "unknown"
    )
    from app.contexts.news.application.planner import resolve_tickers
    assert resolve_tickers("FPT Telecom có doanh thu 100 tỷ VND", user_query=True) == ["FOX"]
    assert resolve_tickers("Hòa Phát công bố lợi nhuận") == ["HPG"]


def test_stock_profile_is_not_article_and_search_hit_preserves_rss_date():
    assert not is_article_url("https://cafef.vn/fpt.html")
    assert not is_article_url("https://finance.vietstock.vn/FPT-ctcp-fpt.htm")
    url = "https://cafef.vn/fpt-cong-bo-188261002150000.chn"
    rss = DiscoveryResult("cafef", url, "FPT business update", published_at=NOW)
    search = DiscoveryResult(
        "cafef", url, "FPT Việt Nam business update", summary="Việt Nam FPT business update report"
    )
    ranked = LiveNewsCollector._rank_discovery([rss, search], "FPT Việt Nam", [])
    assert len(ranked) == 1
    assert ranked[0].published_at == NOW
