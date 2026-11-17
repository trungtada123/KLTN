"""News answers retain material source limits while diagnostics stay structured."""

from types import SimpleNamespace

import pytest
from app.api.v1 import news_query, query
from app.core.config import Settings
from sqlalchemy import event
from sqlalchemy.orm import Session
from test_news_api import AS_OF
from test_news_api import news_client as news_client


def configure(monkeypatch, mode="live"):
    settings = Settings(
        _env_file=None,
        news_mode=mode,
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
    response = client.post("/api/v1/query", json={"question": "Tin mới FPT có gì?"})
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
    response = client.post("/api/v1/query", json={"question": "Tin mới FPT có gì?"})
    data = response.json()
    assert response.status_code == 200 and data["claims"]
    assert "Chưa cập nhật được tin mới nhất" in data["answer"]
    assert "kết quả dựa trên kho đã lưu" in data["answer"]
    assert "news_discovery_unavailable" in data["warnings"]
    assert "Cách tổng hợp" not in data["answer"]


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
