"""Offline checks for the daily SSI input to guarded Market SQL."""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from app.api.v1.query import QueryRequest
from app.contexts.market.application.data_catalog import build_data_catalog
from app.contexts.query.application.query_plan import QueryPlan, QueryTask
from app.contexts.query.infrastructure.market_query_execution import _check_daily_basis
from app.contexts.query.infrastructure.market_sql_ast import prepare_market_sql
from app.contexts.query.infrastructure.ssi_price_window import PriceWindow, bind_prices, price_window

CLOCK = datetime(2026, 12, 16, tzinfo=UTC)
CONTEXT = {"entities": [{"ticker": t, "services": ["market"]} for t in ("AAA", "BBB")]}


def pick(q, part=None, **kwargs):
    task = QueryTask(task_id="market1", service="market", operation="query",
                     interpreted_question=part or q)
    plan = QueryPlan(original_question=q, action="execute", tasks=[task])
    return price_window(QueryRequest(question=q, **kwargs), plan, task, CONTEXT, CLOCK)


def test_original_basis_survives_decomposition():
    day = date(2025, 6, 30)
    assert pick("Ngày 30/06/2025, vốn chủ sở hữu AAA và giá đóng cửa gốc là bao nhiêu?",
                "AAA đóng cửa ở mức giá nào ngày 30/06/2025?") == PriceWindow(
                    "AAA", "unadjusted", day, day)
    assert not pick("Giá gốc AAA ngày 30/06/2025?", "Giá AAA ngày 29/06/2025?")


def test_absolute_month_and_range():
    assert pick("Giá cao nhất đã điều chỉnh AAA tháng 2/2024?") == PriceWindow(
        "AAA", "adjusted", date(2024, 2, 1), date(2024, 2, 29))
    assert pick("Giá chưa điều chỉnh BBB từ 01/02/2025 đến 11/02/2025?") == PriceWindow(
        "BBB", "unadjusted", date(2025, 2, 1), date(2025, 2, 11))


@pytest.mark.parametrize("q", [
    "Giá AAA tháng 11/2026?",
    "Khối lượng trung bình AAA tháng 11/2026?",
    "Giá điều chỉnh AAA và BBB tháng 11/2026?",
    "Giá gốc và giá đã điều chỉnh AAA tháng 11/2026?",
    "Giá điều chỉnh và RSI AAA tháng 11/2026?",
    "Giá điều chỉnh AAA tháng 13/2026?",
    "Giá gốc AAA tháng 10/2026 và tháng 11/2026?",
    "Giá gốc AAA từ 01/01/2024 đến 31/12/2025?",
    "Kỳ hạn gốc của khoản vay và giá AAA ngày 01/01/2025?",
])
def test_other_scopes_are_not_replaced(q):
    assert pick(q) is None


def test_fixed_context_preserved():
    q = "Giá đã điều chỉnh AAA tháng 11/2026?"
    assert not pick(q, dataset_snapshot_id="older")
    assert not pick(q, context={"as_of": CLOCK})
    assert not pick(q, context={"ticker": "BBB"})
    assert not pick(q, options={"force_refresh": True})


def bind(rows):
    return bind_prices(pick("Giá đã điều chỉnh AAA tháng 11/2026?"), rows,
                       {"instruments": "SELECT id FROM public.instruments WHERE ticker='AAA'"},
                       build_data_catalog())


def row():
    return dict(ticker="AAA", session_date=date(2026, 11, 3), sha256="a"*64,
                open_adjusted=Decimal("9"), close_adjusted=Decimal("10"),
                high_adjusted=Decimal("11"), low_adjusted=Decimal("8"),
                high_raw=Decimal("14"))


def test_projection_contains_only_selected_ohlc_and_keeps_guard():
    projections, catalog = bind([row()])
    assert catalog["daily_price_basis"] == "adjusted"
    assert "volume" not in catalog["tables"]["price_bars"]["columns"]
    sql = prepare_market_sql("SELECT MAX(high) AS peak FROM price_bars", projections)
    assert "11" in sql.executed_sql and "14" not in sql.executed_sql
    with pytest.raises(ValueError, match="already scoped"):
        _check_daily_basis("SELECT high FROM price_bars WHERE adjustment_type='unadjusted'",
                           catalog["daily_price_basis"])


@pytest.mark.parametrize("rows", [
    [], [row(), row()], [dict(row(), high_adjusted=Decimal("7"))],
    [dict(row(), ticker="BBB")], [dict(row(), low_adjusted=None)],
    [dict(row(), session_date=date(2026, 10, 1))],
    [row(), dict(row(), sha256="b"*64, session_date=date(2026, 11, 4))],
])
def test_invalid_series_rejected(rows):
    with pytest.raises(ValueError):
        bind(rows)
