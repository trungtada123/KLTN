"""Exercise owned HTTP orchestration with controlled Market and BCTC results."""

from contextlib import closing
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from app.api.v1 import query
from app.contexts.query.infrastructure import ai_query_runtime as runtime
from app.db.models import InstrumentRecord, MarketSymbolSyncRecord
from app.db.session import get_db
from test_ai_query_runtime import OTHER, ask, client, new_conversation  # noqa: F401
from test_market_return_dependency import QUESTION, _section


@pytest.mark.parametrize("scenario", ["winner", "tie", "missing_session", "missing_report", "market_outage"])
def test_dependency_http_keeps_market_result_and_binds_only_a_verified_winner(
    client, monkeypatch, scenario,
):
    browser, market, _ = client
    browser.app.state.ai_calendar_clock = lambda: datetime(2026, 11, 24, 9, tzinfo=UTC)
    settings = query.get_settings().model_copy(update={"query_mixed_financial_enabled": True})
    monkeypatch.setattr(query, "get_settings", lambda: settings)
    with closing(browser.app.dependency_overrides[get_db]()) as sessions:
        db = next(sessions)
        for ticker in ("FPT", "HPG"):
            db.add(InstrumentRecord(
                id=ticker, ticker=ticker, exchange="HOSE", company_name=ticker, currency="VND",
                sector="General",
            ))
            db.add(MarketSymbolSyncRecord(instrument_id=ticker, quality={"asset_type": "Stock"}))
        db.commit()

    def report(ticker, scope, period_end):
        return {
            "document_id": f"{ticker}-{scope}-{period_end}", "ticker": ticker,
            "title": f"{ticker} report", "report_scope": scope, "period_end": period_end,
            "status": "ready",
        }

    catalog = [
        report("HPG", "consolidated", "2025-06-30"),
        report("FPT", "consolidated", "2025-12-31"),
        report("FPT", "separate", "2025-06-30"),
    ]
    if scenario != "missing_report":
        catalog.append(report("FPT", "consolidated", "2025-06-30"))
    reports = SimpleNamespace(
        enabled=True, unified_chat_enabled=True, ai_dialogue_enabled=False, _exact=None,
        catalog=lambda: {"documents": catalog},
    )
    browser.app.dependency_overrides[query._report_service] = lambda: reports

    market_calls, report_calls = [], []

    async def execute_market(task, **kwargs):
        market_calls.append(task.task_id)
        assert task.operation == "query" and "20/11" in task.interpreted_question
        assert kwargs["endpoint_contract"].candidates == ["FPT", "HPG"]
        if scenario == "market_outage":
            return {"status": "unavailable", "reason": "market_ai_unavailable"}
        result = _section()
        table = result["market_query"]
        table["columns"] = [
            {"name": "ticker", "kind": "text", "description": "Mã"},
            {"name": "session_day", "kind": "date", "description": "Ngày phiên"},
            {"name": "price", "kind": "number", "description": "Giá đóng cửa", "unit": "đồng"},
            {"name": "currency", "kind": "text", "description": "Tiền tệ"},
            {"name": "basis", "kind": "text", "description": "Điều chỉnh"},
            {"name": "timeframe", "kind": "text", "description": "Khung"},
        ]
        if scenario == "tie":
            table["rows"][1]["price"] = "45900"
        elif scenario == "missing_session":
            table["rows"].pop()
            table["row_count"] = 3
        return result

    def executor(*_args, **_kwargs):
        async def execute_report(task, dependencies):
            report_calls.append(task)
            assert not dependencies
            assert [entity.ticker for entity in task.entities] == ["FPT"]
            assert task.constraints.scope == "consolidated"
            assert task.time_scope.date == date(2025, 6, 30)
            expected_document = None if scenario == "tie" else "FPT-consolidated-2025-06-30"
            assert task.constraints.document_id == expected_document
            assert task.metrics == ["tiền và tương đương tiền"]
            return {
                "status": "complete", "answer": "Tiền và tương đương tiền là 100 đồng.",
                "verified_numeric": {"source_id": "verified-cell", "value": "100", "unit": "vnd"},
            }
        return execute_report

    async def unexpected_planner(*_args, **_kwargs):
        raise AssertionError("This literal dependency should keep its verified selector.")

    monkeypatch.setattr(market, "execute", execute_market)
    monkeypatch.setattr(runtime, "FinancialTaskExecutor", executor)
    monkeypatch.setattr(runtime, "interpret_question", unexpected_planner)

    conversation = new_conversation(browser)
    response = ask(browser, conversation, QUESTION)
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(market_calls) == 1
    market_result, report_result = body["sections"]
    assert market_result["service"] == "market"
    if scenario == "market_outage":
        assert market_result["status"] == "unavailable"
        assert report_result["source_status"] == "not_queried"
        assert "Chưa truy vấn BCTC" in report_result["answer"]
        assert report_calls == []
        return
    assert market_result["status"] == ("partial" if scenario == "missing_session" else "complete")
    assert len(market_result["market_query"]["rows"]) == (3 if scenario == "missing_session" else 4)
    assert report_result["service"] == "financial"
    proof = report_result["market_dependency"]
    if scenario == "winner":
        assert len(report_calls) == 1
        assert proof["winner"] == "FPT" and proof["timeframe"] == "1D"
        assert "4,11%" in market_result["answer"] and "2,00%" in market_result["answer"]
        assert report_result["status"] == "complete"
        assert report_result["verified_numeric"]["source_id"] == "verified-cell"
    else:
        assert report_calls == []
        assert report_result["source_status"] == "not_queried"
        assert body["status"] == "partial"
        expected = {
            "tie": ("market_return_tie", "đồng hạng"),
            "missing_session": ("market_return_incomplete", "đủ giá đúng phiên"),
            "missing_report": ("winner_report_unavailable", "FPT đúng kỳ và phạm vi"),
        }[scenario]
        assert proof["reason"] == expected[0]
        assert expected[1] in report_result["answer"]
    if scenario == "tie":
        clarification = body["clarification"]
        assert [option["value"] for option in clarification["options"]] == ["FPT", "HPG"]
        assert clarification["supported_option_indices"] == [0, 1]
        assert [task["service"] for task in body["query_plan"]["tasks"]] == ["financial"]
        options = {"plan_followup": {"turn_id": body["turn_id"], "option_index": 0}}
        assert ask(browser, conversation, "FPT", owner=OTHER, options=options).status_code == 404
        assert ask(browser, conversation, "VCB", options=options).status_code == 409
        assert report_calls == []
        resolved = ask(browser, conversation, "FPT", options=options)
        assert resolved.status_code == 200, resolved.text
        assert resolved.json()["sections"][0]["verified_numeric"]["source_id"] == "verified-cell"
        assert len(market_calls) == len(report_calls) == 1
