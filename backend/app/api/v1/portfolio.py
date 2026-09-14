import asyncio
import os
from datetime import UTC, datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError

from app.api.v1.credentials import request_vault
from app.api.v1.market import provider as market_provider
from app.contexts.identity.application.credential_vault import (
    InMemoryCredentialVault,
    ProviderService,
    SqlAlchemyCredentialVault,
)
from app.contexts.market.infrastructure.ssi_client import SsiTradingClient
from app.contexts.portfolio.application.ingestion import persist_provider_snapshot
from app.contexts.portfolio.application.live_service import enrich_provider_portfolio
from app.contexts.portfolio.application.service import PortfolioService
from app.contexts.portfolio.domain.provider_models import normalize_trading_portfolio
from app.contexts.portfolio.infrastructure.fixture_provider import FixturePortfolioProvider
from app.contexts.portfolio.infrastructure.sqlalchemy_reader import SqlAlchemyPortfolioReader
from app.core.config import get_settings
from app.db.session import _session_factory, get_db

router = APIRouter(prefix="/portfolio", tags=["portfolio"])
fixture = FixturePortfolioProvider()
service = PortfolioService(fixture.transactions())
database_reader = SqlAlchemyPortfolioReader(lambda: _session_factory(get_settings().database_url)())
Vault = InMemoryCredentialVault | SqlAlchemyCredentialVault


class SsiPortfolioImportRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=64)
    account_no: str = Field(min_length=1, max_length=64)


class SsiAccount(BaseModel):
    account_no: str
    account_type: str | None = None


class SsiLiveOverviewRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=64)
    account_no: str = Field(min_length=1, max_length=64)


def _normalize_ssi_accounts(payload: object) -> list[SsiAccount]:
    """Normalize the verified account-info response without exposing payloads."""
    raw_items: object
    if isinstance(payload, dict):
        raw_items = payload.get("data", payload.get("accounts", []))
    else:
        raw_items = payload
    if isinstance(raw_items, dict):
        raw_items = raw_items.get("accounts", raw_items.get("data", []))
    if not isinstance(raw_items, list):
        raise ValueError("SSI account response has an invalid shape")
    accounts: list[SsiAccount] = []
    for item in raw_items:
        if not isinstance(item, dict) or not isinstance(item.get("accountNo"), str):
            continue
        account_type = item.get("accountType")
        accounts.append(
            SsiAccount(
                account_no=item["accountNo"],
                account_type=account_type if isinstance(account_type, str) else None,
            )
        )
    return accounts


@router.get("/overview")
def overview(
    as_of: datetime | None = Query(default=None),  # noqa: B008
    x_user_id: str | None = Header(default=None),
) -> dict[str, object]:
    if os.getenv("PORTFOLIO_DATA_MODE", "fixture").lower() == "database":
        try:
            return database_reader.overview(x_user_id or "demo-user", as_of=as_of)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except SQLAlchemyError as exc:
            raise HTTPException(status_code=503, detail="portfolio snapshot is not ready") from exc
    tickers = {
        transaction.ticker for transaction in service.transactions if transaction.ticker is not None
    }
    prices: dict[str, Decimal] = {
        ticker: market_provider.history(ticker)[-1].close for ticker in tickers
    }
    return {
        "provider": fixture.provider_name,
        "account": "SSI-DEMO-001",
        "snapshot": service.snapshot(prices, as_of=as_of or market_provider.as_of),
        "warnings": ["fixture_mode", "no_trading_account_called"],
    }


@router.get("/ssi/accounts", response_model=list[SsiAccount])
async def ssi_accounts(
    session_id: str = Query(min_length=1, max_length=64),
    vault: Vault = Depends(request_vault),  # noqa: B008
    x_user_id: str | None = Header(default=None),
) -> list[SsiAccount]:
    """Discover SSI sub-accounts for an authenticated Trading session.

    The access token is resolved only on the server. The browser receives
    account identifiers and types, never the token or credential ciphertext.
    """
    if not get_settings().ssi_live_enabled:
        raise HTTPException(status_code=503, detail="SSI live mode is disabled")
    user_id = x_user_id or "demo-user"
    access_token = vault.access_token(session_id, user_id, ProviderService.TRADING)
    if access_token is None:
        raise HTTPException(status_code=401, detail="authenticated Trading session is required")
    try:
        payload = await SsiTradingClient(access_token).account_info()
    except Exception as exc:  # provider/network failures must not leak details
        raise HTTPException(status_code=503, detail="SSI account discovery failed") from exc

    try:
        return _normalize_ssi_accounts(payload)
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/import/ssi")
async def import_ssi_portfolio(
    request: SsiPortfolioImportRequest,
    db=Depends(get_db),  # noqa: B008
    vault: Vault = Depends(request_vault),  # noqa: B008
    x_user_id: str | None = Header(default=None),
) -> dict[str, object]:
    """Import one SSI account snapshot after a server-side live session.

    This route is deliberately disabled unless live mode is explicitly
    enabled. Fixture OTP sessions never expose an access token through the
    vault, preventing accidental requests with a fake token.
    """
    if not get_settings().ssi_live_enabled:
        raise HTTPException(status_code=503, detail="SSI live mode is disabled")
    user_id = x_user_id or "demo-user"
    access_token = vault.access_token(request.session_id, user_id, ProviderService.TRADING)
    if access_token is None:
        raise HTTPException(status_code=401, detail="authenticated Trading session is required")
    client = SsiTradingClient(access_token)
    stored = vault.get(user_id, ProviderService.TRADING)
    if stored is None:
        raise HTTPException(status_code=401, detail="Trading credentials are not configured")
    client_id = stored[1].consumer_id
    try:
        balance_payload, positions_payload = await asyncio.gather(
            client.balance(request.account_no, client_id=client_id),
            client.positions(request.account_no, client_id=client_id),
        )
        portfolio = normalize_trading_portfolio(
            balance_payload, positions_payload, source="ssi-trading"
        )
        result = persist_provider_snapshot(
            db,
            user_id=user_id,
            portfolio=portfolio,
            market=market_provider,
            as_of=datetime.now(UTC),
        )
    except (LookupError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:  # provider/network failures must not leak details
        raise HTTPException(status_code=503, detail="SSI portfolio import failed") from exc
    return {
        "portfolio_id": result.portfolio_id,
        "snapshot_id": result.snapshot_id,
        "inserted": result.inserted,
        "holdings_seen": result.holdings_seen,
    }


@router.post("/ssi/overview")
async def ssi_live_overview(
    request: SsiLiveOverviewRequest,
    vault: Vault = Depends(request_vault),  # noqa: B008
    x_user_id: str | None = Header(default=None),
) -> dict[str, object]:
    """Read a live SSI Trading snapshot without requiring PostgreSQL.

    This is intentionally read-only: the normalized result is returned for
    the UI while durable persistence remains an explicit import operation.
    """
    if not get_settings().ssi_live_enabled:
        raise HTTPException(status_code=503, detail="SSI live mode is disabled")
    user_id = x_user_id or "demo-user"
    access_token = vault.access_token(request.session_id, user_id, ProviderService.TRADING)
    if access_token is None:
        raise HTTPException(status_code=401, detail="authenticated Trading session is required")
    stored = vault.get(user_id, ProviderService.TRADING)
    if stored is None:
        raise HTTPException(status_code=401, detail="Trading credentials are not configured")
    client_id = stored[1].consumer_id
    try:
        client = SsiTradingClient(access_token)
        balance_payload, positions_payload = await asyncio.gather(
            client.balance(request.account_no, client_id=client_id),
            client.positions(request.account_no, client_id=client_id),
        )
        portfolio = normalize_trading_portfolio(
            balance_payload, positions_payload, source="ssi-trading"
        )
        overview = enrich_provider_portfolio(portfolio, market_provider)
        return {
            "provider": overview["provider"],
            "account": overview["account"],
            "snapshot": {
                "as_of": datetime.now(UTC),
                "cash": overview["cash"],
                "market_value": overview["market_value"],
                "total_value": overview["total_value"],
                "realized_pnl": Decimal("0"),
                "unrealized_pnl": sum(
                    (row["unrealized_pnl"] for row in overview["holdings"]), Decimal("0")
                ),
                "hhi": overview["hhi"],
                "holdings": overview["holdings"],
            },
            "warnings": [],
        }
    except (LookupError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="SSI portfolio read failed") from exc
