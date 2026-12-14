"""Simulated executor faults/dependency controls, separate from real acceptance."""

import asyncio
import time

import pytest
from app.contexts.query.application.plan_execution import execute_query_plan
from app.contexts.query.application.query_plan import QueryPlan


def plan(tasks, **updates):
    return QueryPlan(
        version="finagent-query-plan-v1",
        original_question="Original request",
        action="execute",
        tasks=tasks,
        **updates,
    )


def task(name, service="market", **updates):
    result = dict(
        task_id=name,
        service=service,
        operation="quote" if service == "market" else "lookup",
        interpreted_question="Same requested task",
    )
    result.update(updates)
    return result


@pytest.mark.asyncio
async def test_one_domain_error_does_not_remove_another_verified_result():
    async def market(_task, _deps):
        return {"status": "complete", "value": "verified-market-value"}

    async def financial(_task, _deps):
        raise RuntimeError("PRIVATE_PROVIDER_SECRET")

    p = plan([task("m"), task("f", "financial")])
    result = await execute_query_plan(
        p, {"market": market, "financial": financial}, deadline=time.monotonic() + 1
    )
    assert result["sections"][0]["value"] == "verified-market-value"
    assert result["sections"][1]["status"] == "unavailable"
    assert "PRIVATE_PROVIDER_SECRET" not in str(result)
    assert result["owner_scoped"]


@pytest.mark.asyncio
async def test_clarification_only_blocks_task_with_unresolved_fields():
    async def market(_task, _deps):
        return {"status": "complete"}

    p = QueryPlan(
        version="finagent-query-plan-v1",
        original_question="Request",
        action="clarify",
        tasks=[task("m"), task("f", "financial", missing_fields=["profit_type"])],
        clarification={
            "fields": ["profit_type"],
            "question": "Trước hay sau thuế?",
            "task_ids": ["f"],
        },
    )
    result = await execute_query_plan(p, {"market": market}, deadline=time.monotonic() + 1)
    assert [r["status"] for r in result["sections"]] == ["complete", "clarify"]


@pytest.mark.asyncio
async def test_dependent_calculation_receives_only_completed_operands_in_order():
    async def execute(t, deps):
        if t.task_id == "subtract":
            assert list(deps) == ["left", "right"]
            return {"status": "complete", "value": deps["left"]["value"] - deps["right"]["value"]}
        return {"status": "complete", "value": 10 if t.task_id == "left" else -2}

    p = plan(
        [
            task("left", "financial"),
            task("right", "financial"),
            task("subtract", "financial", operation="calculate", depends_on=["left", "right"]),
        ]
    )
    result = await execute_query_plan(p, {"financial": execute}, deadline=time.monotonic() + 1)
    assert result["sections"][-1]["value"] == 12


@pytest.mark.asyncio
async def test_dependency_without_source_cannot_be_used_for_calculation():
    calls = []

    async def execute(t, _deps):
        calls.append(t.task_id)
        return {"status": "source_limited"}

    p = plan(
        [
            task("operand", "financial"),
            task("result", "financial", operation="calculate", depends_on=["operand"]),
        ]
    )
    result = await execute_query_plan(p, {"financial": execute}, deadline=time.monotonic() + 1)
    assert calls == ["operand"]
    assert result["sections"][-1]["reason"] == "dependency_not_complete"


@pytest.mark.asyncio
async def test_whole_request_deadline_does_not_retry_or_wait_per_key():
    calls = []

    async def execute(t, _deps):
        calls.append(t.task_id)
        await asyncio.sleep(1)
        return {"status": "complete"}

    begin = time.monotonic()
    result = await execute_query_plan(plan([task("m")]), {"market": execute}, deadline=begin + 0.02)
    assert calls == ["m"]
    assert time.monotonic() - begin < 0.5
    assert result["sections"][0]["reason"] == "request_deadline"


@pytest.mark.asyncio
async def test_cancellation_is_propagated_instead_of_returning_success():
    async def execute(_task, _deps):
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await execute_query_plan(
            plan([task("m")]), {"market": execute}, deadline=time.monotonic() + 1
        )


async def test_ready_dependency_runs_without_waiting_for_unrelated_slow_branch():
    release_news = asyncio.Event()
    calls = []

    async def execute(requested, dependencies):
        calls.append(requested.task_id)
        if requested.task_id == "slow_news":
            await release_news.wait()
        if requested.task_id == "calculation":
            assert dependencies["operand"]["value"] == "verified"
            assert dependencies["operand"]["task_id"] == "operand"
            assert dependencies["operand"]["service"] == "market"
            release_news.set()
        return {"status": "complete", "value": "verified"}

    requested = plan([
        task("operand"), task("slow_news", "news"),
        task("calculation", operation="calculate", depends_on=["operand"]),
    ])
    result = await execute_query_plan(
        requested, {"market": execute, "news": execute}, deadline=time.monotonic()+.5,
    )
    assert result["status"] == "complete"
    assert set(calls) == {"operand", "calculation", "slow_news"}
    assert [section["task_id"] for section in result["sections"]] == [
        "operand", "slow_news", "calculation",
    ]


async def test_executor_cannot_relabel_its_task_or_domain():
    async def execute(requested, dependencies):
        return {"status": "complete", "task_id": "other_private_task", "service": "financial"}

    result = await execute_query_plan(
        plan([task("market_task")]), {"market": execute}, deadline=time.monotonic()+1,
    )
    assert result["sections"][0]["task_id"] == "market_task"
    assert result["sections"][0]["service"] == "market"


@pytest.mark.asyncio
async def test_financial_budget_does_not_extend_market():
    async def execute(t, _deps):
        await asyncio.sleep(0.06)
        return {"status": "complete"}

    now = time.monotonic()
    outcome = await execute_query_plan(
        plan([task("m"), task("f", "financial")]),
        {"financial": execute, "market": execute},
        deadline=now + 0.02, financial_deadline=now + 1,
    )
    assert outcome["sections"][0]["reason"] == "request_deadline"
    assert outcome["sections"][1]["status"] == "complete"


@pytest.mark.asyncio
async def test_expired_financial_budget_does_not_start_work():
    async def execute(t, _deps):
        return {"status": "complete"}

    outcome = await execute_query_plan(
        plan([task("f", "financial")]), {"financial": execute},
        deadline=time.monotonic() + 1, financial_deadline=time.monotonic() - 1,
    )
    assert outcome["sections"][0]["reason"] == "request_deadline"
