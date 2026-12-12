"""Bounded public news-index discovery when the configured search is unavailable.

Only registered publisher URLs are returned. Index titles/snippets/dates are
never retained as financial evidence; the existing article fetcher must read
the original publisher and verify its publication time and exact source text.
"""
from __future__ import annotations

import asyncio
import html
import re
from urllib.parse import parse_qs, urlencode, urlsplit
from xml.etree import ElementTree

import httpx
from app.contexts.news.application.focus_matching import event_match, subject_match
from app.contexts.news.application.search_focus import fold_text
from app.contexts.news.infrastructure.operations_observations import observe_web
from app.contexts.news.infrastructure.search_requests import safe_expression
from app.contexts.news.infrastructure.search_trace import trace_request
from app.contexts.news.infrastructure.sources import (
    canonicalize_url,
    is_article_url,
    source_for_url,
)


class PublicNewsSearch:
    """Four fixed-origin RSS searches, HTTPS, no redirects or arbitrary hosts."""

    def __init__(self, *, timeout_seconds=4.5, transport=None, dns_resolver=None):
        self.timeout = min(5.0, max(0.5, timeout_seconds))
        self.transport = transport
        self.dns_resolver = dns_resolver

    @staticmethod
    def queries(focus):
        subjects = " ".join(group[0] for group in focus.subject_groups[:3])
        if focus.search_queries and (
            focus.event_anchors or focus.required_phrases or focus.required_topic_groups
        ):
            # Use a second query that gives the index some leeway on wording.
            # The collector checks the full scope on the publisher's article.
            primary = focus.search_queries[0]
            short_anchor = min(focus.event_anchors, key=lambda item: len(item.split()), default="")
            alternate = (
                f"{subjects} {short_anchor}".strip()
                if subjects and short_anchor else primary.replace('"', "")
            )
            return tuple(dict.fromkeys(query[:500] for query in (primary, alternate)))
        if subjects and not focus.amount_literals and not focus.event_groups:
            return (subjects,)
        # An approximate remembered amount is a query hint. Try the direction
        # separately as well; never assume that the number is correct.
        amount = " ".join(focus.amount_literals[:1])
        amount = re.sub(r"\s+(?:đô(?:\s+la)?|dollars?|USD)\s*$", "", amount, flags=re.I)
        literal = " ".join((subjects, amount)).strip()
        variants = [literal, subjects]
        return tuple(dict.fromkeys(q[:500] for q in variants if q))[:2]

    @staticmethod
    def target(link):
        parts = urlsplit(link)
        if parts.username or parts.password:
            return None
        if parts.hostname in {"www.bing.com", "bing.com"}:
            # Some HTTPS RSS responses spell their metadata wrapper as http.
            # It is decoded locally, NEVER fetched. The decoded publisher URL
            # still must be HTTPS and pass the normal registered-source policy.
            if (parts.scheme not in {"http", "https"} or parts.path != "/news/apiclick.aspx"
                    or parts.port not in {None, 80, 443}):
                return None
            targets = parse_qs(parts.query).get("url", [])
            if len(targets) != 1:
                return None
            return targets[0]
        return link if parts.scheme == "https" else None

    async def search(self, focus, sources, *, query_override: str | list[str] | None = None):
        from app.contexts.news.infrastructure.providers import (
            DiscoveryResult,
            _assert_public_dns,
            _bounded_response_body,
        )

        variants = (query_override,) if isinstance(query_override, str) else query_override
        queries = list(dict.fromkeys(
            term for item in (variants or self.queries(focus)) if (term := safe_expression(item))
        ))
        if not queries or not sources:
            return [], []
        allowed = {source.id for source in sources if source.search_enabled}
        # Subject verification usually needs independent reporting rather than
        # product feeds; query the media domains selected by the existing policy.
        publishers = [s for s in sources if s.source_type == "media" and s.search_enabled]
        domains = list(dict.fromkeys(domain for s in publishers for domain in s.domains))[:3]
        if not domains:
            return [], []
        # One site per request: public RSS indexes can interpret an OR site
        # clause differently and return a whole publisher beat, not the subject.
        specs = [(domain, queries[0]) for domain in domains]
        if len(queries) > 1:
            # Preserve coverage of each requested issuer under the four-call cap.
            specs = [(domain, query) for domain in domains[:2] for query in queries]
        specs = specs[:4]
        warnings = []
        try:
            await _assert_public_dns("www.bing.com", self.dns_resolver, 2.0)
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(self.timeout, connect=min(2.0, self.timeout)),
                trust_env=False, follow_redirects=False, transport=self.transport,
            ) as client:
                async def one(domain, query):
                    with trace_request("bing_news_rss", query, [domain]) as entry:
                        return await request_feed(domain, query, entry)

                async def request_feed(domain, query, entry):
                    url = "https://www.bing.com/news/search?" + urlencode({
                        "q": f"site:{domain} {query}", "format": "RSS",
                    })
                    async with client.stream("GET", url, headers={
                        "Accept": "application/rss+xml", "User-Agent": "FinAgentNewsReader/1.0",
                    }) as response:
                        entry["http_status"] = response.status_code
                        if response.status_code != 200:
                            raise ValueError("Public discovery unavailable")
                        body = await _bounded_response_body(response, 512*1024)
                    if b"<!DOCTYPE" in body.upper() or b"<!ENTITY" in body.upper():
                        raise ValueError("Invalid public discovery XML")
                    tree = ElementTree.fromstring(body)
                    if tree.tag != "rss" or tree.find("./channel") is None:
                        raise ValueError("Invalid public discovery RSS")
                    hits = []
                    raw = tree.findall(".//item")
                    for item in raw[:20]:
                        try:
                            target = self.target(item.findtext("link") or "")
                            if not target:
                                continue
                            source = source_for_url(target)
                            canonical = canonicalize_url(target, source=source)
                        except ValueError:
                            continue
                        if source.id not in allowed or not is_article_url(canonical):
                            continue
                        title = html.unescape(item.findtext("title") or "")[:1000]
                        summary = html.unescape(re.sub(
                            r"<[^>]*>", " ", item.findtext("description") or "",
                        ))[:4000]
                        # A search hit may match only a site navigation word;
                        # final subject/event admission remains with collector.
                        if not fold_text(title):
                            continue
                        hits.append(DiscoveryResult(
                            source_id=source.id, url=canonical, title=title,
                            summary=summary, published_at=None,
                            # A subject may be secondary in the article and
                            # absent from the index snippet. Permit a bounded
                            # discovery probe only; body/quote relevance remains
                            # mandatory before any claim is returned.
                            subject_requires_article_check=(
                                focus.verification and event_match(focus, title+" "+summary)
                                and not subject_match(focus, title+" "+summary)
                            ),
                        ))
                    entry.update(
                        raw_urls=len(raw), allowed_urls=len(hits),
                        status="ok" if hits else ("filtered" if raw else "empty"),
                    )
                    return hits
                # Preserve successful feeds when another search stalls.
                outcomes = await asyncio.gather(
                    *(asyncio.wait_for(one(d, q), timeout=self.timeout) for d, q in specs),
                    return_exceptions=True,
                )
            results = {}
            for outcome in outcomes:
                if isinstance(outcome, BaseException):
                    if isinstance(
                        outcome, (httpx.TimeoutException, TimeoutError, asyncio.CancelledError)
                    ):
                        observe_web("public_web", "timeout", "provider_timeout")
                    else:
                        observe_web("public_web", "failed", "provider_failed")
                    warnings.append("Public news discovery fallback unavailable.")
                else:
                    observe_web("public_web", "ok")
                    for item in outcome:
                        results.setdefault(item.url, item)
            items = list(results.values())
            direct = [item for item in items if subject_match(focus, item.title+" "+item.summary)]
            probes = [item for item in items if item.subject_requires_article_check][:2]
            return [*direct[:10], *probes], list(dict.fromkeys(warnings))
        except asyncio.CancelledError:
            observe_web("public_web", "timeout", "provider_timeout")
            raise
        except (httpx.TimeoutException, TimeoutError):
            observe_web("public_web", "timeout", "provider_timeout")
            return [], ["Public news discovery fallback unavailable."]
        except (OSError, ValueError, httpx.HTTPError, ElementTree.ParseError):
            observe_web("public_web", "failed", "provider_failed")
            return [], ["Public news discovery fallback unavailable."]
