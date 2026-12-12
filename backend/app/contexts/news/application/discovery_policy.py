"""Decide whether verified archive evidence needs one more acquisition pass."""

import json
import re
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from app.contexts.news.application.focus_matching import event_match, focus_match, phrase_in
from app.contexts.news.application.planner import (
    explicit_web_news_requested,
    infer_news_mode,
    query_news_focus,
    saved_only_news_requested,
)
from app.contexts.news.application.search_focus import SearchFocus, fold_text
from app.contexts.news.domain.models import NewsDocument, NewsQuery
from app.contexts.news.infrastructure.retrieval import (
    document_matches_ticker,
    requested_event_clause_matches,
)
from app.contexts.news.infrastructure.sources import source_for_url

_RANK_FAILURES = {
    "news_semantic_ranking_unavailable",
    "news_semantic_provider_503_using_bm25",
    "news_semantic_model_unavailable_using_bm25",
    "news_semantic_prefilter_incomplete",
    "news_semantic_quote_ranking_unavailable",
}
_LATEST = re.compile(
    r"\b(?:moi nhat|moi day|co gi moi|tin(?: tuc)? moi|hom nay|gan day|hien tai|"
    r"latest|today|recent)\b"
)
_NUMBER = re.compile(r"\b(?:bao nhieu|may phan tram|how (?:much|many)|what percentage)\b")
_PERCENT = re.compile(r"\b(?:phan tram|ty le|percentage|percent)\b|%")


def acquisition_policy(query, request, settings, *, historical, literal, force_refresh):
    """Hard restrictions take precedence over a planner-generated live task."""
    questions = {literal, request.question, query.question}
    if historical or query.snapshot_id or query.prior_publication_cutoff is not None:
        return "historical"
    if (
        query.mode != "live"
        or not settings.news_enabled
        or not settings.news_live_discovery_enabled
        or (settings.news_mode != "live" and request.options.news_mode != "live")
        or request.options.news_mode == "snapshot"
        or any(saved_only_news_requested(q) for q in questions)
        or (
            request.options.news_mode != "live"
            and infer_news_mode(literal, assume_news=True) == "snapshot"
        )
    ):
        return "archive_only"
    focus = query_news_focus(query)
    if not (query.tickers or focus.subject_groups or focus.required_phrases or focus.event_groups):
        terms = set(fold_text(" ".join([*query.keywords, *query.topics])).split())
        if not {term for term in terms if not term.isdecimal()}.difference(
            "tin tuc gi moi nhat co khong nay hom do cua ve cong ty "
            "doanh nghiep nay thi sao the nao tim tren web internet cap nhat them "
            "trong ngay qua gan day news today latest what is the".split()
        ):
            return "ambiguous"
    if (
        force_refresh
        or request.options.force_refresh
        or request.options.news_mode == "live"
        or any(explicit_web_news_requested(q) for q in questions)
        or re.search(
            r"\b(?:cap nhat (?:lai |them )?(?:nguon|tin)|lam moi nguon|refresh news)\b",
            fold_text(literal),
        )
    ):
        return "explicit_refresh"
    return "evaluate_archive"


def _worker_unhealthy(path: Path, query: NewsQuery, cutoff: datetime) -> bool:
    # A standalone API can have no worker receipt. In that case rely on article timestamps.
    try:
        if not path.is_file():
            return False
        if path.is_symlink() or path.stat().st_size > 65536:
            return True
        data = json.loads(path.read_bytes())
        return not (
            data["event"] == "cycle_completed"
            and data["status"] == "ok"
            and cutoff <= datetime.fromisoformat(data["completed_at"]) <= query.as_of
        )
    except (OSError, KeyError, ValueError, TypeError, RecursionError):
        return True


def requires_number(question: str) -> bool:
    return bool(_NUMBER.search(fold_text(question)))


def has_requested_value(question: str, quote: str) -> bool:
    if not requires_number(question):
        return True
    if _PERCENT.search(fold_text(question)) or "%" in question:
        return bool(re.search(r"\d\s*(?:%|phần trăm|percent)", quote, re.I))
    return bool(re.search(r"\d", re.sub(r"\b\d{1,2}[/.-]\d{1,2}[/.-]\d{4}\b", "", quote)))


def _listed_topics(query: NewsQuery, focus: SearchFocus):
    """Separate explicit lists, never split project/partner or verification constraints."""
    if (
        len(query.tickers) != 1
        or focus.verification
        or focus.event_anchors
        or not query.semantic_ranking
        or len(focus.required_topic_groups) < 2
    ):
        return ()
    text = fold_text(query.question)
    groups = focus.required_topic_groups
    # Only split when the user's own wording names a topic on each side.
    parts = re.split(r"\b(?:va|and)\b", text)
    if len(parts) > 1 and all(
        any(phrase_in(part, word) for group in groups for word in group) for part in parts
    ):
        return groups
    return ()


def uncovered_topics(query: NewsQuery, result: dict):
    groups = _listed_topics(query, query_news_focus(query))
    quotes = [
        fold_text(item.get("quote", ""))
        for claim in result["claims"]
        if claim.get("support_status") not in {"disputed", "insufficient"}
        for item in claim.get("evidence", [])
    ]
    return tuple(
        group
        for group in groups
        if not any(phrase_in(quote, word) for quote in quotes for word in group)
    )


def assessment(query: NewsQuery, result: dict, documents: list[NewsDocument], settings):
    """Only verified citations count. A provider error is not a negative relevance vote."""
    if _RANK_FAILURES.intersection(result["warnings"]):
        return "ranking_unavailable", []
    by_id = {doc.id: doc for doc in documents}
    valid = {}
    focus = query_news_focus(query)
    if _listed_topics(query, focus):
        if uncovered_topics(query, result) and result["claims"]:
            return "missing_topic", []
        focus = replace(focus, required_topic_groups=())
    for claim in result["claims"]:
        if claim.get("support_status") in {"disputed", "insufficient"}:
            continue
        for item in claim.get("evidence", []):
            doc = by_id.get(item.get("source_document_id"))
            quote = item.get("quote")
            if (
                not doc
                or not quote
                or not doc.published_at
                or item.get("source_url") != doc.canonical_url
            ):
                continue
            try:
                if source_for_url(doc.canonical_url).id != doc.source_id:
                    continue
            except ValueError:
                continue
            if query.source_ids and doc.source_id not in query.source_ids:
                continue
            if not focus_match(focus, doc.title + "\n" + doc.text):
                continue
            if requested_event_clause_matches(query.question, quote) is False:
                continue
            if requires_number(query.question):
                # A percentage in an unrelated sentence of the same article
                # must not complete the requested event.
                spans = re.split(r"(?<=[.!?;])\s+|\n+", quote)
                if not any(
                    event_match(focus, span) and has_requested_value(query.question, span)
                    for span in spans
                ):
                    continue
            valid[doc.id] = doc
    if not valid:
        return ("missing_detail" if result["claims"] else "no_verified_match"), []
    if result["status"] != "success" or not all(result.get("_news_answer_coverage", {}).values()):
        return "incomplete_coverage", []
    missing = [
        ticker
        for ticker in query.tickers
        if not any(document_matches_ticker(doc, ticker, query.question) for doc in valid.values())
    ]
    if missing:
        return "missing_issuer", missing
    if set(query.source_ids) - {doc.source_id for doc in valid.values()}:
        return "missing_source", []
    if _LATEST.search(fold_text(query.question)) or (
        not query.explicit_window
        and not requires_number(query.question)
        and query.request_operation in {None, "latest", "compare_previous_read"}
    ):
        cutoff = query.as_of - timedelta(seconds=2 * settings.news_worker_interval_seconds)
        state = Path(settings.news_worker_state_dir)
        if not state.is_absolute():
            state = Path(__file__).resolve().parents[5] / state
        if _worker_unhealthy(state / "latest.json", query, cutoff):
            return "worker_stale", []
        recent = [
            doc
            for doc in valid.values()
            if cutoff <= doc.ingested_at <= query.as_of and doc.published_at >= query.window_start
        ]
        if not recent or any(
            not any(document_matches_ticker(doc, ticker, query.question) for doc in recent)
            for ticker in query.tickers
        ):
            return "stale_archive", []
    return "verified_archive", []


def missing_scope(query: NewsQuery, tickers: list[str], result: dict | None) -> NewsQuery:
    # Search independently for listed topics. Validate on the original query after reloading.
    groups = uncovered_topics(query, result or {"claims": []})
    if groups and query.search_focus:
        terms = tuple(
            next((word for word in group if phrase_in(fold_text(query.question), word)), group[0])
            for group in groups
        )
        focus = query.search_focus.model_copy(
            update={
                "required_topic_groups": (tuple(w for group in groups for w in group),),
                "search_queries": tuple(f"{query.tickers[0]} {term}" for term in terms),
                "fallback_search_query": None,
            }
        )
        return query.model_copy(update={"search_focus": focus, "topics": list(terms)})
    if not tickers or len(tickers) == len(query.tickers) or query_news_focus(query).event_anchors:
        return query
    excluded = set(query.tickers) - set(tickers)
    focus = query.search_focus
    if focus:
        focus = focus.model_copy(
            update={
                "subject_groups": tuple(
                    group
                    for group in focus.subject_groups
                    if not excluded.intersection(alias.upper() for alias in group)
                ),
                "search_queries": (),
                "fallback_search_query": None,
            }
        )
    return query.model_copy(
        update={
            "tickers": tickers,
            "search_focus": focus,
            "keywords": [term for term in query.keywords if term.upper() not in excluded],
        }
    )
