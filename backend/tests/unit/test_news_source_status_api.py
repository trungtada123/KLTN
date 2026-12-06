"""News answers retain material source limits while diagnostics stay structured."""

from types import SimpleNamespace

import pytest
from app.api.v1 import news_query, query
from app.contexts.query.application.news_routing import bounded_news_plan
from app.contexts.query.infrastructure import ai_query_runtime as runtime
from app.core.config import Settings
from sqlalchemy import event
from sqlalchemy.orm import Session
from test_news_api import AS_OF
from test_news_api import news_client as news_client


def configure(monkeypatch, mode="live"):
    settings = Settings(
        _env_file=None,
        news_mode=mode,
        news_retrieval="bm25",
        llm_enabled=False,
        ssi_live_enabled=False,
        news_artifact_dir=".runtime/test-news-source-status",
    )
    monkeypatch.setattr(news_query, "get_settings", lambda: settings)
    monkeypatch.setattr(query, "get_settings", lambda: settings)
    monkeypatch.setattr(query.gemini_text_to_sql, "enabled", lambda: False)
    planner = news_query.plan_news_query

    def pinned(question, **kwargs):
        kwargs["context_as_of"] = kwargs.get("context_as_of") or AS_OF
        return planner(question, **kwargs)

    monkeypatch.setattr(news_query, "plan_news_query", pinned)


@pytest.mark.parametrize(
    "warning,phrase",
    [
        ("RSS discovery failed for Vietstock.", "Chưa kiểm tra đầy đủ tin mới nhất"),
        (
            "Some articles have no verified publisher publication date; the date remains unknown.",
            None,
        ),
    ],
)
def test_live_warning_classification_preserves_real_saved_evidence(
    news_client,
    monkeypatch,
    warning,
    phrase,
):
    client, _, _ = news_client
    configure(monkeypatch)

    async def collect(*args, **kwargs):
        return [], [warning]

    monkeypatch.setattr(news_query, "collector", lambda *_args: SimpleNamespace(collect=collect))
    response = client.post(
        "/api/v1/query",
        json={"question": "Tin mới FPT có gì?", "options": {"news_mode": "live"}},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["claims"]
    if phrase:
        assert phrase in data["answer"]
    else:
        assert "Một số nguồn chưa đọc được" not in data["answer"]
    assert "Không có bài mới" not in data["answer"]
    assert warning in data["warnings"]
    assert "phiên bản bài được dẫn vừa thu nhận" not in data["answer"]


def test_discovery_timeout_reports_acquisition_failure_without_losing_saved_sources(
    news_client,
    monkeypatch,
):
    client, _, _ = news_client
    configure(monkeypatch)

    async def timeout(*args, **kwargs):
        raise TimeoutError

    monkeypatch.setattr(news_query, "collector", lambda *_args: SimpleNamespace(collect=timeout))
    response = client.post(
        "/api/v1/query",
        json={"question": "Tin mới FPT có gì?", "options": {"news_mode": "live"}},
    )
    data = response.json()
    assert response.status_code == 200 and data["claims"]
    assert "Chưa cập nhật được tin mới nhất" in data["answer"]
    assert "kết quả dựa trên kho đã lưu" in data["answer"]
    assert "news_discovery_unavailable" in data["warnings"]
    assert "Cách tổng hợp" not in data["answer"]


def _configure_owned_news(client, monkeypatch, tmp_path, *, mode="live"):
    configure(monkeypatch, mode=mode)
    settings = query.get_settings().model_copy(update={
        "query_router_mode": "ai",
        "market_query_engine": "text_to_sql",
        "market_data_mode": "fixture",
        "query_synthesis_enabled": True,
        "news_artifact_dir": str(tmp_path),
    })
    monkeypatch.setattr(news_query, "get_settings", lambda: settings)
    monkeypatch.setattr(query, "get_settings", lambda: settings)
    monkeypatch.setattr(client.app.state, "ai_calendar_clock", lambda: AS_OF, raising=False)


def _ask_owned_news(client, question):
    headers = {"X-Conversation-Key": "news_fallback_test_" + "a" * 32}
    conversation = client.post("/api/v1/conversations", json={}, headers=headers)
    assert conversation.status_code == 200
    return client.post(
        "/api/v1/query",
        json={"question": question, "conversation_id": conversation.json()["id"]},
        headers=headers,
    )


def test_news_route_keeps_saved_evidence_when_planner_and_discovery_fail(
    news_client, monkeypatch, tmp_path,
):
    client, _, _ = news_client
    _configure_owned_news(client, monkeypatch, tmp_path)

    async def unavailable(*args, **kwargs):
        raise runtime.GeminiUnavailable("Controlled upstream failure", status_code=503)

    async def timeout(*args, **kwargs):
        raise TimeoutError

    monkeypatch.setattr(runtime, "interpret_question", unavailable)
    monkeypatch.setattr(news_query, "collector", lambda *_args: SimpleNamespace(collect=timeout))
    response = _ask_owned_news(
        client, "Trong 72 giờ qua có tin gì của FPT không? Tìm thêm trên web.",
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["status"] == "partial"
    assert {"news_planner_fallback", "news_discovery_unavailable"} <= set(data["warnings"])
    [section] = data["sections"]
    assert section["_news_discovery"]["attempted"] is True
    assert section["_news_discovery"]["effective_mode"] == "live"
    assert section["claims"][0]["evidence"][0]["source_url"] == "https://cafef.vn/test-news.html"
    assert "kết quả dựa trên kho đã lưu" in data["answer"]


def test_standalone_news_preserves_the_domain_answer_without_a_second_editor(
    news_client, monkeypatch, tmp_path,
):
    client, _, _ = news_client
    _configure_owned_news(client, monkeypatch, tmp_path, mode="snapshot")

    async def interpret(question, context, *_args):
        return bounded_news_plan(question, context, as_of=AS_OF, default_mode="snapshot")

    async def duplicate_editor(*_args, **_kwargs):
        pytest.fail("A verified single News section needs no cross-section editor")

    monkeypatch.setattr(runtime, "interpret_question", interpret)
    monkeypatch.setattr(runtime, "synthesize_answer", duplicate_editor)
    response = _ask_owned_news(client, "Chỉ xem kho tin đã lưu. FPT có tin gì?")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["status"] == "success"
    [section] = data["sections"]
    assert section["status"] == "complete"
    assert data["answer"] == section["answer"]
    assert data["claims"][0]["evidence"][0]["source_url"] == "https://cafef.vn/test-news.html"


def test_news_snapshot_transaction_is_committed_before_waiting_for_ranker(news_client, monkeypatch):
    client, _, engine = news_client
    configure(monkeypatch, mode="snapshot")
    settings = news_query.get_settings().model_copy(update={"news_llm_ranking": True})
    monkeypatch.setattr(news_query, "get_settings", lambda: settings)
    monkeypatch.setattr(query.gemini_text_to_sql, "enabled", lambda: True)
    committed = []

    def mark_commit(session):
        if session.get_bind() is engine:
            committed.append(True)

    async def rank(_query, _documents, ranker, *_args, **_kwargs):
        assert committed, "Snapshot writes must be visible before ranking awaits the provider"
        return ranker, []

    monkeypatch.setattr(news_query, "prepare_news_ranker", rank)
    event.listen(Session, "after_commit", mark_commit)
    try:
        response = client.post("/api/v1/query", json={"question": "Tin FPT có gì?"})
        assert response.status_code == 200 and response.json()["claims"]
    finally:
        event.remove(Session, "after_commit", mark_commit)


@pytest.mark.parametrize("historical", [False, True])
def test_saved_or_pinned_request_displays_effective_mode_and_never_collects(
    news_client,
    monkeypatch,
    historical,
):
    client, snapshot, _ = news_client
    configure(monkeypatch)

    def forbidden(*args):
        pytest.fail("Stored/pinned query must not construct a web collector")

    monkeypatch.setattr(news_query, "collector", forbidden)
    body = {"question": "Tin FPT có gì?", "options": {"news_mode": "snapshot"}}
    if historical:
        body.update(dataset_snapshot_id=snapshot, options={"news_mode": "live"})
    response = client.post("/api/v1/query", json=body)
    assert response.status_code == 200
    data = response.json()
    assert data["claims"]
    assert ("Dữ liệu tại mốc bạn chọn" if historical else "Theo tin đã lưu trong kho") in data["answer"]
