"""Bounded discovery from a publisher's public archive index."""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import date
from urllib.parse import unquote, urlsplit

from app.contexts.news.application.search_focus import fold_text
from app.contexts.news.infrastructure.sources import (
    NewsSource,
    UnapprovedNewsSourceError,
    canonicalize_url,
    is_article_url,
)

_FPT_INDEX = "https://fpt.com/sitemap.xml"
_FPT_ARTICLE = re.compile(r"/(?:en/news|vi/tin-tuc)/([^/]+)\Z")
_MAX_INDEX_BYTES = 2 * 1024 * 1024
_MAX_LOCATIONS = 10_000
_STOP_WORDS = frozenset({
    "fpt", "tin", "tuc", "bai", "bao", "cong", "bo", "dua", "dau", "tien", "ve", "tim",
    "tren", "web", "trong", "nam", "thang", "ngay", "nao", "gi", "va", "cua", "viet",
    "anh", "nay", "sau", "lai", "article", "news", "the", "and", "into", "from", "which",
    "search", "what", "when", "vietnam",
})


def _terms(text: str) -> set[str]:
    return {
        word for word in fold_text(text).split()
        if len(word) >= 3 and not word.isdecimal() and word not in _STOP_WORDS
    }


def _archive_candidates(
    body: bytes, source: NewsSource, question: str,
    recent_days: tuple[date, date] | None = None,
) -> list[tuple[str, str]]:
    """Rank URL slugs only. The caller still has to read and verify each article."""
    if len(body) > _MAX_INDEX_BYTES:
        raise ValueError("Publisher sitemap exceeded the byte limit")
    payload = body.decode("utf-8-sig")
    upper = payload.upper()
    if "<!DOCTYPE" in upper or "<!ENTITY" in upper:
        raise ValueError("Publisher sitemap contains an XML document type or entity")
    try:
        root = ET.fromstring(payload)
    except ET.ParseError as exc:
        raise ValueError("Publisher sitemap is not valid XML") from exc
    if root.tag.rsplit("}", 1)[-1] != "urlset":
        raise ValueError("Publisher sitemap is not a URL set")

    # For a live digest, instructions for URLs, date formatting, and outage
    # notices often follow the main question and should not rank article slugs.
    query_terms = _terms(question.split("?", 1)[0] if recent_days is not None else question)
    if len(query_terms) < 2 and recent_days is None:
        return []
    matches = {}
    recent = {}
    frequencies: Counter[str] = Counter()
    for index, entry in enumerate(root.findall("./{*}url")):
        if index >= _MAX_LOCATIONS:
            break
        raw = (entry.findtext("./{*}loc") or "").strip()
        if not raw or len(raw) > 2048:
            continue
        try:
            url = canonicalize_url(raw, source=source)
        except (UnapprovedNewsSourceError, ValueError):
            continue
        parts = urlsplit(url)
        path = _FPT_ARTICLE.fullmatch(unquote(parts.path))
        if path is None or parts.query or not is_article_url(url) or url in matches or url in recent:
            continue
        title = " ".join(re.split(r"[-_]+", path[1])).strip()
        terms = _terms(title)
        # English slugs can remove the apostrophe from a possessive name.
        overlap = terms & query_terms
        overlap.update(
            word[:-1] for word in terms if word.endswith("s") and word[:-1] in query_terms
        )
        if recent_days is not None:
            try:
                modified = date.fromisoformat((entry.findtext("./{*}lastmod") or "")[:10])
            except ValueError:
                continue
            if recent_days[0] <= modified <= recent_days[1]:
                recent[url] = (title, len(overlap), modified)
            continue
        frequencies.update(overlap)
        if len(overlap) >= 2:
            matches[url] = title, overlap, len(terms)

    def rank(item: tuple[str, tuple[str, set[str], int]]) -> tuple[float, float, str]:
        url, (_, overlap, length) = item
        score = sum(1 / math.log2(2 + frequencies[word]) for word in sorted(overlap))
        return -score, -len(overlap) / length, url

    if recent_days is not None:
        # lastmod only shortlists downloads. It is never used as a publication date.
        return [(url, item[0]) for url, item in sorted(
            recent.items(),
            key=lambda pair: (
                pair[1][1], pair[1][2], urlsplit(pair[0]).path.startswith("/vi/"),
            ),
            reverse=True,
        )[:5]]
    return [(url, item[0]) for url, item in sorted(matches.items(), key=rank)[:5]]


async def discover_archive(
    fetcher, source: NewsSource, question: str, *, recent_days: tuple[date, date] | None = None,
) -> list[tuple[str, str]]:
    """Read the known FPT index through the standard source fetcher."""
    if source.id != "fpt" or (recent_days is None and len(_terms(question)) < 2):
        return []
    fetched = await fetcher.get(_FPT_INDEX, source, max_bytes=_MAX_INDEX_BYTES)
    return _archive_candidates(fetched.body, source, question, recent_days)
