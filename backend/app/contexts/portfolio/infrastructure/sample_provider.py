"""Explicit synthetic SSI-shaped inputs for the Portfolio walkthrough."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal, cast

from app.contexts.portfolio.application.live_service import enrich_provider_portfolio
from app.contexts.portfolio.domain.provider_models import normalize_trading_portfolio

SampleCase = Literal["complete", "missing_price", "missing_cost", "empty", "negative_cash"]
SAMPLE_TIME = datetime(2026, 6, 30, 8, 0, tzinfo=UTC)


def sample_overview(case: SampleCase = "complete") -> dict[str, object]:
    """Exercise the normalizer and valuation used for SSI without live credentials."""
    account = "SAMPLE-CASH"
    cash = "-2000000" if case == "negative_cash" else "20000000"
    rows = [
        {"accountNo": account, "symbol": "HPG", "quantity": "1000", "costPrice": "50000"},
        {"accountNo": account, "symbol": "FPT", "quantity": "1000", "costPrice": "44000"},
    ]
    if case == "missing_cost":
        rows[1].pop("costPrice")
    if case == "empty":
        rows = []
    prices = {"HPG": Decimal("60000"), "FPT": Decimal("40000")}
    if case == "missing_price":
        prices.pop("FPT")
    portfolio = normalize_trading_portfolio(
        {"equity": {"accountNo": account, "accountBalance": cash, "totalDebt": "0"}},
        {"data": {"equity": rows}},
        source="sample",
    )
    snapshot = enrich_provider_portfolio(
        portfolio,
        None,
        prices,
        allow_market_fallback=False,
        quote_metadata={
            ticker: {
                "price_source": "synthetic-example",
                "price_trading_date": SAMPLE_TIME.date(),
                "price_observed_at": SAMPLE_TIME,
            }
            for ticker in prices
        },
    )
    snapshot.update(
        as_of=SAMPLE_TIME,
        collected_at=SAMPLE_TIME,
        realized_pnl=None,
        valuation_units_status="verified",
        valuation_kind="synthetic_example",
        valuation_assumptions=[],
    )
    return {
        "provider": "sample",
        "account": account,
        "requested_account": account,
        "resolved_account": account,
        "account_type": "CASH",
        "sample_case": case,
        "data_state": "positions_available" if rows else "empty_account",
        "snapshot": snapshot,
        "warnings": ["synthetic_sample_data", *cast(list[str], snapshot["warnings"])],
    }
