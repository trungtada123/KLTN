"""Public progress boundaries, backward compatibility and disconnect cleanup."""

import asyncio
import json

from app.api.v1 import news_query, query
from app.contexts.query.application.progress import progress_sink, report_progress
from fastapi import HTTPException
from test_news_api import news_client as news_client


def frames(body):
    parsed = []
    for block in body.split("\n\n"):
        if not block.strip() or block.startswith(":"):
            continue
        lines = block.splitlines()
        kind = next(line.removeprefix("event: ") for line in lines if line.startswith("event:"))
        data = "\n".join(line.removeprefix("data: ") for line in lines if line.startswith("data:"))
        parsed.append((kind, json.loads(data)))
    return parsed


def test_stream_snapshot_has_real_ordered_operations_and_canonical_result(news_client, monkeypatch):
    client, snapshot, _ = news_client

    def forbidden(*args, **kwargs):
        raise AssertionError("Snapshot queries must never search the live web")

    monkeypatch.setattr(news_query, "collector", forbidden)
    response = client.post(
        "/api/v1/query/stream",
        json={"question": "Tin tức FPT hôm nay", "dataset_snapshot_id": snapshot},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache, no-transform"
    events = frames(response.text)
    assert events[0][0] == "progress"
    assert events[-1][0] == "result"
    progress = [data for kind, data in events if kind == "progress"]
    assert [event["sequence"] for event in progress] == list(range(1, len(progress) + 1))
    assert [event["elapsed_ms"] for event in progress] == sorted(
        event["elapsed_ms"] for event in progress
    )
    routed = next(
        event for event in progress if event["stage"] == "routing" and event["state"] == "completed"
    )
    assert routed["agents"] == ["news", "synthesis"]
    stages = [event["stage"] for event in progress]
    assert (
        stages.index("news_storage")
        < stages.index("news_verification")
        < stages.index("synthesis")
        < stages.index("trace")
    )
    result = events[-1][1]
    assert result["status"] == "success", result
    assert result["claims"][0]["evidence"][0]["source_url"] == "https://cafef.vn/test-news.html"
    assert client.get(f"/api/v1/traces/{result['trace_id']}").json() == result
    assert progress_sink.get() is None


def test_stream_validation_stays_http_and_operation_failures_are_structured(
    news_client, monkeypatch
):
    client, _, _ = news_client
    assert client.post("/api/v1/query/stream", json={}).status_code == 422

    async def unavailable(*args, **kwargs):
        report_progress("routing", "running", "Selecting agents")
        raise HTTPException(status_code=503, detail="provider unavailable")

    monkeypatch.setattr(query, "query", unavailable)
    response = client.post("/api/v1/query/stream", json={"question": "Tin FPT"})
    assert frames(response.text) == [
        (
            "progress",
            {
                "stage": "routing",
                "state": "running",
                "label": "Selecting agents",
                "sequence": 1,
                "elapsed_ms": frames(response.text)[0][1]["elapsed_ms"],
            },
        ),
        ("error", {"message": "provider unavailable"}),
    ]


def test_closing_stream_cancels_request_task_and_resets_progress(monkeypatch):
    async def scenario():
        cancelled = asyncio.Event()

        async def waiting(*args, **kwargs):
            try:
                report_progress("routing", "running", "Selecting agents")
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        monkeypatch.setattr(query, "query", waiting)
        response = await query.query_stream(
            query.QueryRequest(question="Tin FPT"), object(), object(), None
        )
        iterator = response.body_iterator
        first = await asyncio.wait_for(anext(iterator), timeout=1)
        assert frames(first)[0][0] == "progress"
        await iterator.aclose()
        assert cancelled.is_set()
        assert progress_sink.get() is None

    asyncio.run(scenario())


def test_progress_isolated_between_concurrent_requests():
    async def scenario():
        captures = {"one": [], "two": []}

        async def work(name):
            token = progress_sink.set(captures[name].append)
            try:
                report_progress("routing", "running", name)
                await asyncio.sleep(0)
                report_progress("routing", "completed", name)
            finally:
                progress_sink.reset(token)

        await asyncio.gather(work("one"), work("two"))
        for name, events in captures.items():
            assert [event["label"] for event in events] == [name, name]
            assert [event["state"] for event in events] == ["running", "completed"]
        assert progress_sink.get() is None

    asyncio.run(scenario())


def test_invalid_snapshot_closes_the_storage_stage(news_client):
    client, _, _ = news_client
    response = client.post(
        "/api/v1/query/stream",
        json={
            "question": "Tin tức FPT",
            "dataset_snapshot_id": "news-does-not-exist",
        },
    )
    events = frames(response.text)
    storage = [
        event["state"]
        for kind, event in events
        if kind == "progress" and event["stage"] == "news_storage"
    ]
    assert storage == ["running", "warning"]
    assert events[-1][1]["status"] == "insufficient_evidence"


def test_discovery_limits_are_visible_while_stored_evidence_is_used(
    news_client, monkeypatch, tmp_path
):
    from app.core.config import Settings

    client, _, _ = news_client
    settings = Settings(
        news_mode="live",
        news_retrieval="bm25",
        llm_enabled=False,
        ssi_live_enabled=False,
        news_artifact_dir=str(tmp_path / "artifacts"),
    )
    monkeypatch.setattr(news_query, "get_settings", lambda: settings)
    # This test checks discovery failure, not expiry of its October fixture.
    # A live replan uses the fixture clock just like the stored source corpus.
    from test_news_api import AS_OF
    planner = news_query.plan_news_query

    def fixture_plan(question, **kwargs):
        kwargs["context_as_of"] = kwargs.get("context_as_of") or AS_OF
        return planner(question, **kwargs)

    monkeypatch.setattr(news_query, "plan_news_query", fixture_plan)

    class LimitedCollector:
        async def collect(self, *args, **kwargs):
            return [], ["RSS discovery failed for an approved source."]

    monkeypatch.setattr(news_query, "collector", lambda *args: LimitedCollector())
    response = client.post(
        "/api/v1/query/stream",
        json={
            "question": "Tin FPT",
            "options": {"news_mode": "live"},
        },
    )
    events = frames(response.text)
    discovery = [
        event for kind, event in events if kind == "progress" and event["stage"] == "news_discovery"
    ]
    assert [event["state"] for event in discovery] == ["running", "warning"]
    assert discovery[-1]["counts"]["articles"] == 0
    assert events[-1][0] == "result"
    assert events[-1][1]["claims"], events[-1][1]
