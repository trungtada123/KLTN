from __future__ import annotations

from decimal import Decimal
from typing import Any

from app.contexts.identity.application.credential_vault import SsiCredentials
from app.contexts.market.application.ports import MarketDataProvider
from app.contexts.market.infrastructure.ssi_client import (
    SsiApiCredentialMapping,
    SsiAuthClient,
    SsiEndpointMap,
    SsiTradingClient,
    extract_token_response,
)
from app.contexts.portfolio.domain.provider_models import (
    ProviderPosition,
    ProviderPortfolio,
    normalize_trading_portfolio,
    normalize_ppmmr,
)


def merge_provider_portfolios(portfolios: list[ProviderPortfolio]) -> ProviderPortfolio:
    """Combine SSI Cash/Margin snapshots while preserving provider fields."""
    if len(portfolios) == 1:
        return portfolios[0]
    positions: dict[str, ProviderPosition] = {}
    for portfolio in portfolios:
        for position in portfolio.positions:
            previous = positions.get(position.ticker)
            if previous is None:
                positions[position.ticker] = position
                continue
            quantity = previous.quantity + position.quantity
            cost = previous.average_cost * previous.quantity + position.average_cost * position.quantity
            positions[position.ticker] = ProviderPosition(
                ticker=position.ticker,
                quantity=quantity,
                average_cost=cost / quantity if quantity else Decimal("0"),
                market_price=position.market_price or previous.market_price,
                market_value=(previous.market_value or Decimal("0")) + (position.market_value or Decimal("0")) or None,
                block_quantity=(previous.block_quantity or Decimal("0")) + (position.block_quantity or Decimal("0")),
                dividend_quantity=(previous.dividend_quantity or Decimal("0")) + (position.dividend_quantity or Decimal("0")),
                buying_quantity=(previous.buying_quantity or Decimal("0")) + (position.buying_quantity or Decimal("0")),
                bought_quantity=(previous.bought_quantity or Decimal("0")) + (position.bought_quantity or Decimal("0")),
                selling_quantity=(previous.selling_quantity or Decimal("0")) + (position.selling_quantity or Decimal("0")),
                sold_quantity=(previous.sold_quantity or Decimal("0")) + (position.sold_quantity or Decimal("0")),
                t1_sell_quantity=(previous.t1_sell_quantity or Decimal("0")) + (position.t1_sell_quantity or Decimal("0")),
                t2_sell_quantity=(previous.t2_sell_quantity or Decimal("0")) + (position.t2_sell_quantity or Decimal("0")),
                sellable_quantity=(previous.sellable_quantity or Decimal("0")) + (position.sellable_quantity or Decimal("0")),
                restricted_quantity=(previous.restricted_quantity or Decimal("0")) + (position.restricted_quantity or Decimal("0")),
                mortgage_quantity=(previous.mortgage_quantity or Decimal("0")) + (position.mortgage_quantity or Decimal("0")),
            )
    def total(name: str) -> Decimal | None:
        values = [getattr(item, name) for item in portfolios if getattr(item, name) is not None]
        return sum(values, Decimal("0")) if values else None
    def consolidated(name: str) -> Decimal | None:
        values = [getattr(item, name) for item in portfolios if getattr(item, name) is not None]
        return max(values) if values else None
    merged_ppmmr = {}
    for item in portfolios:
        if item.ppmmr:
            merged_ppmmr.update(item.ppmmr)
    return ProviderPortfolio(
        account=portfolios[0].account,
        cash=sum((item.cash for item in portfolios), Decimal("0")),
        positions=tuple(positions.values()),
        source=portfolios[0].source,
        withdrawable=total("withdrawable"), total_debt=total("total_debt"), on_hold_cash=total("on_hold_cash"),
        buy_t0=total("buy_t0"), buy_t1=total("buy_t1"), buy_t2=total("buy_t2"),
        sell_t0=total("sell_t0"), sell_t1=total("sell_t1"), sell_t2=total("sell_t2"),
        interest_loan=total("interest_loan"), overdue_fee_loan=total("overdue_fee_loan"),
        sell_unmatched=total("sell_unmatched"), buy_unmatched=total("buy_unmatched"),
        advanced_cash_t0=total("advanced_cash_t0"), advanced_cash_t1=total("advanced_cash_t1"),
        hold_subscription=total("hold_subscription"), dividend=total("dividend"),
        # ppmmrAccount totals are account-level consolidated figures and are
        # repeated on Cash/Margin siblings; never double-count them.
        investment_asset=consolidated("investment_asset"), total_assets=consolidated("total_assets"), total_equity=consolidated("total_equity"),
        bank_balance=consolidated("bank_balance"), collateral_asset=consolidated("collateral_asset"),
        equity=consolidated("equity"), purchasing_power=consolidated("purchasing_power"),
        margin_ratio=consolidated("margin_ratio"), fees=total("fees"),
        interest_ssi=total("interest_ssi"), interest_spv=total("interest_spv"),
        loan_value=total("loan_value"), liability_ssi=total("liability_ssi"),
        ee=consolidated("ee"), ee_cash=consolidated("ee_cash"),
        lmv_non_marginable=consolidated("lmv_non_marginable"),
        ppmmr=merged_ppmmr or None,
    )


async def fetch_ssi_portfolio(
    credentials: SsiCredentials,
    *,
    account_no: str,
    mapping: SsiApiCredentialMapping,
    auth_client: SsiAuthClient | None = None,
    endpoints: SsiEndpointMap | None = None,
    otp: str | None = None,
    transaction_id: str | None = None,
) -> ProviderPortfolio:
    """Fetch one read-only SSI portfolio using a server-side token.

    The access token is consumed only inside this function and is never part
    of the returned domain object. Callers should keep credentials and OTP in
    the request-scoped/server-side boundary.
    """
    auth = auth_client or SsiAuthClient(endpoints=endpoints)
    token_response = await auth.issue_token(
        credentials,
        mapping=mapping,
        otp=otp,
        transaction_id=transaction_id,
    )
    access_token, _refresh_token = extract_token_response(token_response)
    trading = SsiTradingClient(access_token, endpoints=endpoints)
    # SSI SDK uses the Client ID (the legacy ConsumerID) on account-scoped
    # portfolio queries; it is separate from apiKey/apiSecret used for auth.
    balance_payload, positions_payload = await _read_account(
        trading, account_no, client_id=credentials.consumer_id
    )
    portfolio = normalize_trading_portfolio(
        balance_payload,
        positions_payload,
        source="ssi-trading",
    )
    return portfolio


async def _read_account(
    trading: SsiTradingClient, account_no: str, *, client_id: str | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Read balance and positions concurrently for one SSI sub-account."""
    import asyncio

    async def call(method: Any) -> dict[str, Any]:
        # Keep lightweight provider fakes/older adapters compatible while the
        # production SSI client receives the required Client ID.
        import inspect

        if client_id is not None and "client_id" in inspect.signature(method).parameters:
            return await method(account_no, client_id=client_id)
        return await method(account_no)

    balance_payload, positions_payload = await asyncio.gather(
        call(trading.balance),
        call(trading.positions),
    )
    return balance_payload, positions_payload


def enrich_provider_portfolio(
    portfolio: ProviderPortfolio, market: MarketDataProvider,
    price_overrides: dict[str, Decimal] | None = None,
    *,
    allow_market_fallback: bool = True,
    pnl_overrides: dict[str, Decimal] | None = None,
) -> dict[str, object]:
    """Produce the UI contract without mutating the provider snapshot."""
    rows: list[dict[str, object]] = []
    market_value = Decimal("0")
    for position in portfolio.positions:
        # Position marketPrice is a snapshot and may lag FCData. Always try
        # the market provider first, then fall back to SSI's stored price.
        price = (price_overrides or {}).get(position.ticker)
        # A live SSI snapshot must never be silently valued with the local
        # fixture provider.  That creates plausible-looking but false NAV and
        # PnL numbers when the provider quote request fails.
        if price is None and allow_market_fallback:
            try:
                price = market.latest(position.ticker).price
            except Exception:
                price = None
        # ``position`` does not document a market-price field. In live mode,
        # never trust an accidental/fixture-shaped value carried by an
        # adapter; only an explicit SSI quote override may value the holding.
        if price is None and allow_market_fallback:
            price = position.market_price
        # Some Trading entitlements return position marketValue but omit the
        # quote field. Preserve that provider valuation rather than replacing
        # it with zero; derive a display price only when it is mathematically
        # possible.
        provider_value = position.market_value
        if price is None and provider_value is not None and position.quantity:
            price = provider_value / position.quantity
        value = position.quantity * price if price is not None else provider_value or Decimal("0")
        pnl_override = (pnl_overrides or {}).get(position.ticker)
        pnl = (
            pnl_override
            if pnl_override is not None
            else ((price - position.average_cost) * position.quantity if price is not None else None)
        )
        market_value += value
        rows.append(
            {
                "ticker": position.ticker,
                "quantity": position.quantity,
                "average_cost": position.average_cost,
                "market_price": price,
                "market_value": value,
                "unrealized_pnl": pnl,
                "block_quantity": position.block_quantity,
                "dividend_quantity": position.dividend_quantity,
                "buying_quantity": position.buying_quantity,
                "bought_quantity": position.bought_quantity,
                "selling_quantity": position.selling_quantity,
                "sold_quantity": position.sold_quantity,
                "t1_sell_quantity": position.t1_sell_quantity,
                "t2_sell_quantity": position.t2_sell_quantity,
                "sellable_quantity": position.sellable_quantity,
                "restricted_quantity": position.restricted_quantity,
                "mortgage_quantity": position.mortgage_quantity,
            }
        )
    # SSI ppmmrAccount.totalAssets is the investment/overnight asset balance.
    # ``lmv`` is SSI's consolidated market value of listed positions.  It is
    # authoritative for NAV even when the position endpoint does not include
    # a current quote for every row (using a stale fixture price here was the
    # source of the inflated 199m stock value).
    # In SSI v3, totalAssets is the consolidated amount (LMV + cash), not an
    # additional overnight bucket. Only an explicit investmentAsset field is
    # separate. Derive that bucket from totalAssets only when it exceeds the
    # known LMV+cash components.
    provider_market_value = None
    if portfolio.ppmmr:
        raw_lmv = portfolio.ppmmr.get("lmv")
        if isinstance(raw_lmv, Decimal) and raw_lmv >= 0:
            provider_market_value = raw_lmv
    nav_market_value = provider_market_value if provider_market_value is not None else market_value
    explicit_investment = (
        portfolio.ppmmr.get("investmentAsset") if portfolio.ppmmr else None
    )
    investment_asset = explicit_investment if isinstance(explicit_investment, Decimal) else Decimal("0")
    if investment_asset == 0 and portfolio.total_assets is not None:
        residual = portfolio.total_assets - nav_market_value - portfolio.cash
        if residual > 0:
            investment_asset = residual
    provider_equity = portfolio.total_equity
    total_value = (
        provider_equity
        if provider_equity is not None and investment_asset == 0
        else investment_asset + portfolio.cash + nav_market_value - (portfolio.total_debt or Decimal("0"))
    )
    # SSI's consolidated LMV is the source of truth for allocation/NAV. When
    # individual ticks are rounded or arrive from a different quote channel,
    # scale the row valuations to that LMV so percentages and displayed
    # allocation amounts reconcile exactly to SSI (without changing prices or
    # PnL, which remain quote-derived).
    if provider_market_value is not None and market_value > 0 and rows:
        factor = provider_market_value / market_value
        for row in rows:
            row["market_value"] = row["market_value"] * factor  # type: ignore[operator]
    allocation_denominator = nav_market_value if nav_market_value else market_value
    for row in rows:
        row["weight"] = row["market_value"] / allocation_denominator if allocation_denominator else Decimal("0")
    hhi = sum((row["weight"] * row["weight"] for row in rows), Decimal("0"))
    return {
        "provider": portfolio.source,
        "account": portfolio.account,
        "cash": portfolio.cash,
        "withdrawable": portfolio.withdrawable,
        "total_debt": portfolio.total_debt,
        "on_hold_cash": portfolio.on_hold_cash,
        "buy_t0": portfolio.buy_t0,
        "buy_t1": portfolio.buy_t1,
        "buy_t2": portfolio.buy_t2,
        "sell_t0": portfolio.sell_t0,
        "sell_t1": portfolio.sell_t1,
        "sell_t2": portfolio.sell_t2,
        "interest_loan": portfolio.interest_loan,
        "overdue_fee_loan": portfolio.overdue_fee_loan,
        "sell_unmatched": portfolio.sell_unmatched,
        "buy_unmatched": portfolio.buy_unmatched,
        "advanced_cash_t0": portfolio.advanced_cash_t0,
        "advanced_cash_t1": portfolio.advanced_cash_t1,
        "hold_subscription": portfolio.hold_subscription,
        "dividend": portfolio.dividend,
        "investment_asset": investment_asset,
        "total_assets": portfolio.total_assets,
        "total_equity": portfolio.total_equity,
        "bank_balance": portfolio.bank_balance,
        "collateral_asset": portfolio.collateral_asset,
        "equity": portfolio.equity,
        "purchasing_power": portfolio.purchasing_power,
        "margin_ratio": portfolio.margin_ratio,
        "fees": portfolio.fees,
        "interest_ssi": portfolio.interest_ssi,
        "interest_spv": portfolio.interest_spv,
        "loan_value": portfolio.loan_value,
        "liability_ssi": portfolio.liability_ssi,
        "ee": portfolio.ee,
        "ee_cash": portfolio.ee_cash,
        "lmv_non_marginable": portfolio.lmv_non_marginable,
        "ppmmr": portfolio.ppmmr,
        # Keep the provider's consolidated LMV as the canonical stock value;
        # rows remain individually valued only when a live/daily SSI price is
        # available for that symbol.
        "market_value": nav_market_value,
        "priced_market_value": market_value,
        "total_value": total_value,
        "hhi": hhi,
        "holdings": rows,
    }
