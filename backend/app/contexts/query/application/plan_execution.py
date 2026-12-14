"""Execute one confirmed plan without classifying the question a second time."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from app.contexts.query.application.query_plan import QueryPlan, QueryTask

TaskExecutor = Callable[[QueryTask, Mapping[str, dict]], Awaitable[dict]]


async def execute_query_plan(
    plan: QueryPlan,
    executors: Mapping[str, TaskExecutor],
    *,
    deadline: float,
    financial_deadline: float | None = None,
) -> dict[str, Any]:
    """Preserve usable sections when another domain needs clarification/fails.

    All financial tasks share one absolute cutoff, including time waiting for
    dependencies. Other tasks keep the original monotonic deadline. This function grants no document, DB or credential
    rights and retries no task. It never calls legacy question classifiers.
    """
    owned: dict[str, asyncio.Task] = {}

    async def run(task: QueryTask) -> dict:
        if task.missing_fields:
            return {"status": "clarify", "missing_fields": list(task.missing_fields)}
        executor = executors.get(task.service)
        if executor is None:
            return {"status": "unavailable", "reason": "service_not_enabled"}
        try:
            cutoff = (
                financial_deadline
                if task.service == "financial" and financial_deadline is not None
                else deadline
            )
            remaining = cutoff - time.monotonic()
            if remaining <= 0:
                return {"status": "unavailable", "reason": "request_deadline"}
            async with asyncio.timeout(remaining):
                dependencies = {
                    key: await asyncio.shield(owned[key]) for key in task.depends_on
                }
                if any(value["status"] not in {"complete", "partial"}
                       for value in dependencies.values()):
                    return {"status": "source_limited", "reason": "dependency_not_complete"}
                response = await executor(task, dependencies)
            if not isinstance(response, dict) or response.get("status") not in {
                "complete",
                "partial",
                "source_limited",
                "clarify",
                "unavailable",
                "review_required",
            }:
                return {"status": "unavailable", "reason": "invalid_domain_response"}
            return response
        except TimeoutError:
            return {"status": "unavailable", "reason": "request_deadline"}
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Never expose provider exception bodies, keys, SQL connection
            # strings or private source text in an unrelated domain's result.
            return {
                "status": "unavailable",
                "reason": "domain_execution_error",
                "error_type": type(exc).__name__,
            }

    # Schedule the entire validated DAG. Each task waits only for its own
    # dependencies, not for unrelated tasks in the same execution wave.
    async def execute_owned(task):
        response = await run(task)
        return {**response, "task_id": task.task_id, "service": task.service}

    owned = {task.task_id: asyncio.create_task(execute_owned(task)) for task in plan.tasks}
    try:
        responses = await asyncio.gather(*(owned[task.task_id] for task in plan.tasks))
    except BaseException:
        for child in owned.values():
            if not child.done() and not child.cancelling():
                child.cancel()
        await asyncio.gather(*owned.values(), return_exceptions=True)
        raise
    sections = [
        {**response, "task_id": task.task_id, "service": task.service}
        for task, response in zip(plan.tasks, responses, strict=True)
    ]
    status = (
        "complete" if all(section["status"] == "complete" for section in sections) else "partial"
    )
    return {
        "status": status,
        "sections": sections,
        "clarification": plan.clarification.model_dump(mode="json") if plan.clarification else None,
        "owner_scoped": "financial" in plan.services,
    }
