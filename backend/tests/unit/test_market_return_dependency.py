from copy import deepcopy
from datetime import date

import pytest
from app.contexts.query.application.market_return_dependency import (
    bind_market_return_winner,
    market_return_dependency_plan,
    market_return_tie_plan,
)
from app.contexts.query.application.plan_continuation import apply_plan_choice
from app.contexts.query.application.query_plan import QueryPlan
from app.contexts.query.infrastructure.market_sql_ast import prepare_market_sql


QUESTION = (
    "Giữa FPT và HPG, mã nào tăng mạnh hơn từ phiên 20/11 đến 23/11/2026? "
    "Sau đó tra tiền và tương đương tiền trong BCTC hợp nhất của mã đó tại 30/06/2025."
)
CONTEXT = {
    "entities": [
        {"id": "FPT", "ticker": "FPT", "asset_type": "Stock", "currency": "VND",
         "services": ["market", "financial"], "aliases": ["FPT"]},
        {"id": "HPG", "ticker": "HPG", "asset_type": "Stock", "currency": "VND",
         "services": ["market", "financial"], "aliases": ["Hòa Phát"]},
    ],
    "documents": [
        {"id": "fpt-consolidated", "ticker": "FPT", "scope": "consolidated", "edition_end": "2025-06-30"},
        {"id": "fpt-separate", "ticker": "FPT", "scope": "separate", "edition_end": "2025-06-30"},
        {"id": "hpg-next-year", "ticker": "HPG", "scope": "consolidated", "edition_end": "2026-06-30"},
    ],
}


def _section():
    sql = (
        "SELECT i.ticker AS ticker, p.ts::date AS session_day, p.close AS price, i.currency AS currency, "
        "p.adjustment_type AS basis, p.timeframe AS timeframe "
        "FROM instruments i JOIN price_bars p ON p.instrument_id = i.id"
    )
    prepared = prepare_market_sql(sql, {"instruments": "SELECT * FROM instruments",
                                        "price_bars": "SELECT * FROM price_bars"})
    observations = {
        "FPT": {"2026-11-20": "45000", "2026-11-23": "46850"},
        "HPG": {"2026-11-20": "20000", "2026-11-23": "20400"},
    }
    return {
        "task_id": "market_return", "status": "complete",
        "market_query": {"verification": "read_only_sql_execution", "row_count": 4, "rows": [
            {"ticker": ticker, "session_day": day, "price": price, "currency": "VND",
             "basis": "unadjusted", "timeframe": "1D"}
            for ticker, prices in observations.items() for day, price in prices.items()
        ]},
        "sql_trace": {"status": "COMPLETED", "sql_origin": "model", "database_boundary": {"read_only": "on"},
                      "model_review": {"performed": True}, "same_session_columns": prepared.same_session_columns,
                      "column_lineage": prepared.column_lineage},
    }


def test_winner_uses_verified_input_pairs_and_binds_only_its_matching_report():
    plan = market_return_dependency_plan(QUESTION, CONTEXT)
    assert QueryPlan.model_validate_json(plan.model_dump_json()) == plan
    market, financial = plan.tasks
    request = financial.entity_dependency
    assert request.candidates == ["FPT", "HPG"]
    assert request.start_date == date(2026, 11, 20) and request.end_date == date(2026, 11, 23)
    assert financial.entities == [] and financial.depends_on == [market.task_id]
    assert "giá đóng cửa" in market.interpreted_question
    assert financial.time_scope.date == date(2025, 6, 30)

    bound, proof = bind_market_return_winner(financial, _section(), CONTEXT)
    assert proof["reason"] == "market_return_verified" and proof["winner"] == "FPT"
    assert proof["returns"] == {"FPT": "4,11%", "HPG": "2,00%"}
    assert bound.entities[0].ticker == "FPT" and bound.entity_dependency is None and bound.depends_on == []
    assert bound.constraints.document_id == "fpt-consolidated"
    assert bound.time_scope == financial.time_scope and bound.metrics == ["tiền và tương đương tiền"]


def test_catalog_alias_and_separate_report_scope_survive_literal_plan():
    question = QUESTION.replace("HPG", "Hòa Phát").replace("hợp nhất", "riêng")
    _, financial = market_return_dependency_plan(question, CONTEXT).tasks
    bound, proof = bind_market_return_winner(financial, _section(), CONTEXT)
    assert bound.constraints.document_id == "fpt-separate" and bound.constraints.scope == "separate"
    assert proof["winner"] == "FPT"


def test_tie_choice_runs_only_the_report_lookup_with_same_scope_and_day():
    _, financial = market_return_dependency_plan(QUESTION, CONTEXT).tasks
    market = _section()
    market["market_query"]["rows"][1]["price"] = "45900"
    _, proof = bind_market_return_winner(financial, market, CONTEXT)
    pending = market_return_tie_plan(financial, proof, QUESTION)
    assert [option.value for option in pending.clarification.options] == ["FPT", "HPG"]
    assert pending.services == ["financial"]
    resolved = apply_plan_choice(pending, 0, CONTEXT, "FPT")
    [lookup] = resolved.tasks
    assert resolved.action == "execute"
    assert lookup.entities[0].ticker == "FPT"
    assert lookup.time_scope == financial.time_scope
    assert lookup.constraints.scope == "consolidated"
    assert not lookup.depends_on and lookup.entity_dependency is None


@pytest.mark.parametrize("case, expected", [
    ("tie", "market_return_tie"),
    ("both_down", "market_return_no_increase"),
    ("missing", "market_return_incomplete"),
    ("duplicate", "market_return_incomplete"),
    ("unrequested_date", "market_return_incomplete"),
    ("unrequested_ticker", "market_return_incomplete"),
    ("different_currency", "market_return_incomplete"),
    ("different_adjustment", "market_return_incomplete"),
    ("intraday_instead_of_daily", "market_return_incomplete"),
    ("not_direct", "market_return_incomplete"),
    ("not_reviewed", "market_return_incomplete"),
    ("invalid_price", "market_return_incomplete"),
    ("missing_report", "winner_report_unavailable"),
    ("only_prior_year_comparison", "winner_report_unavailable"),
    ("ambiguous_report", "winner_report_ambiguous"),
])
def test_unproven_winner_or_report_cannot_feed_financial_executor(case, expected):
    context = deepcopy(CONTEXT)
    _, financial = market_return_dependency_plan(QUESTION, context).tasks
    market = _section()
    rows = market["market_query"]["rows"]
    match case:
        case "tie":
            rows[1]["price"] = "45900"
        case "both_down":
            rows[1]["price"], rows[3]["price"] = "40000", "19000"
        case "missing":
            rows.pop()
        case "duplicate":
            rows[2] = rows[0].copy()
        case "unrequested_date":
            rows[3]["session_day"] = "2026-11-24"
        case "unrequested_ticker":
            rows[3]["ticker"] = "PMS"
        case "different_currency":
            context["entities"][1]["currency"] = rows[2]["currency"] = rows[3]["currency"] = "USD"
        case "different_adjustment":
            rows[3]["basis"] = "adjusted"
        case "intraday_instead_of_daily":
            rows[3]["timeframe"] = "1m"
        case "not_direct":
            market["sql_trace"]["same_session_columns"] = {}
        case "not_reviewed":
            market["sql_trace"]["model_review"] = {}
        case "invalid_price":
            rows[1]["price"] = "0"
        case "missing_report":
            context["documents"] = context["documents"][1:]
        case "only_prior_year_comparison":
            context["documents"][0].update(edition_end="2026-06-30", instant_dates=["2025-06-30"])
        case "ambiguous_report":
            context["documents"].append({**context["documents"][0], "id": "second-consolidated"})
    bound, proof = bind_market_return_winner(financial, market, context)
    assert bound is None and proof["reason"] == expected


@pytest.mark.parametrize("question", [
    QUESTION.replace("tăng mạnh hơn", "giao dịch nhiều hơn"),
    QUESTION.replace("tiền và tương đương tiền", "tổng tài sản và nợ ngắn hạn"),
    QUESTION.replace("của mã đó", "của FPT"),
    QUESTION.replace("Giữa FPT và HPG", "Giữa FPT và FPT"),
    QUESTION.replace("hợp nhất", "mới nhất"),
    QUESTION.replace("30/06/2025", "30/06"),
])
def test_dependency_requires_literal_metric_winner_and_dates(question):
    assert market_return_dependency_plan(question, CONTEXT) is None
