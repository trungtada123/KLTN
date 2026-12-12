"""Verified timestamps from article headers, never mentions in the body."""

from datetime import UTC, datetime

from app.contexts.news.infrastructure.providers import _article_header_time

URL = "https://www.hoaphat.com.vn/tin-tuc/tin.html"
HEADER = (
    '<div id="news-detail"><h1>News</h1><p class="clear time">'
    '<i class="fa fa-calendar"></i> 09/07/2026 '
    '<i class="fa fa-clock-o"></i> 11:16</p></div>'
)


def test_header_date_uses_vietnam_clock_only_on_publisher_domain():
    assert _article_header_time(HEADER, URL) == datetime(2026, 7, 9, 4, 16, tzinfo=UTC)
    assert _article_header_time(HEADER, URL.replace("www.", "www.fake")) is None
    assert _article_header_time(HEADER.replace("11:16", ""), URL) is None
    assert _article_header_time(HEADER.replace("news-detail", "sidebar"), URL) is None
    assert _article_header_time(HEADER.replace("09/07", "31/02"), URL) is None
    assert _article_header_time(HEADER * 2, URL) is None


def test_subsidiary_article_header_excludes_related_dates():
    text = (
        '<h1 class="article-content__post-title">News</h1>'
        '<div class="article-content__post-info"><ul>'
        '<li><a><i class="fa fa-calendar"></i> 26/10/2026</a></li>'
        '<li><a><i class="fa fa-clock-o"></i> 10:37</a></li></ul></div>'
        '<div><i class="fa fa-calendar"></i> 10/12/2026</div>'
    )
    assert _article_header_time(text, URL) == datetime(2026, 10, 26, 3, 37, tzinfo=UTC)
