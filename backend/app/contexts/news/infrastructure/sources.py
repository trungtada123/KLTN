"""Allowlisted publishers and canonical URL policy for news ingestion."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


class UnapprovedNewsSourceError(ValueError):
    """Raised when a link is outside the configured publisher registry."""


@dataclass(frozen=True, slots=True)
class NewsSource:
    id: str
    name: str
    source_type: str
    origin_group: str
    domains: tuple[str, ...]
    feed_urls: tuple[str, ...] = ()
    search_enabled: bool = True
    full_text_retention: bool = False
    issuer_tickers: tuple[str, ...] = ()
    subject_aliases: tuple[str, ...] = ()
    country: str = "VN"
    scheduled_rss: bool = False

    def __post_init__(self) -> None:
        if self.source_type not in {"primary", "media"}:
            raise ValueError("source_type must be primary or media")
        if not self.id or not self.origin_group or not self.domains:
            raise ValueError("news sources need an id, origin group, and at least one domain")
        for domain in self.domains:
            normalized = domain.lower().strip(".")
            if normalized != domain or "/" in domain or ":" in domain:
                raise ValueError(f"invalid allowlisted domain: {domain}")


# Publisher ownership groups are explicit so two brands under the same owner
# cannot accidentally be counted as independent confirmation.
NEWS_SOURCES: tuple[NewsSource, ...] = (
    NewsSource(
        id="vnexpress",
        name="VnExpress",
        source_type="media",
        origin_group="fpt-group",
        domains=("vnexpress.net",),
        feed_urls=("https://vnexpress.net/rss/kinh-doanh.rss",),
        scheduled_rss=True,
    ),
    NewsSource(
        id="cafef",
        name="CafeF",
        source_type="media",
        origin_group="cafef",
        domains=("cafef.vn",),
        feed_urls=(
            "https://cafef.vn/thi-truong-chung-khoan.rss",
            "https://cafef.vn/doanh-nghiep.rss",
            "https://cafef.vn/tai-chinh-ngan-hang.rss",
            "https://cafef.vn/vi-mo-dau-tu.rss",
        ),
        scheduled_rss=True,
    ),
    NewsSource(
        id="vietstock",
        name="Vietstock",
        source_type="media",
        origin_group="vietstock",
        domains=("vietstock.vn",),
        feed_urls=("https://vietstock.vn/830/chung-khoan/co-phieu.rss",),
    ),
    NewsSource(
        id="fpt",
        name="FPT Corporation",
        source_type="primary",
        origin_group="fpt-group",
        # fpt.vn is FPT Telecom, a separate listed subsidiary; keep this adapter
        # on FPT Corporation's own fpt.com domain.
        domains=("fpt.com",),
        full_text_retention=True,
    ),
    NewsSource(
        id="hnx",
        name="Hanoi Stock Exchange",
        source_type="primary",
        origin_group="hnx",
        domains=("hnx.vn",),
        full_text_retention=True,
    ),
    NewsSource(
        id="hoaphat",
        name="Hoa Phat Group",
        source_type="primary",
        origin_group="hoa-phat-group",
        domains=("hoaphat.com.vn",),
        full_text_retention=True,
        issuer_tickers=("HPG",),
    ),
    NewsSource(
        id="techcombank",
        name="Techcombank",
        source_type="primary",
        origin_group="techcombank",
        domains=("techcombank.com",),
        full_text_retention=True,
        issuer_tickers=("TCB",),
    ),
    NewsSource(
        id="hose",
        name="Ho Chi Minh Stock Exchange",
        source_type="primary",
        origin_group="hose",
        domains=("hsx.vn",),
        full_text_retention=True,
    ),
    NewsSource(
        id="nvidia",
        name="NVIDIA Newsroom and Blog",
        source_type="primary",
        origin_group="nvidia",
        domains=("nvidianews.nvidia.com", "blogs.nvidia.com"),
        feed_urls=("https://nvidianews.nvidia.com/rss.xml",),
        subject_aliases=("nvidia", "nvda"),
        country="international",
    ),
    NewsSource(
        id="ssc",
        name="State Securities Commission of Vietnam",
        source_type="primary",
        origin_group="ssc",
        domains=("ssc.gov.vn",),
        full_text_retention=True,
    ),
    NewsSource(
        id="sbv",
        name="State Bank of Vietnam",
        source_type="primary",
        origin_group="sbv",
        domains=("sbv.gov.vn",),
        full_text_retention=True,
    ),
)

SOURCE_BY_ID = {source.id: source for source in NEWS_SOURCES}


def requested_media_sources(question: str) -> tuple[str, ...]:
    """Resolve explicit publisher references independently of article topics."""
    framing = (
        r"\b(?:theo(?:\s+(?:bài(?:\s+(?:báo|viết))?|báo|tin)(?:\s+của)?)?"
        r"|(?:bài(?:\s+(?:báo|viết))?|tin)\s+(?:trên|của|từ))\s+(?:báo\s+)?"
    )
    return tuple(
        source.id for source in NEWS_SOURCES
        if source.source_type == "media"
        and any(
            re.search(
                rf"{framing}{re.escape(alias)}\b"
                rf"|\bđược\s+(?:báo\s+)?{re.escape(alias)}\s+(?:nêu|đăng|đưa\s+tin|đề\s+cập)\b",
                question, re.IGNORECASE,
            )
            for alias in {source.id, source.name}
        )
    )


def host_is_allowed(host: str, source: NewsSource) -> bool:
    normalized = host.rstrip(".").lower()
    return any(
        normalized == domain or normalized.endswith(f".{domain}") for domain in source.domains
    )


def source_for_url(url: str) -> NewsSource:
    """Resolve a URL to exactly one registered publisher after syntax checks."""

    parts = urlsplit(url)
    if parts.scheme.lower() != "https" or not parts.hostname or parts.username or parts.password:
        raise UnapprovedNewsSourceError("news URLs must use HTTPS and contain no credentials")
    if parts.port not in (None, 443):
        raise UnapprovedNewsSourceError("nonstandard URL ports are not allowed")
    matches = [source for source in NEWS_SOURCES if host_is_allowed(parts.hostname, source)]
    if len(matches) != 1:
        raise UnapprovedNewsSourceError(
            f"URL host is not in the publisher registry: {parts.hostname}"
        )
    return matches[0]


def canonicalize_url(url: str, *, source: NewsSource | None = None) -> str:
    """Return a stable HTTPS article URL and reject hosts outside the registry."""

    resolved = source_for_url(url)
    if source is not None and resolved.id != source.id:
        raise UnapprovedNewsSourceError("URL does not belong to the selected publisher")
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().rstrip(".")
    path = parts.path or "/"
    if path != "/":
        path = path.rstrip("/")
    tracking_keys = {"fbclid", "gclid", "mc_cid", "mc_eid", "ref", "ref_src"}
    query = urlencode(
        sorted(
            (key, value)
            for key, value in parse_qsl(parts.query, keep_blank_values=True)
            if key.casefold() not in tracking_keys and not key.casefold().startswith("utm_")
        ),
        doseq=True,
    )
    return urlunsplit(("https", host, path, query, ""))


def is_article_url(url: str) -> bool:
    parts = urlsplit(url)
    path = parts.path.casefold().rstrip("/")
    host = (parts.hostname or "").casefold()
    if host == "cafef.vn" or host.endswith(".cafef.vn"):
        # /fpt.html and similar ticker pages contain quotes and news widgets;
        # extracting one of their widget dates does not make them an article.
        if re.fullmatch(r"/[a-z0-9&]{2,8}\.html", path):
            return False
        # CafeF exposes ticker price history as a .chn route. Extracted daily
        # rows can look like dated news, but they are market data rather than
        # publisher articles and must not enter the News corpus.
        if re.fullmatch(r"/du-lieu/lich-su-giao-dich-[a-z0-9&]+-\d+\.chn", path):
            return False
    if host == "finance.vietstock.vn":
        return False
    return bool(path) and not any(
        part in path for part in ("/chu-de/", "/tag/", "/tags/", "/tim-kiem", "/search", "/rss")
    )
