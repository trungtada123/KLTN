from datetime import date
from types import SimpleNamespace

import pytest
from app.contexts.news.infrastructure.archive_discovery import discover_archive
from app.contexts.news.infrastructure.sources import SOURCE_BY_ID


class ArchiveFetcher:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    async def get(self, url, source, *, max_bytes):
        self.calls.append((url, source.id, max_bytes))
        return SimpleNamespace(body=self.payload)


@pytest.mark.asyncio
async def test_archive_ranks_exact_old_topic_and_keeps_only_approved_article_urls():
    source = SOURCE_BY_ID["fpt"]
    exact = "https://fpt.com/en/news/fpt-imports-nvidias-dgx-h100-system-into-vietnam"
    broad = "https://fpt.com/en/news/fpt-nvidia-h100-collaboration"
    urls = [broad, "https://elsewhere.example/en/news/fpt-dgx-nvidia-h100", exact, exact,
            "https://fpt.com/en/careers/fpt-dgx-nvidia-h100",
            "https://fpt.com/en/news/nvidia-dgx-h100?view=all",
            "https://fpt.com/en/news/fpt-announces-annual-results"]
    items = "".join(f"<url><loc>{url}</loc><lastmod>2026-11-12</lastmod></url>" for url in urls)
    index = f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{items}</urlset>'
    fetcher = ArchiveFetcher(index.encode())
    results = await discover_archive(
        fetcher, source,
        "Tìm tin FPT nhập máy chủ NVIDIA DGX H100 đầu tiên về Việt Nam tháng 5/2024",
    )
    assert [item[0] for item in results] == [exact, broad]
    assert "dgx h100" in results[0][1]
    assert fetcher.calls == [("https://fpt.com/sitemap.xml", "fpt", 2 * 1024 * 1024)]


@pytest.mark.asyncio
async def test_archive_does_not_fetch_for_an_unknown_index_or_generic_query():
    fetcher = ArchiveFetcher(b"")
    assert await discover_archive(fetcher, SOURCE_BY_ID["hnx"], "NVIDIA DGX H100") == []
    assert await discover_archive(fetcher, SOURCE_BY_ID["fpt"], "FPT có tin gì mới?") == []
    assert fetcher.calls == []


@pytest.mark.asyncio
async def test_recent_digest_uses_index_dates_to_shortlist_even_without_specific_topic():
    old = "https://fpt.com/vi/tin-tuc/fpt-old-report"
    current = "https://fpt.com/vi/tin-tuc/fpt-current-report"
    future = "https://fpt.com/vi/tin-tuc/fpt-future-report"
    external = "https://elsewhere.example/vi/tin-tuc/fpt-current-report"
    entries = [(old, "2026-11-16"), (current, "2026-11-18"),
               (future, "2026-11-20"), (external, "2026-11-18")]
    members = "".join(f"<url><loc>{url}</loc><lastmod>{day}</lastmod></url>" for url, day in entries)
    fetcher = ArchiveFetcher(f"<urlset>{members}</urlset>".encode())

    results = await discover_archive(
        fetcher, SOURCE_BY_ID["fpt"], "FPT có tin gì mới?",
        recent_days=(date(2026, 11, 17), date(2026, 11, 19)),
    )

    assert results == [(current, "fpt current report")]


@pytest.mark.parametrize("payload", [
    b"<!DOCTYPE urlset [<!ENTITY boom 'not an article'>]><urlset>&boom;</urlset>",
    b"<urlset>",
    b"<sitemapindex/>",
    b"x" * (2 * 1024 * 1024 + 1),
], ids=["doctype", "truncated-xml", "empty-index", "oversized-index"])
@pytest.mark.asyncio
async def test_archive_rejects_unusable_or_oversized_indexes(payload):
    with pytest.raises(ValueError):
        await discover_archive(ArchiveFetcher(payload), SOURCE_BY_ID["fpt"], "NVIDIA DGX H100")
