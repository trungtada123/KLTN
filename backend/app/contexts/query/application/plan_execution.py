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
) -> dict[str, Any]:
    """Preserve usable sections when another domain needs clarification/fails.

    The caller supplies authenticated, domain-specific executors and one shared
    monotonic deadline. This function grants no document, DB or credential
    rights and retries no task. It never calls legacy question classifiers.
    """
    outcomes: dict[str, dict] = {}
    waiting = {task.task_id: task for task in plan.tasks}

    async def run(task: QueryTask) -> dict:
        if task.missing_fields:
            return {"status": "clarify", "missing_fields": list(task.missing_fields)}
        if any(outcomes[key]["status"] not in {"complete", "partial"} for key in task.depends_on):
            return {"status": "source_limited", "reason": "dependency_not_complete"}
        executor = executors.get(task.service)
        if executor is None:
            return {"status": "unavailable", "reason": "service_not_enabled"}
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {"status": "unavailable", "reason": "request_deadline"}
            async with asyncio.timeout(remaining):
                response = await executor(task, {key: outcomes[key] for key in task.depends_on})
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

    while waiting:
        ready = [
            task for task in waiting.values() if all(key in outcomes for key in task.depends_on)
        ]
        if not ready:
            raise ValueError("Unresolvable task dependency graph")
        responses = await asyncio.gather(*(run(task) for task in ready))
        for task, response in zip(ready, responses, strict=True):
            outcomes[task.task_id] = {"task_id": task.task_id, "service": task.service, **response}
            waiting.pop(task.task_id)
    sections = [outcomes[task.task_id] for task in plan.tasks]
    status = (
        "complete" if all(section["status"] == "complete" for section in sections) else "partial"
    )
    return {
        "status": status,
        "sections": sections,
        "clarification": plan.clarification.model_dump(mode="json") if plan.clarification else None,
        "owner_scoped": "financial" in plan.services,
    }
