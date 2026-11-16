"""Context evidence and identity guards; simulated transport, not AI accuracy."""

import json

import pytest
from app.contexts.query.application.query_plan import QueryTask, TimeScope
from app.contexts.query.infrastructure.query_interpreter import (
    InterpretationError,
    _schema_error_summary,
    interpret_question,
    interpreter_context,
)

CATALOG = {
    "entities": [
        {"id": "AAA", "ticker": "AAA", "name": "Alpha", "services": ["financial", "news"]},
        {"id": "BBB", "ticker": "BBB", "name": "Beta", "services": ["financial", "news"]},
    ]
}


class Gateway:
    def __init__(self, *tasks):
        self.tasks = tasks

    def _allow(self, *_args, **_kwargs):
        pass

    async def _generate(self, *_args, **_kwargs):
        return json.dumps(
            {"version": "finagent-query-plan-v1", "action": "execute", "tasks": self.tasks}
        )


class CorrectionGateway(Gateway):
    def __init__(self, *attempts):
        self.attempts = iter(attempts)
        self.inputs = []
        self.debits = []

    def _allow(self, user_id, calls=1):
        self.debits.append((user_id, calls))

    async def _generate(self, prompt, **_kwargs):
        self.inputs.append(json.loads(prompt.split("\nINPUT_DATA_JSON:\n", 1)[1]))
        attempt = next(self.attempts)
        if isinstance(attempt, str):
            return attempt
        self.tasks = [attempt]
        return await super()._generate()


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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("metric", "rewrite", "expected"),
    [
        (
            "Tiền gửi NHNN",
            "  Tiền gửi tại Ngân hàng Nhà nước  ",
            "Tiền gửi tại Ngân hàng Nhà nước",
        ),
        ("Tiền gửi NHNN", "Tiền gửi Ngân hàng Nhà nước tại 30/06/2025 của AAA", None),
        ("Tiền gửi NHNN", "Tiền gửi Ngân hàng Nhà nước của BBB", None),
        ("Tiền gửi NHNN", "Tiền gửi Ngân hàng Nhà nước từ báo cáo hợp nhất", None),
        ("Chứng khoản đầu tư sẵn sàng để bán", "Chứng khoán đầu tư", None),
    ],
)
async def test_financial_search_rewrite_preserves_grounded_request(metric, rewrite, expected):
    entity = {"mention": "AAA", "entity_id": "AAA", "ticker": "AAA"}
    question = f"{metric} tại 30/06/2024 của AAA trong báo cáo riêng"
    task = financial_task([entity])
    task.update(
        interpreted_question=question,
        financial_search_query=rewrite,
        metrics=[metric],
    )
    plan = await interpret_question(question, CATALOG, "owner", Gateway(task))
    assert plan.original_question == question
    actual = plan.tasks[0]
    assert actual.financial_search_query == expected
    assert actual.interpreted_question == question
    assert actual.metrics == [metric]
    assert actual.constraints.scope == "separate"
    assert actual.time_scope.end.isoformat() == "2024-06-30"


def test_oversized_or_non_financial_rewrite_does_not_break_plan():
    task = financial_task([{"mention": "AAA"}])
    task["financial_search_query"] = "x" * 301
    assert QueryTask.model_validate(task).financial_search_query is None
    task.update(service="news", operation="latest", financial_search_query="Tiền gửi")
    assert QueryTask.model_validate(task).financial_search_query is None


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
async def test_model_cannot_ask_for_the_same_company_it_already_resolved():
    task = financial_task([{"mention": "AAA", "entity_id": "AAA", "ticker": "AAA"}])
    task["missing_fields"] = ["entity"]

    class ClarifyingGateway(Gateway):
        async def _generate(self, *_args, **_kwargs):
            return json.dumps({
                "action": "clarify",
                "tasks": self.tasks,
                "clarification": {
                    "fields": ["entity"], "question": "Công ty nào?",
                    "task_ids": ["statement"], "options": [],
                },
            })

    result = await interpret_question(
        "Lợi nhuận trước thuế AAA sáu tháng đầu năm 2024",
        CATALOG, "owner", ClarifyingGateway(task),
    )
    assert result.action == "execute"
    assert result.clarification is None and not result.tasks[0].missing_fields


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


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit_company", [False, True])
async def test_report_scope_followup_checks_latest_cited_company(explicit_company):
    question = "Vậy quay lại cuối tháng 6, nếu chỉ lấy bản riêng thì sao?"
    if explicit_company:
        question = "Còn AAA, lấy bản riêng cuối tháng 6 thì sao?"
    stale = financial_task([{"mention": "AAA", "entity_id": "AAA", "ticker": "AAA"}])
    stale["constraints"]["document_id"] = "aaa-report"
    current = financial_task([{"mention": "BBB", "entity_id": "BBB", "ticker": "BBB"}])
    current["metrics"] = ["Tổng tài sản"]
    current["constraints"]["document_id"] = "bbb-report"
    context = {
        **CATALOG,
        "documents": [
            {"id": "aaa-report", "ticker": "AAA", "scope": "separate"},
            {"id": "bbb-report", "ticker": "BBB", "scope": "consolidated"},
        ],
        "history": [
            {"question": "Lợi nhuận AAA hết tháng 6 là bao nhiêu?"},
            {"question": "Tổng tài sản hợp nhất của BBB cuối tháng 6/2024?",
             "financial_report_id": "bbb-report"},
            {"question": "Còn cuối năm trước? Tăng thêm bao nhiêu tiền?",
             "financial_report_id": "bbb-report"},
        ],
    }
    gateway = CorrectionGateway(stale, current)

    plan = await interpret_question(question, context, "owner", gateway)

    task = plan.tasks[0]
    assert task.entities[0].ticker == ("AAA" if explicit_company else "BBB")
    assert task.constraints.scope == "separate"
    assert task.constraints.document_id == ("aaa-report" if explicit_company else None)
    assert gateway.inputs[0]["context"]["previous_financial_report"]["ticker"] == "BBB"
    if not explicit_company:
        assert task.metrics == ["Tổng tài sản"]
        assert "immediately preceding cited company BBB" in gateway.inputs[1]["plan_correction"]
    assert len(gateway.inputs) == (1 if explicit_company else 2)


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
            financial_search_query="Nguyên tắc ghi nhận hàng tồn kho",
        ),
        disclosure_task(
            "cost", "phương pháp xác định giá gốc",
            "Giải thích phương pháp xác định giá gốc hàng tồn kho từ BCTC riêng AAA.",
            financial_search_query="Xác định giá gốc hàng tồn kho",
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
    assert merged.financial_search_query is None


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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("operation", "formula", "text", "expected_order"),
    [
        (
            "return",
            "subtract",
            "tại 31/12/2025 tăng bao nhiêu triệu đồng so với 31/12/2024",
            ["2025-12-31", "2024-12-31"],
        ),
        (
            "lookup",
            None,
            "tăng bao nhiêu triệu đồng giữa 31/12/2024 và 31/12/2025",
            ["2025-12-31", "2024-12-31"],
        ),
        (
            "calculate",
            "subtract",
            "tại 31/12/2024 trừ số dư tại 31/12/2025",
            ["2024-12-31", "2025-12-31"],
        ),
    ],
)
async def test_financial_difference_keeps_explicit_operand_dates_and_order(
    operation, formula, text, expected_order,
):
    question = f"Tiền gửi tại Ngân hàng Nhà nước từ BCTC riêng AAA {text}?"
    task = disclosure_task(
        "difference",
        "Tiền gửi tại Ngân hàng Nhà nước",
        question,
        operation=operation,
        time_scope={
            "kind": "comparison",
            "intervals": [{"date": "2024-12-31"}, {"date": "2025-12-31"}],
        },
        parameters={
            "comparison": "difference", "formula": formula,
            "operands": ["Tiền gửi tại Ngân hàng Nhà nước"] * 2,
        },
    )
    plan = await interpret_question(question, DISCLOSURE_CATALOG, "owner", Gateway(task))

    difference = plan.tasks[0]
    assert difference.operation == "calculate"
    assert difference.parameters.formula == "subtract"
    assert difference.parameters.operands == expected_order
    assert [item.date.isoformat() for item in difference.time_scope.intervals] == expected_order
    assert difference.constraints.document_id == "aaa-report"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("duration", "years", "expected"),
    [
        ("lũy kế 9 tháng", "2026 tăng bao nhiêu so với cùng kỳ 2025", ("2026", "2025")),
        ("lũy kế chín tháng", "2025 chênh lệch bao nhiêu so với 2026", ("2025", "2026")),
    ],
)
async def test_financial_note_calculation_binds_section_and_cumulative_operands(
    duration, years, expected,
):
    question = f"Theo mục V.24 của BCTC AAA quý III/2026, phí lãi vay {duration} năm {years}?"
    task = disclosure_task(
        "difference", "Phí lãi vay ngân hàng", question,
        operation="calculate",
        constraints={"document_id": "aaa-report", "table": "notes", "row_code": "V.24"},
        field_provenance=[{"field": "constraints.row_code", "source": "proposal"}],
        time_scope={
            "kind": "comparison",
            "intervals": [
                {"start": "2025-01-01", "end": "2025-09-30"},
                {"start": "2026-01-01", "end": "2026-09-30"},
            ],
        },
        parameters={"comparison": "difference", "formula": "subtract"},
    )
    gateway = CorrectionGateway(task)
    plan = await interpret_question(question, DISCLOSURE_CATALOG, "owner", gateway)

    result, = plan.tasks
    assert result.constraints.section_ref == "V.24"
    assert result.constraints.row_code is None
    assert result.constraints.document_id == "aaa-report"
    assert result.parameters.operands == [f"{year}-09-30" for year in expected]
    assert [item.start.isoformat() for item in result.time_scope.intervals] == [
        f"{year}-01-01" for year in expected
    ]
    assert result.field_provenance[0].field == "constraints.section_ref"
    assert result.field_provenance[0].source == "explicit_user"
    assert gateway.debits == [("owner", 1)]


@pytest.mark.asyncio
async def test_financial_note_keeps_explicit_distinct_row_code():
    question = "Theo mục V.26 BCTC AAA, số liệu ở mã dòng 310 là bao nhiêu?"
    task = disclosure_task(
        "note", "mã dòng 310", question, operation="lookup",
        constraints={"document_id": "aaa-report", "section_ref": "v. 26", "row_code": "310"},
    )
    plan = await interpret_question(question, DISCLOSURE_CATALOG, "owner", Gateway(task))
    assert plan.tasks[0].constraints.section_ref == "V.26"
    assert plan.tasks[0].constraints.row_code == "310"


@pytest.mark.asyncio
@pytest.mark.parametrize(("label", "expected"), [
    ("mệnh giá cổ phiếu đang lưu hành", "narrative"),
    ("mệnh giá mỗi trái phiếu", "narrative"),
    ("tổng mệnh giá trái phiếu đang lưu hành", "lookup"),
    ("doanh thu thuần", "lookup"),
])
async def test_reported_security_denomination_uses_prose_with_edition_unchanged(label, expected):
    question = f"Theo mục V.19 của BCTC riêng AAA, {label} là bao nhiêu? Dẫn dòng nguồn."
    proposed = disclosure_task(
        "printed", label, question, operation="lookup",
        constraints={"document_id": "aaa-report", "scope": "separate", "section_ref": "V.19"},
    )
    result = (await interpret_question(question, DISCLOSURE_CATALOG, "owner", Gateway(proposed))).tasks[0]
    assert result.operation == expected
    assert result.constraints.document_id == "aaa-report"
    assert result.constraints.section_ref == "V.19"
    assert result.time_scope == TimeScope.model_validate(proposed["time_scope"])


@pytest.mark.asyncio
@pytest.mark.parametrize("phrase", ["mục V.26", "trong V.26", "V.26"])
async def test_financial_note_accepts_dotted_roman_reference_without_a_section_prefix(phrase):
    question = f"Các loại thuế và thuế suất {phrase} theo BCTC AAA?"
    task = disclosure_task(
        "note", "Thuế suất", question,
        constraints={"document_id": "aaa-report", "section_ref": "V.26"},
    )
    gateway = CorrectionGateway(task)
    plan = await interpret_question(question, DISCLOSURE_CATALOG, "owner", gateway)
    assert plan.tasks[0].constraints.section_ref == "V.26"
    assert gateway.debits == [("owner", 1)]


@pytest.mark.parametrize("phrase", ["không lấy mục V.26", "loại trừ V.26", "mã dòng V.26", "ngày 26.05.2026"])
def test_excluded_or_non_section_references_are_not_bound(phrase):
    from app.contexts.query.infrastructure.query_interpreter import _note_sections

    assert not _note_sections(phrase)


@pytest.mark.asyncio
@pytest.mark.parametrize(("suffix", "continues"), [("", True), (" của năm 2025", False)])
async def test_short_note_followup_can_reuse_the_single_recent_cited_report(suffix, continues):
    question = "Các loại thuế và thuế suất trong V.26" + suffix
    task = disclosure_task(
        "note", "Thuế suất", question, entities=[], constraints={},
        time_scope={"kind": "unspecified"}, missing_fields=["entity"],
    )
    raw = json.dumps({"version": "finagent-query-plan-v1", "action": "clarify", "tasks": [task],
                      "clarification": {"fields": ["entity"], "question": "Công ty nào?"}})
    history = [{"question": "BCTC AAA nói gì?", "financial_report_id": "aaa-report"}]
    gateway = CorrectionGateway(raw)

    plan = await interpret_question(question, {**DISCLOSURE_CATALOG, "history": history}, "owner", gateway)

    assert plan.action == ("execute" if continues else "clarify")
    assert plan.tasks[0].constraints.document_id == ("aaa-report" if continues else None)
    assert gateway.debits == [("owner", 1)]


@pytest.mark.asyncio
@pytest.mark.parametrize("valid_retry", [True, False])
async def test_financial_material_proposal_is_sent_back_once_and_revalidated(valid_retry):
    question = "Trong BCTC AAA quý III/2026, tài sản cố định hữu hình dùng vào việc gì?"
    corrected = disclosure_task("collateral", "Tài sản cố định hữu hình", question)
    invalid = {
        **corrected,
        "constraints": {**corrected["constraints"], "table": "cash_flow"},
        "field_provenance": [{"field": "constraints.table", "source": "proposal"}],
    }
    gateway = CorrectionGateway(invalid, corrected if valid_retry else invalid)
    if valid_retry:
        plan = await interpret_question(question, DISCLOSURE_CATALOG, "owner", gateway)
        assert plan.tasks[0].operation == "narrative"
        assert plan.tasks[0].constraints.table is None
    else:
        with pytest.raises(InterpretationError, match="collateral.*constraints.table"):
            await interpret_question(question, DISCLOSURE_CATALOG, "owner", gateway)
    assert len(gateway.inputs) == 2
    assert gateway.inputs[1]["question"] == question
    assert "collateral [constraints.table]" in gateway.inputs[1]["plan_correction"]
    assert gateway.debits == [("owner", 1), ("owner", 1)]


@pytest.mark.asyncio
async def test_financial_duration_does_not_infer_unmatched_calendar_bounds():
    question = "Lũy kế 9 tháng 2026 phí lãi vay AAA tăng bao nhiêu so với cùng kỳ 2025?"
    invalid = disclosure_task(
        "difference", "Phí lãi vay", question, operation="calculate",
        time_scope={
            "kind": "comparison",
            "intervals": [
                {"start": "2025-07-01", "end": "2025-09-30"},
                {"start": "2026-07-01", "end": "2026-09-30"},
            ],
        },
        parameters={"comparison": "difference", "formula": "subtract"},
    )
    gateway = CorrectionGateway(invalid, invalid)
    with pytest.raises(InterpretationError, match="parameters.operands"):
        await interpret_question(question, DISCLOSURE_CATALOG, "owner", gateway)
    assert len(gateway.inputs) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["calculate", "compare"])
async def test_financial_subtraction_comparison_repairs_missing_operand_order(operation):
    question = "Cuối tháng 9/2025, nợ dài hạn theo BCTC riêng AAA tăng bao nhiêu so với đầu năm?"
    original = disclosure_task(
        "difference", "Nợ dài hạn", question, operation=operation,
        time_scope={
            "kind": "comparison", "intervals": [{"date": "2025-01-01"}, {"date": "2025-09-30"}],
        },
        parameters={"comparison": "difference", "formula": "subtract"},
    )
    expected = ["2025-09-30", "2025-01-01"]
    corrected = {**original, "parameters": {**original["parameters"], "operands": expected}}
    gateway = CorrectionGateway(original, corrected)

    plan = await interpret_question(question, DISCLOSURE_CATALOG, "owner", gateway)

    assert len(gateway.inputs) == 2
    assert "parameters.operands" in gateway.inputs[1]["plan_correction"]
    assert "Available interval keys are ['2025-01-01', '2025-09-30']" in (
        gateway.inputs[1]["plan_correction"]
    )
    calculation = plan.tasks[0]
    assert calculation.operation == "calculate"
    assert calculation.parameters.operands == expected
    assert [interval.date.isoformat() for interval in calculation.time_scope.intervals] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("duration", [False, True])
async def test_financial_interval_schema_correction_explains_conflict_before_retry(duration):
    question = (
        "Theo BCTC riêng AAA, lợi nhuận lũy kế chín tháng 2026 tăng bao nhiêu so với cùng kỳ 2025?"
        if duration else
        "Theo BCTC riêng AAA, nợ dài hạn cuối tháng 9/2025 tăng bao nhiêu so với đầu năm?"
    )
    intervals = (
        [{"start": "2026-01-01", "end": "2026-09-30"},
         {"start": "2025-01-01", "end": "2025-09-30"}]
        if duration else
        [{"date": "2025-09-30"}, {"date": "2025-01-01"}]
    )
    expected = [item.get("date") or item["end"] for item in intervals]
    corrected = disclosure_task(
        "difference", "Lợi nhuận" if duration else "Nợ dài hạn", question,
        operation="calculate", time_scope={"kind": "comparison", "intervals": intervals},
        parameters={"formula": "subtract", "comparison": "difference", "operands": expected},
    )
    conflicting = {"date": expected[0], "start": intervals[0].get("start", "2025-01-01"),
                   "end": expected[0]}
    invalid = {**corrected, "time_scope": {
        "kind": "comparison",
        "intervals": [conflicting, intervals[1]],
    }}
    gateway = CorrectionGateway(invalid, corrected)

    result = await interpret_question(question, DISCLOSURE_CATALOG, "owner", gateway)

    correction = gateway.inputs[1]["plan_correction"]
    assert "tasks.0.time_scope.intervals.0 (value_error)" in correction
    assert "Use an exact date or a date interval, not both" in correction
    assert result.tasks[0].parameters.operands == expected
    assert all((item.date is None) == duration for item in result.tasks[0].time_scope.intervals)
    assert gateway.debits == [("owner", 1), ("owner", 1)]


def test_unrecognized_schema_validator_message_is_not_exposed_to_plan_correction():
    from pydantic import ValidationError

    error = ValidationError.from_exception_data("QueryPlan", [{
        "type": "value_error", "loc": ("tasks", 0, "time_scope"),
        "input": {"date": "SENSITIVE_INPUT"},
        "ctx": {"error": ValueError("SENSITIVE_VALIDATOR_MESSAGE")},
    }])

    assert _schema_error_summary(error) == "tasks.0.time_scope (value_error)"


@pytest.mark.asyncio
async def test_financial_side_by_side_comparison_does_not_require_subtraction_operands():
    question = "Đặt cạnh nhau nợ dài hạn cuối tháng 9/2025 và đầu năm theo BCTC riêng AAA."
    comparison = disclosure_task(
        "compare", "Nợ dài hạn", question, operation="compare",
        time_scope={
            "kind": "comparison", "intervals": [{"date": "2025-09-30"}, {"date": "2025-01-01"}],
        },
        parameters={"comparison": "side_by_side"},
    )

    plan = await interpret_question(question, DISCLOSURE_CATALOG, "owner", Gateway(comparison))

    assert plan.tasks[0].operation == "compare"
    assert not plan.tasks[0].parameters.operands


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_output", ["json", "field"])
async def test_financial_malformed_plan_has_one_safe_repair(bad_output):
    question = "Theo BCTC AAA, thuyết minh giải thích việc gì?"
    good = disclosure_task("note", "giải thích", question)
    if bad_output == "json":
        bad = '{"tasks": ["SENSITIVE_SENTINEL"'
        expected = "invalid JSON"
    else:
        bad = {
            **good,
            "constraints": {
                **good["constraints"], "unit": ["SENSITIVE_SENTINEL"],
                "SENSITIVE_FIELD": "SENSITIVE_SENTINEL",
            },
        }
        expected = "tasks.0.constraints.unit (string_type)"
    gateway = CorrectionGateway(bad, good)

    plan = await interpret_question(question, DISCLOSURE_CATALOG, "owner", gateway)

    correction = gateway.inputs[1]["plan_correction"]
    assert expected in correction
    assert "SENSITIVE" not in correction
    assert plan.original_question == question
    assert plan.tasks[0].constraints.document_id == "aaa-report"
    assert gateway.debits == [("owner", 1), ("owner", 1)]


@pytest.mark.asyncio
@pytest.mark.parametrize("linked", [True, False])
@pytest.mark.parametrize("relative_question", [True, False])
async def test_financial_subtraction_repairs_percent_flag_only_for_absolute_request(
    linked, relative_question,
):
    result_unit = " phần trăm" if relative_question else ""
    question = (
        f"Phí lãi vay lũy kế 9 tháng 2026 của AAA tăng bao nhiêu{result_unit} so với cùng kỳ 2025?"
    )
    sources = [
        disclosure_task(
            key, "Phí lãi vay", question, operation="lookup",
            time_scope={"kind": "date_range", "start": f"{year}-01-01", "end": f"{year}-09-30"},
        )
        for key, year in (("before", 2025), ("after", 2026))
    ]
    operands = ["before", "after"] if linked else ["2025-09-30", "2026-09-30"]
    calculation = disclosure_task(
        "difference", "Phí lãi vay", question, operation="calculate",
        depends_on=operands if linked else [],
        parameters={"formula": "subtract", "comparison": "percent_change", "operands": operands},
        time_scope={
            "kind": "comparison",
            "intervals": [
                {"start": "2025-01-01", "end": "2025-09-30"},
                {"start": "2026-01-01", "end": "2026-09-30"},
            ],
        },
    )
    gateway = Gateway(*(sources if linked else []), calculation)
    plan = await interpret_question(question, DISCLOSURE_CATALOG, "owner", gateway)
    parameters = plan.tasks[-1].parameters
    if relative_question:
        assert parameters.comparison == "percent_change"
        assert parameters.operands == operands
    else:
        assert parameters.comparison == "difference"
        assert parameters.operands == operands[::-1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("entity_id", "question", "is_rebound"),
    [
        ("aaa-report", "Trong BCTC AAA, tài sản thế chấp là gì?", True),
        ("bbb-report", "Trong BCTC AAA, tài sản thế chấp là gì?", False),
        ("aaa-report", "Trong BCTC AAA và BBB, tài sản thế chấp là gì?", False),
    ],
)
async def test_financial_report_id_rebind_requires_unique_literal_same_issuer(
    entity_id, question, is_rebound,
):
    context = {
        **DISCLOSURE_CATALOG,
        "documents": [
            *DISCLOSURE_CATALOG["documents"],
            {"id": "bbb-report", "ticker": "BBB", "scope": "separate"},
        ],
    }
    task = disclosure_task(
        "collateral", "Tài sản thế chấp", question,
        entities=[{"mention": "AAA", "entity_id": entity_id}],
    )
    gateway = CorrectionGateway(task, task)
    if is_rebound:
        plan = await interpret_question(question, context, "owner", gateway)
        assert plan.tasks[0].entities[0].entity_id == "AAA"
        assert plan.tasks[0].constraints.document_id == "aaa-report"
        assert len(gateway.inputs) == 1
    else:
        with pytest.raises(InterpretationError, match="constraints.document_id"):
            await interpret_question(question, context, "owner", gateway)
        assert len(gateway.inputs) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cause", "service"),
    [
        (
            "Báo cáo có nói rõ nguyên nhân là tăng dự trữ bắt buộc không?",
            "financial",
        ),
        ("Báo chí có giải thích nguyên nhân tăng dự trữ bắt buộc không?", "news"),
        ("BCTC này nêu rõ nguyên nhân tăng dự trữ bắt buộc không?", "financial"),
    ],
)
async def test_financial_difference_routes_cause_to_the_requested_source(cause, service):
    amount = (
        "Tiền gửi NHNN từ BCTC riêng AAA tăng bao nhiêu triệu đồng "
        "giữa 31/12/2024 và 31/12/2025?"
    )
    tasks = [
        disclosure_task(
            "difference",
            "Tiền gửi NHNN",
            amount,
            operation="lookup",
            time_scope={
                "kind": "comparison",
                "intervals": [{"date": "2024-12-31"}, {"date": "2025-12-31"}],
            },
            parameters={
                "comparison": "difference", "formula": "subtract",
                "operands": ["Tiền gửi NHNN"] * 2,
            },
        ),
        disclosure_task(
            "cause",
            "Lý do tăng tiền gửi tại Ngân hàng Nhà nước",
            cause,
            service="news",
            operation="verify",
            constraints={"source_mode": "saved"},
            time_scope={"kind": "unspecified"},
            unverified_hints=["Tăng dự trữ bắt buộc"],
        ),
    ]
    plan = await interpret_question(
        f"{amount} {cause}", DISCLOSURE_CATALOG, "owner", Gateway(*tasks),
    )

    difference, explanation = plan.tasks
    assert difference.operation == "calculate"
    assert difference.parameters.operands == ["2025-12-31", "2024-12-31"]
    assert explanation.service == service
    if service == "financial":
        assert explanation.operation == "narrative"
        assert explanation.time_scope.kind == "unspecified"
        assert explanation.constraints.document_id == "aaa-report"
        assert explanation.constraints.scope == "separate"
        assert not explanation.unverified_hints
    else:
        assert explanation.operation == "verify"
        assert explanation.constraints.source_mode == "saved"
