import pytest
from app.contexts.query.application.financial_scope import (
    bind_component_scope_followup,
    bind_missing_annual_report_operands,
    require_financial_scope_choice,
    unproven_financial_component_scope,
)
from app.contexts.query.application.plan_continuation import apply_plan_choice, supported_choice_indices
from app.contexts.query.application.query_plan import QueryPlan

DATE = "2026-09-30"


def catalog():
    return {"documents": [
        {"id": "sep", "ticker": "AAA", "scope": "separate", "edition_end": DATE},
        {"id": "group", "ticker": "AAA", "scope": "consolidated", "report_period": {"end": DATE}},
        {"id": "older", "ticker": "AAA", "scope": "consolidated", "edition_end": "2026-06-30"},
        {"id": "other", "ticker": "BBB", "scope": "consolidated", "edition_end": DATE},
    ]}


def lookup(question="Cuối tháng 9/2026, AAA có bao nhiêu tiền mặt?", **updates):
    return QueryPlan.model_validate({"action": "execute", "original_question": question, "tasks": [{
        "task_id": "lookup", "service": "financial", "operation": "lookup",
        "metrics": ["Tiền và các khoản tương đương tiền"],
        "entities": [{"entity_id": "AAA", "ticker": "AAA", "mention": "AAA"}],
        "interpreted_question": "Đọc báo cáo riêng AAA và lấy số dư tiền.",
        "financial_search_query": "tiền mặt từ báo cáo riêng",
        "constraints": {"scope": "separate", "document_id": "sep", "row_code": "110"},
        "time_scope": {"kind": "date", "date": DATE},
        **updates,
    }]})


def test_explicit_sources_for_annual_sum_do_not_use_a_quarterly_filing():
    question = (
        "Cộng doanh thu thuần cả năm 2024 và 2025 của AAA hợp nhất. "
        "Chỉ lấy số từ đúng hai BCTC năm."
    )
    context = {
        "entities": [{"id": "AAA", "ticker": "AAA", "services": ["financial"]}],
        "documents": [{"id": "q3", "ticker": "AAA", "title": "Báo cáo hợp nhất quý 3 năm 2026"}],
    }
    plan = bind_missing_annual_report_operands(question, context)
    assert [task.time_scope.end.year for task in plan.tasks] == [2024, 2025]
    assert all(task.constraints.scope == "consolidated" for task in plan.tasks)
    context["documents"].append({"id": "year", "ticker": "AAA", "title": "Báo cáo hợp nhất năm 2024"})
    assert bind_missing_annual_report_operands(question, context) is None


def test_model_document_and_scope_are_replaced_by_a_bounded_choice():
    starting = lookup()
    context = catalog()
    decision = require_financial_scope_choice(starting, context)
    assert decision.action == "clarify"
    assert "30/09/2026" in decision.clarification.question
    assert decision.tasks[0].constraints.document_id is None
    assert decision.tasks[0].constraints.scope == "unspecified"
    assert decision.tasks[0].financial_search_query is None
    assert supported_choice_indices(decision, context) == [0, 1]

    continued = apply_plan_choice(decision, 1, context, "Báo cáo hợp nhất")
    updated = continued.tasks[0]
    assert continued.action == "execute" and continued.request_relation == "clarification_reply"
    assert continued.original_question == starting.original_question
    assert updated.metrics == starting.tasks[0].metrics
    assert updated.time_scope == starting.tasks[0].time_scope
    assert updated.constraints.scope == "consolidated" and updated.constraints.row_code == "110"


@pytest.mark.parametrize("phrase", ["tính cả công ty con", "gộp luôn các đơn vị con", "tính cả nhóm"])
def test_group_language_keeps_the_requested_edition(phrase):
    result = require_financial_scope_choice(lookup(f"Cuối tháng 9/2026, AAA có bao nhiêu tiền nếu {phrase}?"), catalog())
    assert result.action == "execute"
    assert result.tasks[0].constraints.document_id == "group"
    assert result.tasks[0].constraints.scope == "consolidated"


@pytest.mark.parametrize("question", ["chỉ tính công ty mẹ AAA", "AAA không tính công ty con"])
def test_explicit_standalone_language_is_not_asked_again(question):
    start = lookup(question)
    assert require_financial_scope_choice(start, catalog()) is start


def test_ask_only_if_both_versions_exist_for_the_same_issuer_and_period():
    context = catalog()
    context["documents"] = [doc for doc in context["documents"] if doc["id"] != "group"]
    start = lookup()
    assert require_financial_scope_choice(start, context) is start
    context = {**catalog(), "selected_report": {"document_id": "sep"}}
    assert require_financial_scope_choice(start, context) is start


def test_only_confirmed_scope_is_inherited_from_the_preceding_cited_turn():
    start = lookup("Còn khoản tiền mặt thì sao?")
    history = {"question": "Xem tài sản theo báo cáo hợp nhất AAA", "financial_report_id": "group"}
    context = {**catalog(), "history": [history]}
    assert require_financial_scope_choice(start, context).tasks[0].constraints.scope == "consolidated"
    history["question"] = "Xem tài sản AAA"
    assert require_financial_scope_choice(start, context).action == "clarify"
    history["selected_financial_report_id"] = "group"
    assert require_financial_scope_choice(start, context).tasks[0].constraints.scope == "consolidated"


@pytest.mark.parametrize("question", [
    "Nếu chỉ lấy số của văn phòng công ty, bỏ hết các chi nhánh và bên dạy lái, thì hai mức âm đó là bao nhiêu?",
    "Khoản này tính riêng các chi nhánh là bao nhiêu?",
    "Thu nhập lãi thuần còn bao nhiêu nếu không tính các đơn vị phụ thuộc?",
    "Giả sử bỏ cả phần chi nhánh, chi phí tài chính còn bao nhiêu?",
    "Khoản này riêng ở trụ sở chính thì bao nhiêu?",
    "Chỉ muốn lấy kết quả tại hội sở chính giúp tui.",
    "Chỉ xem trung tâm đào tạo?",
])
def test_financial_component_scope_cannot_take_values_from_whole_edition(question):
    task = lookup(question, constraints={"scope": "combined", "document_id": "mixed"}).tasks[0]
    assert "Bản tổng hợp" in unproven_financial_component_scope(task, question, catalog())
    for scope in ("separate", "consolidated", "unspecified"):
        constraints = task.constraints.model_copy(update={"scope": scope})
        other_scope = task.model_copy(update={"constraints": constraints})
        assert "bảng số liệu tách theo đơn vị" in unproven_financial_component_scope(
            other_scope, question, catalog(),
        )


@pytest.mark.parametrize("question", [
    "Tui muốn lấy báo cáo riêng của công ty mẹ AAA, bỏ hết công ty con.",
    "Chỉ tính riêng công ty mẹ, kỳ 6 tháng có bao nhiêu tiền?",
    "Tổng doanh thu nếu tính luôn các chi nhánh và trung tâm đào tạo là bao nhiêu?",
    "Chỉ xem bản tổng hợp bao gồm các đơn vị trực thuộc giúp tôi.",
    "Doanh nghiệp có chi nhánh ở đâu, và cuối tháng có bao nhiêu tiền?",
])
def test_corporate_scope_and_mentions_without_exclusion_still_follow_normal_routing(question):
    task = lookup(question).tasks[0]
    assert unproven_financial_component_scope(task, question, catalog()) is None


def test_component_check_uses_literal_scope_and_leaves_news_narrative_untouched():
    question = "Chi phí này nếu chỉ lấy số của văn phòng công ty thì còn mấy đồng?"
    task = lookup(question).tasks[0]
    assert "văn phòng" not in task.interpreted_question
    assert unproven_financial_component_scope(task, question, catalog())
    assert unproven_financial_component_scope(task.model_copy(update={"service": "news"}), question, catalog()) is None
    assert unproven_financial_component_scope(
        task.model_copy(update={"operation": "narrative"}), "Chỉ xem văn phòng công ty có nghĩa là gì?", catalog(),
    ) is None


def test_component_followup_uses_only_preceding_cited_combined_report():
    context = {
        "documents": [{"id": "combined", "ticker": "AAA", "scope": "combined"}],
        "history": [{"financial_report_id": "combined"}],
        "entities": [{"ticker": "BBB", "name": "Beta"}],
    }
    question = "Nếu chỉ lấy số của văn phòng công ty thì hai mức âm đó là bao nhiêu?"
    plan = bind_component_scope_followup(question, context)
    assert plan.tasks[0].entities[0].ticker == "AAA"
    assert "Văn phòng Công ty" in unproven_financial_component_scope(plan.tasks[0], question, context)
    assert bind_component_scope_followup(question + " Xem công ty Beta.", context) is None
    assert bind_component_scope_followup(question, {**context, "history": []}) is None
