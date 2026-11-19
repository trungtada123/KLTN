"""Reply merge safeguards and interpreter transport contract; simulated AI only."""

import json
from copy import deepcopy

import pytest
from app.contexts.query.application.clarification_reply import (
    merge_clarification_reply,
    pending_clarification,
)
from app.contexts.query.application.query_plan import QueryPlan
from app.contexts.query.infrastructure.query_interpreter import (
    InterpretationError,
    interpret_question,
    interpreter_context,
    literal_evidence,
)


def missing_company(metric="sma", period=5, day="2024-03-19"):
    return QueryPlan.model_validate(
        {
            "original_question": f"{metric}{period} tại ngày {day} bao nhiêu?",
            "action": "clarify",
            "tasks": [
                {
                    "task_id": "measure",
                    "service": "market",
                    "operation": "indicator",
                    "interpreted_question": f"{metric}{period} tại ngày {day}",
                    "metrics": [metric],
                    "parameters": {"period": period},
                    "time_scope": {"kind": "date", "date": day},
                    "constraints": {
                        "unit": "VND",
                        "exclude": ["không dùng giá đóng cửa thay chỉ báo"],
                    },
                    "missing_fields": ["entity"],
                }
            ],
            "clarification": {
                "fields": ["entity"],
                "task_ids": ["measure"],
                "question": "Bạn muốn xem công ty nào?",
                "options": [],
            },
        }
    )


def price_proposal(question="mã AAA", service="market"):
    return QueryPlan.model_validate(
        {
            "original_question": question,
            "action": "execute",
            "tasks": [
                {
                    "task_id": "measure",
                    "service": service,
                    "operation": "quote",
                    "interpreted_question": "Giá đóng cửa mới nhất của Alpha",
                    "entities": [{"mention": "AAA", "ticker": "AAA", "entity_id": "AAA"}],
                    "metrics": ["price_bars.close"],
                    "time_scope": {"kind": "latest_available"},
                    "constraints": {"unit": "USD", "exclude": []},
                }
            ],
        }
    )


@pytest.mark.parametrize(
    "metric,period,day",
    [
        ("sma", 5, "2024-03-19"),
        ("rsi", 14, "2025-07-11"),
        ("sma", 20, "2023-10-23"),
    ],
)
def test_company_reply_cannot_erase_indicator_period_date_or_exclusion(metric, period, day):
    stored = missing_company(metric, period, day)
    original = stored.model_dump()
    updated = merge_clarification_reply(stored, price_proposal(), "mã AAA")
    task = updated.tasks[0]
    assert updated.action == "execute" and not updated.clarification
    assert task.operation == "indicator" and task.metrics == [metric]
    assert task.parameters.period == period and task.time_scope.date.isoformat() == day
    assert (
        task.constraints.unit == "VND"
        and task.constraints.exclude == original["tasks"][0]["constraints"]["exclude"]
    )
    assert task.entities[0].ticker == "AAA" and not task.missing_fields
    assert stored.model_dump() == original


def test_reply_cannot_change_service_or_add_unrelated_tasks():
    stored = missing_company()
    with pytest.raises(ValueError, match="switch service"):
        merge_clarification_reply(stored, price_proposal(service="financial"), "mã AAA")
    proposed = price_proposal().model_dump(mode="json")
    proposed["tasks"][0]["task_id"] = "other"
    with pytest.raises(ValueError, match="unrelated"):
        merge_clarification_reply(stored, QueryPlan.model_validate(proposed), "mã AAA")


def test_unanswered_field_remains_pending_instead_of_executing_with_default():
    stored = missing_company()
    proposal = stored.model_copy(deep=True)
    result = merge_clarification_reply(stored, proposal, "tôi chưa chọn công ty")
    assert result.action == "clarify" and result.tasks[0].missing_fields == ["entity"]
    assert result.tasks[0].parameters.period == 5


def test_only_latest_turn_can_supply_a_pending_plan():
    old = missing_company().model_dump(mode="json")
    assert pending_clarification({"history": [{"plan": old}]})
    assert pending_clarification({"history": [{"plan": old}, {"question": "new topic"}]}) is None
    assert pending_clarification({"history": [{"plan": {"action": "clarify"}}]}) is None
    assert pending_clarification({"history": [
        {"plan": old}, {"plan": None, "planner_failed": True},
    ]}) == missing_company()


def test_financial_metric_reply_preserves_confirmed_scope_and_interval():
    stored = QueryPlan.model_validate(
        {
            "original_question": "Lợi nhuận Alpha nửa đầu 2024 báo cáo riêng?",
            "action": "clarify",
            "tasks": [
                {
                    "task_id": "report",
                    "service": "financial",
                    "operation": "lookup",
                    "interpreted_question": "Lợi nhuận Alpha nửa đầu năm 2024 báo cáo riêng",
                    "entities": [{"mention": "AAA", "ticker": "AAA", "entity_id": "AAA"}],
                    "time_scope": {
                        "kind": "date_range",
                        "start": "2024-01-01",
                        "end": "2024-06-30",
                    },
                    "constraints": {"scope": "separate", "document_id": "doc"},
                    "missing_fields": ["profit_type"],
                }
            ],
            "clarification": {
                "fields": ["profit_type"],
                "question": "Loại lợi nhuận nào?",
                "task_ids": ["report"],
            },
        }
    )
    proposal = deepcopy(stored.model_dump(mode="json"))
    proposal.update(action="execute", clarification=None)
    proposal["tasks"][0].update(
        metrics=["pretax_profit"],
        missing_fields=[],
        time_scope={"kind": "latest_available"},
        constraints={"scope": "consolidated"},
    )
    result = merge_clarification_reply(stored, QueryPlan.model_validate(proposal), "trước thuế nhé")
    task = result.tasks[0]
    assert task.metrics == ["pretax_profit"] and task.constraints.scope == "separate"
    assert (
        task.constraints.document_id == "doc" and task.time_scope.start.isoformat() == "2024-01-01"
    )
    assert task.time_scope.end.isoformat() == "2024-06-30"


CATALOG = {
    "entities": [
        {"id": "AAA", "ticker": "AAA", "name": "Alpha", "services": ["market", "news", "financial"]}
    ]
}


class Gateway:
    def __init__(self, proposal, relation):
        self.proposal, self.relation = proposal, relation
        self.calls = []

    def _allow(self, *args, **kwargs):
        pass

    async def _generate(self, prompt, **kwargs):
        self.calls.append((prompt, kwargs))
        raw = self.proposal.model_dump(mode="json")
        raw.pop("original_question")
        raw.pop("normalizations")
        raw.pop("request_relation", None)
        if self.relation is not None:
            raw["request_relation"] = self.relation
        return json.dumps(raw)


@pytest.mark.asyncio
async def test_exact_financial_company_reply_completes_the_pending_narrative_slot():
    question = "Phương pháp và kỳ của báo cáo lưu chuyển tiền tệ"
    pending = QueryPlan.model_validate({
        "original_question": question, "action": "clarify",
        "tasks": [{
            "task_id": "financial", "service": "financial", "operation": "narrative",
            "interpreted_question": question, "financial_search_query": question,
            "constraints": {"table": "cash_flow"}, "missing_fields": ["entity"],
        }],
        "clarification": {"fields": ["entity"], "question": "Mã công ty nào?", "task_ids": ["financial"]},
    })
    gateway = Gateway(None, None)
    context = {
        "entities": [{"id": "AAA", "ticker": "AAA", "name": "Alpha", "services": ["financial"]}],
        "history": [{"question": question, "plan": pending}, {"question": "AAA", "planner_failed": True}],
    }

    result = await interpret_question("AAA", context, "owner", gateway)

    [task] = result.tasks
    assert result.action == "execute" and result.request_relation == "clarification_reply"
    assert task.entities[0].ticker == "AAA" and task.constraints.table == "cash_flow"
    assert task.financial_search_query == question
    assert task.interpreted_question.startswith(question)
    assert not gateway.calls


@pytest.mark.asyncio
async def test_ai_period_delegation_selects_latest_without_losing_report_scope():
    pending = QueryPlan.model_validate({
        "original_question": "Tổng tài sản hợp nhất Alpha",
        "action": "clarify",
        "tasks": [{
            "task_id": "report", "service": "financial", "operation": "lookup",
            "interpreted_question": "Tổng tài sản hợp nhất Alpha",
            "entities": [{"mention": "Alpha", "ticker": "AAA", "entity_id": "AAA"}],
            "metrics": ["Tổng tài sản"],
            "constraints": {"scope": "consolidated", "table": "statement_of_financial_position"},
            "missing_fields": ["period"],
        }],
        "clarification": {
            "fields": ["period"], "task_ids": ["report"], "question": "Bạn muốn xem kỳ nào?",
        },
    })
    context = {**CATALOG, "history": [{"question": pending.original_question, "plan": pending}]}
    data = pending.model_dump(mode="json")
    data.update(action="execute", clarification=None)
    data["tasks"][0].update(
        missing_fields=[], time_scope={"kind": "latest_available"},
        constraints={"scope": "separate"},
    )
    gateway = Gateway(QueryPlan.model_validate(data), "clarification_reply")

    result = await interpret_question("cái nào cũng được", context, "owner", gateway)

    [task] = result.tasks
    assert result.action == "execute" and result.clarification is None
    assert result.request_relation == "clarification_reply" and len(gateway.calls) == 1
    assert task.time_scope.kind == "latest_available"
    assert task.constraints.scope == "consolidated"
    assert task.constraints.table == "statement_of_financial_position"


@pytest.mark.asyncio
async def test_single_ai_reply_decision_preserves_stored_task_and_records_relation():
    pending = missing_company()
    context = {
        **CATALOG,
        "history": [
            {"question": pending.original_question, "plan": pending.model_dump(mode="json")}
        ],
    }
    gateway = Gateway(price_proposal(), "clarification_reply")
    result = await interpret_question("mã AAA nhé", context, "owner", gateway)
    assert result.tasks[0].operation == "indicator" and result.tasks[0].metrics == ["sma"]
    assert result.tasks[0].parameters.period == 5
    assert result.request_relation == "clarification_reply" and len(gateway.calls) == 1
    schema = gateway.calls[0][1]["response_schema"]
    assert schema["propertyOrdering"][0] == "request_relation"
    assert "pending_clarification" in gateway.calls[0][0]


@pytest.mark.asyncio
async def test_explicit_new_request_can_switch_service_instead_of_being_forced_to_old_task():
    pending = missing_company()
    context = {
        **CATALOG,
        "history": [
            {"question": pending.original_question, "plan": pending.model_dump(mode="json")}
        ],
    }
    new = QueryPlan.model_validate(
        {
            "original_question": "Bỏ câu trước, chỉ đọc tin Alpha đã lưu",
            "action": "execute",
            "tasks": [
                {
                    "task_id": "news",
                    "service": "news",
                    "operation": "latest",
                    "interpreted_question": "Chỉ đọc tin Alpha đã lưu",
                    "entities": [{"mention": "Alpha", "ticker": "AAA", "entity_id": "AAA"}],
                    "constraints": {"source_mode": "saved"},
                    "time_scope": {"kind": "latest_available"},
                }
            ],
        }
    )
    gateway = Gateway(new, "new_request")
    result = await interpret_question(new.original_question, context, "owner", gateway)
    assert result.services == ["news"] and result.tasks[0].constraints.source_mode == "saved"
    assert result.request_relation == "new_request" and len(gateway.calls) == 1


@pytest.mark.asyncio
async def test_pending_reply_missing_explicit_relation_is_a_contract_error_not_a_default_quote():
    pending = missing_company()
    context = {
        **CATALOG,
        "history": [
            {"question": pending.original_question, "plan": pending.model_dump(mode="json")}
        ],
    }
    with pytest.raises(InterpretationError, match="relation"):
        await interpret_question("mã AAA", context, "owner", Gateway(price_proposal(), None))


@pytest.mark.parametrize("family,period", [("sma", 3), ("sma", 35), ("rsi", 8)])
def test_stale_invalid_fixed_feature_in_reply_is_discarded_before_final_validation(family, period):
    stored = missing_company(family, period)
    raw = price_proposal().model_dump(mode="json")
    raw["tasks"][0].update(
        operation="indicator", metrics=["market_features.sma20"], parameters={"period": period}
    )
    result = merge_clarification_reply(stored, raw, "mã AAA")
    assert result.tasks[0].metrics == [family] and result.tasks[0].parameters.period == period
    assert result.tasks[0].entities[0].ticker == "AAA"


def test_parameterized_request_catalog_separates_fixed_stored_features_without_mutating_source():
    context = {
        **CATALOG,
        "metrics": {
            "market": {
                "market_features.sma20": {"column": "sma20"},
                "market_features.rsi14": {"column": "rsi14"},
                "price_bars.close": {"column": "close"},
            }
        },
    }
    original = deepcopy(context)
    projected = interpreter_context(context)["metrics"]
    assert projected["market"]["sma"]["period_field"] == "parameters.period"
    assert projected["market"]["rsi"]["not_a_physical_column"]
    assert "market_features.sma20" not in projected["market"]
    assert projected["persisted_market_features"]["market_features.sma20"]["column"] == "sma20"
    assert projected["market"]["price_bars.close"]["column"] == "close"
    assert context == original


@pytest.mark.asyncio
@pytest.mark.parametrize("family,period", [("sma", 5), ("rsi", 14), ("sma", 30)])
async def test_unresolved_indicator_label_is_not_kept_as_a_company(family, period):
    pending = missing_company(family, period)
    data = pending.model_dump(mode="json")
    data["tasks"][0]["entities"] = [{"mention": family.upper() + str(period)}]
    gateway = Gateway(QueryPlan.model_validate(data), None)
    result = await interpret_question(
        f"{family.upper()}{period} ngày 19/03/2024 bao nhiêu?", CATALOG, "owner", gateway
    )
    assert result.action == "clarify" and result.tasks[0].entities == []
    assert "entity" in result.clarification.fields


@pytest.mark.parametrize(
    "key,value,reply",
    [
        ("scope", "separate", "báo cáo riêng"),
        ("unit", "million_VND", "trả theo triệu đồng"),
        ("column", "Tổng cộng", "lấy cột Tổng cộng"),
    ],
)
def test_grouped_literal_provenance_can_fill_an_unknown_constraint(key, value, reply):
    pending = missing_company()
    data = pending.model_dump(mode="json")
    data["tasks"][0]["constraints"][key] = None if key != "scope" else "unspecified"
    stored = QueryPlan.model_validate(data)
    proposal = price_proposal().model_dump(mode="json")
    proposal["tasks"][0]["constraints"] = {key: value}
    proposal["tasks"][0]["field_provenance"] = [
        {"field": "constraints", "source": "explicit_user", "evidence": reply}
    ]
    result = merge_clarification_reply(stored, proposal, "mã AAA, " + reply)
    assert getattr(result.tasks[0].constraints, key) == value
    assert result.tasks[0].parameters.period == 5


@pytest.mark.parametrize("source,evidence", [("proposal", "riêng"), ("explicit_user", "hợp nhất")])
def test_grouped_provenance_without_literal_user_authority_cannot_fill_scope(source, evidence):
    proposal = price_proposal().model_dump(mode="json")
    proposal["tasks"][0]["constraints"] = {"scope": "separate"}
    proposal["tasks"][0]["field_provenance"] = [
        {"field": "constraints", "source": source, "evidence": evidence}
    ]
    result = merge_clarification_reply(missing_company(), proposal, "mã AAA, báo cáo riêng")
    assert result.tasks[0].constraints.scope == "unspecified"


def test_grouped_explicit_constraint_cannot_overwrite_a_confirmed_unit():
    proposal = price_proposal().model_dump(mode="json")
    proposal["tasks"][0]["field_provenance"] = [
        {"field": "constraints", "source": "explicit_user", "evidence": "USD"}
    ]
    result = merge_clarification_reply(missing_company(), proposal, "mã AAA, USD")
    assert result.tasks[0].constraints.unit == "VND"


@pytest.mark.parametrize("extra", [{"table": "currency_risk"}, {"column": "Total"}])
def test_grouped_attribution_cannot_authorize_multiple_unknown_selectors(extra):
    proposal = price_proposal().model_dump(mode="json")
    proposal["tasks"][0]["constraints"] = {"scope": "separate", **extra}
    proposal["tasks"][0]["field_provenance"] = [
        {"field": "constraints", "source": "explicit_user", "evidence": "báo cáo riêng"}
    ]
    result = merge_clarification_reply(missing_company(), proposal, "mã AAA, báo cáo riêng")
    assert result.tasks[0].constraints.scope == "unspecified"
    assert all(getattr(result.tasks[0].constraints, field) is None for field in extra)


def test_grouped_scope_provenance_never_authorizes_document_identity_or_row_code():
    proposal = price_proposal().model_dump(mode="json")
    proposal["tasks"][0]["constraints"] = {
        "scope": "separate", "document_id": "unconfirmed-document", "row_code": "999",
    }
    proposal["tasks"][0]["field_provenance"] = [
        {"field": "constraints", "source": "explicit_user", "evidence": "báo cáo riêng"}
    ]
    result = merge_clarification_reply(missing_company(), proposal, "mã AAA, báo cáo riêng")
    assert result.tasks[0].constraints.scope == "separate"
    assert result.tasks[0].constraints.document_id is None
    assert result.tasks[0].constraints.row_code is None


@pytest.mark.parametrize(
    "question,dates,table",
    [
        ("Từ 04/03/2024 đến 19/03/2024", ["2024-03-04", "2024-03-19"], None),
        ("Ngày 2025-07-11 và 29/02/2025", ["2025-07-11"], None),
        ("Theo báo cáo tình hình tài chính", [], "statement_of_financial_position"),
        ("Không lấy bảng rủi ro tiền tệ", [], "currency_risk"),
        ("Mã 270, doanh thu 2024, báo cáo riêng", [], None),
    ],
)
def test_literal_evidence_normalizes_tokens_without_deciding_intent(question, dates, table):
    evidence = literal_evidence(question)
    assert evidence["dates"] == dates
    assert [item["table_id"] for item in evidence["source_terms"]] == ([table] if table else [])
    # A negated table remains only a lexical candidate; no accepted plan or
    # enforced source restriction is produced by this normalization helper.
    assert set(evidence) == {"dates", "source_terms"}
def test_market_query_clarification_uses_actual_reply_without_fixed_entity_slots():
    pending = QueryPlan.model_validate({"original_question": "Tính công thức trong 7 phiên",
        "action": "clarify", "tasks": [{"task_id": "market", "service": "market", "operation": "query",
            "interpreted_question": "Tính (high-low)/open bình quân trong 7 phiên", "missing_fields": ["entity"]}],
        "clarification": {"fields": ["entity"], "task_ids": ["market"], "question": "Mã nào?", "options": []}})
    proposed = {"tasks": [{"task_id": "market", "service": "market", "operation": "query",
        "interpreted_question": "Một diễn giải khác trong 13 phiên", "missing_fields": []}]}
    result = merge_clarification_reply(pending, proposed, "HPG")
    assert result.action == "execute"
    assert "7 phiên" in result.tasks[0].interpreted_question
    assert "HPG" in result.tasks[0].interpreted_question
    assert "13 phiên" not in result.tasks[0].interpreted_question
