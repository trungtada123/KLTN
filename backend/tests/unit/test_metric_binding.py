"""Controls for explicit catalog vocabulary binding, independent of issuers."""

from copy import deepcopy

import pytest
from app.contexts.query.application.metric_binding import bind_explicit_catalog_metrics
from app.contexts.query.application.query_plan import QueryPlan

QUESTION = "AAA lợi nhuận trước thuế sáu tháng năm 2025, báo cáo riêng, đơn vị đồng."
GROUP = {
    "group_id": "report-a-profit-types",
    "service": "financial",
    "operations": ["lookup"],
    "entity_id": "AAA",
    "document_id": "report-a",
    "field": "profit_type",
    "aliases": ["profit", "unspecified_profit"],
    "candidates": [
        {
            "label": "Tổng lợi nhuận kế toán trước thuế",
            "value": "pretax_profit",
            "aliases": ["lợi nhuận trước thuế", "profit before tax"],
        },
        {
            "label": "Lợi nhuận sau thuế thu nhập doanh nghiệp",
            "value": "aftertax_profit",
            "aliases": ["lợi nhuận sau thuế", "profit after tax"],
        },
    ],
}


def make_task(**updates):
    value = {
        "task_id": "a",
        "service": "financial",
        "operation": "lookup",
        "interpreted_question": QUESTION,
        "entities": [{"mention": "AAA", "entity_id": "AAA", "ticker": "AAA"}],
        "metrics": [],
        "time_scope": {"kind": "date_range", "start": "2025-01-01", "end": "2025-06-30"},
        "constraints": {"document_id": "report-a", "scope": "separate", "unit": "đồng"},
        "missing_fields": ["profit_type"],
    }
    value.update(updates)
    return value


def make_plan(*, question=QUESTION, tasks=None, fields=None, task_ids=None):
    tasks = tasks or [make_task()]
    return QueryPlan.model_validate(
        {
            "original_question": question,
            "action": "clarify",
            "tasks": tasks,
            "clarification": {
                "fields": fields or ["profit_type"],
                "question": "Bạn muốn xem loại lợi nhuận nào?",
                "task_ids": task_ids
                if task_ids is not None
                else [task["task_id"] for task in tasks],
                "options": [
                    {"label": candidate["label"], "value": candidate["value"]}
                    for candidate in GROUP["candidates"]
                ],
            },
        }
    )


def bind(plan, group=None, **context):
    return bind_explicit_catalog_metrics(plan, {"metric_ambiguities": [group or GROUP], **context})


@pytest.mark.parametrize(
    "metrics", [[], ["profit"], ["unspecified_profit"], ["profit", "unspecified_profit"]]
)
def test_explicit_choice_fills_only_metric_and_removes_resolved_clarification(metrics):
    original = make_plan(tasks=[make_task(metrics=metrics)])
    before = original.model_dump(mode="json")
    result = bind(original)
    assert result.action == "execute"
    assert result.clarification is None
    assert result.tasks[0].metrics == ["pretax_profit"]
    assert result.tasks[0].missing_fields == []
    assert result.original_question == original.original_question
    assert result.tasks[0].entities == original.tasks[0].entities
    assert result.tasks[0].time_scope == original.tasks[0].time_scope
    assert result.tasks[0].constraints == original.tasks[0].constraints
    assert result.normalizations[0].effect == "bind_explicit_metric"
    assert result.normalizations[0].catalog_group_id == GROUP["group_id"]
    assert result.tasks[0].field_provenance[0].source == "explicit_user"
    assert original.model_dump(mode="json") == before


def test_aliases_are_general_catalog_vocabulary_for_another_issuer_and_metric():
    question = "ZZZ what is operating surplus before charges?"
    group = {
        **GROUP,
        "entity_id": "ZZZ",
        "document_id": "report-z",
        "field": "surplus_type",
        "candidates": [
            {
                "label": "Operating surplus",
                "value": "operating_surplus",
                "aliases": ["operating surplus before charges"],
            },
            {"label": "Net surplus", "value": "net_surplus", "aliases": ["net surplus"]},
        ],
    }
    task = make_task(
        interpreted_question=question,
        entities=[{"mention": "ZZZ", "entity_id": "ZZZ"}],
        constraints={"document_id": "report-z", "unit": "USD"},
        missing_fields=["surplus_type"],
    )
    result = bind(make_plan(question=question, tasks=[task], fields=["surplus_type"]), group)
    assert result.tasks[0].metrics == ["operating_surplus"]
    assert result.tasks[0].constraints.unit == "USD"
    assert result.action == "execute"


def test_english_alias_only_binds_when_catalog_supplies_it():
    question = "AAA what is profit before tax?"
    plan = make_plan(question=question, tasks=[make_task(interpreted_question=question)])
    assert bind(plan).tasks[0].metrics == ["pretax_profit"]
    group = deepcopy(GROUP)
    group["candidates"][0]["aliases"] = ["lợi nhuận trước thuế"]
    assert bind(plan, group) is plan


@pytest.mark.parametrize("metrics", [["aftertax_profit"], ["revenue"], ["profit", "revenue"]])
def test_concrete_or_mixed_metric_is_never_overwritten(metrics):
    plan = make_plan(tasks=[make_task(metrics=metrics)])
    assert bind(plan) is plan


@pytest.mark.parametrize(
    "changes",
    [
        {"service": "market"},
        {"operations": ["compare"]},
        {"entity_id": "BBB"},
        {"document_id": "report-b"},
    ],
)
def test_other_service_operation_issuer_or_document_never_supplies_a_choice(changes):
    plan = make_plan()
    assert bind(plan, {**GROUP, **changes}) is plan


def test_unresolved_identity_does_not_match_a_scoped_catalog_group():
    plan = make_plan(tasks=[make_task(entities=[{"mention": "AAA"}])])
    assert bind(plan) is plan


@pytest.mark.parametrize(
    "original, interpreted", [(QUESTION, "AAA profit?"), ("AAA profit?", QUESTION)]
)
def test_choice_must_be_explicit_in_both_original_and_interpreted_text(original, interpreted):
    plan = make_plan(question=original, tasks=[make_task(interpreted_question=interpreted)])
    assert bind(plan) is plan


def test_two_explicit_candidates_are_not_reduced_to_one():
    question = "AAA lợi nhuận trước thuế và lợi nhuận sau thuế?"
    plan = make_plan(question=question, tasks=[make_task(interpreted_question=question)])
    assert bind(plan) is plan


@pytest.mark.parametrize("prefix", ["không lấy", "đừng lấy", "ngoại trừ", "exclude", "not"])
def test_negative_or_exclusion_instruction_vetoes_binding(prefix):
    question = prefix + " " + QUESTION
    plan = make_plan(question=question, tasks=[make_task(interpreted_question=question)])
    assert bind(plan) is plan


def test_task_exclusion_is_preserved_even_when_original_phrase_is_positive():
    plan = make_plan(tasks=[make_task(interpreted_question="Không lấy " + QUESTION)])
    assert bind(plan) is plan


def test_conflicting_groups_do_not_choose_a_metric_by_catalog_order():
    plan = make_plan()
    alternative = deepcopy(GROUP)
    alternative["group_id"] = "conflicting-row-map"
    alternative["candidates"][0]["value"] = "different_profit"
    for groups in ([GROUP, alternative], [alternative, GROUP]):
        assert bind_explicit_catalog_metrics(plan, {"metric_ambiguities": groups}) is plan


def test_binding_one_task_preserves_another_tasks_same_missing_field():
    other = make_task(
        task_id="b",
        interpreted_question="BBB profit?",
        entities=[{"mention": "BBB", "entity_id": "BBB"}],
        constraints={"document_id": "report-b"},
    )
    result = bind(make_plan(tasks=[make_task(), other]))
    assert result.tasks[0].metrics == ["pretax_profit"]
    assert result.tasks[1].metrics == []
    assert result.tasks[1].missing_fields == ["profit_type"]
    assert result.action == "clarify"
    assert result.clarification.fields == ["profit_type"]
    assert result.clarification.task_ids == ["b"]
    assert result.clarification.options


def test_partial_repair_keeps_period_and_asks_only_the_remaining_question():
    original = make_plan(
        tasks=[make_task(missing_fields=["profit_type", "period"])],
        fields=["profit_type", "period"],
    )
    result = bind(original)
    assert result.action == "clarify"
    assert result.tasks[0].missing_fields == ["period"]
    assert result.clarification.fields == ["period"]
    assert result.clarification.task_ids == ["a"]
    assert "kỳ" in result.clarification.question
    assert "lợi nhuận" not in result.clarification.question
    assert result.clarification.options == []


def test_partial_repair_uses_configured_remaining_field_question():
    original = make_plan(
        tasks=[make_task(missing_fields=["profit_type", "period"])],
        fields=["profit_type", "period"],
    )
    result = bind(original, field_questions={"period": "Which reporting interval?"})
    assert result.clarification.question == "Which reporting interval?"


def test_compound_tasks_keep_all_other_unresolved_fields_and_task_ids():
    other = make_task(
        task_id="b", interpreted_question="Which company?", entities=[], missing_fields=["entity"]
    )
    original = make_plan(
        tasks=[make_task(missing_fields=["profit_type", "period"]), other],
        fields=["profit_type", "period", "entity"],
    )
    result = bind(original)
    assert result.action == "clarify"
    assert result.clarification.fields == ["period", "entity"]
    assert result.clarification.task_ids == ["a", "b"]
    assert result.tasks[1] == original.tasks[1]


@pytest.mark.parametrize("own_missing_fields", [[], ["profit_type"]])
def test_other_tasks_field_only_clarification_cannot_be_cleared(own_missing_fields):
    other = make_task(
        task_id="b",
        interpreted_question="BBB profit?",
        entities=[{"mention": "BBB", "entity_id": "BBB"}],
        missing_fields=[],
    )
    original = make_plan(
        tasks=[make_task(missing_fields=own_missing_fields), other], task_ids=["b"]
    )
    result = bind(original)
    assert result.action == "clarify"
    assert result.clarification.fields == ["profit_type"]
    assert result.clarification.task_ids == ["b"]


def test_binding_is_idempotent_and_does_not_duplicate_trace_or_provenance():
    once = bind(make_plan())
    twice = bind(once)
    assert twice.model_dump(mode="json") == once.model_dump(mode="json")
    assert len(twice.normalizations) == 1
    assert len(twice.tasks[0].field_provenance) == 1
