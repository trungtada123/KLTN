"""Context evidence and identity guards; simulated transport, not AI accuracy."""

import json

import pytest
from app.contexts.query.infrastructure.query_interpreter import (
    InterpretationError,
    interpret_question,
    interpreter_context,
)

CATALOG = {
    "entities": [
        {"id": "AAA", "ticker": "AAA", "name": "Alpha", "services": ["financial", "news"]},
        {"id": "BBB", "ticker": "BBB", "name": "Beta", "services": ["financial", "news"]},
    ]
}


def test_prompt_finds_symbols_beyond_old_500_limit_without_sending_full_market():
    entities=[{'id':f'X{i:04}','ticker':f'X{i:04}','name':f'Company {i}',
        'aliases':[f'X{i:04}'],'services':['market']} for i in range(2200)]
    context={'entities':entities,'history':[]}
    projected=interpreter_context(context,'So sánh giá X2199 và X1500')
    assert {e['id'] for e in projected['entities']}=={'X2199','X1500'}
    assert projected['entity_catalog_count']==2200
    assert len(json.dumps(projected))<2000


class Gateway:
    def __init__(self, *tasks):
        self.tasks = tasks

    def _allow(self, *_args, **_kwargs):
        pass

    async def _generate(self, *_args, **_kwargs):
        return json.dumps(
            {"version": "finagent-query-plan-v1", "action": "execute", "tasks": self.tasks}
        )


async def test_market_query_does_not_need_ticker_or_fixed_metric_slots():
    task = {"task_id": "screen", "service": "market", "operation": "query",
            "interpreted_question": "Lọc 10 mã có khối lượng tăng mạnh và biên độ lớn", "entities": [],
            "metrics": ["volume_growth", "high_minus_low"]}
    result = await interpret_question("Lọc 10 mã có khối lượng tăng mạnh và biên độ lớn", CATALOG,
                                       "owner", Gateway(task))
    assert result.action == "execute"
    assert result.tasks[0].operation == "query"
    assert result.tasks[0].missing_fields == []


async def test_orchestrator_provider_contract_does_not_force_market_dsl_fields():
    proposal = {"task_id": "screen", "service": "market", "operation": "query",
                "interpreted_question": "Xếp hạng cổ phiếu theo công thức mới", "missing_fields": [], "depends_on": []}

    class MinimalGateway(Gateway):
        async def _generate(self, prompt, **kwargs):
            required = kwargs["response_schema"]["properties"]["tasks"]["items"]["required"]
            assert "metrics" not in required and "time_scope" not in required
            assert "Mỗi task Market chỉ có một metric" not in prompt
            return await super()._generate(prompt, **kwargs)

    result = await interpret_question("Xếp hạng cổ phiếu theo công thức mới", CATALOG,
                                       "owner", MinimalGateway(proposal))
    assert result.tasks[0].operation == "query"


async def test_market_query_ignores_legacy_slot_gates_but_keeps_full_natural_request():
    question = "Lọc tất cả mã có tỷ lệ tăng khối lượng, biên độ và các phép tính theo yêu cầu"
    proposal = {"task_id": "screen", "service": "market", "operation": "query",
        "interpreted_question": question,
        "entities": [{"mention": "model hint", "entity_id": "UNKNOWN_MODEL_ID"}]*20,
        "metrics": ["computed_measure_"+str(i) for i in range(20)],
        "time_scope": {"kind": "date_range", "start": "2026-11-01"},
        "field_provenance": [{"field": "metric", "source": "proposal"}],
        "constraints": {"document_id": "UNRELATED_PRIVATE_DOCUMENT"}}
    result = await interpret_question(question, CATALOG, "owner", Gateway(proposal))
    assert result.action == "execute"
    assert result.tasks[0].interpreted_question == question
    assert result.tasks[0].time_scope.kind == "unspecified"
    assert result.tasks[0].constraints.document_id is None


async def test_month_start_return_resolves_calendar_boundary_not_nontrading_exact_date():
    proposal = dict(task_id="m", service="market", operation="return",
                    interpreted_question="Biến động giá AAA",
                    entities=[dict(mention="AAA", ticker="AAA")], metrics=["price_bars.close"],
                    time_scope={"kind": "comparison", "intervals": [
                        {"date": "2026-11-01"}, {"date": "2026-11-17"}]})
    result = await interpret_question(
        "Giá của AAA hôm nay so với đầu tháng đã biến động bao nhiêu rồi",
        {**CATALOG, "calendar_anchor": "2026-11-17T19:00:00+07:00"}, "owner", Gateway(proposal))
    actual = result.tasks[0]
    assert actual.time_scope.kind == "calendar_period"
    assert str(actual.time_scope.start) == "2026-11-01"
    assert str(actual.time_scope.end) == "2026-11-17"
    assert actual.parameters.baseline == "interval_start"


def financial_task(entities):
    return {
        "task_id": "statement",
        "service": "financial",
        "operation": "lookup",
        "interpreted_question": "Tra lợi nhuận trước thuế của công ty được yêu cầu",
        "entities": entities,
        "metrics": ["pretax_profit"],
        "time_scope": {"kind": "date_range", "start": "2024-01-01", "end": "2024-06-30"},
        "constraints": {"scope": "separate", "unit": "VND"},
    }


@pytest.mark.parametrize("word,ticker", [("Alpha", "AAA"), ("bbb", "BBB"), ("AAA", "AAA")])
def test_recent_entity_context_comes_from_actual_user_mentions(word, ticker):
    context = {**CATALOG, "history": [{"question": f"Lợi nhuận {word} bao nhiêu?"}]}
    evidence = interpreter_context(context)["recent_user_entities"]
    assert [item["ticker"] for item in evidence[0]["entities"]] == [ticker]


def test_model_proposals_and_clarification_options_do_not_become_user_entities():
    context = {
        **CATALOG,
        "history": [
            {
                "question": "Lợi nhuận công ty đó bao nhiêu?",
                "plan": {
                    "tasks": [{"entities": [{"mention": "Alpha", "entity_id": "AAA"}]}],
                    "clarification": {"options": [{"label": "Beta", "value": "BBB"}]},
                },
            }
        ],
    }
    assert interpreter_context(context)["recent_user_entities"] == []


def test_context_keeps_multiple_entities_and_their_turn_order_without_picking_one():
    evidence = interpreter_context(
        {
            **CATALOG,
            "history": [{"question": "So Alpha với Beta"}, {"question": "Giờ xem BBB"}],
        }
    )["recent_user_entities"]
    assert [[item["ticker"] for item in turn["entities"]] for turn in evidence] == [
        ["AAA", "BBB"],
        ["BBB"],
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("mention", ["báo cáo riêng", "sáu tháng", "Công ty chưa đăng ký"])
async def test_report_request_cannot_execute_with_scope_or_period_as_company(mention):
    task = financial_task([{"mention": mention}])
    result = await interpret_question(
        f"Lợi nhuận trước thuế {mention}?", CATALOG, "owner", Gateway(task)
    )
    assert result.action == "clarify"
    assert "entity" in result.clarification.fields
    assert result.tasks[0].time_scope.start.isoformat() == "2024-01-01"
    assert result.tasks[0].constraints.scope == "separate"
    assert result.tasks[0].constraints.unit == "VND"


@pytest.mark.asyncio
@pytest.mark.parametrize("ticker", ["AAA", "BBB"])
async def test_explicit_company_survives_clarification_without_reasking_identity(ticker):
    task = financial_task([{"mention": ticker, "entity_id": ticker, "ticker": ticker}])
    context = {**CATALOG, "history": [{"question": f"{ticker} lời bao nhiêu?"}]}
    result = await interpret_question(
        "Lấy trước thuế, sáu tháng đầu năm", context, "owner", Gateway(task)
    )
    assert result.action == "execute"
    assert result.tasks[0].entities[0].provenance == "confirmed_turn"


@pytest.mark.asyncio
async def test_new_company_overrides_old_company_in_history():
    task = financial_task([{"mention": "BBB", "entity_id": "BBB", "ticker": "BBB"}])
    context = {**CATALOG, "history": [{"question": "AAA lời bao nhiêu?"}]}
    result = await interpret_question("Chuyển sang lợi nhuận BBB", context, "owner", Gateway(task))
    assert result.tasks[0].entities[0].ticker == "BBB"
    assert result.tasks[0].entities[0].provenance == "explicit_user"


@pytest.mark.parametrize("ticker", ["AAA", "BBB"])
def test_verified_selected_report_context_is_projected_from_registered_metadata(ticker):
    context = {
        **CATALOG,
        "documents": [
            {
                "id": "report",
                "ticker": ticker,
                "scope": "separate",
                "report_period": {"kind": "duration", "start": "2024-01-01", "end": "2024-06-30"},
            }
        ],
        "selected_report": {
            "document_id": "report",
            "ticker": ticker,
            "scope": "separate",
            "report_period": {"start": "2024-01-01", "end": "2024-06-30"},
            "metadata_status": "verified",
        },
    }
    assert interpreter_context(context)["selected_report"]["report_period"]["end"] == "2024-06-30"


@pytest.mark.parametrize(
    "field,value",
    [("ticker", "BBB"), ("scope", "consolidated"), ("report_period", {"start": "2030-01-01"})],
)
def test_selected_report_cannot_override_registered_identity_scope_or_period(field, value):
    context = {
        **CATALOG,
        "documents": [
            {
                "id": "report",
                "ticker": "AAA",
                "scope": "separate",
                "report_period": {"start": "2024-01-01", "end": "2024-06-30"},
            }
        ],
        "selected_report": {
            "document_id": "report",
            "ticker": "AAA",
            "scope": "separate",
            "report_period": {"start": "2024-01-01", "end": "2024-06-30"},
            "metadata_status": "verified",
            field: value,
        },
    }
    with pytest.raises(InterpretationError):
        interpreter_context(context)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "unit,expression", [("quarters", "this_quarter"), ("years", "this_year"), ("months", "a_month")]
)
async def test_unbounded_calendar_guess_becomes_unresolved_period_not_confirmed_time(
    unit, expression
):
    task = financial_task([{"mention": "AAA", "entity_id": "AAA"}])
    task["time_scope"] = {"kind": "calendar_period", "unit": unit, "expression": expression}
    plan = await interpret_question("AAA kỳ này", CATALOG, "owner", Gateway(task))
    assert plan.action == "clarify"
    assert "period" in plan.clarification.fields
    assert plan.tasks[0].time_scope.kind == "unspecified"


def disclosure_task(task_id, metric, question, **updates):
    return {
        **financial_task([{"mention": "AAA", "entity_id": "AAA", "ticker": "AAA"}]),
        "task_id": task_id,
        "operation": "narrative",
        "interpreted_question": question,
        "metrics": [metric],
        "constraints": {"document_id": "aaa-report", "scope": "separate"},
        **updates,
    }


DISCLOSURE_CATALOG = {
    **CATALOG,
    "documents": [{"id": "aaa-report", "ticker": "AAA", "scope": "separate"}],
}


@pytest.mark.asyncio
async def test_numbered_facets_of_one_disclosure_keep_all_requested_details():
    tasks = [
        disclosure_task(
            "recognition", "nguyên tắc ghi nhận hàng tồn kho",
            "Giải thích nguyên tắc ghi nhận hàng tồn kho từ BCTC riêng AAA.",
        ),
        disclosure_task(
            "cost", "phương pháp xác định giá gốc",
            "Giải thích phương pháp xác định giá gốc hàng tồn kho từ BCTC riêng AAA.",
        ),
        disclosure_task(
            "accounting", "phương pháp hạch toán hàng tồn kho",
            "Giải thích phương pháp hạch toán hàng tồn kho từ BCTC riêng AAA.",
        ),
    ]
    plan = await interpret_question(
        "Theo thuyết minh BCTC riêng AAA sáu tháng đầu năm 2024, giải thích thành ba ý về "
        "hàng tồn kho: nguyên tắc ghi nhận, xác định giá gốc và phương pháp hạch toán.",
        DISCLOSURE_CATALOG, "owner", Gateway(*tasks),
    )
    assert [task.task_id for task in plan.tasks] == ["recognition"]
    merged = plan.tasks[0]
    assert merged.constraints.document_id == "aaa-report"
    assert merged.constraints.scope == "separate"
    assert merged.time_scope.end.isoformat() == "2024-06-30"
    assert merged.metrics == [task["metrics"][0] for task in tasks]
    assert all(task["interpreted_question"] in merged.interpreted_question for task in tasks)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "updates",
    [
        {"interpreted_question": "Giải thích phương pháp khấu hao từ BCTC riêng AAA."},
        {"time_scope": {"kind": "date_range", "start": "2023-01-01", "end": "2023-06-30"}},
        {"constraints": {"document_id": "other-report", "scope": "consolidated"}},
        {"depends_on": ["recognition"]},
        {"operation": "lookup"},
    ],
)
async def test_distinct_or_dependent_disclosures_stay_separate(updates):
    context = {
        **DISCLOSURE_CATALOG,
        "documents": [
            *DISCLOSURE_CATALOG["documents"],
            {"id": "other-report", "ticker": "AAA", "scope": "consolidated"},
        ],
    }
    task1 = disclosure_task(
        "recognition", "nguyên tắc ghi nhận hàng tồn kho",
        "Giải thích nguyên tắc ghi nhận hàng tồn kho.",
    )
    task2 = {
        **disclosure_task(
            "detail", "phương pháp xác định giá gốc",
            "Giải thích phương pháp xác định giá gốc hàng tồn kho.",
        ),
        **updates,
    }
    plan = await interpret_question(
        "Đọc chính sách hàng tồn kho và khấu hao trong báo cáo AAA.",
        context, "owner", Gateway(task1, task2),
    )
    assert [task.task_id for task in plan.tasks] == ["recognition", "detail"]
    assert plan.tasks[0].time_scope.unit is None
    assert plan.tasks[0].time_scope.expression is None
