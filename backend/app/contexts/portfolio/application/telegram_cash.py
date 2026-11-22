"""Read the minimum SSI Cash facts needed for the linked Telegram chat."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

import httpx
from app.contexts.identity.application.credential_vault import (
    ProviderService,
    SqlAlchemyCredentialVault,
)
from app.contexts.market.infrastructure.ssi_client import SsiEndpointMap, SsiTradingClient
from cryptography.fernet import InvalidToken
from sqlalchemy.exc import SQLAlchemyError


@dataclass(frozen=True, slots=True)
class CashSummary:
    status: Literal[
        "ok", "ssi_auth_required", "cash_unavailable", "cash_ambiguous", "provider_unavailable"
    ]
    cash: Decimal | None = None
    total_equity: Decimal | None = None
    position_count: int | None = None


async def read_cash_summary(
    vault: SqlAlchemyCredentialVault, user_id: str, *, api_base_url: str | None = None,
) -> CashSummary:
    # Reuse the same wire parsers and account checks as the web portfolio.
    from app.api.v1.portfolio import _normalize_ssi_accounts, _read_combined_ssi_portfolio_with_raw

    service = ProviderService.TRADING
    try:
        session_id = vault.latest_authenticated_session_id(user_id, service)
        if session_id is None:
            return CashSummary("ssi_auth_required")
        token = vault.access_token(session_id, user_id, service)
        stored = vault.get(user_id, service) if token else None
        if not token or stored is None:
            return CashSummary("ssi_auth_required")

        endpoints = SsiEndpointMap(api_base_url=api_base_url) if api_base_url else None
        client = SsiTradingClient(token, endpoints=endpoints)
        accounts = _normalize_ssi_accounts(await client.account_info())
        cash_accounts = [
            account for account in accounts if (account.account_type or "").strip().upper() == "CASH"
        ]
        if not cash_accounts:
            return CashSummary("cash_unavailable")
        if len(cash_accounts) != 1:
            return CashSummary("cash_ambiguous")
        account_no = cash_accounts[0].account_no
        if not account_no or account_no != account_no.strip():
            return CashSummary("cash_unavailable")
        if sum(account.account_no == account_no for account in accounts) != 1:
            return CashSummary("cash_ambiguous")
        if vault.access_token(session_id, user_id, service) != token:
            return CashSummary("ssi_auth_required")

        portfolio, _ = await _read_combined_ssi_portfolio_with_raw(
            client, account_no, stored[1].consumer_id
        )
        if vault.access_token(session_id, user_id, service) != token:
            return CashSummary("ssi_auth_required")

        count = None
        if portfolio.positions_available and all(
            item.quantity is not None for item in portfolio.positions
        ):
            count = len({item.ticker for item in portfolio.positions if item.quantity})
        return CashSummary(
            "ok", cash=portfolio.cash, total_equity=portfolio.total_equity, position_count=count
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 401:
            return CashSummary("ssi_auth_required")
        return CashSummary("provider_unavailable")
    except (httpx.RequestError, InvalidToken, RuntimeError, SQLAlchemyError, ValueError):
        return CashSummary("provider_unavailable")
