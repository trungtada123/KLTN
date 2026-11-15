"""Domain-contract controls independent of particular acceptance questions."""

import json
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from app.contexts.query.application.market_sql_results import reference_inputs
from app.contexts.query.application.query_plan import QueryTask
from app.contexts.query.infrastructure.query_interpreter import interpret_question
from pydantic import ValidationError


def task(**updates):
    value = dict(
        task_id="measure",
        service="market",
        operation="compare",
        interpreted_question="Compare a requested measure",
        metrics=["price_bars.high"],
        time_scope={"kind": "date_range", "start": "2024-02-01", "end": "2024-02-09"},
    )
    value.update(updates)
    return value


@pytest.mark.parametrize("metric, expected", [("high", "max"), ("low", "min")])
def test_period_extremum_comparison_uses_matching_aggregation(metric, expected):
    result = QueryTask.model_validate(task(metrics=["price_bars." + metric]))
    assert result.aggregation == expected


@pytest.mark.parametrize(
    "updates",
    [
        {"metrics": ["price_bars.close"]},
        {"operation": "history"},
        {"time_scope": {"kind": "date", "date": "2024-02-09"}},
    ],
)
def test_extremum_contract_does_not_aggregate_unrelated_tasks(updates):
    assert QueryTask.model_validate(task(**updates)).aggregation == "none"


def test_exact_target_and_previous_session_baseline_do_not_need_invented_second_date():
    result = QueryTask.model_validate(
        task(
            operation="return",
            metrics=["price_bars.close"],
            parameters={"baseline": "previous_trading_session", "formula": "percent_change"},
            time_scope={"kind": "comparison", "intervals": [{"date": "2024-02-09"}]},
        )
    )
    assert result.time_scope.kind == "date"
    assert result.time_scope.date.isoformat() == "2024-02-09"
    assert result.parameters.baseline == "previous_trading_session"


@pytest.mark.parametrize("target_date, metric", [("2024-02-09", "close"), ("2023-08-17", "open")])
@pytest.mark.parametrize("placeholder_first", [True, False])
def test_symbolic_previous_session_and_one_target_use_the_target_date(
    target_date, metric, placeholder_first
):
    intervals = [
        {"label": "source-defined baseline", "date": None, "start": None, "end": None},
        {"label": "requested target", "date": target_date, "start": None, "end": None},
    ]
    if not placeholder_first:
        intervals.reverse()
    result = QueryTask.model_validate(
        task(
            operation="return",
            metrics=["price_bars." + metric],
            parameters={"baseline": "previous_trading_session", "formula": "percent_change"},
            time_scope={
                "kind": "comparison",
                "intervals": intervals,
                "expression": "requested session",
                "clock_time": "14:30",
            },
        )
    )
    assert result.time_scope.kind == "date"
    assert result.time_scope.date.isoformat() == target_date
    assert result.time_scope.intervals == []
    assert result.time_scope.expression == "requested session"
    assert result.time_scope.clock_time == "14:30"
    assert result.parameters.baseline == "previous_trading_session"
    assert result.parameters.formula == "percent_change"
    assert result.metrics == ["price_bars." + metric]


@pytest.mark.parametrize("baseline", ["unspecified", "interval_start", "comparison_interval"])
def test_undated_comparison_is_not_normalized_for_other_baselines(baseline):
    with pytest.raises(ValidationError):
        QueryTask.model_validate(
            task(
                operation="return",
                parameters={"baseline": baseline},
                time_scope={
                    "kind": "comparison",
                    "intervals": [{"label": "unknown baseline"}, {"date": "2024-02-09"}],
                },
            )
        )


@pytest.mark.parametrize(
    "other_interval",
    [
        {"start": "2024-02-01"},
        {"end": "2024-02-08"},
        {"date": "2024-02-08", "start": "2024-02-01", "end": "2024-02-08"},
    ],
)
def test_previous_session_normalization_does_not_discard_invalid_interval_dates(other_interval):
    with pytest.raises(ValidationError):
        QueryTask.model_validate(
            task(
                operation="return",
                parameters={"baseline": "previous_trading_session"},
                time_scope={
                    "kind": "comparison",
                    "intervals": [other_interval, {"date": "2024-02-09"}],
                },
            )
        )


@pytest.mark.parametrize(
    "top_level",
    [
        {"date": "2024-02-08"},
        {"start": "2024-02-01"},
        {"start": "2024-02-01", "end": "2024-02-09"},
    ],
)
def test_previous_session_normalization_rejects_conflicting_top_level_dates(top_level):
    with pytest.raises(ValidationError, match="contradicts top-level dates"):
        QueryTask.model_validate(
            task(
                operation="return",
                parameters={"baseline": "previous_trading_session"},
                time_scope={
                    "kind": "comparison",
                    "intervals": [{"label": "baseline"}, {"date": "2024-02-09"}],
                    **top_level,
                },
            )
        )


def test_indicator_without_symbolic_baseline_does_not_gain_an_inferred_date():
    with pytest.raises(ValidationError):
        QueryTask.model_validate(
            task(
                operation="indicator",
                metrics=["market_features.sma12"],
                time_scope={
                    "kind": "comparison",
                    "intervals": [{"label": "unspecified period"}, {"date": "2024-02-09"}],
                },
            )
        )


def test_incomplete_comparison_without_defined_baseline_is_still_rejected():
    with pytest.raises(ValidationError):
        QueryTask.model_validate(
            task(time_scope={"kind": "comparison", "intervals": [{"date": "2024-02-09"}]})
        )


def test_two_explicit_comparison_dates_remain_explicit():
    result = QueryTask.model_validate(
        task(
            parameters={"baseline": "previous_trading_session"},
            time_scope={
                "kind": "comparison",
                "intervals": [{"date": "2024-02-08"}, {"date": "2024-02-09"}],
            },
        )
    )
    assert result.time_scope.kind == "comparison"
    assert len(result.time_scope.intervals) == 2


class Gateway:
    def __init__(self, value):
        self.value, self.calls = value, 0

    def _allow(self, *_args, **_kwargs):
        pass

    async def _generate(self, prompt, **_kwargs):
        self.calls += 1
        self.context = json.loads(prompt.split("\nINPUT_DATA_JSON:\n", 1)[1])["context"]
        return json.dumps(self.value)


MARKET_CONTEXT = {
    "entities": [
        {"id": "AAA", "ticker": "AAA", "services": ["market"]},
        {"id": "BBB", "ticker": "BBB", "services": ["market"]},
    ],
    # Midnight has passed in Vietnam, while it is still Sunday in UTC.
    "calendar_anchor": "2024-02-11T18:00:00+00:00",
    "timezone": "Asia/Ho_Chi_Minh",
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source_request, proposed, expected_table, expected_scope",
    [
        ("theo báo cáo riêng", "báo cáo riêng", None, "separate"),
        ("theo báo cáo tài chính riêng", "BCTC riêng", None, "separate"),
        ("theo BCTC hợp nhất", "báo cáo hợp nhất", None, "consolidated"),
        ("riêng cột USD", "riêng", "riêng", "unspecified"),
        ("theo bảng rủi ro tiền tệ", "rủi ro tiền tệ", "currency_risk", "unspecified"),
        ("theo báo cáo KQKD", "ket_qua_kinh_doanh", "income_statement", "unspecified"),
        ("theo báo cáo riêng, chỉ lấy bảng thuyết minh 11", "báo cáo riêng",
         "báo cáo riêng", "unspecified"),
        ("không lấy báo cáo riêng", "báo cáo riêng", "báo cáo riêng", "unspecified"),
    ],
)
async def test_financial_report_scope_is_distinct_from_the_source_table(
    source_request, proposed, expected_table, expected_scope,
):
    question = f"Số tiền gửi của AAA {source_request} tại 30/06/2025?"
    gateway = Gateway({
        "action": "execute",
        "tasks": [task(
            service="financial",
            operation="lookup",
            interpreted_question=question,
            entities=[{"mention": "AAA"}],
            metrics=["Tiền gửi của khách hàng"],
            time_scope={"kind": "date", "date": "2025-06-30"},
            constraints={"table": proposed, "column": "USD", "unit": "triệu đồng"},
            field_provenance=[{
                "field": "constraints.table", "source": "explicit_user", "evidence": source_request,
            }],
        )],
    })
    context = {"entities": [{"id": "AAA", "ticker": "AAA", "services": ["financial"]}]}
    result = await interpret_question(question, context, "owner", gateway)
    planned, = result.tasks
    assert planned.constraints.table == expected_table
    assert planned.constraints.scope == expected_scope
    assert planned.constraints.column == "USD"
    assert planned.constraints.unit == "triệu đồng"
    assert planned.time_scope.date == date(2025, 6, 30)
    field, = planned.field_provenance
    assert field.field == ("constraints.scope" if expected_table is None else "constraints.table")


@pytest.mark.asyncio
@pytest.mark.parametrize("question,resolves_from_column", [
    ("Còn ở cột Số đầu kỳ?", True),
    ("Còn số đầu kỳ của chỉ tiêu đó?", True),
    ("Còn số đầu kỳ tại ngày 30/06/2025?", False),
    ("Còn ở cột Số đầu kỳ theo báo cáo hợp nhất?", False),
])
async def test_financial_column_only_followup_does_not_inherit_the_previous_date(
    question, resolves_from_column,
):
    original = "Tổng tài sản của AAA mã 270 ở bảng cân đối kế toán ngày 30/06/2025?"
    previous = task(
        service="financial", operation="lookup", interpreted_question=original,
        entities=[{"mention": "AAA", "entity_id": "AAA", "ticker": "AAA"}],
        metrics=["total_assets"], time_scope={"kind": "date", "date": "2025-06-30"},
        constraints={
            "table": "statement_of_financial_position", "row_code": "270", "unit": "đồng",
        },
    )
    reply = {
        **previous, "interpreted_question": question,
        "constraints": {**previous["constraints"], "column": "Số đầu kỳ"},
    }
    context = {
        "entities": [{"id": "AAA", "ticker": "AAA", "services": ["financial"]}],
        "history": [{
            "question": original,
            "plan": {"action": "execute", "original_question": original, "tasks": [previous]},
        }],
    }
    plan = await interpret_question(question, context, "owner", Gateway({
        "action": "execute", "tasks": [reply],
    }))
    item, = plan.tasks
    assert item.time_scope.date == (None if resolves_from_column else date(2025, 6, 30))
    assert item.constraints.column == "Số đầu kỳ"
    assert item.constraints.row_code == "270"
    assert item.metrics == ["total_assets"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "question, comparison, baseline, scope",
    [
        (
            "So sánh giá mở cửa AAA và BBB hôm nay",
            "side_by_side",
            "unspecified",
            {"kind": "date", "date": "2024-02-12"},
        ),
        (
            "AAA và BBB mã nào mở cửa mạnh hơn hôm nay?",
            "percent_change",
            "previous_trading_session",
            {"kind": "date", "date": "2024-02-12"},
        ),
        (
            "So giá mở cửa của AAA và BBB so với giá đóng cửa phiên trước, mã nào tăng hơn?",
            "percent_change",
            "previous_trading_session",
            {"kind": "latest_available"},
        ),
    ],
)
async def test_opening_comparisons_keep_one_metric_and_the_requested_baseline(
    question, comparison, baseline, scope
):
    gateway = Gateway({
        "action": "execute",
        "tasks": [
            task(
                interpreted_question=question,
                entities=[{"mention": "AAA"}, {"mention": "BBB"}],
                metrics=["price_bars.open"],
                parameters={"comparison": comparison, "baseline": baseline},
                time_scope=scope,
            )
        ],
    })
    plan = await interpret_question(question, MARKET_CONTEXT, "owner", gateway)
    assert gateway.context["calendar_reference"]["today"] == "2024-02-12"
    assert plan.action == "execute"
    planned, = plan.tasks
    assert [entity.ticker for entity in planned.entities] == ["AAA", "BBB"]
    assert planned.operation == "compare"
    assert planned.metrics == ["price_bars.open"]
    assert planned.aggregation == "none"
    assert planned.parameters.comparison == comparison
    assert planned.parameters.baseline == baseline
    assert planned.time_scope.kind == scope["kind"]
    if "date" in scope:
        assert planned.time_scope.date == date.fromisoformat(scope["date"])


@pytest.mark.asyncio
async def test_prior_three_close_sessions_exclude_today_and_preserve_calendar_gaps():
    question = "AAA đóng cửa 3 phiên trước thế nào?"
    gateway = Gateway({
        "action": "execute",
        "tasks": [
            task(
                operation="history",
                interpreted_question=question,
                entities=[{"mention": "AAA"}],
                metrics=["price_bars.close"],
                time_scope={
                    "kind": "rolling",
                    "count": 3,
                    "unit": "trading_sessions",
                    "end": "2024-02-11",
                },
            )
        ],
    })
    plan = await interpret_question(question, MARKET_CONTEXT, "owner", gateway)
    assert gateway.context["calendar_reference"]["yesterday"] == "2024-02-11"
    assert plan.action == "execute"
    planned, = plan.tasks
    assert planned.operation == "history"
    assert planned.quote_kind == "daily_close"
    assert planned.aggregation == "none"
    source_rows = [
        {"ticker": "AAA", "instrument_id": "AAA", "ts": date(2024, 2, day), "close": Decimal(day)}
        for day in (6, 7, 8, 9, 12)
    ]
    as_of = datetime(2024, 2, 12, 12, tzinfo=UTC)
    reference = reference_inputs(planned, source_rows, as_of)["AAA"]
    assert reference["status"] == "ANSWERABLE"
    assert [row["date"].day for row in reference["inputs"]] == [7, 8, 9]


@pytest.mark.parametrize(
    "label, period, family", [("sma5", 5, "sma"), ("sma100", 100, "sma"), ("rsi14", 14, "rsi")]
)
def test_parameterized_indicator_label_is_not_assumed_to_be_a_physical_column(
    label, period, family
):
    result = QueryTask.model_validate(
        task(
            operation="indicator",
            metrics=["market_features." + label],
            parameters={"period": period},
            constraints={"table": "market_features", "column": label},
        )
    )
    assert result.metrics == [family]
    assert result.parameters.period == period
    assert result.constraints.column is None
    assert result.constraints.table is None


def test_conflicting_indicator_period_is_rejected_instead_of_substituted():
    with pytest.raises(ValidationError):
        QueryTask.model_validate(
            task(operation="indicator", metrics=["sma5"], parameters={"period": 20})
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("mention", ["09/02/2024", "Unknown Example Company"])
async def test_unresolved_scalar_instrument_requires_identity_without_losing_date(mention):
    body = {
        "version": "finagent-query-plan-v1",
        "action": "execute",
        "tasks": [
            task(
                operation="quote",
                metrics=["price_bars.close"],
                interpreted_question="Closing price for requested date",
                time_scope={"kind": "date", "date": "2024-02-09"},
                entities=[{"mention": mention}],
            )
        ],
        "clarification": None,
    }
    gateway = Gateway(body)
    plan = await interpret_question(
        "Giá của " + mention + " ngày 09/02/2024?", {}, "owner", gateway
    )
    assert plan.action == "clarify"
    assert "entity" in plan.clarification.fields
    assert plan.tasks[0].time_scope.date.isoformat() == "2024-02-09"
    assert gateway.calls == 1
    assert not plan.tasks[0].entities if mention == "09/02/2024" else plan.tasks[0].entities


@pytest.mark.asyncio
async def test_known_scalar_identity_executes_without_extra_question():
    body = {
        "version": "finagent-query-plan-v1",
        "action": "execute",
        "tasks": [
            task(
                operation="quote",
                metrics=["price_bars.close"],
                entities=[{"mention": "Example", "entity_id": "EXM"}],
            )
        ],
        "clarification": None,
    }
    context = {
        "entities": [{"id": "EXM", "ticker": "EXM", "name": "Example", "aliases": ["Example"]}]
    }
    plan = await interpret_question("Example closing price?", context, "owner", Gateway(body))
    assert plan.action == "execute"
    assert plan.tasks[0].entities[0].entity_id == "EXM"


@pytest.mark.asyncio
async def test_missing_market_aggregate_ticker_resumes_same_verified_window():
    question = "Khối lượng trung bình 7 phiên kết thúc ngày 09/02/2024?"
    aggregate = task(
        operation="aggregate", aggregation="mean", metrics=["price_bars.volume"],
        entities=[], interpreted_question=question,
        time_scope={"kind": "rolling", "count": 7, "unit": "trading_sessions", "end": "2024-02-09"},
    )
    gateway = Gateway({"action": "execute", "tasks": [aggregate]})
    first = await interpret_question(question, MARKET_CONTEXT, "owner", gateway)
    assert first.action == "clarify"
    assert first.clarification.fields == ["entity"]
    assert first.tasks[0].missing_fields == ["entity"]

    context = {**MARKET_CONTEXT, "history": [{"question": question, "plan": first.model_dump()}]}
    followup = Gateway(None)
    final = await interpret_question("Mã AAA.", context, "owner", followup)
    planned, = final.tasks
    assert final.action == "execute"
    assert final.request_relation == "clarification_reply"
    assert planned.operation == "aggregate"
    assert planned.metrics == ["price_bars.volume"]
    assert planned.aggregation == "mean"
    assert planned.time_scope == first.tasks[0].time_scope
    assert [entity.ticker for entity in planned.entities] == ["AAA"]
    assert followup.calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("wording,metric,kind,day", [
    (
        "Giá khớp hiện tại của AAA là bao nhiêu?", "quote_events.price",
        "matched_trade", "2024-02-12",
    ),
    ("AAA giá vừa khớp bao nhiêu?", "quote_events.price", "matched_trade", "2024-02-12"),
    ("Cổ phiếu AAA vừa khớp giá bao nhiêu?", "quote_events.price", "matched_trade", "2024-02-12"),
    ("Giá khớp lệnh gần nhất của AAA?", "quote_events.price", "matched_trade", None),
    ("Giá mới nhất của AAA?", "quote_events.price", "latest_available", None),
    ("Giá đóng cửa gần nhất của AAA, không lấy giá khớp", "price_bars.close", "daily_close", None),
])
async def test_explicit_trade_quote_preserves_price_kind_and_current_session(
    wording, metric, kind, day,
):
    is_close = kind == "daily_close"
    gateway = Gateway({"action": "execute", "tasks": [task(
        operation="quote", interpreted_question=wording,
        entities=[{"mention": "AAA"}],
        metrics=["price_bars.close" if is_close else "quote_events.price"],
        quote_kind="daily_close" if is_close else "latest_available",
        time_scope={"kind": "latest_available"},
    )]})
    plan = await interpret_question(wording, MARKET_CONTEXT, "owner", gateway)
    planned, = plan.tasks
    assert planned.metrics == [metric]
    assert planned.quote_kind == kind
    assert planned.time_scope.date == (date.fromisoformat(day) if day else None)


@pytest.mark.parametrize(
    "operation, expected", [("latest", "latest_available"), ("verify", "unspecified")]
)
def test_news_latest_policy_does_not_narrow_unspecified_verification_window(operation, expected):
    result = QueryTask.model_validate(
        task(service="news", operation=operation, metrics=[], time_scope={})
    )
    assert result.time_scope.kind == expected
