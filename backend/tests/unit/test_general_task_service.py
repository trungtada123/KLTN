import asyncio
import json
import time

import pytest
from app.contexts.query.application.answer_synthesis import _render_draft
from app.contexts.query.application.answer_synthesis_evidence import synthesis_evidence
from app.contexts.query.application.query_plan import QueryTask
from app.contexts.query.infrastructure.general_task_service import execute_general_task


class Gateway:
    def __init__(self, value):
        self.value, self.prompts = value, []

    def _allow(self, *_args, **_kwargs):
        pass

    async def _generate(self, prompt, **_kwargs):
        self.prompts.append(prompt)
        if isinstance(self.value, BaseException):
            raise self.value
        return self.value


def task():
    return QueryTask.model_validate(dict(
        task_id="concept", service="general", operation="explain",
        interpreted_question="SMA có nghĩa là gì?",
        constraints={"document_id": "PRIVATE_DOCUMENT_SENTINEL"},
        unverified_hints=["PRIVATE_HINT_SENTINEL"],
    ))


async def test_general_draft_receives_only_assigned_question_then_enters_final_synthesis():
    answer = "SMA là trung bình cộng của các giá đóng cửa trong số phiên được chọn."
    gateway = Gateway(json.dumps({"answer": answer, "requires_data": False}))
    result = await execute_general_task(task(), gateway, user_id="PRIVATE_OWNER_SENTINEL",
                                        deadline=time.monotonic()+1)
    assert result["status"] == "complete" and result["claims"] == []
    assert "SENTINEL" not in gateway.prompts[0]
    evidence = synthesis_evidence([{**result, "task_id": "concept", "service": "general"}])
    assert evidence[0]["kind"] == "explanation"
    assert "SENTINEL" not in str(evidence)
    final = _render_draft(json.dumps({"paragraphs": [{
        "kind": "explanation", "refs": ["E1"], "excerpt": answer,
    }]}), evidence)
    assert final["answer"] == "Giải thích chung: "+answer
    with pytest.raises(ValueError):
        _render_draft(json.dumps({"paragraphs": [{"kind": "number", "refs": ["E1"]}]}), evidence)


@pytest.mark.parametrize("payload", [
    {"answer": "Cần kiểm giá từ DB.", "requires_data": True},
    {"answer": "", "requires_data": False},
    {"answer": "bogus", "requires_data": "false"},
])
async def test_general_cannot_certify_unavailable_data_or_invalid_model_output(payload):
    result = await execute_general_task(task(), Gateway(json.dumps(payload)), user_id="owner",
                                        deadline=time.monotonic()+1)
    assert result["status"] != "complete"
    assert "explanation" not in result and result["claims"] == []


async def test_general_cancellation_propagates_and_expired_budget_does_not_call_model():
    gateway = Gateway(asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await execute_general_task(task(), gateway, user_id="owner", deadline=time.monotonic()+1)
    gateway.prompts.clear()
    result = await execute_general_task(
        task(), gateway, user_id="owner", deadline=time.monotonic()-1
    )
    assert result["status"] == "unavailable" and not gateway.prompts
