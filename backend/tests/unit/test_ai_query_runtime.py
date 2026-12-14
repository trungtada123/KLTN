"""Actual HTTP/SQLite state and ACL tests; planner/Market are simulated here."""

import asyncio
import json
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from app.api.v1 import conversations, news_query, query, traces
from app.api.v1.credentials import request_vault
from app.contexts.query.application.plan_continuation import InvalidPlanChoice, apply_plan_choice
from app.contexts.query.application.query_plan import QueryPlan
from app.contexts.query.infrastructure import ai_query_runtime as runtime
from app.core import operations_status
from app.core.config import Settings
from app.db.models import Base, DatasetSnapshotRecord, InstrumentRecord
from app.db.session import get_db
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

OWNER = "owner_a_" + "a" * 40
OTHER = "owner_b_" + "b" * 40


def market_task(ticker="AAA"):
    return {
        "task_id": "market1",
        "service": "market",
        "operation": "quote",
        "interpreted_question": "Giá đóng cửa " + ticker,
        "entities": [{"mention": ticker, "ticker": ticker, "entity_id": ticker}],
        "metrics": ["price_bars.close"],
        "time_scope": {"kind": "latest_available"},
        "quote_kind": "daily_close",
    }


def plan(question, *, clarify=False):
    task = market_task()
    data = {"original_question": question, "action": "execute", "tasks": [task]}
    if clarify:
        task["entities"] = []
        task["missing_fields"] = ["entity"]
        data.update(
            action="clarify",
            clarification={
                "fields": ["entity"],
                "question": "Bạn muốn xem công ty nào?",
                "task_ids": ["market1"],
                "options": [{"label": "Alpha", "value": "AAA"}],
            },
        )
    return QueryPlan.model_validate(data)


class Market:
    def __init__(self):
        self.calls, self.closed = [], 0

    async def execute(self, task, **kwargs):
        self.calls.append(task)
        return {
            "status": "complete",
            "market": {
                "status": "COMPLETE",
                "entities": {
                    task.entities[0].ticker: {
                        "status": "ANSWERABLE",
                        "value": Decimal("12345.67"),
                        "sample_count": 1,
                        "inputs": [{"date": "2026-11-06", "value": Decimal("12345.67")}],
                    }
                },
            },
            "sql_trace": {"raw_sql": "SELECT ticker,date,value FROM scoped_price"},
            "source_update": {"mode": "fixed_source_replay"},
        }

    async def close(self):
        self.closed += 1


@pytest.fixture
def client(monkeypatch, request):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(
            InstrumentRecord(
                id="instrument-a",
                ticker="AAA",
                exchange="HOSE",
                company_name="Alpha",
                currency="VND",
                sector="General",
            )
        )
        db.commit()
    settings = Settings(
        query_router_mode="ai",
        market_query_engine="text_to_sql",
        ssi_live_enabled=False,
        financial_reports_enabled=False,
        # Keep these HTTP orchestration tests deterministic and offline.
        news_llm_ranking=False,
        query_synthesis_enabled=getattr(request, "param", False),
    )
    monkeypatch.setattr(query, "get_settings", lambda: settings)
    calls = []

    async def interpret(question, context, user_id, gateway):
        calls.append((question, context))
        return plan(question, clarify=question == "giá bao nhiêu")

    monkeypatch.setattr(runtime, "interpret_question", interpret)
    app = FastAPI()
    app.include_router(query.router, prefix="/api/v1")
    app.include_router(conversations.router, prefix="/api/v1")
    app.include_router(traces.router, prefix="/api/v1")
    market = Market()
    app.state.ai_market_service_factory = lambda _provider: market
    app.state.ai_calendar_clock = lambda: datetime(2026, 11, 8, 12, tzinfo=UTC)

    def sessions():
        with Session(engine, expire_on_commit=False) as db:
            yield db

    app.dependency_overrides[get_db] = sessions
    app.dependency_overrides[request_vault] = lambda: object()
    app.dependency_overrides[query._report_service] = lambda: None
    with TestClient(app) as browser:
        yield browser, market, calls
    engine.dispose()


def new_conversation(browser):
    response = browser.post("/api/v1/conversations", headers={"X-Conversation-Key": OWNER}, json={})
    assert response.status_code == 200
    return response.json()["id"]


def ask(browser, conversation, question, *, client_id=None, options=None, owner=OWNER):
    return browser.post(
        "/api/v1/query",
        headers={"X-Conversation-Key": owner},
        json={
            "question": question,
            "conversation_id": conversation,
            "client_turn_id": client_id or str(uuid4()),
            "options": options or {},
        },
    )


def test_planner_503_emits_only_operator_metadata(client, monkeypatch, tmp_path):
    browser, _market, _calls = client
    settings = Settings(_env_file=None, operations_status_dir=tmp_path)
    monkeypatch.setattr(operations_status, "get_settings", lambda: settings)
    monkeypatch.setattr(operations_status, "_pending", {})

    async def failed_planner(*_args):
        raise runtime.GeminiUnavailable(
            "provider-body-not-for-admin", reason="provider_unavailable", status_code=503,
        )

    monkeypatch.setattr(runtime, "interpret_question", failed_planner)
    result = ask(browser, new_conversation(browser), "QA-only private question")
    assert result.status_code == 200
    assert "ai_query_planner_unavailable" in result.json()["warnings"]
    report = operations_status._pending["routing"]
    assert report["status"] == "failed" and report["http_status"] == 503
    assert report["error_code"] == "provider_unavailable"
    assert report["model"].startswith("gemini-")
    assert "private" not in str(report) and "provider-body" not in str(report)


def test_http_runs_typed_market_once_and_preserves_private_history(client):
    browser, market, calls = client
    conversation, identity = new_conversation(browser), str(uuid4())
    response = ask(browser, conversation, "Giá Alpha", client_id=identity)
    assert response.status_code == 200, response.text
    assert "private" in response.headers["cache-control"]
    assert response.headers["vary"] == "Cookie, X-Conversation-Key"
    body = response.json()
    assert body["owner_scoped"] is True
    assert body["trace_id"].startswith("aq_")
    assert body["sections"][0]["market"]["entities"]["AAA"]["value"] == "12345.67"
    assert body["sections"][0]["sql_trace"]["raw_sql"].startswith("SELECT")
    assert "synthesis" not in body
    repeated = ask(browser, conversation, "Giá Alpha", client_id=identity)
    assert repeated.json() == body
    assert len(calls) == len(market.calls) == 1
    history = browser.get(
        f"/api/v1/conversations/{conversation}", headers={"X-Conversation-Key": OWNER}
    ).json()
    assert history["turns"][0]["response"]["query_plan"] == body["query_plan"]
    assert query.service.trace(body["trace_id"]) is None


@pytest.mark.parametrize("channel", ["web", "telegram"])
@pytest.mark.parametrize("force_refresh", [False, True])
def test_channel_refresh_option_reaches_executed_market_task(client, channel, force_refresh):
    browser, market, _ = client
    response = browser.post(
        "/api/v1/query", headers={"X-Conversation-Key": OWNER}, json={
            "question": "Giá đóng cửa Alpha", "channel": channel,
            "conversation_id": new_conversation(browser), "client_turn_id": str(uuid4()),
            "options": {"force_refresh": force_refresh},
        },
    )
    assert response.status_code == 200
    executed = market.calls[0]
    assert executed.constraints.refresh is force_refresh
    assert executed.metrics == ["price_bars.close"] and executed.quote_kind == "daily_close"
    recorded = response.json()["query_plan"]["tasks"][0]
    assert recorded["constraints"]["refresh"] is force_refresh


@pytest.mark.parametrize("restriction", ["as_of", "snapshot", "pinned", "saved", "task_snapshot"])
def test_channel_refresh_cannot_override_fixed_or_saved_source(client, monkeypatch, restriction):
    browser, market, _ = client
    data = {
        "question": "Giá đóng cửa Alpha", "channel": "telegram",
        "conversation_id": new_conversation(browser), "client_turn_id": str(uuid4()),
        "options": {"force_refresh": True},
    }
    if restriction == "as_of":
        data["context"] = {"as_of": "2026-11-06T10:00:00+00:00"}
    elif restriction == "snapshot":
        data["dataset_snapshot_id"] = "market-sql-fixed-source"
    elif restriction == "pinned":
        market.pinned_scope = object()
    else:
        async def interpret(question, context, user_id, gateway):
            result = plan(question)
            result.tasks[0].constraints.source_mode = (
                "saved" if restriction == "saved" else "snapshot"
            )
            return result

        monkeypatch.setattr(runtime, "interpret_question", interpret)
    response = browser.post("/api/v1/query", headers={"X-Conversation-Key": OWNER}, json=data)
    assert response.status_code == 200
    assert market.calls[0].constraints.refresh is False
    assert response.json()["query_plan"]["tasks"][0]["constraints"]["refresh"] is False


def test_main_market_dispatch_keeps_original_question_and_coalesces_metric_tasks():
    original = "So sánh giá, biên độ và khối lượng AAA trong 5 phiên"
    first = market_task()
    second = {**market_task(), "task_id": "volume", "metrics": ["price_bars.volume"]}
    source = QueryPlan.model_validate({"original_question": original, "action": "execute",
                                      "tasks": [first, second]})
    result = runtime.question_led_market_plan(source)
    assert len(result.tasks) == 1
    assert result.tasks[0].operation == "query"
    assert original in result.tasks[0].interpreted_question


def test_mixed_plan_does_not_send_private_financial_question_to_market_sql():
    source = QueryPlan.model_validate({"original_question": "Giá AAA và đọc PRIVATE_PDF_SENTINEL",
        "action": "execute", "tasks": [market_task(), {
            "task_id": "financial", "service": "financial", "operation": "lookup",
            "interpreted_question": "Đọc PRIVATE_PDF_SENTINEL", "metrics": ["revenue"],
        }]})
    result = runtime.question_led_market_plan(source)
    assert result.tasks[0].operation == "query"
    assert "PRIVATE_PDF_SENTINEL" not in result.tasks[0].interpreted_question


def test_telegram_refresh_keeps_question_led_sql_and_resolves_named_source_target(client, monkeypatch):
    browser, market, _ = client
    question = "Cập nhật giá đóng cửa phiên gần nhất của AAA"

    async def interpret(text, context, user_id, gateway):
        return QueryPlan.model_validate({
            "original_question": text,
            "action": "execute",
            "tasks": [{**market_task(), "operation": "query", "interpreted_question": text}],
        })

    monkeypatch.setattr(runtime, "interpret_question", interpret)
    response = browser.post(
        "/api/v1/query", headers={"X-Conversation-Key": OWNER}, json={
            "question": question, "channel": "telegram",
            "conversation_id": new_conversation(browser), "client_turn_id": str(uuid4()),
            "options": {"force_refresh": True},
        },
    )
    assert response.json()["status"] == "success", json.dumps(response.json())
    [execution] = market.calls
    assert execution.interpreted_question == question and execution.operation == "query"
    assert execution.constraints.refresh and execution.metrics == ["price_bars.close"]
    assert [entity.ticker for entity in execution.entities] == ["AAA"]


def test_latest_financial_answer_sends_top5_with_verified_amount_and_renders_one_card(
    client, monkeypatch,
):
    from types import SimpleNamespace

    browser, _market, calls = client
    report = SimpleNamespace(
        unified_chat_enabled=True, enabled=True, _exact=None,
        catalog=lambda: {"documents": [{
            "document_id": "report-a", "ticker": "AAA", "title": "Báo cáo AAA",
        }]},
    )
    browser.app.dependency_overrides[query._report_service] = lambda: report
    passages = [
        {"source_id": f"chunk-{i}", "page": i, "quote": f"Đoạn nguồn {i}"}
        for i in range(1, 6)
    ]
    prompts = []

    async def interpret(question, context, user_id, gateway):
        calls.append(question)
        return QueryPlan.model_validate({
            "original_question": question, "action": "execute", "tasks": [{
                "task_id": "financial1", "service": "financial", "operation": "lookup",
                "interpreted_question": question, "entities": [{"mention": "AAA", "ticker": "AAA"}],
                "metrics": ["Tổng tài sản"], "time_scope": {"kind": "latest_available"},
            }],
        })

    def financial_executor(*args, **kwargs):
        async def run(task, _dependencies):
            return {
                "status": "complete", "answer": "Số liệu dự phòng.",
                "task": task.model_dump(mode="json"),
                "financial": {"answer": "Số liệu dự phòng.", "request_context": {
                    "period_notice": "Kỳ mới nhất trong kho.",
                }},
                "verified_numeric": {
                    "document_id": "report-a", "source_id": "cell-a", "ticker": "AAA",
                    "label": "Tổng tài sản", "value": "1234", "unit": "vnd",
                    "day": "2025-06-30", "page": 9,
                },
                "_financial_lookup_context": {
                    "passages": passages, "value": "0.001234", "unit": "million_vnd",
                },
            }
        return run

    async def generate(prompt, **kwargs):
        prompts.append(json.loads(prompt.splitlines()[-1]))
        return json.dumps({"paragraphs": [{"kind": "number", "refs": ["E1"]}]})

    monkeypatch.setattr(runtime, "FinancialTaskExecutor", financial_executor)
    monkeypatch.setattr(runtime, "interpret_question", interpret)
    monkeypatch.setattr(query.gemini_text_to_sql, "_allow", lambda *args, **kwargs: None)
    monkeypatch.setattr(query.gemini_text_to_sql, "_generate", generate)
    response = ask(browser, new_conversation(browser), "Tổng tài sản AAA là bao nhiêu?")
    body = response.json()

    assert response.status_code == 200 and body["status"] == "success"
    assert len(calls) == len(prompts) == 1
    assert list(prompts[0]["financial_context"].values()) == [passages]
    assert prompts[0]["evidence"][0]["value"] == "0.001234"
    [section] = body["sections"]
    assert "_financial_lookup_context" not in section and "synthesis" not in body
    assert section["verified_numeric"]["value"] == "1234"
    assert section["answer"] == body["answer"] == section["financial"]["answer"]
    assert "0,001234 triệu đồng" in body["answer"] and "Kỳ mới nhất" in body["answer"]


@pytest.mark.parametrize("failure", [None, "invalid_answer", "no_passages", "verified_answer"])
def test_ai_mode_writes_exact_financial_lookup_or_shows_evidence(client, monkeypatch, failure):
    from types import SimpleNamespace

    browser, _market, _calls = client
    passages = [{"page": 9, "quote": f"Đoạn nguồn {n}"} for n in range(1, 6)]
    settings = object()
    report = SimpleNamespace(
        enabled=True, unified_chat_enabled=True, ai_dialogue_enabled=True,
        settings=settings, _exact=None,
        catalog=lambda: {"documents": [{
            "document_id": "report-a", "ticker": "AAA", "title": "Báo cáo AAA",
        }]},
        _registered_passages=lambda *_args: [] if failure == "no_passages" else passages,
    )
    browser.app.dependency_overrides[query._report_service] = lambda: report
    question = "Tổng tài sản AAA tại 30/06/2025 là bao nhiêu?"
    calls = []

    async def interpret(text, *_args):
        calls.append(text)
        assert text == question
        return QueryPlan.model_validate({
            "original_question": text,
            "action": "execute",
            "tasks": [{
                "task_id": "financial1",
                "service": "financial",
                "operation": "lookup",
                "interpreted_question": question,
                "entities": [{"mention": "AAA", "ticker": "AAA", "entity_id": "AAA"}],
                "metrics": ["Tổng tài sản"],
                "constraints": {"table": "statement_of_financial_position"},
                "time_scope": {"kind": "date", "date": "2025-06-30"},
            }],
        })

    def financial_executor(*_args, defer_scalar_composition, **_kwargs):
        assert defer_scalar_composition

        async def execute(task, _dependencies):
            answer = ("Tổng tài sản AAA tại ngày 30/06/2025 là 1.234 đồng."
                      if failure == "verified_answer" else "Mẫu chưa được diễn đạt.")
            return {
                "status": "complete", "answer": answer,
                "task": task.model_dump(mode="json"),
                "financial": {
                    "answer": answer,
                    "citations": [{"source_id": "cell-a", "claim_text": "Mẫu cũ", "page": 9}],
                    **({"publication_validation": {"valid": True, "source_id": "cell-a"}}
                       if failure == "verified_answer" else {}),
                },
                "verified_numeric": {
                    "document_id": "report-a", "source_id": "cell-a", "ticker": "AAA",
                    "label": "Tổng tài sản", "value": "1234", "unit": "vnd",
                    "day": "2025-06-30", "page": 9,
                },
            }

        return execute

    def write(provider_settings, dialogue, facts, sources, *, timeout):
        assert failure not in {"no_passages", "verified_answer"}
        assert provider_settings is settings
        assert dialogue == [{"role": "user", "text": question}]
        assert facts["amount"] == "1.234" and facts["date"] == "30/06/2025"
        assert sources == passages and timeout > 0
        if failure == "invalid_answer":
            raise ValueError("rejected model output")
        return "Theo báo cáo AAA, tổng tài sản đến ngày 30/06/2025 là 1.234 đồng."

    monkeypatch.setattr(runtime, "interpret_question", interpret)
    monkeypatch.setattr(runtime, "FinancialTaskExecutor", financial_executor)
    monkeypatch.setattr(runtime.financial_ai_dialogue, "write_answer", write)
    response = ask(browser, new_conversation(browser), question)
    assert response.status_code == 200
    body = response.json()
    assert calls == [question] and "synthesis" not in body, body
    [section] = body["sections"]
    financial = section["financial"]
    assert financial["citations"][0]["source_id"] == "cell-a"
    assert financial["answer"] == body["answer"]
    if failure == "verified_answer":
        assert body["status"] == "success" and "1.234 đồng" in body["answer"]
        assert body["dataset_snapshot_id"] == "financial_report"
        assert "financial_stop" not in section
    elif failure:
        assert body["status"] == "partial" and "mở ô số đã xác minh" in body["answer"]
        assert section["financial_stop"] == "draft_unverified"
        assert financial["citations"][0]["claim_text"] == ""
        assert financial["request_context"]["answer_path"] == "verified_evidence_only"
        assert financial["verified_fact"]["source_id"] == "cell-a"
        assert financial["verified_fact"]["amount"] == "1.234"
    else:
        assert body["status"] == "success" and "1.234 đồng" in body["answer"]
        assert "financial_stop" not in section
        assert financial["ai_processing"] == {
            "interpretation": "gemini", "answer": "gemini", "pdf_passages": 5,
        }


def test_ambiguous_financial_scope_is_clarified_before_opening_a_pdf(client, monkeypatch):
    from types import SimpleNamespace

    browser, _market, _calls = client
    report = SimpleNamespace(
        enabled=True, unified_chat_enabled=True, ai_dialogue_enabled=False, _exact=None,
        catalog=lambda: {"documents": [
            {"document_id": scope, "ticker": "AAA", "title": title, "status": "ready",
             "report_scope": scope, "period_end": "2026-09-30"}
            for scope, title in (("separate", "AAA riêng"), ("consolidated", "AAA hợp nhất"))
        ]},
    )
    browser.app.dependency_overrides[query._report_service] = lambda: report
    question = "AAA còn bao nhiêu tiền vào cuối tháng 9/2026?"
    interpreted = []

    async def interpret(text, *_args):
        interpreted.append(text)
        return QueryPlan.model_validate({"original_question": text, "action": "execute", "tasks": [{
            "task_id": "lookup", "service": "financial", "operation": "lookup",
            "interpreted_question": "Tra báo cáo riêng AAA",
            "entities": [{"mention": "AAA", "ticker": "AAA", "entity_id": "AAA"}],
            "metrics": ["Tiền và các khoản tương đương tiền"],
            "time_scope": {"kind": "date", "date": "2026-09-30"},
            "constraints": {"document_id": "separate", "scope": "separate"},
        }]})

    executed = []

    def financial_executor(*_args, original_question, **_kwargs):
        async def execute(task, dependencies):
            executed.append((task.constraints.scope, task.time_scope.date.isoformat(), original_question))
            return {"status": "complete", "answer": "Kết quả đã xác minh."}

        return execute

    monkeypatch.setattr(runtime, "interpret_question", interpret)
    monkeypatch.setattr(runtime, "FinancialTaskExecutor", financial_executor)
    conversation = new_conversation(browser)
    started = ask(browser, conversation, question).json()
    assert started["status"] == "partial"
    assert started["clarification"]["supported_option_indices"] == [0, 1]
    assert executed == []

    selected = ask(browser, conversation, "Báo cáo hợp nhất", options={
        "plan_followup": {"turn_id": started["turn_id"], "option_index": 1},
    }).json()
    assert selected["status"] == "success"
    assert interpreted == [question]
    assert executed == [("consolidated", "2026-09-30", question)]


def test_complete_calculation_composes_once_without_rewriting_its_operand_answers(
    client, monkeypatch,
):
    from types import SimpleNamespace

    browser, _market, _calls = client
    report = SimpleNamespace(
        enabled=True, unified_chat_enabled=True, ai_dialogue_enabled=True, _exact=None,
        catalog=lambda: {"documents": [{
            "document_id": "report-a", "ticker": "AAA", "title": "Báo cáo AAA",
        }]},
    )
    browser.app.dependency_overrides[query._report_service] = lambda: report
    question = "Tổng tài sản AAA tại 30/06/2025 giảm bao nhiêu so với đầu năm?"
    lookup_ids = ("closing", "opening")
    dates = ("2025-06-30", "2025-01-01")
    entities = [{"mention": "AAA", "ticker": "AAA", "entity_id": "AAA"}]

    async def interpret(text, *_args):
        tasks = [{
            "task_id": identity, "service": "financial", "operation": "lookup",
            "interpreted_question": f"Tra tổng tài sản AAA ngày {day}.",
            "entities": entities, "metrics": ["Tổng tài sản"],
            "time_scope": {"kind": "date", "date": day},
        } for identity, day in zip(lookup_ids, dates, strict=True)]
        tasks.append({
            "task_id": "delta", "service": "financial", "operation": "calculate",
            "interpreted_question": text, "entities": entities,
            "parameters": {"formula": "subtract", "operands": lookup_ids},
            "depends_on": lookup_ids,
        })
        return QueryPlan.model_validate({
            "original_question": text, "action": "execute", "tasks": tasks,
        })

    def financial_executor(*_args, defer_scalar_composition, **_kwargs):
        assert defer_scalar_composition

        async def execute(task, dependencies):
            if task.operation == "calculate":
                inputs = [dependencies[identity] for identity in lookup_ids]
                return {
                    "status": "complete", "answer": "Chênh lệch là -60 đồng.",
                    "calculation": {
                        "formula": "subtract", "value": "-60", "unit": "vnd",
                        "operand_order": lookup_ids,
                        "operand_proofs": [section["verified_numeric"] for section in inputs],
                    },
                    "source_turns": [section["financial"] for section in inputs],
                }
            amount = "40" if task.task_id == "closing" else "100"
            day = task.time_scope.date.isoformat()
            source_id = f"cell-{task.task_id}"
            answer = f"Tổng tài sản AAA ngày {day} là {amount} đồng."
            return {
                "status": "complete", "answer": answer,
                "task": task.model_dump(mode="json"),
                "financial": {
                    "document_id": "report-a", "turn_id": task.task_id, "revision": 1,
                    "status": "draft", "answer": answer,
                    "citations": [{"source_id": source_id, "quote": amount, "page": 9}],
                },
                "verified_numeric": {
                    "kind": "pinned_exact_cell", "document_id": "report-a", "source_id": source_id,
                    "ticker": "AAA", "label": "Tổng tài sản", "value": amount, "unit": "vnd",
                    "day": day, "page": 9,
                },
            }

        return execute

    async def unexpected_composition(*_args, **_kwargs):
        pytest.fail("The completed calculation already uses these verified operands")

    calls = []

    async def generate(prompt, **_kwargs):
        calls.append(prompt)
        return json.dumps({"answer": "Tổng tài sản của AAA {result1} so với đầu năm."})

    monkeypatch.setattr(runtime, "interpret_question", interpret)
    monkeypatch.setattr(runtime, "FinancialTaskExecutor", financial_executor)
    monkeypatch.setattr(runtime, "_write_financial_lookup", unexpected_composition)
    monkeypatch.setattr(query.gemini_text_to_sql, "_generate", generate)
    response = ask(browser, new_conversation(browser), question)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "success"
    assert body["financial_summary"]["mode"] == "ai"
    assert body["answer"] == "Tổng tài sản của AAA giảm 60 đồng so với đầu năm."
    assert len(calls) == 1
    *lookups, calculated = body["sections"]
    assert all(section["status"] == "complete" for section in body["sections"])
    assert [section["verified_numeric"]["value"] for section in lookups] == ["40", "100"]
    assert [section["financial"]["citations"][0]["source_id"] for section in lookups] == [
        "cell-closing", "cell-opening",
    ]
    assert calculated["calculation"]["operand_proofs"] == [
        section["verified_numeric"] for section in lookups
    ]


@pytest.mark.parametrize("client", [True], indirect=True)
def test_synthesis_result_is_in_stream_and_owner_history(client, monkeypatch):
    browser, market, _ = client
    calls = []

    async def generate(prompt, **kwargs):
        calls.append(prompt)
        return json.dumps({"paragraphs": [{"kind": "number", "refs": ["E1"]}]})

    monkeypatch.setattr(query.gemini_text_to_sql, "_allow", lambda *args, **kwargs: None)
    monkeypatch.setattr(query.gemini_text_to_sql, "_generate", generate)
    conversation = new_conversation(browser)
    response = browser.post(
        "/api/v1/query/stream",
        headers={"X-Conversation-Key": OWNER},
        json={"question": "Giá Alpha", "conversation_id": conversation},
    )
    assert response.status_code == 200
    result = next(event for event in response.text.split("\n\n") if "event: result" in event)
    body = json.loads(result.split("data: ", 1)[1])
    assert "12.345,67" in body["synthesis"]["answer"]
    assert "2026-11-06" in calls[0]
    assert body["sections"][0]["market"]["entities"]["AAA"]["value"] == "12345.67"
    assert len(calls) == len(market.calls) == 1
    url = f"/api/v1/conversations/{conversation}"
    assert browser.get(url, headers={"X-Conversation-Key": OTHER}).status_code == 404
    history = browser.get(url, headers={"X-Conversation-Key": OWNER}).json()
    assert history["turns"][0]["response"]["synthesis"] == body["synthesis"]
    url = f"/api/v1/evidence/{body['trace_id']}"
    assert browser.get(url, headers={"X-Conversation-Key": OTHER}).status_code == 404
    evidence = browser.get(url, headers={"X-Conversation-Key": OWNER}).json()
    assert evidence["claims"] == body["claims"]
    url = f"/api/v1/traces/{body['trace_id']}"
    assert browser.get(url, headers={"X-Conversation-Key": OTHER}).status_code == 404
    trace = browser.get(url, headers={"X-Conversation-Key": OWNER}).json()
    assert trace["synthesis"] == body["synthesis"]
    assert trace["sections"] == body["sections"]


@pytest.mark.parametrize("client", [True], indirect=True)
def test_synthesis_failure_keeps_the_verified_sections_and_pending_choice(client, monkeypatch):
    browser, market, _ = client
    calls = []

    async def generate(*args, **kwargs):
        calls.append(1)
        raise TimeoutError

    monkeypatch.setattr(query.gemini_text_to_sql, "_allow", lambda *args, **kwargs: None)
    monkeypatch.setattr(query.gemini_text_to_sql, "_generate", generate)
    conversation = new_conversation(browser)
    first = ask(browser, conversation, "giá bao nhiêu").json()
    assert first["clarification"]["question"] == "Bạn muốn xem công ty nào?"
    assert not calls and not market.calls
    body = ask(browser, conversation, "Giá Alpha").json()
    assert body["status"] == "partial"
    assert body["sections"][0]["market"]["entities"]["AAA"]["value"] == "12345.67"
    assert "synthesis" not in body
    assert "query_synthesis_timeout" in body["warnings"]
    assert len(calls) == len(market.calls) == 1


@pytest.mark.parametrize("failure,warning", [
    (TimeoutError, "ai_query_planner_timeout"),
    (runtime.GeminiUnavailable, "ai_query_planner_unavailable"),
    (runtime.GeminiRateLimitError, "ai_query_planner_rate_limited"),
    (runtime.InterpretationError, "ai_query_plan_invalid"),
])
def test_planner_failure_reports_unprocessed_intent_without_dispatch(
    client, monkeypatch, failure, warning,
):
    browser, market, _ = client

    async def fail(*args, **kwargs):
        raise failure

    monkeypatch.setattr(runtime, "interpret_question", fail)
    conversation = new_conversation(browser)
    result = ask(browser, conversation, "Giá đóng cửa AAA là bao nhiêu?").json()
    assert result["status"] == "partial"
    assert result["dataset_snapshot_id"] == "not_queried"
    assert result["warnings"] == [warning]
    assert not market.calls

    conversation = new_conversation(browser)
    result = ask(browser, conversation, "Giải thích vì sao AAA biến động mạnh.").json()
    assert result["status"] == "partial"
    assert result["dataset_snapshot_id"] == "not_queried"
    assert "chưa truy vấn nguồn" in result["answer"].casefold()
    assert result["warnings"] == [warning]
    assert not market.calls


def test_mixed_question_timeout_does_not_guess_a_price_task(
    client, monkeypatch,
):
    browser, market, _ = client

    async def fail(*args, **kwargs):
        raise TimeoutError

    monkeypatch.setattr(runtime, "interpret_question", fail)
    result = ask(
        browser, new_conversation(browser),
        "Giá đóng cửa AAA là bao nhiêu? Giải thích tác động của lãi suất.",
    ).json()
    assert result["status"] == "partial"
    assert not result.get("sections") and not result["claims"]
    assert result["warnings"] == ["ai_query_planner_timeout"]
    assert not market.calls


@pytest.mark.parametrize("turn_limit, expected", [(5, "success"), (1, "partial")])
def test_query_planner_uses_the_turn_deadline(client, monkeypatch, turn_limit, expected):
    browser, market, _ = client
    settings = query.get_settings().model_copy(update={
        "gemini_pool_request_timeout_seconds": 1,
        "gemini_pool_turn_timeout_seconds": turn_limit,
    })
    monkeypatch.setattr(query, "get_settings", lambda: settings)

    async def analyze_after_two_calls(question, *_args):
        await asyncio.sleep(0.6)
        await asyncio.sleep(0.6)
        return plan(question)

    monkeypatch.setattr(runtime, "interpret_question", analyze_after_two_calls)
    response = ask(browser, new_conversation(browser), "Giá đóng cửa AAA là bao nhiêu?")
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == expected
    if expected == "success":
        assert len(market.calls) == 1
        assert "ai_query_planner_timeout" not in result["warnings"]
    else:
        assert not market.calls
        assert result["dataset_snapshot_id"] == "not_queried"
        assert result["warnings"] == ["ai_query_planner_timeout"]


@pytest.mark.parametrize(
    "question, ticker, source, unit",
    [
        (
            "Chỉ xem kho. Sau khi mua xong, Kokuyo nắm gián tiếp bao nhiêu phần trăm ở Thiên Long?",
            "TLG", "snapshot", None,
        ),
        (
            "Đợt Vinamilk hẹn trả cổ tức cuối tháng 11/2026, mỗi cổ được mấy đồng?",
            "VNM", "snapshot", None,
        ),
        ("Tìm trên web xem tin FPT trong 48 giờ qua", "FPT", "live", "hours"),
        (
            "FPT có tin kinh doanh gì đáng chú ý trong 48 giờ qua? Tìm thêm trên web, "
            "ghi ngày đăng và dẫn link từng bài. Nếu không cập nhật được, nói rõ phần nào đã kiểm được.",
            "FPT", "live", "hours",
        ),
    ],
)
def test_planner_outage_dispatches_only_literal_news_scope(
    client, monkeypatch, question, ticker, source, unit,
):
    browser, market, _ = client
    seen = []

    async def unavailable(*args, **kwargs):
        raise runtime.GeminiUnavailable

    async def answer(
        request, db, user_id, *, planned_query, force_refresh=False, ranking_question=None,
    ):
        seen.append(planned_query)
        return {
            "status": "insufficient_evidence", "answer": "Đã tìm.", "warnings": [], "claims": [],
            "dataset_snapshot_id": "checked-news",
        }

    monkeypatch.setattr(runtime, "interpret_question", unavailable)
    monkeypatch.setattr(news_query, "answer_news_request", answer)
    body = ask(
        browser, new_conversation(browser), question,
        options={"news_mode": source} if ticker == "VNM" else {},
    ).json()
    assert body["query_plan"]["tasks"][0]["time_scope"]["unit"] == unit
    assert body["dataset_snapshot_id"] == "checked-news"
    assert "news_planner_fallback" in body["warnings"]
    assert len(seen) == 1 and seen[0].tickers == [ticker] and seen[0].mode == source
    if unit == "hours":
        assert seen[0].window_end - seen[0].window_start == timedelta(hours=48)
    assert not market.calls


@pytest.mark.parametrize("scenario", [
    "complete", "planner_503", "planner_invalid", "wrong_period", "wrong_metric", "wrong_scope",
    "missing_cell", "flag_disabled",
])
def test_independent_financial_expression_and_saved_news_use_separate_source_contexts(
    client, monkeypatch, scenario,
):
    from types import SimpleNamespace

    from test_query_recovery import INDEPENDENT_FINANCIAL_NEWS_QUESTION

    browser, market, calls = client
    settings = query.get_settings().model_copy(update={
        "query_mixed_financial_enabled": scenario != "flag_disabled",
    })
    monkeypatch.setattr(query, "get_settings", lambda: settings)
    report = SimpleNamespace(
        enabled=True, unified_chat_enabled=True, ai_dialogue_enabled=True, _exact=None,
        catalog=lambda: {"documents": [{
            "document_id": "report-a", "ticker": "AAA", "period_end": "2025-06-30",
            "title": "AAA · Báo cáo riêng 6 tháng 2025", "report_scope": "separate", "status": "ready",
        }]},
    )
    browser.app.dependency_overrides[query._report_service] = lambda: report
    question = INDEPENDENT_FINANCIAL_NEWS_QUESTION.replace("HPG", "AAA")
    finance_questions, archived, planning_calls = [], [], []

    async def generate(prompt, **_kwargs):
        if "INPUT_DATA_JSON" not in prompt:
            return json.dumps({"answer": "Biên lợi nhuận gộp là {result1}."})
        payload = json.loads(prompt.split("\nINPUT_DATA_JSON:\n", 1)[1])
        assert "tính biên lợi nhuận gộp" in payload["question"] and "08/04/2025" not in payload["question"]
        planning_calls.append(payload)
        if scenario == "planner_503":
            raise runtime.GeminiUnavailable("Gemini unavailable", status_code=503)
        if scenario == "planner_invalid":
            return json.dumps({"version": "finagent-query-plan-v1", "action": "execute", "tasks": [None] * 5})
        period = "2024-01-01/2024-06-30" if scenario == "wrong_period" else "2025-01-01/2025-06-30"
        sales = "Doanh thu thuần bán hàng và cung cấp dịch vụ" if scenario == "wrong_metric" else "Doanh thu thuần về cung cấp dịch vụ"
        scope = "consolidated" if scenario == "wrong_scope" else "separate"
        return json.dumps({"scope": scope, "expression": {
            "inputs": [{"id": key, "metric": metric, "period": period}
                       for key, metric in (("sales", sales), ("cost", "Giá vốn"))],
            "steps": [{"id": "gross", "op": "subtract", "args": ["sales", "cost"]},
                      {"id": "margin", "op": "percent_of_total", "args": ["gross", "sales"]}],
            "result": "margin", "result_unit": "percent",
        }})

    def executor(*_args, original_question, **_kwargs):
        async def run(task, _dependencies):
            finance_questions.append(original_question)
            assert "08/04/2025" not in original_question
            assert task.constraints.scope == "separate" and task.constraints.document_id == "report-a"
            if scenario == "missing_cell":
                return {"status": "source_limited", "answer": "Chưa xác minh được ô giá vốn."}
            proofs = [
                {"input_id": key, "label": label, "document_id": "report-a", "source_id": f"cell-{key}",
                 "unit": "vnd", "value": value, "page": 9}
                for key, label, value in (("sales", "Doanh thu", "177661419641"), ("cost", "Giá vốn", "126525372761"))
            ]
            return {"status": "complete", "answer": "28,78%", "calculation": {
                "formula": "expression", "value": "28.78286517", "unit": "percent", "result": "margin",
                "steps": [step.model_dump() for step in task.expression.steps], "operand_proofs": proofs,
            }}
        return run

    async def answer_news(
        request, _db, _user_id, *, planned_query, force_refresh=False, ranking_question=None,
    ):
        archived.append(planned_query)
        assert "6 tháng" not in request.question
        return {"status": "success", "answer": "Bài cổ tức đã lưu.", "warnings": [], "claims": []}

    async def keep_news(_query, result, *_args, **_kwargs):
        return result

    monkeypatch.setattr(runtime, "FinancialTaskExecutor", executor)
    monkeypatch.setattr(query.gemini_text_to_sql, "_allow", lambda *args, **kwargs: None)
    monkeypatch.setattr(query.gemini_text_to_sql, "_generate", generate)
    monkeypatch.setattr(news_query, "answer_news_request", answer_news)
    monkeypatch.setattr(runtime, "synthesize_news_result", keep_news)
    body = ask(browser, new_conversation(browser), question, options={"news_mode": "live"}).json()
    if scenario == "flag_disabled":
        assert calls and calls[0][0] == question
        assert not archived and not finance_questions
        return
    assert not calls and not market.calls
    assert body["query_plan"]["original_question"] == question
    assert [task["service"] for task in body["query_plan"]["tasks"]] == ["financial", "news"]
    assert len(archived) == 1 and archived[0].mode == "snapshot" and archived[0].requested_day == date(2025, 4, 8)
    assert archived[0].tickers == ["AAA"] and "Bài cổ tức đã lưu." in body["answer"]
    if scenario == "complete":
        assert body["status"] == "success"
        assert all(text in body["answer"] for text in ("28,78%", "177.661.419.641", "126.525.372.761"))
    else:
        assert body["status"] == "partial"
        if scenario in {"planner_503", "planner_invalid", "wrong_period", "wrong_metric", "wrong_scope"}:
            assert "phần báo cáo tài chính chưa được truy vấn" in body["answer"].lower()
            assert not finance_questions
            if scenario != "planner_503":
                assert len(planning_calls) == 2 and "plan_correction" in planning_calls[1]
                assert "ai_query_plan_invalid" in body["warnings"]
        else:
            assert finance_questions and "Chưa xác minh được ô giá vốn." in body["answer"]


@pytest.mark.parametrize("scenario", ["verified", "missing_news", "unverified_pdf", "linked", "dropped_metric"])
@pytest.mark.parametrize("client", [True], indirect=True)
def test_optional_editor_keeps_verified_independent_financial_and_news_answers(client, monkeypatch, scenario):
    from types import SimpleNamespace

    browser, market, _ = client
    settings = query.get_settings().model_copy(update={"query_mixed_financial_enabled": True})
    monkeypatch.setattr(query, "get_settings", lambda: settings)
    report = SimpleNamespace(
        enabled=True, unified_chat_enabled=True, ai_dialogue_enabled=True, _exact=None,
        catalog=lambda: {"documents": [{
            "document_id": "report-a", "ticker": "AAA", "period_end": "2025-06-30",
            "title": "AAA · Báo cáo riêng 6 tháng 2025", "report_scope": "separate", "status": "ready",
        }]},
    )
    browser.app.dependency_overrides[query._report_service] = lambda: report
    finance = "Theo BCTC riêng AAA 6 tháng đầu 2025, tiền và các khoản tương đương tiền tại 30/06/2025 là bao nhiêu?"
    if scenario == "dropped_metric":
        finance = finance.replace("tại 30/06/2025 là", "và nợ vay tại 30/06/2025 lần lượt là")
    archive = "Chỉ xem kho tin đã lưu, tìm bài về cổ tức AAA đăng ngày 08/04/2025 và dẫn link gốc."
    question = f"{finance} {archive}"
    if scenario == "linked":
        question += " Từ hai thông tin, rút ra nhận xét chung."
    source_url = "https://example.test/dividend"
    calls = []

    async def interpret(text, *_args):
        assert text == question
        return QueryPlan(original_question=text, action="execute", tasks=[{
            "task_id": "financial", "service": "financial", "operation": "lookup", "interpreted_question": finance,
            "entities": [{"mention": "AAA", "ticker": "AAA"}], "metrics": ["Tiền và các khoản tương đương tiền"],
            "time_scope": {"kind": "date", "date": "2025-06-30"},
            "constraints": {"scope": "separate", "document_id": "report-a"},
        }, {
            "task_id": "news", "service": "news", "operation": "latest", "interpreted_question": archive,
            "entities": [{"mention": "AAA", "ticker": "AAA"}], "time_scope": {"kind": "date", "date": "2025-04-08"},
            "constraints": {"source_mode": "saved"},
        }])

    def executor(*_args, **_kwargs):
        async def run(task, _dependencies):
            if scenario == "unverified_pdf":
                return {"status": "complete", "answer": "Có đoạn tham chiếu PDF."}
            answer = "Tiền và các khoản tương đương tiền là 1.234 đồng."
            return {"status": "complete", "answer": answer,
                    "verified_numeric": {"value": "1234", "unit": "vnd", "scope": "separate", "source_id": "cash"},
                    "financial": {"answer": answer, "citations": [{"source_id": "cash", "page": 7}],
                                  "publication_validation": {"valid": True, "source_id": "cash"}}}
        return run

    async def answer_news(
        _request, _db, _user_id, *, planned_query, force_refresh=False, ranking_question=None,
    ):
        assert planned_query.mode == "snapshot" and planned_query.requested_day == date(2025, 4, 8)
        if scenario == "missing_news":
            return {"status": "insufficient_evidence", "answer": "Chưa tìm được bài.", "claims": [], "warnings": []}
        return {"status": "success", "answer": f"Bài cổ tức đã lưu. [Nguồn]({source_url})", "warnings": [],
                "claims": [{"evidence": [{"source_url": source_url}]}]}

    async def keep_news(_question, result, *_args, **_kwargs):
        return result

    async def interrupted_editor(*args, **kwargs):
        calls.append("editor")
        return None, "query_synthesis_unavailable"

    monkeypatch.setattr(runtime, "interpret_question", interpret)
    monkeypatch.setattr(runtime, "FinancialTaskExecutor", executor)
    monkeypatch.setattr(news_query, "answer_news_request", answer_news)
    monkeypatch.setattr(runtime, "synthesize_news_result", keep_news)
    monkeypatch.setattr(runtime, "synthesize_answer", interrupted_editor)
    body = ask(browser, new_conversation(browser), question).json()
    assert calls == ["editor"] and "query_synthesis_unavailable" in body["warnings"]
    assert body["status"] == ("success" if scenario == "verified" else "partial")
    assert (source_url in body["answer"]) == (scenario != "missing_news")
    if scenario == "verified":
        assert "1.234 đồng" in body["answer"]
        assert body["sections"][0]["financial"]["citations"][0]["source_id"] == "cash"
    assert not market.calls


@pytest.mark.parametrize(
    "scenario", ["normal", "planner_503", "planner_503_complex", "sql_503", "no_session"],
)
@pytest.mark.parametrize("client", [True], indirect=True)
def test_explicit_close_and_saved_news_keep_independent_dates_during_provider_outage(
    client, monkeypatch, scenario,
):
    browser, market, _ = client
    with closing(browser.app.dependency_overrides[get_db]()) as sessions:
        db = next(sessions)
        db.add(InstrumentRecord(id="instrument-tin", ticker="TIN", exchange="UPCOM",
                                company_name="VietCredit", currency="VND", sector="Finance"))
        db.commit()
    market_execute = market.execute
    question = (
        "Giá đóng cửa AAA ngày 06/11/2026 là bao nhiêu? Và chỉ xem kho tin đã lưu, "
        "tìm bài về phương án cổ tức của AAA đăng đúng ngày 08/04/2025, kèm link bài gốc."
    )
    if scenario == "planner_503_complex":
        question = question.replace(
            "Giá đóng cửa AAA ngày 06/11/2026 là bao nhiêu",
            "So sánh giá đóng cửa AAA ngày 05/11/2026 và 06/11/2026",
        )
    news_lookups, market_lookups = [], []

    async def interpret(question, context, user_id, gateway):
        if scenario.startswith("planner_503"):
            raise runtime.GeminiUnavailable("Gemini provider unavailable", status_code=503)
        [price, news] = question.split("? ")
        return QueryPlan(original_question=question, action="execute", tasks=[
            {**market_task(), "interpreted_question": price},
            {"task_id": "event", "service": "news", "operation": "latest",
             "interpreted_question": news, "entities": [{"mention": "AAA", "ticker": "AAA"}],
             "time_scope": {"kind": "date", "date": "2025-04-08"}},
        ])

    async def execute_market(task, **kwargs):
        market_lookups.append((task, kwargs.copy()))
        if scenario == "planner_503":
            assert task.operation == "quote" and kwargs["prefer_scoped_sql"] is True
            assert task.time_scope.date == date(2026, 11, 6)
        else:
            assert task.operation == "query"
            typed = kwargs["fallback_close"]
            assert typed.time_scope.date == date(2026, 11, 6)
            if scenario in {"sql_503", "no_session"}:
                kwargs["audit_sink"]["fallback_reason"] = "model_close_unavailable"
                task = typed
        if scenario == "no_session":
            return {"status": "source_limited", "market": {"entities": {
                "AAA": {"status": "NO_SESSION", "value": None, "inputs": []},
            }}}
        return await market_execute(task, **kwargs)

    async def answer_news(
        request, db, user_id, *, planned_query, force_refresh=False, ranking_question=None,
    ):
        news_lookups.append(planned_query)
        return {"status": "success", "answer": "Tin cổ tức có nguồn.", "warnings": [], "claims": []}

    async def keep_news(question, result, *args, **kwargs):
        return result

    async def unavailable_editor(*args, **kwargs):
        return None, "query_synthesis_unavailable"

    monkeypatch.setattr(runtime, "interpret_question", interpret)
    monkeypatch.setattr(market, "execute", execute_market)
    monkeypatch.setattr(news_query, "answer_news_request", answer_news)
    monkeypatch.setattr(runtime, "synthesize_news_result", keep_news)
    monkeypatch.setattr(runtime, "synthesize_answer", unavailable_editor)
    response = ask(browser, new_conversation(browser), question, options={"news_mode": "live"})
    assert response.status_code == 200, response.text
    result = response.json()

    assert len(news_lookups) == 1, result
    assert len(market_lookups) == (0 if scenario == "planner_503_complex" else 1), result
    assert news_lookups[0].mode == "snapshot"
    assert news_lookups[0].requested_day == date(2025, 4, 8)
    assert {part["service"] for part in result["sections"]} == {"market", "news"}
    assert "Tin cổ tức có nguồn." in result["answer"]
    partial = scenario in {"no_session", "planner_503_complex"}
    assert ("12.345,67" in result["answer"]) == (not partial)
    assert result["status"] == ("partial" if partial else "success")
    recovered = "market_news_planner_fallback" in result["warnings"]
    assert recovered == scenario.startswith("planner_503")
    if not recovered:
        assert "query_synthesis_unavailable" in result["warnings"]
    if scenario == "planner_503_complex":
        assert "Phần Thị trường chưa được truy vấn" in result["answer"]


@pytest.mark.parametrize("services, failure, archive_form", [
    (("market", "news", "financial"), "editor_outage", None),
    (("market", "news"), "none", None),
    (("financial", "market"), "none", None),
    (("news", "financial"), "none", None),
    (("market", "news", "financial"), "none", None),
    (("financial", "news", "market"), "planner_503", None),
    (("news", "market", "financial"), "news_outage", None),
    (("market", "financial", "news"), "finance_missing", None),
    (("financial", "market", "news"), "finance_unplanned", None),
    (
        ("market", "news", "financial"), "planner_503",
        "Tìm bài cổ tức AAA đăng ngày 08/04/2025 trong kho.",
    ),
    (
        ("news", "financial", "market"), "none",
        "Đọc giúp tui bài viết về cổ tức AAA xuất bản ngày 08/04/2025 trong thư viện tin.",
    ),
])
def test_mixed_sources_preserve_dates_sources_and_independent_results(
    client, monkeypatch, services, failure, archive_form,
):
    from types import SimpleNamespace

    from app.contexts.query.application.query_recovery import recover_independent_sources

    browser, market, _ = client
    settings = query.get_settings().model_copy(update={"query_mixed_financial_enabled": True})
    if failure == "editor_outage":
        settings = settings.model_copy(update={"query_synthesis_enabled": True})
    monkeypatch.setattr(query, "get_settings", lambda: settings)
    report = SimpleNamespace(
        enabled=True, unified_chat_enabled=True, ai_dialogue_enabled=False, _exact=None,
        catalog=lambda: {"documents": [{
            "document_id": "report-a", "ticker": "AAA", "period_end": "2025-06-30",
            "title": "AAA · Báo cáo riêng 6 tháng 2025", "report_scope": "separate", "status": "ready",
        }]},
    )
    browser.app.dependency_overrides[query._report_service] = lambda: report
    clauses = {
        "market": "Giá đóng cửa AAA ngày 06/11/2026 là bao nhiêu?",
        "news": "Chỉ dùng kho tin đã lưu, tìm bài về phương án cổ tức AAA đăng đúng ngày 08/04/2025.",
        "financial": "Tiền và tương đương tiền của AAA tại 30/06/2025 trong BCTC riêng là bao nhiêu?",
    }
    if archive_form:
        clauses["market"] = "AAA đóng cửa phiên 06/11/2026 bao nhiêu?"
        clauses["news"] = archive_form
        clauses["financial"] = (
            "Cho tui thêm tiền và tương đương tiền trong BCTC riêng của AAA tại 30/06/2025, kèm ô PDF."
        )
    if failure == "finance_unplanned":
        clauses["financial"] = clauses["financial"].replace("BCTC riêng", "BCTC")
    question = " ".join(clauses[service] for service in services)
    handled = {}

    async def interpret(text, context, *_args):
        if failure in {"planner_503", "finance_unplanned"}:
            raise runtime.GeminiUnavailable("temporary", status_code=503)
        parsed, skipped = recover_independent_sources(
            text, context, as_of=browser.app.state.ai_calendar_clock(), default_news_mode="live",
        )
        assert parsed and not skipped
        return parsed

    original_market = market.execute

    async def execute_market(task, **kwargs):
        assert task.entities[0].ticker == "AAA"
        assert task.time_scope.date == date(2026, 11, 6)
        assert "08/04/2025" not in task.interpreted_question
        handled["market"] = task.operation
        return await original_market(task, **kwargs)

    def make_financial(_reports, _owner, deadline, **_kwargs):
        async def execute(task, dependencies):
            # The factory also runs for plans without BCTC. Only active
            # financial tasks get the full five-minute budget.
            assert 295 < deadline - runtime.time.monotonic() <= 300
            assert runtime._deadline.get() == deadline
            assert not dependencies
            assert task.entities[0].ticker == "AAA"
            assert task.constraints.scope == "separate" and task.time_scope.date == date(2025, 6, 30)
            assert "08/04/2025" not in task.interpreted_question
            handled["financial"] = task.operation
            if failure == "finance_missing":
                return {"status": "source_limited", "answer": "Đã đọc PDF nhưng thiếu ô số phù hợp."}
            return {"status": "complete", "answer": "Số tiền đã kiểm trong ô PDF."}
        return execute

    async def find_news(
        request, db, user_id, *, planned_query, force_refresh=False, ranking_question=None,
    ):
        assert planned_query.tickers == ["AAA"] and planned_query.mode == "snapshot"
        assert planned_query.requested_day == date(2025, 4, 8)
        assert "30/06/2025" not in request.question
        handled["news"] = planned_query.mode
        if failure == "news_outage":
            return {"status": "error", "answer": "Kho tin đang gián đoạn.",
                    "warnings": ["news_storage_unavailable"], "claims": []}
        return {"status": "success", "answer": "Đã tìm đúng bài cổ tức.", "warnings": [],
                "claims": [{"claim_type": "fact", "evidence": [{"source_url": "https://example.com/news"}]}]}

    async def keep_news(_question, result, *_args, **_kwargs):
        return result

    monkeypatch.setattr(runtime, "interpret_question", interpret)
    if failure == "editor_outage":
        async def no_editor(*args, **kwargs):
            return None, "query_synthesis_unavailable"

        monkeypatch.setattr(runtime, "synthesize_answer", no_editor)
    monkeypatch.setattr(market, "execute", execute_market)
    monkeypatch.setattr(runtime, "FinancialTaskExecutor", make_financial)
    monkeypatch.setattr(news_query, "answer_news_request", find_news)
    monkeypatch.setattr(runtime, "synthesize_news_result", keep_news)
    result = ask(browser, new_conversation(browser), question, options={"news_mode": "live"}).json()
    sections = {section["service"]: section for section in result["sections"]}
    assert set(sections) == set(services), result
    assert set(handled) == set(services) - ({"financial"} if failure == "finance_unplanned" else set())
    assert result["status"] == ("success" if failure in {"none", "planner_503"} else "partial")
    if "market" in services:
        assert "12.345,67" in sections["market"]["answer"]
    if failure == "planner_503":
        assert "ai_query_planner_fallback" in result["warnings"] and handled["market"] == "quote"
    if failure == "finance_unplanned":
        assert sections["financial"]["source_status"] == "not_queried"
    if failure == "editor_outage":
        assert "query_sections_preserved" in result["warnings"]
        assert all(s["answer"] in result["answer"] for s in sections.values())
    if failure == "news_outage":
        assert "query_sections_preserved" not in result["warnings"]
        assert sections["news"]["status"] == "unavailable"
    if failure == "finance_missing":
        assert sections["financial"]["status"] == "source_limited"


@pytest.mark.parametrize("provider_mode", ["live", "saved"])
def test_mixed_market_news_respects_literal_saved_only(
    client, monkeypatch, tmp_path, provider_mode,
):
    from app.contexts.query.infrastructure.query_interpreter import interpret_question

    browser, market, _ = client
    settings = query.get_settings().model_copy(update={
        "news_artifact_dir": str(tmp_path), "news_retrieval": "bm25", "news_llm_ranking": False,
    })
    monkeypatch.setattr(news_query, "get_settings", lambda: settings)
    monkeypatch.setattr(runtime, "interpret_question", interpret_question)

    class Planner:
        def _allow(self, *_args, **_kwargs):
            pass

        async def _generate(self, *_args, **_kwargs):
            return json.dumps({
                "action": "execute", "tasks": [{
                    "task_id": "n", "service": "news", "operation": "latest",
                    "interpreted_question": "Tin mới nhất của AAA là gì?",
                    "entities": [{"mention": "AAA", "ticker": "AAA", "entity_id": "AAA"}],
                    "constraints": {"source_mode": provider_mode, "refresh": True},
                    "field_provenance": [
                        {"field": "constraints.source_mode", "source": "proposal"},
                    ],
                }, market_task()],
            })

    def forbid_discovery(*_args, **_kwargs):
        pytest.fail("An explicit saved-only question cannot start News discovery")

    monkeypatch.setattr(query, "gemini_text_to_sql", Planner())
    monkeypatch.setattr(news_query, "collector", forbid_discovery)
    response = ask(
        browser, new_conversation(browser),
        "Chỉ đọc kho tin đã lưu: tin mới nhất của AAA là gì? Đồng thời cho xem giá AAA.",
        options={"news_mode": "live"},
    )
    assert response.status_code == 200
    body = response.json()
    news = next(task for task in body["query_plan"]["tasks"] if task["service"] == "news")
    assert news["constraints"]["source_mode"] == "saved"
    assert not news["constraints"]["refresh"]
    assert news["field_provenance"][0]["source"] == "explicit_user"
    assert len(market.calls) == 1


@pytest.mark.parametrize("client", [True], indirect=True)
@pytest.mark.parametrize("available", [True, False])
def test_exact_past_close_uses_verified_source_without_a_model_call(client, monkeypatch, available):
    browser, market, _ = client
    browser.app.state.ai_calendar_clock = lambda: datetime(2026, 11, 22, 5, tzinfo=UTC)

    async def no_model(*args, **kwargs):
        raise AssertionError("An exact dated close is answerable from the pinned history")

    async def close(task, **kwargs):
        assert kwargs["prefer_scoped_sql"] and task.operation == "quote"
        assert task.time_scope.date == date(2026, 11, 20) and task.entities[0].ticker == "AAA"
        inputs = [{"date": "2026-11-20", "value": Decimal(45000)}] if available else []
        value = dict(status="ANSWERABLE" if inputs else "NO_DATA", inputs=inputs,
                     value=Decimal(45000) if inputs else None, sample_count=len(inputs))
        return {"status": "complete" if inputs else "source_limited", "market": {"entities": {"AAA": value}}}

    monkeypatch.setattr(runtime, "interpret_question", no_model)
    monkeypatch.setattr(runtime, "synthesize_answer", no_model)
    monkeypatch.setattr(market, "execute", close)
    body = ask(browser, new_conversation(browser), "Giá đóng cửa AAA ngày 20/11/2026 là bao nhiêu?").json()
    assert body["status"] == ("success" if available else "partial"), body
    assert ("45.000" in body["answer"]) is available


@pytest.mark.parametrize("provider_down", [False, True])
def test_multiple_closes_on_one_date_require_model_sql(client, monkeypatch, provider_down):
    browser, market, calls = client
    browser.app.state.ai_calendar_clock = lambda: datetime(2026, 11, 24, 12, tzinfo=UTC)
    with closing(browser.app.dependency_overrides[get_db]()) as sessions:
        db = next(sessions)
        db.add(InstrumentRecord(id="instrument-b", ticker="BBB", exchange="HOSE",
                                company_name="Beta", currency="VND", sector="General"))
        db.commit()

    question = "So sánh giá đóng cửa AAA và BBB trong phiên 23/11/2026. Mỗi mã đóng cửa bao nhiêu?"

    async def execute(task, **kwargs):
        assert task.operation == "query" and task.interpreted_question.startswith(question)
        assert not kwargs.get("prefer_scoped_sql") and not kwargs.get("fallback_close")
        trace = {"sql_origin": "model", "phase": "generating_sql"}
        if provider_down:
            return {"status": "unavailable", "reason": "market_ai_unavailable",
                    "answer": "Dịch vụ AI chưa tạo được SQL.", "sql_trace": trace}
        return {
            "status": "complete", "sql_trace": trace,
            "market_query": {
                "columns": [{"name": "ticker", "kind": "text"}, {"name": "close", "kind": "number"}],
                "rows": [{"ticker": "AAA", "close": "12300"}, {"ticker": "BBB", "close": "45600"}],
            },
        }

    monkeypatch.setattr(market, "execute", execute)
    result = ask(browser, new_conversation(browser), question).json()
    assert [original for original, _ in calls] == [question]
    assert result["sections"][0]["sql_trace"]["sql_origin"] == "model"
    assert result["status"] == ("partial" if provider_down else "success")
    assert ("market_query" in result["sections"][0]) is not provider_down


@pytest.mark.parametrize("client", [True], indirect=True)
@pytest.mark.parametrize("editor_available", [True, False])
def test_market_sql_rows_remain_visible_and_channels_use_validated_comparison(
    client, monkeypatch, editor_available,
):
    from app.integrations.telegram.presentation import render_answer

    browser, market, _ = client
    prices = [{"ticker": "AAA", "close": "12300"}, {"ticker": "BBB", "close": "45600"}]
    comparison = "BBB đóng cửa ở 45.600 đồng/cổ phiếu, cao hơn AAA ở 12.300 đồng/cổ phiếu."

    async def execute(task, **kwargs):
        assert task.operation == "query"
        return {
            "status": "complete", "sql_trace": {"sql_origin": "model", "phase": "completed"},
            "market_query": {
                "columns": [{"name": "ticker", "kind": "text"}, {"name": "close", "kind": "number"}],
                "rows": prices,
            },
        }

    async def synthesize(question, sections, *args, **kwargs):
        assert sections[0]["market_query"]["rows"] == prices
        if not editor_available:
            return None, "query_synthesis_unavailable"
        return {"answer": comparison, "source_refs": ["E1", "E2"], "market_session_comparison": True}, None

    monkeypatch.setattr(market, "execute", execute)
    monkeypatch.setattr(runtime, "synthesize_answer", synthesize)
    result = ask(browser, new_conversation(browser), "So sánh giá đóng cửa AAA và BBB").json()
    assert result["status"] == "success", result
    assert result["sections"][0]["market_query"]["rows"] == prices
    telegram_text = "\n".join(render_answer(result).parts)
    assert "12.300" in telegram_text and "45.600" in telegram_text
    if editor_available:
        assert result["synthesis"]["answer"] == comparison
        assert result["answer"] == comparison and comparison in telegram_text
    else:
        assert "market_interpretation_unavailable" in result["sections"][0]["warnings"]
        assert "Phần nhận xét chưa hoàn tất" in telegram_text


@pytest.mark.parametrize("client", [True], indirect=True)
@pytest.mark.parametrize("show_each_session", [False, True])
def test_long_close_series_answers_comparison_without_losing_rows(
    client, monkeypatch, show_each_session,
):
    from app.integrations.telegram.presentation import render_answer

    browser, market, _ = client
    rows = [
        {"symbol": ticker, "session": f"2026-10-{i:02}", "closing": first + step * (i - 1)}
        for ticker, first, step in (("AAA", 15000, -200), ("BBB", 10000, -50))
        for i in range(1, 22)
    ]

    async def execute(task, **kwargs):
        return {
            "status": "complete",
            "sql_trace": {
                "status": "COMPLETED", "sql_origin": "model", "model_review": {"performed": True},
                "same_session_columns": {
                    "ticker": "symbol", "day": "session", "metric": "closing",
                    "measure": "price_bars.close",
                },
                "column_lineage": {
                    "symbol": ["instruments.ticker"], "session": ["price_bars.ts"],
                    "closing": ["price_bars.close"],
                },
            },
            "market_query": {
                "columns": [
                    {"name": "symbol", "kind": "text"}, {"name": "session", "kind": "date"},
                    {"name": "closing", "kind": "number", "unit": "đồng/cổ phiếu"},
                ],
                "rows": rows, "row_count": len(rows), "verification": "read_only_sql_execution",
            },
        }

    synthesis_calls = []

    async def synthesize(*args, **kwargs):
        synthesis_calls.append(True)
        return None, None

    async def interpret(question, *args, **kwargs):
        task = market_task()
        task["entities"] += market_task("BBB")["entities"]
        return QueryPlan.model_validate({
            "original_question": question, "action": "execute", "tasks": [task],
        })

    monkeypatch.setattr(runtime, "interpret_question", interpret)
    monkeypatch.setattr(market, "execute", execute)
    monkeypatch.setattr(runtime, "synthesize_answer", synthesize)
    question = "So sánh giá đóng cửa AAA và BBB trong tháng qua"
    if show_each_session:
        question += ", liệt kê từng phiên."
    result = ask(browser, new_conversation(browser), question).json()
    assert result["status"] == "success", result
    table = result["sections"][0]["market_query"]
    assert table["rows"] == rows
    if show_each_session:
        assert "narrative" not in table
        assert synthesis_calls == [True]
    else:
        assert synthesis_calls == []
        answer = table["narrative"]
        assert answer == result["answer"]
        assert "AAA giảm 26,67%" in answer and "BBB giảm 10,00%" in answer
        assert "AAA giảm mạnh hơn BBB" in answer
        assert "01/10/2026" in answer and "21/10/2026" in answer
        assert answer in "\n".join(render_answer(result).parts)


@pytest.mark.parametrize("client", [True], indirect=True)
@pytest.mark.parametrize("failure", ["planner", "model", "missing_session"])
def test_compare_two_closes_survives_provider_failure(client, monkeypatch, failure):
    browser, market, _ = client
    question = (
        "So sánh giá đóng cửa AAA ngày 05/11/2026 và 06/11/2026, "
        "chênh bao nhiêu đồng và bao nhiêu phần trăm?"
    )

    async def interpret(question, context, user_id, gateway):
        if failure == "planner":
            raise runtime.GeminiUnavailable("Gemini provider unavailable", status_code=503)
        return plan(question)

    async def close_comparison(task, **kwargs):
        if failure == "planner":
            assert task.operation == "return" and kwargs["prefer_scoped_sql"]
        else:
            assert task.operation == "query"
            task = kwargs["fallback_close"]
        dates = [item.date for item in task.time_scope.intervals]
        assert dates == [date(2026, 11, 5), date(2026, 11, 6)]
        kwargs["audit_sink"].update(sql_generation="NOT_REQUIRED_TYPED_CLOSE_COMPARISON",
                                    fallback_reason="model_close_unavailable", sql_origin="scoped")
        if failure == "missing_session":
            output = dict(status="NO_DATA", inputs=[], value=None)
        else:
            output = dict(status="ANSWERABLE", sample_count=2, value=Decimal("-1.5317"), inputs=[
                {"date": "2026-11-05", "value": Decimal(45700)},
                {"date": "2026-11-06", "value": Decimal(45000)},
            ])
        return {"status": "source_limited" if failure == "missing_session" else "complete",
                "market": {"entities": {"AAA": output}}, "sql_trace": kwargs["audit_sink"]}

    async def unused_synthesis(*args, **kwargs):
        raise AssertionError("The verified comparison is already complete")

    monkeypatch.setattr(runtime, "interpret_question", interpret)
    monkeypatch.setattr(market, "execute", close_comparison)
    monkeypatch.setattr(runtime, "synthesize_answer", unused_synthesis)
    response = ask(browser, new_conversation(browser), question)
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["sections"]) == 1, body
    if failure == "missing_session":
        assert body["status"] == "partial"
        assert "Chưa có đủ dữ liệu" in body["answer"] and "1,53%" not in body["answer"]
    else:
        assert body["status"] == "success", body
        assert all(value in body["answer"] for value in ("giảm 700", "1,53%", "45.700", "45.000"))
    assert "05/11/2026" in body["answer"] and "06/11/2026" in body["answer"]


@pytest.mark.parametrize("client", [True], indirect=True)
@pytest.mark.parametrize("provider_failure", ["unavailable", "rate_limited"])
@pytest.mark.parametrize("used_sessions", [7, 3])
def test_explicit_session_range_http_does_not_require_planner_or_final_model(
    client, monkeypatch, provider_failure, used_sessions,
):
    browser, market, fixture_planner_calls = client
    browser.app.state.ai_calendar_clock = lambda: datetime(2026, 11, 22, 5, tzinfo=UTC)
    with closing(browser.app.dependency_overrides[get_db]()) as sessions:
        db = next(sessions)
        db.add(InstrumentRecord(id="instrument-aav", ticker="AAV", exchange="HNX",
                                company_name="AAV", currency="VND", sector="General"))
        db.commit()
    question = (
        "Tính trung bình của (giá cao nhất − giá thấp nhất) ÷ giá mở cửa × 100 "
        "trong 7 phiên gần nhất của AAV, tính đến hết 20/11/2026. "
        "Cho biết đã tính đủ bao nhiêu phiên."
    )
    planner_calls, synthesis_calls, executions = [], [], []

    async def unavailable_planner(*args, **kwargs):
        planner_calls.append((args, kwargs))
        if provider_failure == "rate_limited":
            raise runtime.GeminiRateLimitError("controlled rate limit")
        raise runtime.GeminiUnavailable("controlled provider unavailable", status_code=503)

    async def forbidden_synthesis(*args, **kwargs):
        synthesis_calls.append((args, kwargs))
        raise AssertionError("An exact verified session-range answer needs no model editor")

    async def session_range(task, **kwargs):
        executions.append((task, kwargs))
        assert kwargs["session_range"] is True
        assert task.operation == "aggregate" and task.aggregation == "mean"
        assert task.metrics == ["session_range_percent"]
        assert [entity.ticker for entity in task.entities] == ["AAV"]
        assert task.time_scope.kind == "rolling" and task.time_scope.unit == "trading_sessions"
        assert task.time_scope.count == 7 and task.time_scope.end == date(2026, 11, 20)
        audit = kwargs["audit_sink"]
        audit.update(sql_origin="scoped", sql_generation="NOT_REQUIRED_SESSION_RANGE")
        return {
            "status": "complete" if used_sessions == 7 else "source_limited",
            "market_query": {
                "columns": [
                    {"name": "ticker", "description": "Mã", "unit": "none", "kind": "text"},
                    {"name": "average_percent", "description": "Biên độ bình quân",
                     "unit": "%", "kind": "number"},
                    {"name": "used_sessions", "description": "Số phiên đã tính",
                     "unit": "phiên", "kind": "number"},
                ],
                "rows": [{"ticker": "AAV", "average_percent": "4.2875",
                          "requested_sessions": 7, "used_sessions": used_sessions,
                          "start_date": "2026-11-12" if used_sessions == 7 else "2026-11-18",
                          "end_date": "2026-11-20"}],
                "row_count": 1, "verification": "scoped_session_range",
                "interpretation": "Trung bình của từng tỷ lệ (high-low)/open*100, gồm phiên 0%.",
                "assumptions": [],
            },
            "claims": [], "sql_trace": audit,
            "source_update": {"mode": "fixed_source_replay", "attempted": False},
            "dataset_snapshot_id": "market-session-range-controlled",
        }

    monkeypatch.setattr(runtime, "interpret_question", unavailable_planner)
    monkeypatch.setattr(runtime, "synthesize_answer", forbidden_synthesis)
    monkeypatch.setattr(market, "execute", session_range)
    conversation = new_conversation(browser)
    response = ask(browser, conversation, question)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == ("success" if used_sessions == 7 else "partial"), body
    assert len(executions) == 1
    assert not planner_calls and not fixture_planner_calls and not synthesis_calls
    assert "synthesis" not in body
    assert body["dataset_snapshot_id"] == "market-session-range-controlled"
    assert "AAV" in body["answer"] and "4,29%" in body["answer"]
    assert "20/11/2026" in body["answer"] and f"({used_sessions} phiên)" in body["answer"]
    assert ("3/7" in body["answer"]) == (used_sessions == 3)
    [section] = body["sections"]
    assert section["status"] == ("complete" if used_sessions == 7 else "source_limited")
    assert section["market_query"]["verification"] == "scoped_session_range"
    assert section["market_query"]["rows"][0]["average_percent"] == "4.2875"
    assert section["market_query"]["rows"][0]["used_sessions"] == used_sessions
    [task] = body["query_plan"]["tasks"]
    assert task["operation"] == "aggregate" and task["metrics"] == ["session_range_percent"]
    assert task["time_scope"]["count"] == 7 and task["time_scope"]["end"] == "2026-11-20"
    history = browser.get(
        f"/api/v1/conversations/{conversation}", headers={"X-Conversation-Key": OWNER},
    ).json()
    saved = history["turns"][0]["response"]
    assert saved["query_plan"] == body["query_plan"]
    assert saved["sections"][0]["market_query"] == section["market_query"]


def test_disclosure_misroute_does_not_execute_market(client, monkeypatch):
    browser, market, _ = client
    seen = []

    async def answer(
        request, db, user_id, *, planned_query, force_refresh=False, ranking_question=None,
    ):
        seen.append(planned_query)
        return {
            "status": "insufficient_evidence", "answer": "Đã tìm.", "warnings": [], "claims": [],
            "dataset_snapshot_id": "checked-news",
        }

    monkeypatch.setattr(news_query, "answer_news_request", answer)
    question = "Thiên Long và Kokuyo giao dịch xong rồi, Kokuyo nắm gián tiếp bao nhiêu phần trăm?"
    result = ask(
        browser, new_conversation(browser), question, options={"news_mode": "snapshot"},
    ).json()
    assert result["query_plan"]["tasks"][0]["service"] == "news"
    assert "news_route_corrected_from_literal" in result["warnings"]
    assert not market.calls
    assert len(seen) == 1 and seen[0].tickers == ["TLG"] and seen[0].mode == "snapshot"


def test_pinned_news_fallback_resolves_rolling_cutoff_from_snapshot(client, monkeypatch):
    browser, _, _ = client
    seen = []
    pinned = datetime(2026, 11, 5, 13, tzinfo=UTC)
    session_factory = browser.app.dependency_overrides[get_db]
    sessions = session_factory()
    try:
        db = next(sessions)
        db.add(DatasetSnapshotRecord(
            id="news-pin", slug="news", version=1, status="published",
            as_of=pinned, content_hash="4" * 64, created_at=pinned,
        ))
        db.commit()
    finally:
        sessions.close()

    async def unavailable(*args, **kwargs):
        raise runtime.GeminiUnavailable

    async def answer(
        request, db, user_id, *, planned_query, force_refresh=False, ranking_question=None,
    ):
        seen.append(planned_query)
        return {
            "status": "insufficient_evidence", "answer": "Đã tìm.", "warnings": [], "claims": [],
            "dataset_snapshot_id": planned_query.snapshot_id,
        }

    monkeypatch.setattr(runtime, "interpret_question", unavailable)
    monkeypatch.setattr(news_query, "answer_news_request", answer)
    response = browser.post(
        "/api/v1/query",
        headers={"X-Conversation-Key": OWNER},
        json={
            "question": "Tìm trên web xem tin FPT trong 48 giờ qua",
            "conversation_id": new_conversation(browser),
            "dataset_snapshot_id": "news-pin",
        },
    )
    assert response.status_code == 200
    [planned] = seen
    assert planned.snapshot_id == "news-pin"
    assert planned.mode == "snapshot" and planned.as_of == planned.window_end == pinned
    assert planned.window_end - planned.window_start == timedelta(hours=48)


def test_plain_price_still_goes_through_planning(client):
    browser, market, calls = client
    conversation = new_conversation(browser)
    for question in ("giá Alpha bao nhiêu bạn", "Alpha đang có giá bao nhiêu?", "Giá AAA?"):
        result = ask(browser, conversation, question).json()
        assert result["status"] == "success"
        assert result["warnings"] == []
        assert result["sections"][0]["market"]["entities"]["AAA"]["value"] == "12345.67"
    assert len(calls) == len(market.calls) == 3
    assert all(task.quote_kind == "daily_close" for task in market.calls)


@pytest.mark.asyncio
async def test_fixture_price_executor_uses_daily_quotes_and_rejects_trade_substitution():
    from app.contexts.query.infrastructure.fixture_market_tasks import FixtureMarketTaskService

    adapter = FixtureMarketTaskService()
    payload = {**market_task("TCB"), "parameters": {"adjustment": "unadjusted"}}
    quote = QueryPlan.model_validate({
        "action": "execute", "original_question": "Giá TCB", "tasks": [payload],
    }).tasks[0]
    result = await adapter.execute(quote, user_id="fixture-test")
    assert result["status"] == "complete" and result["source_update"]["mode"] == "fixture"
    trade = quote.model_copy(update={"quote_kind": "matched_trade"})
    limited = await adapter.execute(trade, user_id="fixture-test")
    assert limited["status"] == "source_limited" and not limited.get("market")


@pytest.mark.parametrize("prefix", ["traces", "evidence", "query/traces", "query/evidence"])
def test_all_trace_aliases_require_the_conversation_owner(client, prefix):
    browser, _, _ = client
    conversation = new_conversation(browser)
    body = ask(browser, conversation, "Giá Alpha").json()
    url = f"/api/v1/{prefix}/{body['trace_id']}"
    for headers in ({}, {"X-Conversation-Key": OTHER}):
        denied = browser.get(url, headers=headers)
        assert denied.status_code == 404
        assert "private" in denied.headers["cache-control"]
    allowed = browser.get(url, headers={"X-Conversation-Key": OWNER})
    assert allowed.status_code == 200
    assert "no-store" in allowed.headers["cache-control"]


def test_clarification_button_uses_owned_stored_choice_without_ai_reinterpretation(client):
    browser, market, calls = client
    conversation = new_conversation(browser)
    first = ask(browser, conversation, "giá bao nhiêu").json()
    assert first["clarification"]["supported_option_indices"] == [0]
    assert not market.calls
    second = ask(
        browser,
        conversation,
        "Alpha",
        options={"plan_followup": {"turn_id": first["turn_id"], "option_index": 0}},
    )
    assert second.status_code == 200, second.text
    assert len(calls) == 1
    assert market.calls[0].entities[0].ticker == "AAA"
    assert market.calls[0].entities[0].provenance == "confirmed_turn"
    stale = ask(
        browser,
        conversation,
        "Alpha",
        options={"plan_followup": {"turn_id": first["turn_id"], "option_index": 0}},
    )
    assert stale.status_code == 409
    assert len(market.calls) == 1


def test_wrong_owner_cannot_execute_or_continue_a_turn(client):
    browser, market, calls = client
    conversation = new_conversation(browser)
    denied = ask(browser, conversation, "Giá Alpha", owner=OTHER)
    assert denied.status_code == 404
    assert calls == market.calls == []


def test_stream_result_and_history_are_private_and_raw_context_is_preserved(client):
    browser, market, calls = client
    conversation = new_conversation(browser)
    response = browser.post(
        "/api/v1/query/stream",
        headers={"X-Conversation-Key": OWNER},
        json={"question": "Giá Alpha", "conversation_id": conversation},
    )
    assert response.status_code == 200
    assert "event: result" in response.text and '"owner_scoped": true' in response.text
    assert "private" in response.headers["cache-control"]
    assert len(calls) == len(market.calls) == 1


def test_new_turn_history_contains_actual_user_words_and_plan_but_no_answer(client):
    browser, _, calls = client
    conversation = new_conversation(browser)
    ask(browser, conversation, "Giá Alpha")
    ask(browser, conversation, "còn phiên trước")
    history = calls[-1][1]["history"]
    assert history[0]["question"] == "Giá Alpha"
    assert set(history[0]) == {"question", "plan"}
    assert "12345.67" not in str(history)


@pytest.mark.parametrize("index,question", [(1, "Alpha"), (0, "Giá công ty khác"), (True, "Alpha")])
def test_choice_rejects_unknown_index_or_mismatched_caption(index, question):
    context = {"entities": [{"id": "AAA", "ticker": "AAA", "services": ["market"]}]}
    with pytest.raises(InvalidPlanChoice):
        apply_plan_choice(plan("giá bao nhiêu", clarify=True), index, context, question)


def test_no_session_cannot_create_a_public_ai_trace(client):
    browser, market, calls = client
    response = browser.post("/api/v1/query", json={"question": "Giá Alpha"})
    assert response.status_code == 422
    assert calls == market.calls == []


def test_market_renderer_labels_collector_backfill_as_published_history():
    task = QueryPlan.model_validate({
        "original_question": "giá đóng cửa", "action": "execute", "tasks": [market_task()],
    }).tasks[0]
    result = runtime.render_market_section(task, {
        "status": "complete",
        "market": {"entities": {}},
        "source_update": {"mode": "collector_cache", "collector_phase": "backfilling"},
    })
    assert "đang cập nhật" in result["answer"]
    assert "snapshot đã công bố" in result["answer"]
    assert "market_collector_update_pending" in result["warnings"]


def test_return_renderer_shows_both_close_prices_and_one_percent_sign():
    task = QueryPlan.model_validate({
        "original_question": "biến động", "action": "execute",
        "tasks": [{**market_task(), "operation": "return"}],
    }).tasks[0]
    result = runtime.render_market_section(task, {
        "status": "complete", "market": {"entities": {"AAA": {
            "status": "ANSWERABLE", "value": Decimal("2.9411764705882353"),
            "inputs": [{"date": "2026-11-02", "value": Decimal(20400)},
                       {"date": "2026-11-17", "value": Decimal(21000)}],
        }}},
    }, {"AAA": "VND"}, {"AAA": "Stock"})
    assert "+2,94%" in result["answer"]
    assert "%%" not in result["answer"]
    assert "20.400 VND/cổ phiếu" in result["answer"]
    assert "21.000 VND/cổ phiếu" in result["answer"]


def test_market_renderer_keeps_history_rows_and_missing_scope_separate():
    task = QueryPlan.model_validate(
        {
            "original_question": "lịch sử",
            "action": "execute",
            "tasks": [{**market_task(), "operation": "history"}],
        }
    ).tasks[0]
    result = runtime.render_market_section(
        task,
        {
            "status": "source_limited",
            "market": {
                "entities": {
                    "AAA": {
                        "status": "ANSWERABLE",
                        "value": Decimal(10),
                        "inputs": [
                            {"date": "2026-11-05", "value": Decimal(9)},
                            {"date": "2026-11-06", "value": Decimal(10)},
                        ],
                    },
                    "BBB": {"status": "NO_DATA"},
                }
            },
        },
    )
    assert "2026-11-05: 9" in result["answer"]
    assert "2026-11-06: 10" in result["answer"]
    assert len(result["claims"]) == 1
    assert "BBB" in result["answer"]


@pytest.mark.parametrize("replay", [False, True])
def test_live_news_and_fixed_replay_keep_explicit_query_window_and_label_origin(
    client, monkeypatch, replay
):
    from app.api.v1 import news_query

    browser, _, _ = client
    seen = []
    boundary = datetime(2026, 11, 8, 16, tzinfo=UTC)
    if replay:
        browser.app.state.ai_news_replay = {"as_of": boundary, "snapshot_id": "news-fixed"}

    async def interpret(question, context, user_id, gateway):
        return QueryPlan.model_validate(
            {
                "original_question": question,
                "action": "execute",
                "tasks": [
                    {
                        "task_id": "n",
                        "service": "news",
                        "operation": "evolution",
                        "interpreted_question": question,
                        "entities": [{"mention": "AAA", "ticker": "AAA", "entity_id": "AAA"}],
                        "time_scope": {
                            "kind": "date_range",
                            "start": "2025-03-01",
                            "end": "2025-04-30",
                        },
                        "constraints": {"source_mode": "live"},
                    }
                ],
            }
        )

    async def answer(
        request, db, user_id, *, planned_query, force_refresh=False, ranking_question=None,
    ):
        seen.append((request, planned_query))
        return {
            "status": "success",
            "answer": "Verified source text",
            "warnings": [],
            "claims": [],
            "dataset_snapshot_id": planned_query.snapshot_id or "news-new",
        }

    async def synthesize(question, result, gateway, **kwargs):
        assert kwargs["cache_root"] is None
        return result

    monkeypatch.setattr(runtime, "interpret_question", interpret)
    monkeypatch.setattr(news_query, "answer_news_request", answer)
    monkeypatch.setattr(runtime, "synthesize_news_result", synthesize)
    body = ask(browser, new_conversation(browser), "Các mốc AAA từ tháng3 đến tháng4?").json()
    assert body["status"] == "success"
    request, planned = seen[0]
    assert planned.request_operation == "evolution"
    assert str(planned.window_start.date()) == "2025-02-28"  # midnight VN in UTC
    assert str(planned.window_end.date()) == "2025-04-30"
    if replay:
        assert planned.mode == "snapshot" and request.dataset_snapshot_id == "news-fixed"
        assert body["sections"][0]["source_replay"]["requested_mode"] == "live"
        assert body["sections"][0]["source_replay"]["web_attempted"] is False
        assert "lượt này không gọi web" in body["answer"]
    else:
        assert planned.mode == "live" and planned.snapshot_id is None
        assert "source_replay" not in body["sections"][0]


def test_bare_news_followup_keeps_prior_topic_and_cites_the_matching_read(client, monkeypatch):
    from app.api.v1 import news_query

    browser, _, _ = client
    conversation = new_conversation(browser)
    first_topic = "AAA mở trung tâm sáng tạo tại Tokyo"
    recent_topic = "Diễn biến dự án trung tâm dữ liệu AAA tại Osaka từ lúc công bố"
    followup = "So với lần xem trước có gì mới?"
    started = datetime(2026, 11, 8, 12, tzinfo=UTC)
    calls, queries = [], []

    async def interpret(question, context, user_id, gateway):
        calls.append(question)
        assert question in {first_topic, recent_topic}
        return QueryPlan.model_validate({
            "original_question": question,
            "action": "execute",
            "tasks": [{
                "task_id": "news",
                "service": "news",
                "operation": "evolution",
                "interpreted_question": question,
                "entities": [{"mention": "AAA", "ticker": "AAA", "entity_id": "AAA"}],
                "constraints": {"source_mode": "saved", "event": question},
            }],
        })

    async def answer(
        request, db, user_id, *, planned_query, force_refresh=False, ranking_question=None,
    ):
        queries.append(planned_query)
        prior = planned_query.request_operation != "compare_previous_read"
        snapshot_id = "news-read-" + str(len(queries))
        as_of = started + timedelta(minutes=len(queries))
        db.add(DatasetSnapshotRecord(
            id=snapshot_id, slug="news", version=len(queries), status="published",
            as_of=as_of, created_at=as_of, content_hash=f"{len(queries):064x}",
        ))
        db.commit()
        return {
            "status": "success",
            "answer": "Đã xem nguồn",
            "warnings": [],
            "dataset_snapshot_id": snapshot_id,
            "_news_query_context": {"as_of": as_of.isoformat()},
            "_news_research": {"mode": "evolution", "compare_previous": not prior},
            "claims": [{"evidence": [{
                "source_document_id": (
                    "osaka" if planned_query.question == recent_topic else "tokyo"
                ),
                "available_at": started.isoformat(),
            }]}],
        }

    async def synthesize(question, result, gateway, **kwargs):
        if question == followup:
            assert kwargs["allow_model"] is False
            research = result["_news_research"]
            assert research["comparison_baseline"]["snapshot_id"] == "news-read-2"
            assert research["comparison_baseline"]["document_ids"] == ["osaka"]
            assert research["new_document_ids"] == []
            assert result["claims"] == []
            assert "lượt trước" in result["answer"]
        return result

    monkeypatch.setattr(runtime, "interpret_question", interpret)
    monkeypatch.setattr(news_query, "answer_news_request", answer)
    monkeypatch.setattr(runtime, "synthesize_news_result", synthesize)
    for question in (first_topic, recent_topic, followup):
        response = ask(browser, conversation, question)
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "success", response.json()
    assert calls == [first_topic, recent_topic]
    task = response.json()["query_plan"]["tasks"][0]
    assert response.json()["query_plan"]["original_question"] == followup
    assert task["constraints"]["event"] == recent_topic
    assert queries[-1].question == recent_topic
    assert queries[-1].request_operation == "compare_previous_read"
    assert queries[-1].mode == "snapshot"


@pytest.mark.parametrize("client", [True], indirect=True)
@pytest.mark.parametrize("stream", [False, True])
def test_general_question_runs_assigned_agent_then_final_ai_without_market_access(
    client, monkeypatch, stream
):
    browser, market, _calls = client
    answer = "SMA là trung bình cộng của giá đóng cửa trong số phiên được chọn."

    async def interpret(question, context, user_id, gateway):
        return QueryPlan.model_validate(dict(
            action="general", original_question=question,
            tasks=[dict(task_id="concept", service="general", operation="explain",
                        interpreted_question=question)],
        ))

    prompts = []

    async def generate(prompt, **kwargs):
        prompts.append(prompt)
        if "requires_data" in kwargs["response_schema"]["properties"]:
            return json.dumps({"answer": answer, "requires_data": False})
        return json.dumps({"paragraphs": [{"kind": "explanation", "refs": ["E1"],
                                           "excerpt": answer}]})

    monkeypatch.setattr(runtime, "interpret_question", interpret)
    monkeypatch.setattr(query.gemini_text_to_sql, "_allow", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(query.gemini_text_to_sql, "_generate", generate)
    cid = new_conversation(browser)
    response = browser.post("/api/v1/query/stream" if stream else "/api/v1/query",
                            headers={"X-Conversation-Key": OWNER},
                            json={"question": "SMA là gì?", "conversation_id": cid})
    assert response.status_code == 200
    if stream:
        packets = [packet for packet in response.text.split("\n\n") if "data: " in packet]
        body = next(json.loads(packet.split("data: ", 1)[1])
                    for packet in packets if "event: result" in packet)
        progress = [json.loads(packet.split("data: ", 1)[1])
                    for packet in packets if "event: progress" in packet]
        assert [(event["stage"], event["state"]) for event in progress
                if event["stage"] in {"general", "synthesis"}] == [
            ("general", "running"), ("general", "completed"),
            ("synthesis", "running"), ("synthesis", "completed"),
        ]
    else:
        body = response.json()
    assert body["status"] == "success"
    assert body["synthesis"]["answer"] == "Giải thích chung: "+answer
    assert body["claims"] == [] and not market.calls
    assert len(prompts) == 2 and all(OWNER not in prompt for prompt in prompts)


@pytest.mark.parametrize("client", [True], indirect=True)
def test_slow_branch_leaves_final_ai_time_to_summarize_verified_market_result(
    client, monkeypatch
):
    import asyncio

    browser, _market, _calls = client
    query.get_settings().gemini_pool_turn_timeout_seconds = 1

    async def interpret(question, context, user_id, gateway):
        parsed = plan(question)
        data = parsed.model_dump()
        data["tasks"].append(dict(task_id="concept", service="general", operation="explain",
                                  interpreted_question="Giải thích SMA"))
        return QueryPlan.model_validate(data)

    async def slow_general(*args, **kwargs):
        await asyncio.sleep(2)
        raise AssertionError("unrelated slow branch was not cancelled")

    async def generate(prompt, **kwargs):
        return json.dumps({"paragraphs": [{"kind": "number", "refs": ["E1"]}]})

    monkeypatch.setattr(runtime, "interpret_question", interpret)
    monkeypatch.setattr(runtime, "execute_general_task", slow_general)
    monkeypatch.setattr(query.gemini_text_to_sql, "_allow", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(query.gemini_text_to_sql, "_generate", generate)
    response = browser.post("/api/v1/query", headers={"X-Conversation-Key": OWNER},
                            json={"question": "Giá Alpha và giải thích SMA",
                                  "conversation_id": new_conversation(browser)})
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "partial"
    assert body.get("synthesis"), "source execution consumed the whole final-AI budget"
    assert "12.345,67" in body["synthesis"]["answer"]


def test_market_timeout_keeps_public_sql_phase_in_owned_response(client, monkeypatch):
    import asyncio

    browser, market, _calls = client
    query.get_settings().gemini_pool_turn_timeout_seconds = 1

    async def blocked(task, **kwargs):
        kwargs["audit_sink"].update(phase="reviewing_sql", sql_origin="model",
                                    initial_sql="SELECT close FROM price_bars")
        await asyncio.sleep(3)

    monkeypatch.setattr(market, "execute", blocked)
    response = ask(browser, new_conversation(browser), "Giá Alpha")
    assert response.status_code == 200
    section = response.json()["sections"][0]
    assert section["reason"] == "request_deadline"
    assert section["sql_trace"]["phase"] == "reviewing_sql"
    assert section["sql_trace"]["status"] == "INTERRUPTED"


def test_market_sql_single_row_has_a_data_answer_for_channels_without_a_table():
    result = runtime.render_market_section(plan("Giá Alpha").tasks[0], {
        "market_query": {
            "row_count": 1,
            "columns": [
                {"name": "date", "description": "Phiên", "kind": "date", "unit": ""},
                {"name": "close", "description": "Giá đóng cửa", "kind": "number", "unit": "đồng"},
                {"name": "pe", "description": "P/E", "kind": "number", "unit": "lần"},
            ],
            "rows": [{"date": "2026-11-17", "close": "21000.000000", "pe": None}],
        },
    })
    assert result["answer"] == "Phiên: 2026-11-17\nGiá đóng cửa: 21.000 đồng\nP/E: chưa có dữ liệu"
    assert result["claims"] == []


@pytest.mark.parametrize("client", [True], indirect=True)
def test_mixed_news_editor_uses_the_domain_deadline_to_keep_sourced_answer(client, monkeypatch):
    from app.api.v1 import news_query

    browser, market, _calls = client
    market_execute = market.execute
    deadlines = {}

    async def interpret(question, context, user_id, gateway):
        data = plan(question).model_dump()
        data["tasks"].append(dict(task_id="event", service="news", operation="latest",
                                  interpreted_question="Tin AAA", constraints={"source_mode": "saved"}))
        return QueryPlan.model_validate(data)

    async def execute_market(task, **kwargs):
        deadlines["market"] = kwargs["deadline"]
        return await market_execute(task, **kwargs)

    async def answer_news(*args, **kwargs):
        return {"status": "success", "answer": "Tin đã xác minh", "warnings": [], "claims": []}

    async def edit_news(question, result, gateway, *, deadline, **kwargs):
        deadlines["news_editor"] = deadline
        return result

    async def synthesize(question, sections, gateway, *, deadline, **kwargs):
        deadlines["final"] = deadline
        return None, None

    monkeypatch.setattr(runtime, "interpret_question", interpret)
    monkeypatch.setattr(market, "execute", execute_market)
    monkeypatch.setattr(news_query, "answer_news_request", answer_news)
    monkeypatch.setattr(runtime, "synthesize_news_result", edit_news)
    monkeypatch.setattr(runtime, "synthesize_answer", synthesize)
    response = ask(browser, new_conversation(browser), "Giá Alpha và tin của Alpha")
    assert response.status_code == 200
    assert response.json()["status"] == "success"
    assert deadlines["market"] == deadlines["news_editor"] < deadlines["final"]
