"""Discover recent business news from the publishers' public archive indexes."""

from __future__ import annotations

import asyncio
import calendar
import json
import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit

import httpx
from app.contexts.news.infrastructure.providers import VN_TZ, NewsProviderError
from app.contexts.news.infrastructure.sources import SOURCE_BY_ID, canonicalize_url
from lxml import etree, html

WINDOW = timedelta(days=30)
MAX_INDEX_BYTES = 2 * 1024 * 1024
VNEXPRESS_PAGE_LIMIT = 32
CAFEF_ARTICLE_ID = re.compile(r"-(?:188)(\d{6})(\d{9})\.chn$")
VNEXPRESS_ARTICLE = re.compile(r"-\d+\.html$")
# The sitemap mixes all sections. Take a bounded selection across business topics.
CAFEF_TOPICS = (
    ("chung-khoan", "co-phieu", "thi-truong-chung-khoan", "vn-index"),
    ("doanh-nghiep", "co-tuc", "loi-nhuan", "doanh-thu", "kinh-doanh"),
    ("ngan-hang", "lai-suat", "ty-gia", "tin-dung"),
    ("kinh-te", "xuat-khau", "dau-tu", "gdp"),
)


def _business_items(body: bytes):
    page = html.fromstring(body)
    for script in page.xpath('//script[@type="application/ld+json"]/text()'):
        try:
            graph = json.loads(script).get("@graph", [])
        except (ValueError, AttributeError):
            continue
        if not isinstance(graph, list):
            continue
        for collection in graph:
            if not isinstance(collection, dict):
                continue
            listing = collection.get("mainEntity")
            entries = listing.get("itemListElement") if isinstance(listing, dict) else None
            if isinstance(entries, list):
                for entry in entries:
                    if isinstance(entry, dict) and isinstance(entry.get("item"), dict):
                        yield entry["item"]


def parse_vnexpress(body: bytes) -> dict[str, datetime]:
    documents = {}
    for item in _business_items(body):
        url = item.get("url")
        try:
            if not isinstance(url, str) or not VNEXPRESS_ARTICLE.search(urlsplit(url).path):
                continue
            stamp = datetime.fromisoformat(item["datePublished"])
            canonical = canonicalize_url(url, source=SOURCE_BY_ID["vnexpress"])
        except (KeyError, TypeError, ValueError):
            continue
        if stamp.utcoffset() is not None:
            documents[canonical] = stamp
    return documents


def cafef_sitemaps(first_day: date, last_day: date) -> dict[str, tuple[date, date]]:
    urls = {}
    for offset in range((last_day - first_day).days + 1):
        day = first_day + timedelta(days=offset)
        first = min(26, (day.day - 1) // 5 * 5 + 1)
        last = first + 4 if first < 26 else calendar.monthrange(day.year, day.month)[1]
        url = f"https://cafef.vn/sitemaps/sitemaps-{day.year}-{day.month}-{first}-{last}.xml"
        urls[url] = (
            max(first_day, day.replace(day=first)), min(last_day, day.replace(day=last)),
        )
    return urls


def parse_cafef(body: bytes, first_day: date, last_day: date) -> dict[str, date]:
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    root = etree.fromstring(body, parser=parser)
    if etree.QName(root).localname != "urlset":
        raise NewsProviderError("CafeF archive did not return a URL sitemap")
    groups = defaultdict(list)
    for node in root.xpath("./*[local-name()='url']/*[local-name()='loc']"):
        url = node.text or ""
        try:
            path = urlsplit(url).path
        except ValueError:
            continue
        match = CAFEF_ARTICLE_ID.search(path)
        if match is None:
            continue
        token = match[1]
        try:
            day = date.fromisoformat(f"20{token[:2]}-{token[2:4]}-{token[4:]}")
            canonical = canonicalize_url(url, source=SOURCE_BY_ID["cafef"])
        except ValueError:
            continue
        if not first_day <= day <= last_day:
            continue
        slug = f"-{path[1:match.start()]}-"
        for index, terms in enumerate(CAFEF_TOPICS):
            if any(f"-{term}-" in slug for term in terms):
                groups[day, index].append((match[2], canonical))
                break
    return {
        url: day
        for (day, _), articles in groups.items()
        for _, url in sorted(set(articles), reverse=True)[:2]
    }


async def _read_index(fetcher, url, source):
    try:
        return await fetcher.get(url, source, max_bytes=MAX_INDEX_BYTES)
    except (httpx.TimeoutException, httpx.RemoteProtocolError, httpx.ConnectError):
        # Retry transport failures once. Never retry a publisher pause here.
        await asyncio.sleep(1)
        return await fetcher.get(url, source, max_bytes=MAX_INDEX_BYTES)


async def discover_vnexpress(fetcher, start: datetime, end: datetime, *, next_page, save_page):
    source = SOURCE_BY_ID["vnexpress"]
    for page in range(next_page, VNEXPRESS_PAGE_LIMIT + 1):
        url = "https://vnexpress.net/kinh-doanh" + (f"-p{page}" if page > 1 else "")
        try:
            fetched = await _read_index(fetcher, url, source)
            items = parse_vnexpress(fetched.body)
        except (httpx.HTTPError, NewsProviderError, etree.LxmlError, ValueError) as error:
            return type(error).__name__
        if not items:
            return "empty_archive_page"
        if max(items.values()) < start:
            return None
        save_page({
            link: stamp.astimezone(VN_TZ).date()
            for link, stamp in items.items() if start <= stamp <= end
        })
    return "archive_page_limit"


async def discover_cafef(fetcher, start: datetime, end: datetime, *, next_page, save_page):
    first_day = start.astimezone(VN_TZ).date()
    last_day = end.astimezone(VN_TZ).date()
    sitemaps = list(cafef_sitemaps(first_day, last_day).items())
    for url, (block_start, block_end) in sitemaps[next_page - 1:]:
        try:
            fetched = await _read_index(fetcher, url, SOURCE_BY_ID["cafef"])
            candidates = parse_cafef(fetched.body, block_start, block_end)
        except (httpx.HTTPError, NewsProviderError, etree.LxmlError, ValueError) as error:
            save_page({}, type(error).__name__)
        else:
            save_page(candidates)
    return None


def order_candidates(by_source: dict[str, dict[str, date]]) -> list[str]:
    """Visit each publisher and date before taking the next article for that slot."""
    groups = defaultdict(list)
    for source, candidates in by_source.items():
        for url, day in candidates.items():
            groups[day, source].append(url)
    buckets = [groups[key] for key in sorted(groups)]
    return [
        bucket[index]
        for index in range(max(map(len, buckets), default=0))
        for bucket in buckets
        if index < len(bucket)
    ]
