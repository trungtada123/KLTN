"""Contract tests with a fake transport; these are not AI-accuracy measurements."""

import json
from copy import deepcopy

import pytest
from app.contexts.query.application.query_plan import (
    PLAN_VERSION,
    QueryPlan,
    SourceConstraints,
    TaskParameters,
    TimeInterval,
    TimeScope,
)
from app.contexts.query.infrastructure.query_interpreter import (
    QUERY_PLAN_PROVIDER_SCHEMA,
    QUERY_PLAN_RESPONSE_SCHEMA,
    InterpretationError,
    compile_provider_schema,
    interpret_question,
    interpreter_context,
)
from pydantic import ValidationError

CONTEXT = {
    "calendar_anchor": "2026-01-10T12:00:00+07:00",
    "entities": [
        {
            "id": "AAA",
            "ticker": "AAA",
            "name": "Công ty Thử nghiệm",
            "aliases": ["AAA", "Thử nghiệm"],
            "services": ["market", "news"],
        }
    ],
    "documents": [{"id": "report-a", "ticker": "AAA", "instant_dates": ["2025-12-31"]}],
}


def market_task(**changes):
    return {
        "task_id": "m1",
        "service": "market",
        "operation": "quote",
        "interpreted_question": "Tra giá của AAA.",
        "entities": [{"mention": "AAA", "entity_id": "AAA", "ticker": "AAA"}],
        "metrics": ["close"],
        "time_scope": {"kind": "latest_available"},
        **changes,
    }


def payload(**changes):
    return {"version": PLAN_VERSION, "action": "execute", "tasks": [market_task()], **changes}


class FakeGateway:
    def __init__(self, data):
        self.data = data
        self.calls = []
        self.prompts = []

    def _allow(self, user_id, calls=1):
        self.calls.append((user_id, calls))

    async def _generate(self, prompt, *, response_schema=None, max_output_tokens=None):
        self.prompts.append((prompt, response_schema, max_output_tokens))
        return (
            self.data if isinstance(self.data, str) else json.dumps(self.data, ensure_ascii=False)
        )


@pytest.mark.asyncio
async def test_one_structured_call_preserves_original_utterance_and_entity():
    gateway = FakeGateway(payload())
    question = "  cho xem giá aAa với  "
    plan = await interpret_question(question, CONTEXT, "owner-a", gateway)
    assert plan.original_question == question
    assert plan.services == ["market"]
    assert plan.tasks[0].entities[0].entity_id == "AAA"
    assert plan.tasks[0].entities[0].provenance == "explicit_user"
    assert gateway.calls == [("owner-a", 1)]
    assert len(gateway.prompts) == 1
    assert gateway.prompts[0][1]["properties"]["tasks"]["items"]["type"] == "OBJECT"


@pytest.mark.asyncio
async def test_compact_planner_context_preserves_validated_pending_task_and_confirmation():
    task = market_task(
        service="financial",
        operation="calculate",
        metrics=["tổng tài sản", "nợ phải trả"],
        parameters={"formula": "subtract", "operands": ["tổng tài sản", "nợ phải trả"]},
        constraints={"scope": "separate", "document_id": "report-a"},
        time_scope={"kind": "unspecified"},
        missing_fields=["period"],
    )
    clarification = {
        "fields": ["period"],
        "task_ids": ["m1"],
        "question": "Bạn muốn xem kỳ nào?",
        "options": [{"label": "31/12/2025", "value": "2025-12-31"}],
    }
    previous = QueryPlan.model_validate(
        {
            **payload(action="clarify", tasks=[task], clarification=clarification),
            "original_question": "Lấy tổng tài sản AAA trừ nợ phải trả.",
        }
    )
    context = {
        **CONTEXT,
        "history": [
            {
                "question": previous.original_question,
                "plan": previous.model_dump(mode="json"),
                "confirmed_slots": {"scope": "separate"},
                "api_key": "private",
            }
        ],
    }
    completed = {
        **task,
        "time_scope": {"kind": "date", "date": "2025-12-31"},
        "missing_fields": [],
    }
    gateway = FakeGateway(payload(tasks=[completed], request_relation="new_request"))
    await interpret_question("AAA tại 31/12/2025", context, "owner", gateway)

    raw = gateway.prompts[0][0].split("\nINPUT_DATA_JSON:\n", 1)[1]
    sent = json.loads(raw)
    assert raw == json.dumps(sent, ensure_ascii=False, separators=(",", ":"))
    assert "private" not in raw
    history_turn = sent["context"]["history"][0]
    assert history_turn["confirmed_slots"] == {"scope": "separate"}
    assert QueryPlan.model_validate(history_turn["plan"]) == previous
    pending = sent["context"]["pending_clarification"]
    assert pending["clarification"] == clarification
    assert pending["tasks"] == [previous.tasks[0].model_dump(mode="json", exclude_none=True)]
    assert len(raw) < len(json.dumps(sent, ensure_ascii=False))
    assert len(gateway.calls) == 1


@pytest.mark.asyncio
async def test_alias_is_resolved_from_catalog_and_not_from_keyword_router():
    gateway = FakeGateway(
        payload(tasks=[market_task(entities=[{"mention": "Thử nghiệm", "entity_id": "AAA"}])])
    )
    plan = await interpret_question("Công ty Thử nghiệm giá ra sao?", CONTEXT, "owner", gateway)
    assert plan.tasks[0].entities[0].ticker == "AAA"


@pytest.mark.asyncio
async def test_model_cannot_replace_original_question_or_add_answer_fields():
    for extra in ({"original_question": "different"}, {"answer": "42"}):
        with pytest.raises(InterpretationError):
            await interpret_question("AAA giá?", CONTEXT, "owner", FakeGateway(payload(**extra)))


@pytest.mark.asyncio
async def test_unknown_entity_id_is_not_promoted_to_a_canonical_identity():
    task = market_task(entities=[{"mention": "AAA", "entity_id": "BBB", "ticker": "BBB"}])
    with pytest.raises(InterpretationError, match="Unknown canonical"):
        await interpret_question("AAA giá?", CONTEXT, "owner", FakeGateway(payload(tasks=[task])))


@pytest.mark.asyncio
async def test_known_but_unmentioned_entity_cannot_execute():
    with pytest.raises(InterpretationError, match="not grounded"):
        await interpret_question("Giá công ty nào đó?", CONTEXT, "owner", FakeGateway(payload()))


@pytest.mark.asyncio
async def test_unknown_literal_news_subject_is_preserved_without_invented_ticker():
    task = {
        "task_id": "n1",
        "service": "news",
        "operation": "verify",
        "interpreted_question": "Kiểm chứng sự kiện ở Sample Robotics.",
        "entities": [{"mention": "Sample Robotics"}],
        "unverified_hints": ["thiệt hại nghe nói"],
    }
    plan = await interpret_question(
        "Sample Robotics nghe nói thiệt hại?", CONTEXT, "owner", FakeGateway(payload(tasks=[task]))
    )
    assert plan.tasks[0].entities[0].entity_id is None
    assert plan.tasks[0].entities[0].ticker is None
    assert plan.tasks[0].unverified_hints == ["thiệt hại nghe nói"]


@pytest.mark.asyncio
async def test_previous_validated_plan_supplies_entity_for_followup():
    previous = QueryPlan.model_validate({**payload(), "original_question": "Giá AAA?"})
    context = {
        **CONTEXT,
        "history": [{"question": "Giá AAA?", "plan": previous.model_dump(mode="json")}],
    }
    task = market_task(
        operation="history", time_scope={"kind": "rolling", "count": 4, "unit": "trading_sessions"}
    )
    plan = await interpret_question(
        "Cho xem bốn phiên của mã đó", context, "owner", FakeGateway(payload(tasks=[task]))
    )
    assert plan.tasks[0].entities[0].provenance == "confirmed_turn"
    assert plan.tasks[0].time_scope.count == 4
    assert plan.tasks[0].time_scope.unit == "trading_sessions"


@pytest.mark.asyncio
async def test_prior_model_proposal_and_menu_do_not_confirm_an_entity():
    suggestion = payload(
        action="clarify",
        tasks=[
            market_task(
                entities=[
                    {
                        "mention": "AAA",
                        "entity_id": "AAA",
                        "provenance": "proposal",
                    }
                ]
            )
        ],
        clarification={
            "fields": ["company"],
            "question": "Bạn chọn công ty?",
            "options": [{"label": "AAA", "value": "AAA"}],
        },
    )
    suggestion["original_question"] = "Giá công ty nào đó?"
    context = {**CONTEXT, "history": [{"question": "Giá công ty nào đó?", "plan": suggestion}]}
    with pytest.raises(InterpretationError, match="not grounded"):
        await interpret_question(
            "Công ty đó đi",
            context,
            "owner",
            FakeGateway(payload(request_relation="clarification_reply")),
        )


@pytest.mark.asyncio
async def test_other_company_report_dates_are_not_offered_as_this_company_dates():
    context = {
        **CONTEXT,
        "documents": [
            *CONTEXT["documents"],
            {
                "id": "unrelated",
                "ticker": "ZZZ",
                "instant_dates": ["2030-06-30"],
            },
        ],
    }
    data = payload(
        action="clarify",
        clarification={
            "fields": ["date"],
            "question": "Bạn chọn ngày?",
            "task_ids": ["m1"],
            "options": [{"label": "30/06/2030", "value": "2030-06-30"}],
        },
    )
    with pytest.raises(InterpretationError, match="date is not grounded"):
        await interpret_question("AAA ngày nào?", context, "owner", FakeGateway(data))


@pytest.mark.asyncio
async def test_clarification_dates_must_be_metadata_or_user_dates():
    clarification = {
        "fields": ["date"],
        "question": "Bạn muốn ngày nào?",
        "task_ids": ["m1"],
        "options": [{"label": "31/12/2025", "value": "2025-12-31"}],
    }
    data = payload(
        action="clarify", clarification=clarification, tasks=[market_task(missing_fields=["date"])]
    )
    valid = await interpret_question("AAA ngày nào?", CONTEXT, "owner", FakeGateway(data))
    assert valid.clarification.options[0].value == "2025-12-31"
    clarification["options"] = [{"label": "31/12/2029", "value": "2029-12-31"}]
    with pytest.raises(InterpretationError, match="date is not grounded"):
        await interpret_question("AAA ngày nào?", CONTEXT, "owner", FakeGateway(data))


@pytest.mark.asyncio
async def test_material_proposal_needs_confirmation_before_execution():
    task = market_task(field_provenance=[{"field": "time_scope", "source": "proposal"}])
    with pytest.raises(InterpretationError, match="proposal"):
        await interpret_question("AAA giá?", CONTEXT, "owner", FakeGateway(payload(tasks=[task])))


def test_calendar_days_and_trading_sessions_remain_different():
    sessions = TimeScope(kind="rolling", count=4, unit="trading_sessions")
    days = TimeScope(kind="rolling", count=4, unit="calendar_days")
    assert sessions != days
    for data in (
        {"kind": "rolling", "count": 4},
        {"kind": "date", "date": "2026-02-30"},
        {"kind": "date_range", "start": "2026-01-09", "end": "2026-01-01"},
        {"kind": "unspecified", "date": "2026-01-01"},
    ):
        with pytest.raises(ValidationError):
            TimeScope.model_validate(data)


def test_provider_schema_compilation_preserves_shape_and_backend_bounds():
    original = json.dumps(QUERY_PLAN_RESPONSE_SCHEMA, sort_keys=True)
    compact = compile_provider_schema(QUERY_PLAN_RESPONSE_SCHEMA)
    excluded = {"format", "minimum", "maximum", "maxItems", "description"}

    def compare_nodes(full, provider):
        assert set(provider) == set(full) - excluded
        assert provider["type"] == full["type"]
        if "enum" in full:
            assert provider["enum"] == full["enum"]
        if "nullable" in full:
            assert provider["nullable"] == full["nullable"]
        if "properties" in full:
            assert set(provider["properties"]) == set(full["properties"])
            for key in full["properties"]:
                compare_nodes(full["properties"][key], provider["properties"][key])
        if "items" in full:
            compare_nodes(full["items"], provider["items"])

    compare_nodes(QUERY_PLAN_RESPONSE_SCHEMA, compact)
    assert compact == QUERY_PLAN_PROVIDER_SCHEMA
    assert json.dumps(QUERY_PLAN_RESPONSE_SCHEMA, sort_keys=True) == original
    # Provider simplification never relaxes the backend's validated contract.
    for changes in (
        {"parameters": {"period": 10001}},
        {"time_scope": {"kind": "rolling", "count": 10001, "unit": "trading_sessions"}},
        {"time_scope": {"kind": "date", "date": "2026-02-30"}},
        {"metrics": ["x" * 201]},
    ):
        with pytest.raises(ValidationError):
            QueryPlan.model_validate(
                {**payload(tasks=[market_task(**changes)]), "original_question": "AAA?"}
            )


def test_comparison_keeps_aggregation_and_ordered_subtraction():
    task = market_task(
        operation="compare",
        aggregation="max",
        metrics=["high"],
        parameters={"comparison": "difference", "formula": "subtract", "operands": ["AAA", "BBB"]},
        time_scope={
            "kind": "comparison",
            "intervals": [
                {"start": "2026-01-01", "end": "2026-01-05"},
                {"start": "2026-01-06", "end": "2026-01-09"},
            ],
        },
    )
    plan = QueryPlan.model_validate({**payload(tasks=[task]), "original_question": "Compare"})
    assert plan.tasks[0].aggregation == "max"
    assert plan.tasks[0].parameters.operands == ["AAA", "BBB"]


@pytest.mark.asyncio
async def test_market_subtraction_keeps_explicit_user_date_order_and_rejects_wrong_metric():
    question = "Giá mở cửa AAA ngày 05/01/2026 trừ giá mở cửa ngày 06/01/2026, bao nhiêu đồng?"
    task = market_task(
        operation="calculate", metrics=["price_bars.open"],
        parameters={"formula": "subtract"},
        time_scope={"kind": "date_range", "start": "2026-01-05", "end": "2026-01-06"},
    )
    result = await interpret_question(
        question, CONTEXT, "owner", FakeGateway(payload(tasks=[task])),
    )
    scope = result.tasks[0].time_scope
    assert scope.kind == "comparison"
    assert [interval.date.isoformat() for interval in scope.intervals] == [
        "2026-01-05", "2026-01-06",
    ]

    for bad_question, bad_task in [
        (question, {**task, "metrics": ["price_bars.close"]}),
        (question.replace("trừ giá mở cửa", "trừ giá đóng cửa"), task),
    ]:
        with pytest.raises(InterpretationError, match="explicit operand metric"):
            await interpret_question(
                bad_question, CONTEXT, "owner", FakeGateway(payload(tasks=[bad_task]))
            )

    other = {"id": "BBB", "ticker": "BBB", "services": ["market"]}
    two_issuers = {**task, "entities": [*task["entities"], {
        "mention": "BBB", "entity_id": "BBB", "ticker": "BBB",
    }]}
    with pytest.raises(InterpretationError, match="different issuers"):
        await interpret_question(
            question.replace("trừ giá mở cửa", "trừ giá mở cửa BBB"),
            {**CONTEXT, "entities": [*CONTEXT["entities"], other]},
            "owner", FakeGateway(payload(tasks=[two_issuers])),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("with_dependencies", [False, True])
async def test_financial_subtraction_equality_keeps_three_ordered_operands(with_dependencies):
    metrics = ["tổng tài sản", "nợ phải trả", "vốn chủ sở hữu"]
    ids = ["assets", "debt", "equity"]
    base = market_task(
        service="financial",
        operation="lookup",
        time_scope={"kind": "date", "date": "2025-12-31"},
        constraints={"scope": "separate"},
    )
    tasks = (
        [
            {**base, "task_id": task_id, "metrics": [metric]}
            for task_id, metric in zip(ids, metrics, strict=True)
        ]
        if with_dependencies else []
    )
    operands = ids if with_dependencies else metrics
    tasks.append({
        **base,
        "operation": "calculate",
        "metrics": [] if with_dependencies else metrics,
        "depends_on": ids if with_dependencies else [],
        "parameters": {"formula": "subtract", "comparison": "equals", "operands": operands},
    })
    gateway = FakeGateway(payload(tasks=tasks))
    question = "Tại 31/12/2025, tổng tài sản AAA trừ nợ phải trả có bằng vốn chủ sở hữu không?"
    plan = await interpret_question(question, CONTEXT, "owner", gateway)

    provider_task = gateway.prompts[0][1]["properties"]["tasks"]["items"]["properties"]
    assert "equals" in provider_task["parameters"]["properties"]["comparison"]["enum"]
    assert plan.tasks[-1].parameters.comparison == "equals"
    assert plan.tasks[-1].parameters.operands == operands
    assert len(gateway.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("formula", "metrics", "extra", "question"), [
    ("multiply", ["tổng tài sản"], {"factor": "1.5"}, "Tổng tài sản AAA nhân 1,5"),
    ("mean", ["tổng tài sản", "nợ phải trả", "vốn chủ sở hữu"], {},
     "Trung bình cộng tổng tài sản, nợ phải trả và vốn chủ sở hữu của AAA"),
    ("loss_margin", ["lợi nhuận sau thuế", "doanh thu"], {},
     "Lỗ sau thuế của AAA bằng bao nhiêu phần trăm doanh thu?"),
])
async def test_provider_and_typed_plan_share_new_financial_formulas(formula, metrics, extra, question):
    task = market_task(
        service="financial", operation="calculate", metrics=metrics,
        time_scope={"kind": "date", "date": "2025-12-31"},
        parameters={"formula": formula, "operands": metrics, **extra},
    )
    gateway = FakeGateway(payload(tasks=[task]))
    plan = await interpret_question(question + " theo báo cáo AAA tại 31/12/2025", CONTEXT,
                                    "owner", gateway)

    provider_task = gateway.prompts[0][1]["properties"]["tasks"]["items"]["properties"]
    provider_parameters = provider_task["parameters"]["properties"]
    assert formula in provider_parameters["formula"]["enum"]
    assert provider_parameters["factor"]["type"] == "STRING"
    assert plan.tasks[0].parameters.formula == formula
    assert plan.tasks[0].parameters.operands == metrics
    assert plan.tasks[0].parameters.factor == extra.get("factor")


def test_dependencies_are_validated_instead_of_silently_dropping_tasks():
    a = market_task(task_id="a", depends_on=["b"])
    b = market_task(task_id="b", depends_on=["a"])
    with pytest.raises(ValidationError, match="cycle"):
        QueryPlan.model_validate({**payload(tasks=[a, b]), "original_question": "AAA"})
    with pytest.raises(ValidationError, match="Unknown task"):
        QueryPlan.model_validate({**payload(tasks=[a]), "original_question": "AAA"})


@pytest.mark.asyncio
async def test_mixed_request_is_one_plan_and_one_model_call():
    news = {
        "task_id": "n",
        "service": "news",
        "operation": "latest",
        "interpreted_question": "Tin của AAA",
        "entities": [{"mention": "AAA", "entity_id": "AAA"}],
    }
    gateway = FakeGateway(payload(tasks=[market_task(), news]))
    plan = await interpret_question("Giá và tin của AAA", CONTEXT, "owner", gateway)
    assert plan.services == ["market", "news"]
    assert gateway.calls == [("owner", 1)]


def test_private_context_and_previous_answers_are_not_planner_inputs():
    context = {
        **CONTEXT,
        "api_key": "private",
        "history": [
            {"question": "AAA?", "answer": "invented number", "confirmed_slots": {"ticker": "AAA"}}
        ],
    }
    projected = interpreter_context(context)
    assert "api_key" not in projected
    assert "answer" not in projected["history"][0]
    assert "invented number" not in json.dumps(projected)


@pytest.mark.asyncio
async def test_invalid_transport_json_is_not_retried_or_reinterpreted():
    gateway = FakeGateway("not JSON")
    with pytest.raises(InterpretationError, match="invalid request"):
        await interpret_question("AAA?", CONTEXT, "owner", gateway)
    assert len(gateway.calls) == len(gateway.prompts) == 1


@pytest.mark.asyncio
async def test_news_lost_calendar_expression_is_restored_only_in_the_matching_task():
    news = market_task(
        service="news", operation="latest", metrics=[],
        interpreted_question="Tóm tắt tin tức AAA tuần này.",
        time_scope={"kind": "calendar_period", "start": "2025-12-29", "end": "2026-01-04"},
    )
    gateway = FakeGateway(payload(tasks=[news]))
    plan = await interpret_question("Tóm tắt tin tức AAA tuần này.", CONTEXT, "owner", gateway)
    assert plan.tasks[0].time_scope.expression == "tuan nay"
    assert plan.tasks[0].time_scope.start.isoformat() == "2026-01-05"
    assert plan.tasks[0].time_scope.end.isoformat() == "2026-01-11"
    assert len(gateway.calls) == 1


@pytest.mark.asyncio
async def test_news_ambiguous_calendar_expression_gets_at_most_one_correction():
    news = market_task(
        service="news", operation="latest", metrics=[],
        interpreted_question="Tóm tắt tin tức AAA tuần này.",
        time_scope={"kind": "calendar_period", "start": "2026-01-05", "end": "2026-01-10"},
    )
    gateway = FakeGateway(payload(tasks=[news]))
    with pytest.raises(InterpretationError, match="requested expression"):
        await interpret_question(
            "Đối chiếu tin tức AAA tuần này với tuần trước.", CONTEXT, "owner", gateway,
        )
    assert len(gateway.calls) == 2
    assert "plan_correction" in gateway.prompts[-1][0]


@pytest.mark.asyncio
async def test_unknown_document_and_private_service_are_rejected():
    for task in (
        market_task(constraints={"document_id": "made-up"}),
        market_task(service="portfolio"),
    ):
        with pytest.raises(InterpretationError):
            await interpret_question("AAA?", CONTEXT, "owner", FakeGateway(payload(tasks=[task])))


@pytest.mark.parametrize(
    "aggregation,metric,count", [("mean", "volume", 7), ("min", "low", 3), ("max", "high", 12)]
)
def test_typed_historical_reduction_canonicalizes_without_losing_window(aggregation, metric, count):
    raw = market_task(
        operation="history",
        aggregation=aggregation,
        metrics=[metric],
        time_scope={"kind": "rolling", "count": count, "unit": "trading_sessions"},
    )
    before = json.loads(json.dumps(raw))
    plan = QueryPlan.model_validate({**payload(tasks=[raw]), "original_question": "request"})
    task = plan.tasks[0]
    assert task.operation == "aggregate"
    assert task.aggregation == aggregation
    assert task.time_scope.count == count
    assert task.metrics == [metric]
    assert raw == before


@pytest.mark.parametrize(
    "kind,metric,table,expected",
    [
        ("unspecified", "price_bars.close", None, "daily_close"),
        ("latest_available", "close", "price_bars", "daily_close"),
        ("matched_trade", "price", "quote_events", "matched_trade"),
        ("minute_close", "close", None, "minute_close"),
        ("unspecified", "close", None, "unspecified"),
    ],
)
def test_quote_kind_uses_explicit_table_semantics_not_ambiguous_close(
    kind, metric, table, expected
):
    plan = QueryPlan.model_validate(
        {
            **payload(
                tasks=[market_task(metrics=[metric], quote_kind=kind, constraints={"table": table})]
            ),
            "original_question": "request",
        }
    )
    assert plan.tasks[0].quote_kind == expected


@pytest.mark.parametrize(
    "service,operation,expected",
    [
        ("financial", "verify", "narrative"),
        ("financial", "fundamental", "lookup"),
        ("news", "verify", "verify"),
        ("market", "fundamental", "fundamental"),
    ],
)
def test_service_vocabulary_normalization_does_not_move_sources(service, operation, expected):
    plan = QueryPlan.model_validate(
        {
            **payload(
                tasks=[market_task(service=service, operation=operation, quote_kind="unspecified")]
            ),
            "original_question": "request",
        }
    )
    assert plan.tasks[0].operation == expected
    assert plan.tasks[0].service == service


def test_news_metric_labels_become_topics_without_discarding_search_requirements():
    raw = market_task(
        service="news",
        operation="latest",
        metrics=["profit", "revenue"],
        constraints={"topics": ["profit"], "source_mode": "saved"},
    )
    plan = QueryPlan.model_validate({**payload(tasks=[raw]), "original_question": "request"})
    assert plan.tasks[0].metrics == []
    assert plan.tasks[0].constraints.topics == ["profit", "revenue"]
    assert plan.tasks[0].constraints.source_mode == "saved"
    assert raw["metrics"] == ["profit", "revenue"]


@pytest.mark.parametrize(
    "anchor,yesterday,start,end",
    [
        ("2025-01-01T01:00:00+07:00", "2024-12-31", "2024-12-30", "2025-01-05"),
        ("2024-03-01T12:00:00+07:00", "2024-02-29", "2024-02-26", "2024-03-03"),
        ("2026-07-06T00:00:00+07:00", "2026-07-05", "2026-07-06", "2026-07-12"),
    ],
)
def test_calendar_reference_uses_injected_clock_and_never_claims_sessions(
    anchor, yesterday, start, end
):
    reference = interpreter_context({**CONTEXT, "calendar_anchor": anchor})["calendar_reference"]
    assert reference["yesterday"] == yesterday
    assert reference["this_week"] == {"start": start, "end": end}
    assert "not a trading calendar" in reference["meaning"]
    assert "knowledge_scope" not in reference


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source_mode,expected", [("auto", "live"), ("saved", "saved"), ("snapshot", "snapshot")]
)
async def test_news_auto_source_policy_does_not_reclassify_service(source_mode, expected):
    task = market_task(service="news", operation="latest", metrics=[])
    plan = await interpret_question(
        "Tin AAA?",
        {**CONTEXT, "source_mode": source_mode},
        "owner",
        FakeGateway(payload(tasks=[task])),
    )
    assert plan.services == ["news"]
    assert plan.tasks[0].constraints.source_mode == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("question", "proposed", "settings", "expected"),
    [
        ("Có tin mới nào về dự án của AAA?", "saved", {}, "live"),
        ("Chỉ đọc kho. Tin mới nhất của AAA là gì?", "live", {}, "saved"),
        ("Tìm trên web tin mới về AAA.", "live", {"snapshot_id": "fixed"}, "snapshot"),
        ("Tìm trên web tin mới về AAA.", "live", {"as_of": "2024-02-09"}, "snapshot"),
        ("Tin mới nhất của AAA?", "live", {"source_mode": "snapshot"}, "snapshot"),
    ],
)
async def test_news_source_boundary_applies_even_if_model_supplies_a_different_mode(
    question, proposed, settings, expected,
):
    task = market_task(
        service="news", operation="latest", metrics=[], constraints={"source_mode": proposed},
    )
    plan = await interpret_question(
        question, {**CONTEXT, **settings}, "owner", FakeGateway(payload(tasks=[task])),
    )
    assert plan.tasks[0].constraints.source_mode == expected


@pytest.mark.asyncio
async def test_previous_read_retains_saved_mode_and_entity_without_inventing_baseline_date():
    prior = QueryPlan.model_validate(
        {
            **payload(
                tasks=[
                    market_task(
                        service="news",
                        operation="latest",
                        metrics=[],
                        constraints={"source_mode": "saved"},
                    )
                ]
            ),
            "original_question": "Tin AAA trong kho?",
        }
    )
    task = market_task(service="news", operation="compare_previous_read", metrics=[])
    context = {
        **CONTEXT,
        "history": [{"question": "Tin AAA trong kho?", "plan": prior.model_dump(mode="json")}],
    }
    plan = await interpret_question(
        "So với lần vừa xem?", context, "owner", FakeGateway(payload(tasks=[task]))
    )
    assert plan.tasks[0].constraints.compare_previous
    assert plan.tasks[0].constraints.source_mode == "saved"
    assert plan.tasks[0].time_scope.kind == "since_previous_read"
    assert plan.tasks[0].time_scope.date is None
    assert plan.tasks[0].entities[0].provenance == "confirmed_turn"


@pytest.mark.asyncio
async def test_explicit_web_mode_overrides_prior_saved_read_and_new_price_remains_market():
    prior = QueryPlan.model_validate(
        {
            **payload(
                tasks=[
                    market_task(
                        service="news",
                        operation="latest",
                        metrics=[],
                        constraints={"source_mode": "saved"},
                    )
                ]
            ),
            "original_question": "Tin AAA trong kho?",
        }
    )
    context = {
        **CONTEXT,
        "history": [{"question": "Tin AAA trong kho?", "plan": prior.model_dump(mode="json")}],
    }
    news = market_task(
        service="news",
        operation="compare_previous_read",
        metrics=[],
        constraints={"source_mode": "live"},
    )
    plan = await interpret_question(
        "So với trước, tìm web cho AAA", context, "owner", FakeGateway(payload(tasks=[news]))
    )
    assert plan.tasks[0].constraints.source_mode == "live"
    price = await interpret_question("Giá AAA?", context, "owner", FakeGateway(payload()))
    assert price.services == ["market"]


@pytest.mark.asyncio
async def test_exact_unique_catalog_alias_can_bind_without_model_guessing_id():
    task = market_task(entities=[{"mention": "Thử nghiệm"}])
    plan = await interpret_question(
        "Giá Thử nghiệm?", CONTEXT, "owner", FakeGateway(payload(tasks=[task]))
    )
    assert plan.tasks[0].entities[0].entity_id == "AAA"
    assert plan.tasks[0].entities[0].ticker == "AAA"


@pytest.mark.asyncio
async def test_ambiguous_alias_and_unknown_literal_do_not_become_canonical_ticker():
    other = {"id": "BBB", "ticker": "BBB", "aliases": ["Thử nghiệm"]}
    context = {**CONTEXT, "entities": [*CONTEXT["entities"], other]}
    task = market_task(entities=[{"mention": "Thử nghiệm"}])
    plan = await interpret_question(
        "Giá Thử nghiệm?", context, "owner", FakeGateway(payload(tasks=[task]))
    )
    assert plan.tasks[0].entities[0].entity_id is None
    unknown = market_task(
        entities=[{"mention": "ZZZ Robotics"}], service="news", operation="verify"
    )
    plan = await interpret_question(
        "ZZZ Robotics có tin gì?", CONTEXT, "owner", FakeGateway(payload(tasks=[unknown]))
    )
    assert plan.tasks[0].entities[0].entity_id is None


@pytest.mark.asyncio
async def test_profit_clarification_preserves_confirmed_entity_and_fully_specified_followup():
    uncertain = market_task(
        service="financial",
        operation="lookup",
        metrics=["lợi nhuận"],
        missing_fields=["profit_type"],
    )
    clarification = {
        "fields": ["profit_type"],
        "task_ids": ["m1"],
        "question": "Bạn muốn loại lợi nhuận nào?",
        "options": [
            {"label": "Trước thuế", "value": "pretax"},
            {"label": "Sau thuế", "value": "aftertax"},
        ],
    }
    first = await interpret_question(
        "Lợi nhuận AAA?",
        CONTEXT,
        "owner",
        FakeGateway(payload(action="clarify", tasks=[uncertain], clarification=clarification)),
    )
    assert first.action == "clarify"
    context = {
        **CONTEXT,
        "history": [{"question": "Lợi nhuận AAA?", "plan": first.model_dump(mode="json")}],
    }
    precise = market_task(
        service="financial",
        operation="lookup",
        metrics=["lợi nhuận trước thuế"],
        time_scope={"kind": "date_range", "start": "2024-01-01", "end": "2024-12-31"},
        constraints={"scope": "separate"},
        field_provenance=[
            {"field": "time_scope", "source": "explicit_user", "evidence": "năm 2024"},
            {"field": "constraints.scope", "source": "explicit_user", "evidence": "riêng"},
        ],
    )
    followup = await interpret_question(
        "Trước thuế năm 2024, riêng nhé",
        context,
        "owner",
        FakeGateway(payload(tasks=[precise], request_relation="clarification_reply")),
    )
    assert followup.action == "execute"
    assert followup.tasks[0].entities[0].provenance == "confirmed_turn"
    assert followup.tasks[0].time_scope.end.isoformat() == "2024-12-31"
    invalid = payload(tasks=[uncertain])
    with pytest.raises(InterpretationError, match="invalid request"):
        await interpret_question("Lợi nhuận AAA?", CONTEXT, "owner", FakeGateway(invalid))


AMBIGUITY_GROUP = {
    "group_id": "verified-a-result-family",
    "service": "financial",
    "entity_id": "AAA",
    "document_id": "report-a",
    "field": "result_type",
    "aliases": ["result", "unspecified_result"],
    "question": "Bạn muốn xem loại kết quả nào?",
    "candidates": [
        {"label": "Kết quả hoạt động", "value": "operating_result"},
        {"label": "Kết quả tài chính", "value": "financial_result"},
    ],
}


@pytest.mark.asyncio
async def test_catalog_metric_family_guard_asks_without_changing_entity_period_or_source():
    task = market_task(
        service="financial",
        operation="lookup",
        metrics=["result"],
        time_scope={"kind": "date", "date": "2025-12-31"},
        constraints={"scope": "separate", "document_id": "report-a"},
    )
    context = {**CONTEXT, "metric_ambiguities": [AMBIGUITY_GROUP]}
    plan = await interpret_question(
        "Result AAA?", context, "owner", FakeGateway(payload(tasks=[task]))
    )
    assert plan.action == "clarify"
    assert plan.clarification.fields == ["result_type"]
    assert plan.tasks[0].time_scope.date.isoformat() == "2025-12-31"
    assert plan.tasks[0].constraints.document_id == "report-a"
    assert plan.tasks[0].constraints.scope == "separate"
    assert plan.normalizations[0].catalog_group_id == AMBIGUITY_GROUP["group_id"]
    assert plan.normalizations[0].effect == "require_clarification"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation,metric",
    [
        ("lookup", "operating_result"),
        ("narrative", "result"),
        ("lookup", "unlisted_result"),
    ],
)
async def test_catalog_guard_does_not_ask_about_resolved_metric_narrative_or_unknown_family(
    operation, metric
):
    task = market_task(service="financial", operation=operation, metrics=[metric])
    plan = await interpret_question(
        "AAA result?",
        {**CONTEXT, "metric_ambiguities": [AMBIGUITY_GROUP]},
        "owner",
        FakeGateway(payload(tasks=[task])),
    )
    assert plan.action == "execute"
    assert plan.normalizations == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"entity_id": "BBB"},
        {"document_id": "other-report"},
        {"entity_id": None, "entity_ids": [], "document_id": "other-report"},
    ],
)
async def test_catalog_guard_never_uses_another_entity_or_document_family(changes):
    task = market_task(
        service="financial",
        operation="lookup",
        metrics=["result"],
        constraints={"document_id": "report-a"},
    )
    context = {**CONTEXT, "metric_ambiguities": [{**AMBIGUITY_GROUP, **changes}]}
    plan = await interpret_question(
        "AAA result?", context, "owner", FakeGateway(payload(tasks=[task]))
    )
    assert plan.action == "execute"
    assert plan.normalizations == []


@pytest.mark.asyncio
async def test_model_cannot_forge_catalog_normalization_trace():
    data = payload(
        normalizations=[
            {
                "kind": "catalog_metric_ambiguity",
                "task_id": "m1",
                "field": "metric",
                "catalog_group_id": "made-up",
            }
        ]
    )
    with pytest.raises(InterpretationError, match="server-owned"):
        await interpret_question("AAA?", CONTEXT, "owner", FakeGateway(data))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operations,expected_action",
    [
        (["lookup"], "clarify"),
        (["compare"], "execute"),
        ([], "execute"),
    ],
)
async def test_ambiguity_catalog_operation_scope_is_authoritative(operations, expected_action):
    task = market_task(service="financial", operation="lookup", metrics=["result"])
    context = {**CONTEXT, "metric_ambiguities": [{**AMBIGUITY_GROUP, "operations": operations}]}
    plan = await interpret_question(
        "AAA result?", context, "owner", FakeGateway(payload(tasks=[task]))
    )
    assert plan.action == expected_action


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "service,mode,refresh",
    [
        ("market", "auto", True),
        ("market", "snapshot", False),
        ("news", "saved", True),
    ],
)
async def test_typed_refresh_keeps_source_mode_and_does_not_add_services(service, mode, refresh):
    task = market_task(
        service=service,
        operation="quote" if service == "market" else "latest",
        constraints={"source_mode": mode, "refresh": refresh},
    )
    plan = await interpret_question("AAA?", CONTEXT, "owner", FakeGateway(payload(tasks=[task])))
    assert plan.services == [service]
    assert plan.tasks[0].constraints.refresh is refresh
    assert plan.tasks[0].constraints.source_mode == mode


@pytest.mark.parametrize(
    "aggregation,metric", [("min", "low"), ("max", "high"), ("mean", "volume")]
)
def test_quote_with_explicit_reduction_keeps_math_as_an_aggregate(aggregation, metric):
    raw = market_task(
        operation="quote",
        aggregation=aggregation,
        metrics=[metric],
        time_scope={"kind": "date_range", "start": "2024-04-01", "end": "2024-04-12"},
    )
    task = QueryPlan.model_validate({**payload(tasks=[raw]), "original_question": "request"}).tasks[
        0
    ]
    assert task.operation == "aggregate"
    assert task.aggregation == aggregation
    assert task.metrics == [metric]
    assert task.time_scope.end.isoformat() == "2024-04-12"
    assert raw["operation"] == "quote"


def test_provider_order_extracts_slots_before_workflow_and_requires_time_boundaries():
    schema = QUERY_PLAN_PROVIDER_SCHEMA
    assert schema["propertyOrdering"].index("tasks") < schema["propertyOrdering"].index("action")
    task = schema["properties"]["tasks"]["items"]
    order = task["propertyOrdering"]
    assert set(order) == set(task["properties"])
    for field in ("interpreted_question", "entities", "metrics", "time_scope"):
        assert order.index(field) < order.index("operation") < order.index("missing_fields")
    time = task["properties"]["time_scope"]
    assert set(time["required"]) == set(time["properties"])
    assert time["propertyOrdering"][:3] == ["kind", "start", "end"]
    for field in ("start", "end", "date", "count", "unit", "expression", "clock_time"):
        assert time["properties"][field]["nullable"]


@pytest.mark.parametrize(
    "scope",
    [
        {"kind": "date_range", "start": "2024-04-01", "end": None},
        {"kind": "date_range", "start": None, "end": "2024-04-12"},
        {"kind": "date_range", "start": "2024-04-01", "end": "2024-02-30"},
    ],
)
def test_required_nullable_provider_fields_do_not_relax_backend_interval_checks(scope):
    with pytest.raises(ValidationError):
        TimeScope.model_validate(scope)


def test_metric_ontology_exposes_choices_without_pre_written_clarification_priming():
    group = {
        **AMBIGUITY_GROUP,
        "question": "DO_NOT_PRIME_THIS_QUESTION",
        "aliases": ["DO_NOT_PRIME_THIS_ALIAS"],
    }
    projected = interpreter_context({**CONTEXT, "metric_ambiguities": [group]})
    assert "metric_ambiguities" not in projected
    assert projected["metric_ontology"][0]["candidates"] == group["candidates"]
    assert projected["metric_ontology"][0]["entity_id"] == "AAA"
    assert "DO_NOT_PRIME" not in json.dumps(projected)
    assert "field" not in projected["metric_ontology"][0]


@pytest.mark.asyncio
async def test_scoped_metric_ontology_does_not_force_asking_when_precise_choice_is_supplied():
    group = {
        **AMBIGUITY_GROUP,
        "field": "profit_type",
        "aliases": ["profit", "profit_unspecified"],
        "candidates": [
            {"label": "Trước thuế", "value": "pretax_profit"},
            {"label": "Sau thuế", "value": "aftertax_profit"},
        ],
    }
    context = {**CONTEXT, "metric_ambiguities": [group]}
    known = market_task(
        service="financial",
        operation="lookup",
        metrics=["pretax_profit"],
        time_scope={"kind": "date_range", "start": "2024-01-01", "end": "2024-12-31"},
    )
    precise = await interpret_question(
        "Lợi nhuận trước thuế AAA năm 2024?", context, "owner", FakeGateway(payload(tasks=[known]))
    )
    assert precise.action == "execute"
    assert precise.normalizations == []
    ambiguous = {**known, "metrics": ["profit_unspecified"]}
    unresolved = await interpret_question(
        "Lợi nhuận AAA năm 2024?", context, "owner", FakeGateway(payload(tasks=[ambiguous]))
    )
    assert unresolved.action == "clarify"
    assert unresolved.clarification.fields == ["profit_type"]
    assert unresolved.tasks[0].time_scope == precise.tasks[0].time_scope
    narrative = {**known, "operation": "narrative", "metrics": ["profit"]}
    explanation = await interpret_question(
        "Chính sách ghi nhận lợi nhuận của AAA?",
        context,
        "owner",
        FakeGateway(payload(tasks=[narrative])),
    )
    assert explanation.action == "execute"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation,kind,hints",
    [
        ("verify", "unspecified", ["con số chưa xác minh"]),
        ("latest", "latest_available", []),
        ("evolution", "date_range", []),
    ],
)
async def test_news_verification_recency_and_timeline_intents_remain_distinct(
    operation, kind, hints
):
    time = {"kind": kind}
    if kind == "date_range":
        time.update(start="2024-04-01", end="2024-05-31")
    task = market_task(
        service="news",
        operation=operation,
        metrics=[],
        time_scope=time,
        unverified_hints=hints,
        constraints={"source_mode": "live"},
    )
    plan = await interpret_question(
        "Tin AAA?", CONTEXT, "owner", FakeGateway(payload(tasks=[task]))
    )
    assert plan.tasks[0].operation == operation
    assert plan.tasks[0].time_scope.kind == kind
    assert plan.tasks[0].unverified_hints == hints

MALFORMED_NORMALIZATION_SLOTS = [
    pytest.param({"metrics": [42]}, ("metrics", 0), id="numeric-indicator-metric"),
    pytest.param({"metrics": 42}, ("metrics",), id="numeric-metrics-container"),
    pytest.param({"metrics": None}, ("metrics",), id="null-metrics-container"),
    pytest.param({"metrics": {"rsi14": 1}}, ("metrics",), id="mapping-metrics-container"),
    pytest.param({"parameters": [42]}, ("parameters",), id="list-parameters"),
    pytest.param({"parameters": None}, ("parameters",), id="null-parameters"),
    pytest.param({"time_scope": [42]}, ("time_scope",), id="list-time-scope"),
    pytest.param({"time_scope": None}, ("time_scope",), id="null-time-scope"),
    pytest.param(
        {"time_scope": {"intervals": 42}}, ("time_scope", "intervals"), id="numeric-intervals"
    ),
    pytest.param(
        {"time_scope": {"intervals": [42]}}, ("time_scope", "intervals", 0), id="numeric-interval"
    ),
    pytest.param({"constraints": [42]}, ("constraints",), id="list-constraints"),
    pytest.param({"operation": []}, ("operation",), id="list-operation"),
    pytest.param({"quote_kind": []}, ("quote_kind",), id="list-quote-kind"),
    pytest.param({"time_scope": {"kind": []}}, ("time_scope", "kind"), id="list-scope-kind"),
    pytest.param(
        {"constraints": {"topics": 42}}, ("constraints", "topics"), id="numeric-news-topics"
    ),
    pytest.param(
        {"constraints": {"topics": [{}]}}, ("constraints", "topics", 0), id="mapping-news-topic"
    ),
]


@pytest.mark.parametrize("changes,field_path", MALFORMED_NORMALIZATION_SLOTS)
@pytest.mark.parametrize(
    "service,operation",
    [("market", "indicator"), ("financial", "lookup"), ("news", "latest")],
)
def test_malformed_normalization_slots_are_typed_validation_errors(
    changes, field_path, service, operation
):
    raw = market_task(service=service, operation=operation, metrics=["rsi14"])
    raw.update(changes)
    original = deepcopy(raw)
    with pytest.raises(ValidationError) as error:
        QueryPlan.model_validate({**payload(tasks=[raw]), "original_question": "request"})
    assert any(item["loc"] == ("tasks", 0, *field_path) for item in error.value.errors())
    assert raw == original


@pytest.mark.asyncio
@pytest.mark.parametrize("changes,field_path", MALFORMED_NORMALIZATION_SLOTS)
async def test_interpreter_rejects_malformed_normalization_slots(changes, field_path):
    task = market_task(operation="indicator", metrics=["rsi14"])
    task.update(changes)
    with pytest.raises(InterpretationError, match="invalid request"):
        await interpret_question("RSI AAA", CONTEXT, "owner", FakeGateway(payload(tasks=[task])))


@pytest.mark.parametrize(
    "changes",
    [
        {"operation": "quote", "metrics": ["close"], "quote_kind": []},
        {"operation": "compare", "time_scope": {"kind": []}},
        {"parameters": {"period": []}},
        {
            "service": "news", "operation": "compare_previous_read",
            "constraints": {"compare_previous": True}, "time_scope": {"kind": []},
        },
    ],
)
def test_unhashable_scalar_slots_cannot_crash_matching_normalization_branches(changes):
    raw = market_task(operation="indicator", metrics=["rsi14"])
    raw.update(changes)
    with pytest.raises(ValidationError):
        QueryPlan.model_validate({**payload(tasks=[raw]), "original_question": "request"})


@pytest.mark.parametrize("typed", [False, True])
def test_canonicalization_accepts_typed_models_and_tuple_sequences(typed):
    parameters = {"period": 14}
    scope = {"kind": "latest_available"}
    constraints = {"table": "market_features", "column": "rsi14"}
    raw = market_task(
        operation="indicator", metrics=("rsi14",),
        parameters=TaskParameters(**parameters) if typed else parameters,
        time_scope=TimeScope(**scope) if typed else scope,
        constraints=SourceConstraints(**constraints) if typed else constraints,
    )
    result = QueryPlan.model_validate({**payload(tasks=[raw]), "original_question": "request"})
    task = result.tasks[0]
    assert task.metrics == ["rsi"]
    assert task.parameters.period == 14
    assert task.constraints.table is None
    assert task.constraints.column is None
    task.time_scope = TimeScope(kind="date", date="2024-02-09")
    assert isinstance(task.parameters, TaskParameters)
    assert isinstance(task.constraints, SourceConstraints)
    financial = market_task(
        service="financial", operation="fundamental",
        parameters=TaskParameters(), time_scope=TimeScope(), constraints=SourceConstraints(),
    )
    result = QueryPlan.model_validate(
        {**payload(tasks=[financial]), "original_question": "request"}
    )
    assert result.tasks[0].operation == "lookup"
    news = market_task(
        service="news", operation="latest", metrics=("earnings",),
        constraints={"topics": ("results",)},
    )
    result = QueryPlan.model_validate({**payload(tasks=[news]), "original_question": "request"})
    assert result.tasks[0].constraints.topics == ["results", "earnings"]
    previous = market_task(
        operation="return", parameters={"baseline": "previous_trading_session"},
        time_scope={"kind": "comparison", "intervals": (TimeInterval(date="2024-02-09"),)},
    )
    result = QueryPlan.model_validate({**payload(tasks=[previous]), "original_question": "request"})
    assert result.tasks[0].time_scope.kind == "date"
