"""Actual HTTP flag/rollback routing; executor responses are simulated."""

import json

import pytest
from app.api.v1 import query
from test_ai_query_runtime import OWNER, ask, client, new_conversation  # noqa: F401


@pytest.mark.parametrize("mode", ["legacy", "shadow"])
@pytest.mark.parametrize("stream", [False, True])
def test_configuration_rollback_uses_ordinary_path_and_keeps_owned_history(
    client,
    monkeypatch,
    mode,
    stream,  # noqa: F811
):
    browser, market, interpreted = client
    settings = query.get_settings()
    settings.query_router_mode = mode
    settings.market_query_engine = "legacy"
    ordinary = []

    async def legacy(request, *args, **kwargs):
        ordinary.append(request.question)
        return query.QueryResponse(
            trace_id="tr_rollback",
            status="success",
            answer="Dữ liệu đối chứng của luồng cũ.",
            claims=[],
            warnings=[],
            dataset_snapshot_id="fixture-rollback",
        )

    async def forbidden(*args, **kwargs):
        raise AssertionError("Rollback must not enter the AI plan executor")

    monkeypatch.setattr(query, "_execute_query", legacy)
    monkeypatch.setattr(query, "_execute_owned_plan", forbidden)
    conversation = new_conversation(browser)
    if stream:
        from uuid import uuid4

        response = browser.post(
            "/api/v1/query/stream",
            headers={"X-Conversation-Key": OWNER},
            json={
                "question": "giá Alpha",
                "conversation_id": conversation,
                "client_turn_id": str(uuid4()),
            },
        )
        assert response.status_code == 200
        final = response.text.split("event: result\ndata: ", 1)[1].split("\n\n", 1)[0]
        body = json.loads(final)
    else:
        response = ask(browser, conversation, "giá Alpha")
        assert response.status_code == 200
        body = response.json()
    assert body["answer"] == "Dữ liệu đối chứng của luồng cũ."
    assert ordinary == ["giá Alpha"] and not market.calls and not interpreted
    history = browser.get(
        "/api/v1/conversations/" + conversation, headers={"X-Conversation-Key": OWNER}
    )
    assert any(turn.get("response") == body for turn in history.json()["turns"])


def test_partial_flag_change_reports_configuration_error_without_running_executor(client):  # noqa: F811
    browser, market, interpreted = client
    query.get_settings().market_query_engine = "legacy"
    response = ask(browser, new_conversation(browser), "giá Alpha")
    assert response.status_code == 503
    assert "Text-to-SQL" in response.json()["detail"]
    assert not market.calls and not interpreted
