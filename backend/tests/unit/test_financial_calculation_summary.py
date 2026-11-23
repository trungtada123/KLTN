import asyncio
import json
from time import monotonic
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from app.contexts.query.application.financial_calculation_summary import (
    compose_financial_calculations,
)


def _verified_section():
    return {
        "task_id": "compare",
        "service": "financial",
        "status": "complete",
        "answer": "Giảm 6,78% so với cùng kỳ.",
        "calculation": {
            "formula": "percent_change",
            "value": "-6.7836083",
            "unit": "percent",
            "operand_proofs": [
                {
                    "source_id": "cell_now",
                    "document_id": "report",
                    "value": "12511958",
                    "unit": "million_vnd",
                    "day": "2025-06-30",
                },
                {
                    "source_id": "cell_then",
                    "document_id": "report",
                    "value": "13422487",
                    "unit": "million_vnd",
                    "day": "2024-06-30",
                },
            ],
        },
    }


@pytest.mark.asyncio
async def test_equivalent_printed_labels_keep_a_cross_report_decrease_unsigned():
    section = _verified_section()
    section["calculation"].update(formula="subtract", unit="vnd", value="-4252268675")
    current, previous = section["calculation"]["operand_proofs"]
    current["label"] = "I. Tiền và các khoản tương đương tiền"
    previous["label"] = "Tiền và các khoản tương đương tiền"
    gateway = SimpleNamespace(_allow=Mock(), _generate=AsyncMock(
        return_value=json.dumps({"answer": "Tiền và các khoản tương đương tiền giảm {result1}."}),
    ))
    summary, _ = await compose_financial_calculations(
        "Tiền và các khoản tương đương tiền tăng hay giảm bao nhiêu?", [section], gateway,
        user_id="guest", deadline=monotonic() + 10, settings=None,
    )
    assert summary["answer"] == "Tiền và các khoản tương đương tiền giảm 4.252.268.675 đồng."


@pytest.mark.asyncio
@pytest.mark.parametrize("model_omits_period_values", [False, True])
async def test_period_comparison_summary_preserves_both_calculated_currency_values(model_omits_period_values):
    section = _verified_section()
    section["calculation"].update(
        formula="expression", unit="vnd", value="-98174156759", result="change",
        steps=[
            {"id": "now", "op": "subtract", "args": ["income25", "expense25"],
             "day": "2025-09-30", "period_start": "2025-07-01", "unit": "vnd",
             "value": "103164554594"},
            {"id": "then", "op": "subtract", "args": ["income24", "expense24"],
             "day": "2024-09-30", "period_start": "2024-07-01", "unit": "vnd",
             "value": "201338711353"},
            {"id": "change", "op": "subtract", "args": ["now", "then"],
             "day": "2025-09-30", "period_start": "2025-07-01", "unit": "vnd",
             "value": "-98174156759"},
        ],
    )
    rewrite = (
        "Chênh lệch {result1}." if model_omits_period_values
        else "Kỳ này còn {current1}, kỳ trước là {prior1}. Kết quả {result1}."
    )
    gateway = SimpleNamespace(
        _allow=Mock(), _generate=AsyncMock(return_value=json.dumps({"answer": rewrite})),
    )
    summary, _ = await compose_financial_calculations(
        "Doanh thu trừ chi phí tài chính còn bao nhiêu và thay đổi thế nào?",
        [section], gateway, user_id="guest", deadline=monotonic() + 10, settings=object(),
    )
    assert summary["mode"] == ("fallback" if model_omits_period_values else "ai")
    assert "103.164.554.594 đồng" in summary["answer"]
    assert "201.338.711.353 đồng" in summary["answer"]
    assert "giảm 98.174.156.759 đồng" in summary["answer"]


@pytest.mark.asyncio
async def test_profit_attribution_summary_distinguishes_owner_share_from_standalone_profit():
    section = _verified_section()
    section["calculation"].update(
        formula="expression", unit="vnd", value="75", result="total",
        profit_attribution={"total": "75", "parent": "80", "noncontrolling": "-5",
                            "standalone": "32"},
    )
    gateway = SimpleNamespace(
        _allow=Mock(), _generate=AsyncMock(return_value=json.dumps({
            "answer": "Tổng lãi hợp nhất là {result1}, gồm {parent1} của cổ đông công ty mẹ "
                      "và {noncontrolling1} của cổ đông không kiểm soát. "
                      "Trên bản riêng, công ty mẹ lãi {standalone1}.",
        })),
    )
    summary, _ = await compose_financial_calculations(
        "Vì sao lợi nhuận của cổ đông mẹ cao hơn cả nhóm? Bản riêng bao nhiêu?",
        [section], gateway, user_id="guest", deadline=monotonic() + 10, settings=object(),
    )

    assert summary["mode"] == "ai"
    assert "75 đồng, gồm 80 đồng" in summary["answer"]
    assert "-5 đồng của cổ đông không kiểm soát" in summary["answer"]
    assert "bản riêng, công ty mẹ lãi 32 đồng" in summary["answer"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rewrite, expected_mode",
    [("Thu nhập {result1} so với cùng kỳ, chênh lệch là {amount1}.", "ai"),
     ("Thu nhập {result1} so với cùng kỳ.", "fallback")],
)
async def test_growth_summary_preserves_the_reported_currency_change(rewrite, expected_mode):
    section = _verified_section()
    section["answer"] = "Chênh lệch là -910.529 triệu đồng, tỷ lệ thay đổi -6,78%."
    section["calculation"]["absolute_change"] = {"value": "-910529", "unit": "million_vnd"}
    gateway = SimpleNamespace(
        _allow=Mock(), _generate=AsyncMock(return_value=json.dumps({"answer": rewrite})),
    )
    summary, _ = await compose_financial_calculations(
        "Tính mức tăng giảm cả bằng tiền lẫn tỷ lệ.", [section], gateway,
        user_id="guest", deadline=monotonic() + 10, settings=object(),
    )
    assert summary["mode"] == expected_mode
    assert "-910.529 triệu đồng" in summary["answer"]
    assert "6,78%" in summary["answer"]


@pytest.mark.asyncio
@pytest.mark.parametrize("omit_inputs", [False, True])
async def test_growth_summary_includes_both_source_values_when_requested(omit_inputs):
    section = _verified_section()
    section["answer"] = "Chênh lệch là -910.529 triệu đồng, tỷ lệ thay đổi -6,78%."
    section["calculation"]["absolute_change"] = {"value": "-910529", "unit": "million_vnd"}
    rewrite = "Thu nhập {result1}, chênh lệch {amount1}."
    if not omit_inputs:
        rewrite += " Kỳ này là {current1}, kỳ trước là {prior1}."
    gateway = SimpleNamespace(
        _allow=Mock(), _generate=AsyncMock(return_value=json.dumps({"answer": rewrite})),
    )

    summary, _ = await compose_financial_calculations(
        "Tính chênh lệch tiền và tỷ lệ, nêu hai số gốc.", [section], gateway,
        user_id="guest", deadline=monotonic() + 10, settings=None,
    )

    assert summary["mode"] == ("fallback" if omit_inputs else "ai")
    for amount in ("12.511.958", "13.422.487", "-910.529", "6,78%"):
        assert amount in summary["answer"]


@pytest.mark.asyncio
async def test_financial_composition_uses_certified_results_and_cites_only_existing_sources():
    section = _verified_section()
    gateway = SimpleNamespace(
        _allow=Mock(),
        _generate=AsyncMock(
            return_value=json.dumps(
                {
                    "answer": "Thu nhập lãi thuần của ACB {result1} so với cùng kỳ.",
                }
            )
        ),
    )
    report_settings = object()
    summary, task_ids = await compose_financial_calculations(
        "ACB tăng hay giảm?",
        [section],
        gateway,
        user_id="guest",
        deadline=monotonic() + 10,
        settings=report_settings,
    )
    assert summary["answer"] == "Thu nhập lãi thuần của ACB giảm 6,78% so với cùng kỳ."
    assert summary["mode"] == "ai"
    assert task_ids == {"compare"}
    gateway._allow.assert_called_once_with("guest", calls=1)
    request = gateway._generate.await_args
    assert '"source_id": "cell_then"' in request.args[0]
    assert request.kwargs["financial_settings"] is report_settings
    assert section["calculation"]["operand_proofs"][0]["source_id"] == "cell_now"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rewrite",
    [
        "Thu nhập tăng 6,78% so với cùng kỳ.",
        "Thu nhập không {result1} so với cùng kỳ.",
        "Thu nhập {result1} do {unknown1}.",
        "Thu nhập giữ nguyên so với cùng kỳ.",
    ],
)
async def test_financial_composition_rejects_unverified_numbers_directions_and_references(rewrite):
    section = _verified_section()
    gateway = SimpleNamespace(
        _allow=Mock(), _generate=AsyncMock(return_value=json.dumps({"answer": rewrite}))
    )
    summary, _ = await compose_financial_calculations(
        "Tăng hay giảm?",
        [section],
        gateway,
        user_id="guest",
        deadline=monotonic() + 10,
        settings=None,
    )
    assert summary["mode"] == "fallback"
    assert summary["answer"] == section["answer"]


@pytest.mark.asyncio
async def test_financial_composition_failure_preserves_answer_and_partial_does_not_call_ai():
    section = _verified_section()
    gateway = SimpleNamespace(_allow=Mock(), _generate=AsyncMock(side_effect=TimeoutError))
    summary, _ = await compose_financial_calculations(
        "Tăng hay giảm?",
        [section],
        gateway,
        user_id="guest",
        deadline=monotonic() + 10,
        settings=None,
    )
    assert summary["mode"] == "fallback"
    gateway._generate.assert_awaited_once()
    section["status"] = "source_limited"
    assert await compose_financial_calculations(
        "Tăng hay giảm?",
        [section],
        gateway,
        user_id="guest",
        deadline=monotonic() + 10,
        settings=None,
    ) == (None, set())
    gateway._generate.assert_awaited_once()


@pytest.mark.asyncio
async def test_financial_composition_propagates_cancellation():
    gateway = SimpleNamespace(
        _allow=Mock(), _generate=AsyncMock(side_effect=asyncio.CancelledError)
    )
    with pytest.raises(asyncio.CancelledError):
        await compose_financial_calculations(
            "Tăng hay giảm?",
            [_verified_section()],
            gateway,
            user_id="guest",
            deadline=monotonic() + 10,
            settings=None,
        )


@pytest.mark.asyncio
async def test_period_composition_keeps_the_verified_method_instead_of_the_model_method():
    section = _verified_section()
    sources = section["calculation"]["operand_proofs"]
    sources[0].update(input_id="ytd", period_start="2026-01-01", day="2026-09-30")
    sources[1].update(input_id="quarter", period_start="2026-07-01", day="2026-09-30")
    section["calculation"].update(
        formula="expression", value="16168121367", unit="vnd", result="first_half",
        steps=[{"id": "first_half", "op": "period_difference", "args": ["ytd", "quarter"],
                "period_start": "2026-01-01", "day": "2026-06-30"}],
    )
    answer = "PTX lãi {result1} bằng cách lấy số sáu tháng đầu năm trừ đi quý một."
    gateway = SimpleNamespace(
        _allow=Mock(), _generate=AsyncMock(return_value=json.dumps({"answer": answer})),
    )
    summary, _ = await compose_financial_calculations(
        "Trước khi bước vào tháng 7, PTX lãi bao nhiêu?", [section], gateway,
        user_id="guest", deadline=monotonic() + 10, settings=None,
    )
    assert summary["mode"] == "ai"
    assert summary["answer"].startswith("PTX lãi 16.168.121.367 đồng.")
    assert "quý một" not in summary["answer"]
    assert "30/09/2026 trừ số của giai đoạn 01/07/2026–30/09/2026" in summary["answer"]
