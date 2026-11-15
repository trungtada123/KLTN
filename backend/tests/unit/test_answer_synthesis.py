import asyncio
import json
from time import monotonic

import pytest
from app.contexts.query.application import answer_synthesis as synthesis


def _number(ref, ticker="HPG", **changes):
    return {
        "ref": ref, "task_id": "market", "service": "market", "kind": "number",
        "ticker": ticker, "metric": "price_bars.volume", "operation": "compare",
        "aggregation": "mean", "value": "200", "unit": "cổ phiếu/phiên",
        "period_end": "2026-11-06", "session_dates": ["2026-11-06"], **changes,
    }


def _draft(*blocks):
    return json.dumps({"paragraphs": blocks})


def test_comparison_uses_the_verified_sessions_and_computes_the_gap():
    evidence = [_number("E1"), _number("E2", "FPT", value="125")]
    draft = _draft({"kind": "compare", "refs": ["E2", "E1"]})
    result = synthesis._render_draft(draft, evidence)
    assert "HPG cao hơn FPT 75 cổ phiếu/phiên" in result["answer"]
    assert result["source_refs"] == ["E2", "E1"]
    evidence[1]["session_dates"] = ["2026-11-05"]
    with pytest.raises(ValueError, match="comparable"):
        synthesis._render_draft(draft, evidence)


def test_sign_change_uses_ordered_proofs_across_financial_tasks():
    fields = {
        "service": "financial", "metric": "Lưu chuyển tiền thuần", "unit": "vnd",
        "scope": "separate", "source": {"page": 10, "row_code": "50"},
    }
    rows = [
        _number("E1", "SAWACO", task_id="new", period_end="2025-09-30", value="40", **fields),
        _number("E2", "SAWACO", task_id="old", period_end="2024-09-30", value="-27", **fields),
        _number("E3", "SAWACO", task_id="calc", formula="subtract", value="67",
                operand_refs=["E1", "E2"], **fields),
    ]
    draft = _draft({"kind": "sign_change", "refs": ["E3"]})
    result = synthesis._render_draft(draft, rows)
    assert "chuyển từ âm sang dương" in result["answer"]
    assert "mã dòng 50, trang PDF 10" in result["answer"]
    assert "67 đồng" in result["answer"]
    assert result["source_refs"] == ["E3", "E1", "E2"]
    rows[0]["scope"] = "consolidated"
    with pytest.raises(ValueError, match="ordered periods"):
        synthesis._render_draft(draft, rows)


@pytest.mark.parametrize("blocks", [
    [{"kind": "number", "refs": ["E7"]}],
    [{"kind": "number", "refs": ["E1"], "value": "999"}],
    [{"kind": "number", "refs": ["E1"]}],
    [{"kind": "number", "refs": ["E1"]},
     {"kind": "excerpt", "refs": ["E2"], "excerpt": "Không có câu này trong nguồn."}],
])
def test_draft_rejects_invented_sources_amounts_and_omitted_tasks(blocks):
    evidence = [_number("E1"), {
        "ref": "E2", "task_id": "news", "service": "news", "kind": "passage",
        "text": "Bài báo xác nhận tên hạng mục giải thưởng.",
    }]
    with pytest.raises(ValueError):
        synthesis._render_draft(_draft(*blocks), evidence)


@pytest.mark.asyncio
async def test_synthesis_budget_and_cancellation_are_bounded(monkeypatch):
    monkeypatch.setattr(synthesis, "synthesis_evidence", lambda _: [_number("E1")])
    admitted, generated = [], asyncio.Event()

    class Gateway:
        def _allow(self, user_id, *, calls):
            admitted.append((user_id, calls))

        async def _generate(self, *_args, **_kwargs):
            generated.set()
            await asyncio.Future()

    gateway = Gateway()
    assert await synthesis.synthesize_answer(
        "Câu hỏi", [], gateway, user_id="test", deadline=monotonic(),
    ) == (None, "query_synthesis_budget")
    assert admitted == []
    task = asyncio.create_task(synthesis.synthesize_answer(
        "Câu hỏi", [], gateway, user_id="test", deadline=monotonic() + 2,
    ))
    await asyncio.wait_for(generated.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert admitted == [("test", 1)]
