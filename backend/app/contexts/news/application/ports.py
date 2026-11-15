"""Ports for swapping news storage and ranking providers."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Protocol

from app.contexts.news.domain.models import NewsDocument, NewsQuery

if TYPE_CHECKING:
    from app.contexts.news.infrastructure.providers import DiscoveryResult
    from app.contexts.news.infrastructure.sources import NewsSource


class NewsRepository(Protocol):
    """Read immutable news documents selected by a named snapshot."""

    def list_documents(self, snapshot_id: str | None = None) -> Sequence[NewsDocument]: ...


class NewsRanker(Protocol):
    """Order already eligible documents for a query."""

    def rank(
        self, query: NewsQuery, documents: Sequence[NewsDocument]
    ) -> Sequence[NewsDocument]: ...


class SearchProvider(Protocol):
    """Discovery identifies URLs; its snippets never become source evidence."""

    async def search(
        self, query: str, sources: Sequence[NewsSource], query_variants: Sequence[str] = ()
    ) -> tuple[list[DiscoveryResult], list[str]]: ...
