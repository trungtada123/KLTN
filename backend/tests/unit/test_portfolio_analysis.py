from decimal import Decimal

import pytest
from app.contexts.portfolio.application.analysis import (
    analyze_portfolio,
    price_scenario,
    render_portfolio_answer,
)
from app.contexts.portfolio.application.live_service import enrich_provider_portfolio
from app.contexts.portfolio.domain.provider_models import ProviderPortfolio, ProviderPosition


def portfolio(*, missing_price=False, missing_cost=False, verified=True):
    snapshot = enrich_provider_portfolio(
        ProviderPortfolio(
            account="synthetic-cash",
            source="sample",
            cash=Decimal("20000000"),
            positions=(
                ProviderPosition("HPG", Decimal("1000"), Decimal("50000")),
                ProviderPosition(
                    "FPT", Decimal("1000"), None if missing_cost else Decimal("44000")
                ),
            ),
        ),
        market=None,
        price_overrides={
            "HPG": Decimal("60000"),
            **({} if missing_price else {"FPT": Decimal("40000")}),
        },
        allow_market_fallback=False,
        quote_metadata={"HPG": {"price_source": "sample", "price_trading_date": "2026-11-16"}},
    )
    if verified:
        snapshot["valuation_units_status"] = "verified"
    return snapshot


def test_summary_reuses_equity_only_weights_and_pnl_contributions():
    snapshot = portfolio()
    result = analyze_portfolio(snapshot)
    assert result["status"] == "complete"
    assert result["market_value"] == Decimal("100000000")
    assert result["top_holding"]["ticker"] == "HPG"
    assert result["top_holding"]["weight"] == Decimal("0.6")
    assert result["hhi_points"] == Decimal("5200")
    assert result["unrealized_pnl"] == Decimal("6000000")
    assert result["top_gain"]["unrealized_pnl"] == Decimal("10000000")
    assert result["top_loss"]["unrealized_pnl"] == Decimal("-4000000")
    assert result["top_gain"]["price_trading_date"] == "2026-11-16"
    assert snapshot["cash"] == Decimal("20000000")


def test_partial_quote_preserves_known_fact_but_never_claims_full_ranking():
    snapshot = portfolio(missing_price=True)
    result = analyze_portfolio({"snapshot": snapshot})
    assert result["status"] == "partial"
    assert result["priced_market_value"] == Decimal("60000000")
    assert result["market_value"] is None
    assert result["top_holding"] is None
    assert result["top_gain"] is None
    assert result["unrealized_pnl"] is None
    assert result["known_pnl_contributions"][0]["unrealized_pnl"] == Decimal("10000000")
    assert result["missing_prices"] == ["FPT"]


def test_missing_cost_keeps_weights_but_full_pnl_is_unknown():
    result = analyze_portfolio(portfolio(missing_cost=True))
    assert result["top_holding"]["weight"] == Decimal("0.6")
    assert result["hhi_points"] == Decimal("5200")
    assert result["unrealized_pnl"] is None
    assert result["missing_costs"] == ["FPT"]


def test_user_selected_scenario_keeps_other_prices_constant():
    snapshot = portfolio()
    result = price_scenario(snapshot, " hpg ", Decimal("-10"))
    assert result["status"] == "complete"
    assert result["change_value"] == Decimal("-6000000")
    assert result["portfolio_change_percent"] == Decimal("-6")
    assert result["new_market_value"] == Decimal("94000000")
    assert snapshot["market_value"] == Decimal("100000000")


def test_partial_scenario_returns_position_impact_without_full_percentage():
    result = price_scenario(portfolio(missing_price=True), "HPG", Decimal("-10"))
    assert result["status"] == "partial"
    assert result["change_value"] == Decimal("-6000000")
    assert result["portfolio_change_percent"] is None
    assert result["new_market_value"] is None


def test_scenario_on_unpriced_or_unheld_position_does_not_invent_value():
    assert (
        price_scenario(portfolio(missing_price=True), "FPT", Decimal("10"))["status"]
        == "source_missing"
    )
    assert price_scenario(portfolio(), "VCB", Decimal("10"))["status"] == "ticker_not_held"


@pytest.mark.parametrize("change", ["NaN", "Infinity", "-100.01", "1000001"])
def test_scenario_rejects_impossible_or_nonfinite_input(change):
    with pytest.raises(ValueError):
        price_scenario(portfolio(), "HPG", Decimal(change))


def test_empty_and_zero_quantity_preserve_valid_zero_and_signed_cash():
    empty = enrich_provider_portfolio(
        ProviderPortfolio(account="empty", source="sample", cash=Decimal("-10"), positions=()),
        market=None,
    )
    result = analyze_portfolio(empty)
    assert result["market_value"] == 0
    assert result["unrealized_pnl"] == 0
    assert result["hhi"] is None
    assert result["top_holding"] is None
    assert empty["cash"] == -10
    zero = enrich_provider_portfolio(
        ProviderPortfolio(
            account="zero",
            source="sample",
            cash=Decimal("0"),
            positions=(ProviderPosition("HPG", Decimal("0"), None),),
        ),
        market=None,
    )
    assert analyze_portfolio(zero)["missing_prices"] == []
    assert price_scenario(zero, "HPG", Decimal("-100"))["change_value"] == 0


def test_derivative_facts_cannot_enter_equity_analysis():
    value = {"snapshot": {"derivative": {"balance": {}}, "holdings": []}}
    assert analyze_portfolio(value)["status"] == "unsupported"
    assert price_scenario(value, "VN30F1M", Decimal("10"))["status"] == "unsupported"


def test_local_answer_keeps_currency_uncertainty_visible():
    snapshot = portfolio(verified=False)
    result = analyze_portfolio(snapshot)
    assert result["status"] == "estimated"
    answer = render_portfolio_answer(result, ["overview"])
    assert "60%" in answer
    assert "theo đơn vị nguồn" in answer
    assert "chưa được đối soát" in answer
    assert " đồng" not in answer


def test_local_pnl_answer_states_when_all_held_positions_are_nonprofitable():
    snapshot = portfolio()
    snapshot["holdings"][0]["unrealized_pnl"] = Decimal("-2000000")
    snapshot["unrealized_pnl"] = Decimal("-6000000")
    answer = render_portfolio_answer(analyze_portfolio(snapshot), ["unrealized_pnl"])
    assert "-6.000.000 đồng" in answer
    assert "FPT đóng góp lỗ lớn nhất" in answer
    assert "chưa có mã nào lãi" in answer


def test_local_answer_contains_exact_assumption_and_user_scenario_results():
    snapshot = portfolio()
    answer = render_portfolio_answer(
        analyze_portfolio(snapshot),
        ["price_scenario"],
        price_scenario(snapshot, "HPG", Decimal("-10")),
    )
    assert "-6.000.000 đồng" in answer
    assert "-6%" in answer
    assert "94.000.000 đồng" in answer
    assert "Giá các mã khác và số lượng cổ phiếu giữ nguyên" in answer
