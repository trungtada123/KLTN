from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest
from app.contexts.news.application.history_import import link_chain, source_span, validate_manifest
from app.contexts.news.domain.models import NewsDocument

NOW = datetime(2026, 11, 8, 6, 0, tzinfo=UTC)
TEXTS = [
    "FPT Corporation announced the AI Factory Vietnam programme, "
    "with a planned investment in computing infrastructure.",
    "FPT Corporation confirms the AI Factory Vietnam programme is now operating, "
    "with independent capacity milestones.",
]


def examples():
    stages, documents = [], []
    for index, text in enumerate(TEXTS):
        url = f"https://fpt.com/en/news/test-history-{index}"
        published = NOW - timedelta(days=100 - index * 30)
        stages.append(
            dict(
                url=url,
                title=f"FPT programme stage {index}",
                published_at=published.isoformat(),
                publication_evidence={
                    "url": url,
                    "basis": "issuer dated announcement",
                    "date": published.isoformat(),
                },
                stage=f"Stage {index}",
                evidence_quote=text,
                anchors=["AI Factory Vietnam programme"],
            )
        )
        documents.append(
            NewsDocument(
                id=f"doc-{index}",
                source_id="fpt",
                source_name="FPT",
                source_type="primary",
                canonical_url=url,
                title=stages[-1]["title"],
                text=text,
                published_at=published,
                first_seen_at=NOW,
                ingested_at=NOW,
                available_at=NOW,
            )
        )
    chain = dict(
        id="fpt-ai-factory-vietnam",
        issuer="FPT",
        title="FPT AI factory Vietnam",
        link_basis="Both statements explicitly identify the same AI Factory Vietnam programme",
        shared_event_identity=[
            {"value": "AI factory programme", "variants": ["AI Factory"]},
            {"value": "Vietnam location", "variants": ["Vietnam"]},
        ],
        stages=stages,
    )
    return chain, documents


def test_whitespace_tolerant_evidence_retains_original_offsets_and_ligatures():
    text = "The ofﬁcial\n  announcement confirms AI Factory Vietnam programme."
    result = source_span(text, "official announcement confirms AI Factory Vietnam")
    assert result["quote"] == text[result["char_start"] : result["char_end"]]
    assert "ofﬁcial\n  announcement" in result["quote"]


def test_historical_links_are_curated_without_backdating_or_rewriting_source():
    chain, documents = examples()
    linked, receipt = link_chain(chain, documents, known_at=NOW + timedelta(minutes=1))
    assert linked[0].event_id == linked[1].event_id
    assert linked[0].related_document_ids == [linked[1].id]
    assert linked[0].text == documents[0].text
    assert linked[0].content_hash == documents[0].content_hash
    assert linked[0].available_at == NOW
    assert linked[0].published_at < NOW
    assert linked[0].annotation_known_at > NOW
    assert linked[0].event_status == "unknown"
    assert receipt["relationship_method"].startswith("curated")


def test_future_knowledge_and_missing_stage_are_rejected():
    chain, documents = examples()
    with pytest.raises(ValueError, match="precede"):
        link_chain(chain, documents, known_at=NOW - timedelta(seconds=1))
    with pytest.raises(ValueError, match="Incomplete"):
        link_chain(chain, documents[:1], known_at=NOW)


def test_same_ticker_without_source_passage_does_not_link():
    chain, documents = examples()
    documents[1] = documents[1].model_copy(
        update={"text": "FPT announced an unrelated property project for a different operator."}
    )
    with pytest.raises(ValueError, match="does not occur"):
        link_chain(chain, documents, known_at=NOW)


def test_different_issuer_source_is_rejected_even_if_phrase_matches():
    chain, documents = examples()
    documents[1] = documents[1].model_copy(
        update={"title": "HPG programme", "text": TEXTS[1].replace("FPT", "HPG")}
    )
    with pytest.raises(ValueError, match="issuer"):
        link_chain(chain, documents, known_at=NOW)


def test_manifest_requires_dates_and_dedicated_distinct_event_sources():
    chain, _ = examples()
    assert validate_manifest({"chains": [chain]}) == [chain]
    bad = deepcopy(chain)
    bad["stages"][0]["published_at"] = "2026-01-01"
    with pytest.raises(ValueError, match="timezone"):
        validate_manifest({"chains": [bad]})
    second = deepcopy(chain)
    second["id"] = "different-event"
    with pytest.raises(ValueError, match="two independent"):
        validate_manifest({"chains": [chain, second]})


def test_same_issuer_and_valid_quotes_without_common_event_identity_are_rejected():
    chain, documents = examples()
    unrelated = (
        "FPT Corporation announced a cash dividend payment for shareholders "
        "in the fiscal year 2025."
    )
    documents[1] = documents[1].model_copy(update={"text": unrelated})
    chain["stages"][1]["evidence_quote"] = unrelated
    with pytest.raises(ValueError, match="same issuer"):
        link_chain(chain, documents, known_at=NOW)


def test_missing_or_issuer_only_identity_is_not_accepted_as_event_continuity():
    chain, _ = examples()
    del chain["shared_event_identity"]
    with pytest.raises(ValueError, match="two source-verifiable"):
        validate_manifest({"chains": [chain]})


@pytest.mark.asyncio
async def test_historical_fetch_preserves_publisher_date_over_manifest_hint(tmp_path):
    import httpx
    from app.contexts.news.infrastructure.providers import (
        DiscoveryResult,
        LiveNewsCollector,
        _BoundedSourceFetcher,
    )

    def handle(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        text = "FPT announced a source-verified infrastructure programme in Vietnam. " * 5
        return httpx.Response(200, headers={"content-type": "text/html"}, text=(
            '<html><head><meta property="article:published_time" '
            'content="2025-04-15T12:00:00+07:00"></head><body><article>'
            f'<h1>FPT infrastructure programme</h1><p>{text}</p></article></body></html>'
        ))

    transport = httpx.MockTransport(handle)
    reader = LiveNewsCollector(cache_root=tmp_path, transport=transport)
    async with _BoundedSourceFetcher(timeout_seconds=2, max_concurrent=1,
        transport=transport, dns_resolver=lambda host: ["93.184.216.34"]) as fetcher:
        document = await reader._download_candidate(fetcher, DiscoveryResult(
            source_id="fpt", url="https://fpt.com/en/news/test-date", title="FPT",
            published_at=datetime(2000,1,1,tzinfo=UTC)), [],
            store_artifact=False, prefer_article_dates=True)
    assert document.published_at == datetime(2025,4,15,5,tzinfo=UTC)
