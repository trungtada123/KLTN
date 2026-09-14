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
    ProviderPortfolio,
    normalize_trading_portfolio,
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
    return normalize_trading_portfolio(
        balance_payload,
        positions_payload,
        source="ssi-trading",
    )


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
    portfolio: ProviderPortfolio, market: MarketDataProvider
) -> dict[str, object]:
    """Produce the UI contract without mutating the provider snapshot."""
    rows: list[dict[str, object]] = []
    market_value = Decimal("0")
    for position in portfolio.positions:
        price = position.market_price or market.latest(position.ticker).price
        value = position.market_value or position.quantity * price
        pnl = (price - position.average_cost) * position.quantity
        market_value += value
        rows.append(
            {
                "ticker": position.ticker,
                "quantity": position.quantity,
                "average_cost": position.average_cost,
                "market_price": price,
                "market_value": value,
                "unrealized_pnl": pnl,
            }
        )
    total_value = portfolio.cash + market_value
    for row in rows:
        row["weight"] = row["market_value"] / total_value if total_value else Decimal("0")
    hhi = sum((row["weight"] * row["weight"] for row in rows), Decimal("0"))
    return {
        "provider": portfolio.source,
        "account": portfolio.account,
        "cash": portfolio.cash,
        "market_value": market_value,
        "total_value": total_value,
        "hhi": hhi,
        "holdings": rows,
    }
