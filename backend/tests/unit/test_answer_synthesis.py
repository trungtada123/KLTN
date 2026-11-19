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


@pytest.mark.asyncio
@pytest.mark.parametrize("deadline,expected", [(190.0, 24.0), (105.0, 5.0)])
async def test_synthesis_uses_request_budget_without_exceeding_turn(monkeypatch, deadline, expected):
    from contextlib import asynccontextmanager

    observed = []
    monkeypatch.setattr(synthesis, "monotonic", lambda: 100.0)
    monkeypatch.setattr(synthesis, "synthesis_evidence", lambda _: [_number("E1")])

    @asynccontextmanager
    async def timeout(seconds):
        observed.append(seconds)
        raise TimeoutError
        yield  # pragma: no cover

    monkeypatch.setattr(synthesis.asyncio, "timeout", timeout)
    result = await synthesis.synthesize_answer(
        "Câu hỏi", [], object(), user_id="test", deadline=deadline,
        request_timeout_seconds=24.0,
    )
    assert observed == [expected]
    assert result == (None, "query_synthesis_timeout")


async def test_final_answer_discloses_when_long_history_was_summarized_from_a_subset():
    sections = [{"service": "market", "task_id": "history", "status": "complete",
                 "task": {"operation": "history"}, "claims": [{
                     "claim_type": "market_metric", "support_status": "supported",
                     "ticker": "HPG", "metric": "price_bars.close",
                     "value": {"value": "0", "unit": "VND/cổ phiếu", "inputs": [
                         {"date": f"2026-10-{day:02d}", "value": str(100+day)}
                         for day in range(1, 21)
                     ]},
                 }]}]

    class Gateway:
        def _allow(self, *args, **kwargs):
            pass

        async def _generate(self, prompt, **kwargs):
            payload = json.loads(prompt.rsplit("\n", 1)[1])
            assert payload["coverage_limited"] is True
            return _draft(*[{"kind": "number", "refs": [row["ref"]]}
                            for row in payload["evidence"]])

    result, warning = await synthesis.synthesize_answer(
        "Lịch sử 20 phiên", sections, Gateway(), user_id="owner", deadline=monotonic()+2,
    )
    assert warning is None
    assert "Phần tổng hợp chỉ trình bày một phần dữ kiện" in result["answer"]


def test_indicator_summary_keeps_period_and_rounds_display_without_altering_evidence():
    fact = _number("E1", metric="rsi", operation="indicator", aggregation="none",
                   indicator_period=14, value="50.57471264367816091954022988505746", unit="điểm")
    result = synthesis._render_draft(_draft({"kind": "number", "refs": ["E1"]}), [fact])
    assert "RSI 14" in result["answer"]
    assert "50,57 điểm" in result["answer"]
    assert fact["value"] == "50.57471264367816091954022988505746"


def test_final_answer_cannot_omit_a_missing_sql_measure():
    notice = "P/E trả về NULL, chưa có giá trị để kết luận."
    facts = [_number("E1", operation="query", metric="Giá đóng cửa", value="21000", unit="VND"),
             {"ref": "E2", "task_id": "market", "service": "market", "kind": "passage",
              "required": True, "text": notice, "source": {"name": "SSI FCData · SQL"}}]
    with pytest.raises(ValueError, match="required data limitation"):
        synthesis._render_draft(_draft({"kind": "number", "refs": ["E1"]}), facts)
    result = synthesis._render_draft(_draft({"kind": "number", "refs": ["E1"]},
        {"kind": "excerpt", "refs": ["E2"], "excerpt": notice}), facts)
    assert "P/E trả về NULL" in result["answer"]
