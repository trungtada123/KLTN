"""HTTP200 is not a healthy search when SearxNG reports upstream failures."""

import json

import httpx
import pytest
from app.contexts.news.infrastructure.providers import SearxNGSearchProvider
from app.contexts.news.infrastructure.sources import SOURCE_BY_ID


def provider(payload):
    return SearxNGSearchProvider(
        "http://searxng:8080",
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=payload)),
    )


async def search(payload):
    return await provider(payload).search("NVIDIA 15 billion", [SOURCE_BY_ID["cafef"]])


@pytest.mark.asyncio
async def test_http200_all_engines_blocked_is_not_a_successful_empty_search():
    results, warnings = await search({"results": [], "unresponsive_engines": [
        ["duckduckgo", "CAPTCHA secret-sample"],
        ["google", "Suspended: access denied"],
        ["google news", "Suspended: access denied"],
    ]})
    assert results == []
    assert warnings == ["SearxNG discovery failed for publishers."]
    assert "secret-sample" not in json.dumps(warnings)
    assert "CAPTCHA" not in json.dumps(warnings)


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [{"results": []}, {"results": [], "unresponsive_engines": []}])
async def test_healthy_empty_search_remains_distinct_from_engine_failure(payload):
    assert await search(payload) == ([], [])


@pytest.mark.asyncio
async def test_partial_engine_outage_preserves_usable_results_and_reports_limits():
    results, warnings = await search({"results": [
        {"url": "https://cafef.vn/nvidia-report-123.chn", "title": "NVIDIA report",
         "content": "Search snippet only", "publishedDate": "2026-11-06"},
    ], "unresponsive_engines": [["google", "Access denied secret-sample"]]})
    assert len(results) == 1
    assert results[0].url == "https://cafef.vn/nvidia-report-123.chn"
    assert results[0].published_at is None
    assert warnings == ["SearxNG discovery incomplete for publishers."]
    assert "secret-sample" not in json.dumps(warnings)


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata", [None, "not-a-list", {"engine": "secret-sample"}, True])
async def test_malformed_failure_metadata_cannot_be_interpreted_as_search_success(metadata):
    results, warnings = await search({"results": [], "unresponsive_engines": metadata})
    assert results == []
    assert warnings == ["SearxNG discovery failed for publishers."]


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [[], "invalid envelope", {"results": "invalid list"}])
async def test_invalid_result_envelope_has_a_sanitized_failure(payload):
    results, warnings = await search(payload)
    assert results == []
    assert warnings == ["SearxNG discovery failed for publishers."]


@pytest.mark.asyncio
async def test_each_parallel_group_preserves_its_own_partial_status():
    def handle(request):
        if "site:cafef.vn" in request.url.params["q"]:
            return httpx.Response(200, json={"results": [
                {"url": "https://cafef.vn/nvidia-report-123.chn", "title": "NVIDIA report"},
            ], "unresponsive_engines": [["engine", "denied"]]})
        return httpx.Response(200, json={"results": [], "unresponsive_engines": []})

    active = SearxNGSearchProvider("http://searxng:8080", transport=httpx.MockTransport(handle))
    results, warnings = await active.search(
        "NVIDIA", [SOURCE_BY_ID["cafef"], SOURCE_BY_ID["nvidia"]],
    )
    assert len(results) == 1
    assert warnings == ["SearxNG discovery incomplete for publishers."]
