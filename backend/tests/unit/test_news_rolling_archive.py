import asyncio
import json
from datetime import UTC, date, datetime, timedelta
from functools import partial
from types import SimpleNamespace

import httpx
import pytest
from app.contexts.news.infrastructure.models import SourceDocumentRecord
from app.contexts.news.infrastructure.rolling_archive import (
    cafef_sitemaps,
    parse_cafef,
    parse_vnexpress,
)
from app.db.models import Base
from app.workers import news_archive
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker


def test_cafef_archive_ignores_lastmod_and_combines_end_of_month():
    first, last = date(2026, 10, 30), date(2026, 11, 1)
    assert list(cafef_sitemaps(first, last)) == [
        "https://cafef.vn/sitemaps/sitemaps-2026-10-26-31.xml",
        "https://cafef.vn/sitemaps/sitemaps-2026-11-1-5.xml",
    ]
    xml = b"""<urlset>
        <url><loc>https://cafef.vn/gia-co-phieu-188261030121212123.chn</loc>
          <lastmod>2026-12-01</lastmod></url>
        <url><loc>https://cafef.vn/tin-thoi-trang-188261030121212123.chn</loc></url>
        <url><loc>https://cafef.vn/gia-co-phieu-188261002121212123.chn</loc></url>
    </urlset>"""
    assert parse_cafef(xml, first, last) == {
        "https://cafef.vn/gia-co-phieu-188261030121212123.chn": first,
    }


def test_vnexpress_business_listing_contains_nested_article_entities():
    page = b"""<script type="application/ld+json">{"@graph":[
        {"@type":["CollectionPage","WebPage"],"mainEntity":{"itemListElement":[
            {"item":{"url":"https://vnexpress.net/fpt-123456.html",
                     "datePublished":"2026-11-01T12:30:00+07:00"}},
            {"item":{"url":"https://example.com/fpt-123457.html",
                     "datePublished":"2026-11-01T12:35:00+07:00"}}
        ]}}
    ]}</script>"""
    assert parse_vnexpress(page) == {
        "https://vnexpress.net/fpt-123456.html": datetime(2026, 11, 1, 5, 30, tzinfo=UTC),
    }


@pytest.mark.asyncio
async def test_archive_resumes_without_refetching_committed_url(tmp_path, monkeypatch):
    now = datetime.now(UTC)
    published = now - timedelta(days=29)
    old = now - timedelta(days=31)
    valid_url = "https://vnexpress.net/fpt-kinh-doanh-123456.html"
    outside_url = "https://vnexpress.net/fpt-kinh-doanh-123457.html"
    requests = []

    async def cafef(*_, **kwargs):
        return None

    async def vnexpress(*_, save_page, **kwargs):
        save_page({valid_url: published.date(), outside_url: published.date()})

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        url = str(request.url)
        requests.append(url)
        stamp = published if url == valid_url else old
        paragraph = "FPT công bố kết quả kinh doanh sau cuộc họp hội đồng quản trị. " * 30
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, text=(
            f'<html><head><meta property="article:published_time" content="{stamp.isoformat()}">'
            '<title>FPT công bố kết quả kinh doanh</title></head>'
            f'<body><article><p>{paragraph}</p></article></body></html>'
        ))

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine)
    monkeypatch.setattr(news_archive, "discover_cafef", cafef)
    monkeypatch.setattr(news_archive, "discover_vnexpress", vnexpress)
    monkeypatch.setattr(news_archive, "_BoundedSourceFetcher", partial(
        news_archive._BoundedSourceFetcher,
        transport=httpx.MockTransport(handler),
        dns_resolver=lambda _: ["93.184.216.34"],
    ))
    arguments = dict(directory=tmp_path, artifact_root=tmp_path, factory=factory, max_articles=1)
    try:
        first = await news_archive.refresh_archive(**arguments)
        assert first["saved"] == 1 and first["pending"] == 1
        checkpoint = tmp_path / "archive-state.json"
        state = news_archive._load_checkpoint(checkpoint)
        state["pending"].insert(0, valid_url)  # Simulate a crash after commit, before checkpoint.
        news_archive._checkpoint(checkpoint, state)

        class RestartClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return (now + timedelta(days=2)).astimezone(tz)

        monkeypatch.setattr(news_archive, "datetime", RestartClock)
        second = await news_archive.refresh_archive(**arguments)
        assert second["status"] == "ok" and second["rejected"] == 1
        assert second["already_saved"] == 1
        assert requests == [valid_url, outside_url]
        with factory() as db:
            record = db.scalars(select(SourceDocumentRecord)).one()
            assert record.canonical_url == valid_url and record.retention == "excerpt"
            assert record.published_at.date() == published.date()
            assert record.available_at.replace(tzinfo=UTC) >= now
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_archive_resumes_index_discovery_after_timeout(tmp_path, monkeypatch):
    published_at = datetime.now(UTC) - timedelta(days=29)
    old_at = published_at - timedelta(days=2)
    listings = []
    downloads = []
    cafef_url = "https://cafef.vn/co-phieu-188261130121212123.chn"
    first_url = "https://vnexpress.net/fpt-123456.html"
    second_url = "https://vnexpress.net/fpt-123457.html"
    deadline = None

    async def cafef(*_, next_page, save_page):
        assert next_page == 1
        save_page({cafef_url: published_at.date()}, "ReadTimeout")

    class Fetcher:
        def __init__(self, **_):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def get(self, url, *_args, **_kwargs):
            listings.append(url)
            first_page = not url.endswith(("-p2", "-p3"))
            if deadline is not None and url.endswith("-p2"):
                deadline.reschedule(asyncio.get_running_loop().time())
                await asyncio.Future()
            stamp = old_at if url.endswith("-p3") else published_at
            article = {
                "url": first_url if first_page else second_url,
                "datePublished": stamp.isoformat(),
            }
            graph = {"@graph": [{"mainEntity": {"itemListElement": [{"item": article}]}}]}
            body = f'<script type="application/ld+json">{json.dumps(graph)}</script>'
            return SimpleNamespace(body=body.encode())

    async def download(_collector, _fetcher, url):
        downloads.append(url)

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(news_archive, "discover_cafef", cafef)
    monkeypatch.setattr(news_archive, "_BoundedSourceFetcher", Fetcher)
    monkeypatch.setattr(news_archive, "_download", download)
    arguments = dict(
        directory=tmp_path, artifact_root=tmp_path, factory=sessionmaker(engine), max_articles=3,
    )
    try:
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(None) as deadline:
                await news_archive.refresh_archive(**arguments)
        checkpoint = news_archive._load_checkpoint(tmp_path / "archive-state.json")
        assert checkpoint["discovery"]["vnexpress"]["next_page"] == 2
        assert list(checkpoint["discovery"]["vnexpress"]["candidates"]) == [first_url]
        assert checkpoint["discovery"]["cafef"]["complete"]
        assert downloads == []

        deadline = None
        result = await news_archive.refresh_archive(**arguments)
        assert listings == [
            f"https://vnexpress.net/kinh-doanh{page}" for page in ("", "-p2", "-p2", "-p3")
        ]
        assert sorted(downloads) == sorted([cafef_url, first_url, second_url])
        assert result["indexed_at"] == checkpoint["indexed_at"]
        assert result["discovered"] == {"cafef": 1, "vnexpress": 2}
        assert result["index_errors"] == {"cafef": "ReadTimeout"}
        assert result["status"] == "partial"
    finally:
        engine.dispose()
