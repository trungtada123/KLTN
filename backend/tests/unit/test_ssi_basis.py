from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from app.contexts.market.domain.models import PriceBar
from app.contexts.query.infrastructure.market_task_service import _daily_basis, _wants_raw
from app.workers import full_market as fm


def bar(day, price):
    dt = datetime(2025, 5, day, tzinfo=UTC)
    p = Decimal(price)
    return PriceBar("ABC", dt, p, p, p, p, 100, dt)


def test_basis():
    assert _daily_basis("ssi-fcdata-v3") == "adjusted"
    assert _daily_basis("ssi-fcdata-v2") == "unadjusted"
    for q, raw in [
        ("Giá gốc", True),
        ("giá chưa điều chỉnh", True),
        ("giá đã điều chỉnh", False),
        ("giá đóng cửa", False),
    ]:
        assert (
            _wants_raw(
                SimpleNamespace(
                    interpreted_question=q, parameters=SimpleNamespace(adjustment="unspecified")
                )
            )
            == raw
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("price", [95, 50])
async def test_reprice(monkeypatch, price):
    old = [bar(1, 200), bar(2, 100)]
    fresh = [bar(2, price), bar(3, price + 1)]
    start, end = old[0].timestamp, fresh[-1].timestamp
    fetch = AsyncMock(return_value=([bar(1, price * 2), *fresh], {}))
    monkeypatch.setattr(fm, "fetch_history", fetch)
    result, meta, full = await fm.reconcile_history(None, "ABC", old, fresh, {}, start, end, False)
    assert full and meta["full_reload_reason"] == "prices_revised"
    merged = fm.merge_history(old, result, start)
    assert [b.close for b in merged] == [price * 2, price, price + 1]
    await fm.reconcile_history(None, "ABC", merged, fresh, {}, start, end, False)
    fetch.assert_awaited_once()
    for bad in [fresh, [old[0], old[1], fresh[-1]]]:
        fetch.return_value = (bad, {})
        with pytest.raises(fm.FullMarketSourceError):
            await fm.reconcile_history(None, "ABC", old, fresh, {}, start, end, False)


def test_prevent_empty_scope_from_model_filter():
    from app.contexts.query.infrastructure.market_query_execution import _check_daily_basis

    _check_daily_basis("SELECT p.adjustment_type FROM price_bars p", "adjusted")
    with pytest.raises(ValueError, match="already scoped"):
        _check_daily_basis(
            "SELECT p.close FROM price_bars p WHERE p.adjustment_type = 'unadjusted'", "adjusted"
        )


def test_verified_close_labels():
    from app.contexts.query.infrastructure.market_query_execution import _label_daily_close

    table = {"columns": [{"name": "px"}], "rows": [{"ccy": "VND"}]}
    roles = {"metric": "px", "measure": "price_bars.close", "currency": "ccy"}
    _label_daily_close(table, roles, "adjusted")
    assert table["columns"][0]["unit"] == "đồng/cổ phiếu"
    assert "đã điều chỉnh" in table["columns"][0]["description"]


def test_no_masked_basis_predicate():
    from app.contexts.query.infrastructure.market_query_execution import _check_daily_basis

    with pytest.raises(ValueError, match="already scoped"):
        _check_daily_basis(
            "WITH q AS (SELECT adjustment_type AS basis FROM price_bars) "
            "SELECT * FROM q WHERE basis = 'unadjusted'",
            "adjusted",
        )
