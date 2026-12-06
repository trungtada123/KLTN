"""A short continuation must retain one sourced dividend program and its mode."""

from datetime import UTC, datetime

import pytest
from app.api.v1 import news_query, query
from app.contexts.news.application.evidence_coverage import coverage_requirements
from app.contexts.query.application.domain_requests import news_request_from_task
from app.contexts.query.application.news_continuation import dividend_followup_plan
from app.contexts.query.application.query_plan import QueryPlan
from app.contexts.query.infrastructure import ai_query_runtime as runtime
from test_ai_query_runtime import ask, new_conversation
from test_ai_query_runtime import client as client

HPG = (
    "Chỉ xem kho tin đã lưu. Cổ tức năm 2024 của Hòa Phát thay đổi thế nào "
    "từ dự kiến ban đầu đến nghị quyết điều chỉnh?"
)
TCB = "Vụ cổ tức tiền mặt 2024 của Techcombank, chốt danh sách hôm nào và dự kiến trả hôm nào?"
FORM = "Vậy theo phương án cuối cùng, cổ đông có nhận tiền mặt cho đợt cổ tức đó không?"
SHORT_FORM = "Vậy cuối cùng cổ đông có nhận tiền mặt cho đợt đó không?"
AS_OF = datetime(2026, 11, 8, 12, tzinfo=UTC)


def prior(question, ticker):
    return QueryPlan.model_validate({
        "original_question": question,
        "action": "execute",
        "tasks": [{
            "task_id": "dividend",
            "service": "news",
            "operation": "evolution",
            "interpreted_question": question,
            "entities": [{"mention": ticker, "ticker": ticker, "entity_id": ticker}],
            "constraints": {"source_mode": "saved"},
        }],
    })


def bind(question, *plans):
    return dividend_followup_plan(question, {
        "history": [{"plan": plan.model_dump(mode="json")} for plan in plans],
    })


@pytest.mark.parametrize(("question", "previous", "ticker", "target"), [
    (FORM, HPG, "HPG", "dividend_amount"),
    (SHORT_FORM, HPG, "HPG", "dividend_amount"),
    ("Thế cổ phiếu được giao dịch từ ngày nào?", HPG, "HPG", "dividend_trading_date"),
    ("Vậy đã trả chưa?", TCB, "TCB", "actual_payment"),
    ("Thế thì hẹn trả hôm nào?", TCB, "TCB", "payment_date"),
    ("Còn chốt quyền ngày nào?", TCB, "TCB", "record_date"),
])
def test_binds_event_and_replaces_the_requested_fact(question, previous, ticker, target):
    first_plan = prior(previous, ticker)
    plan = bind(question, first_plan)
    assert plan is not None and plan.original_question == question
    [task] = plan.tasks
    assert coverage_requirements(task.interpreted_question) == (target,)
    assert not task.constraints.compare_previous
    assert first_plan.tasks[0].interpreted_question == previous
    query = news_request_from_task(task, as_of=AS_OF, literal_question=task.interpreted_question)
    assert query.mode == "snapshot" and query.tickers == [ticker]
    assert query.window_start.date().isoformat() == "2023-12-31"


def test_followup_inherits_the_last_bound_dividend_after_multiple_turns():
    first = prior(HPG, "HPG")
    second = bind(FORM, first)
    assert second is not None
    latest = bind("Thế cổ phiếu giao dịch ngày nào?", first, second)
    assert latest is not None and latest.tasks[0].entities[0].ticker == "HPG"
    assert "2024" in latest.tasks[0].interpreted_question


@pytest.mark.parametrize(("question", "previous", "ticker"), [
    ("Còn VNM đã trả chưa?", HPG, "HPG"),
    ("Thế giá đóng cửa hôm nay?", HPG, "HPG"),
    ("Còn cổ tức 2025 có tiền mặt không?", HPG, "HPG"),
    (FORM, "Cổ tức HPG và TCB năm 2024 có gì?", "HPG"),
    (FORM, "Cổ tức năm 2024 và 2025 của HPG thay đổi ra sao?", "HPG"),
    (FORM, "Tạm ứng cổ tức năm 2026 của VNM có gì?", "VNM"),
    (FORM, "Tin mới nhất về cổ tức của HPG", "HPG"),
    (FORM, HPG, "TCB"),
])
def test_leaves_new_or_ambiguous_requests_to_the_normal_planner(question, previous, ticker):
    assert bind(question, prior(previous, ticker)) is None


@pytest.mark.parametrize(("first_question", "ticker", "followup", "target"), [
    (HPG, "HPG", FORM, "dividend_amount"),
    (TCB, "TCB", "Thế đã trả chưa?", "actual_payment"),
])
def test_http_same_event_followup_can_retrieve_while_model_is_unavailable(
    client, monkeypatch, first_question, ticker, followup, target,
):
    browser, market, _ = client
    settings = query.get_settings().model_copy(update={"news_retrieval": "bm25"})
    monkeypatch.setattr(news_query, "get_settings", lambda: settings)
    monkeypatch.setattr(query, "get_settings", lambda: settings)
    conversation = new_conversation(browser)
    plans, queries = [], []

    async def interpret(question, context, user_id, gateway):
        plans.append(question)
        if question == first_question:
            return prior(question, ticker)
        raise runtime.GeminiUnavailable

    async def answer(
        request, db, user_id, *, planned_query, force_refresh=False, ranking_question=None,
    ):
        queries.append(planned_query)
        return {
            "status": "insufficient_evidence", "answer": "Đã tìm nguồn lưu.",
            "warnings": [], "claims": [], "dataset_snapshot_id": "checked-news",
        }

    monkeypatch.setattr(runtime, "interpret_question", interpret)
    monkeypatch.setattr(news_query, "answer_news_request", answer)
    first = ask(browser, conversation, first_question)
    assert first.status_code == 200, first.text
    assert first.json().get("sections", []), first.json()
    assert first.json()["sections"][0]["service"] == "news"
    body = ask(browser, conversation, followup).json()
    assert body["query_plan"]["original_question"] == followup
    assert len(body["sections"]) == 1 and body["sections"][0]["service"] == "news"
    assert plans == [first_question] and not market.calls
    program = queries[-1]
    assert program.mode == "snapshot" and program.tickers == [ticker]
    assert program.window_start.date().isoformat() == "2023-12-31"
    assert coverage_requirements(program.question) == (target,)
