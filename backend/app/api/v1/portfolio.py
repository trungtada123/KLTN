import asyncio
import logging
import os
import secrets
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError

from app.api.v1.credentials import request_vault
from app.api.v1.market import provider as market_provider
from app.contexts.identity.application.credential_vault import (
    InMemoryCredentialVault,
    ProviderService,
    SqlAlchemyCredentialVault,
)
from app.contexts.market.infrastructure.ssi_client import SsiTradingClient, SsiFcDataClient
from app.contexts.market.infrastructure.ssi_normalizers import normalize_daily_summary
from app.contexts.portfolio.application.ingestion import persist_provider_snapshot
from app.contexts.portfolio.application.live_service import enrich_provider_portfolio
from app.contexts.portfolio.application.service import PortfolioService
from app.contexts.portfolio.domain.provider_models import normalize_trading_portfolio
from app.contexts.portfolio.infrastructure.fixture_provider import FixturePortfolioProvider
from app.contexts.portfolio.infrastructure.sqlalchemy_reader import SqlAlchemyPortfolioReader
from app.contexts.portfolio.infrastructure.ssi_capture import (
    capture_ssi_snapshot,
    compare_captures,
    list_captures,
    read_capture,
)
from app.core.config import get_settings
from app.db.session import _session_factory, get_db

router = APIRouter(prefix="/portfolio", tags=["portfolio"])
logger = logging.getLogger(__name__)
fixture = FixturePortfolioProvider()
service = PortfolioService(fixture.transactions())
database_reader = SqlAlchemyPortfolioReader(lambda: _session_factory(get_settings().database_url)())
Vault = InMemoryCredentialVault | SqlAlchemyCredentialVault


async def _read_realtime_prices(
    token: str, tickers: set[str], *, account_no: str | None = None
) -> tuple[dict[str, Decimal], dict[str, Decimal]]:
    """Read one short SSI market-stream snapshot for the held symbols.

    The stream is the only documented realtime source. REST
    ``securitiesSummary`` is retained as a daily-close fallback below.
    """
    if not tickers:
        return {}, {}
    try:
        import json
        import websockets

        # SSI exposes the best bid/ask on ``quote`` and the last matched
        # price on ``trade``.  Subscribing only to quote leaves a holding
        # without a last price and used to make the UI fall back to stale
        # fixture values.  Keep both channels in the same short snapshot.
        topics = [
            topic
            for ticker in sorted(tickers)
            for topic in (f"quote.{ticker}@tick", f"trade.{ticker}@tick")
        ]
        async with websockets.connect(
            get_settings().ssi_stream_url,
            additional_headers={"Authorization": f"Bearer {token}"},
            open_timeout=8,
            close_timeout=2,
        ) as socket:
            # SSI v3 stream contract uses method/channel (not the Binance-like
            # ``action`` envelope). DATA carries market ticks and TRADING
            # carries the account portfolio stream.
            await socket.send(
                json.dumps(
                    {"method": "SUBSCRIBE", "channel": "DATA", "topics": topics},
                    separators=(",", ":"),
                )
            )
            if account_no:
                await socket.send(
                    json.dumps(
                        {"method": "SUBSCRIBE", "channel": "TRADING", "topics": [f"portfolio.{account_no}"]},
                        separators=(",", ":"),
                    )
                )
            prices: dict[str, Decimal] = {}
            pnls: dict[str, Decimal] = {}
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 5
            while loop.time() < deadline and len(prices) < len(tickers):
                try:
                    raw = await asyncio.wait_for(socket.recv(), timeout=max(0.1, deadline - loop.time()))
                except (TimeoutError, asyncio.TimeoutError):
                    break
                payload = json.loads(raw.decode() if isinstance(raw, bytes) else raw)
                if isinstance(payload, dict) and str(payload.get("method", "")).upper() == "PING":
                    await socket.send(
                        json.dumps(
                            {"method": "PONG", "channel": "HEARTBEAT", "time": payload.get("time")},
                            separators=(",", ":"),
                        )
                    )
                    continue
                # Depending on the SSI gateway/SDK version, a tick can be
                # wrapped as data, result, payload, or nested in a list. Walk
                # those envelopes instead of assuming one response shape.
                def iter_rows(value):
                    if isinstance(value, list):
                        for item in value:
                            yield from iter_rows(item)
                    elif isinstance(value, dict):
                        symbol_keys = {str(key).lower() for key in value}
                        if symbol_keys & {"s", "symbol", "ticker", "securitycode"}:
                            yield value
                        else:
                            for nested in value.values():
                                yield from iter_rows(nested)

                for row in iter_rows(payload):
                    if not isinstance(row, dict):
                        continue
                    symbol = str(
                        row.get("s") or row.get("symbol") or row.get("Symbol")
                        or row.get("ticker") or row.get("securityCode") or ""
                    ).upper()
                    # ``p`` is SSI's compact trade last-price field.  Do not
                    # use ``or`` for numeric values: zero/empty bid fields
                    # must not mask a valid last price in another alias.
                    price = next(
                        (row.get(key) for key in (
                            "p", "matchPrice", "MatchPrice", "lastPrice",
                            "LastPrice", "tradePrice", "TradePrice", "marketPrice",
                            "MarketPrice", "price", "Price", "close", "Close",
                        ) if row.get(key) not in (None, "")),
                        None,
                    )
                    floating = next(
                        (row.get(key) for key in ("floatingPL", "FloatingPL", "unrealizedPL", "UnrealizedPL") if row.get(key) not in (None, "")),
                        None,
                    )
                    if symbol in tickers and price not in (None, ""):
                        try:
                            value = Decimal(str(price))
                            if value > 0:
                                prices[symbol] = value
                        except Exception:
                            continue
                    if floating is not None:
                        try:
                            pnls[symbol] = Decimal(str(floating))
                        except Exception:
                            pass
            return prices, pnls
    except Exception:
        return {}, {}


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
        raw_items = payload.get(
            "data", payload.get("Data", payload.get("accounts", payload.get("accountList", [])))
        )
    else:
        raw_items = payload
    if isinstance(raw_items, dict):
        raw_items = raw_items.get(
            "accounts", raw_items.get("accountList", raw_items.get("data", raw_items.get("Data", raw_items.get("items", []))))
        )
    if not isinstance(raw_items, list):
        raise ValueError("SSI account response has an invalid shape")
    accounts: list[SsiAccount] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        account_no = item.get("accountNo", item.get("AccountNo", item.get("account", item.get("Account"))))
        if not isinstance(account_no, str):
            continue
        account_type = item.get("accountType", item.get("AccountType"))
        accounts.append(
            SsiAccount(
                account_no=account_no,
                account_type=account_type if isinstance(account_type, str) else None,
            )
        )
    return accounts


async def _read_combined_ssi_portfolio(
    client: SsiTradingClient, requested_account: str, client_id: str
):
    """Read exactly the account selected by the user.

    SSI returns Cash/Margin siblings and consolidated ppmmr totals. Merging
    siblings implicitly can duplicate balances and positions (and makes a
    valid cash-only account look wrong), so aggregation is deliberately left
    to an explicit future workflow.
    """
    portfolio, _raw = await _read_combined_ssi_portfolio_with_raw(client, requested_account, client_id)
    return portfolio


async def _read_combined_ssi_portfolio_with_raw(
    client: SsiTradingClient, requested_account: str, client_id: str
):
    result = await asyncio.gather(
        client.balance(requested_account, client_id=client_id),
        client.positions(requested_account, client_id=client_id),
        # The SSI V3 contract documents ppmmrAccount as account-scoped with
        # only ``accountNo``.  Sending the Trading clientId here causes some
        # gateways to reject the request or return an empty envelope, which
        # then made all margin/balance facts appear as 0/unknown in Portfolio.
        client.ppmmr_account(requested_account),
        return_exceptions=True,
    )
    balance_payload, positions_payload, ppmmr_payload = result
    if isinstance(balance_payload, Exception):
        raise ValueError("SSI accountBalance request failed; balances were not loaded")
    if isinstance(positions_payload, Exception):
        raise ValueError("SSI position request failed; holdings were not loaded")
    if not isinstance(balance_payload, dict):
        raise ValueError("SSI accountBalance returned an invalid response")
    if not isinstance(positions_payload, dict):
        raise ValueError("SSI position returned an invalid response")
    portfolio = normalize_trading_portfolio(
        balance_payload,
        positions_payload,
        source="ssi-trading",
        ppmmr_payload=ppmmr_payload if isinstance(ppmmr_payload, dict) else None,
    )
    return portfolio, {
        "accountBalance": balance_payload,
        "position": positions_payload,
        "ppmmrAccount": ppmmr_payload if isinstance(ppmmr_payload, dict) else {"error": str(ppmmr_payload)},
    }


@router.get("/overview")
def overview(
    response: Response,
    as_of: datetime | None = Query(default=None),  # noqa: B008
    x_user_id: str | None = Header(default=None),
) -> dict[str, object]:
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    response.headers["Pragma"] = "no-cache"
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
        portfolio, raw_provider = await _read_combined_ssi_portfolio_with_raw(client, request.account_no, client_id)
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
    response: Response,
    vault: Vault = Depends(request_vault),  # noqa: B008
    x_user_id: str | None = Header(default=None),
) -> dict[str, object]:
    """Read a live SSI Trading snapshot without requiring PostgreSQL.

    This is intentionally read-only: the normalized result is returned for
    the UI while durable persistence remains an explicit import operation.
    """
    if not get_settings().ssi_live_enabled:
        raise HTTPException(status_code=503, detail="SSI live mode is disabled")
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    response.headers["Pragma"] = "no-cache"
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
        portfolio, raw_provider = await _read_combined_ssi_portfolio_with_raw(
            client, request.account_no, client_id
        )
        # SSI may expose a Margin shell account with no equity rows while the
        # actual holdings/cash live in its Cash sibling.  Prefer the account
        # that contains positions instead of rendering a valid account as 0.
        if not portfolio.positions:
            try:
                accounts = _normalize_ssi_accounts(await client.account_info())
                candidates = [
                    item for item in accounts
                    if item.account_no != request.account_no
                    and item.account_type
                    and item.account_type.upper() == "CASH"
                ]
                for candidate in candidates:
                    sibling, sibling_raw = await _read_combined_ssi_portfolio_with_raw(
                        client, candidate.account_no, client_id
                    )
                    if sibling.positions or sibling.cash or sibling.investment_asset:
                        portfolio = sibling
                        raw_provider = sibling_raw
                        break
            except Exception:
                # Keep the originally requested account error semantics if
                # account discovery is unavailable.
                pass
        # Trading position does not expose a current market price. Read the
        # newest SSI daily summary for each held symbol using the authenticated
        # token, then calculate value/PnL from those prices. This prevents the
        # stale position snapshot or fixture quote from reaching the UI.
        price_overrides: dict[str, Decimal] = {}
        realtime_prices, realtime_pnls = await _read_realtime_prices(
                access_token,
                {item.ticker for item in portfolio.positions},
                account_no=request.account_no,
            )
        price_overrides.update(realtime_prices)
        fcdata = SsiFcDataClient(access_token)
        end = datetime.now(UTC)
        start = end - timedelta(days=10)
        async def read_price(ticker: str) -> tuple[str, Decimal | None]:
            try:
                payload = await fcdata.securities_summary(ticker, start, end, page_index=1, page_size=10)
                rows = normalize_daily_summary(payload, ticker=ticker)
                if rows:
                    def summary_date(item: dict[str, object]) -> tuple[int, str]:
                        raw = str(item.get("trading_date", ""))
                        # SSI documents YYYY/MM/DD; tolerate DD/MM/YYYY
                        # variants without selecting an older row lexically.
                        parts = raw.replace("-", "/").split("/")
                        if len(parts) == 3 and len(parts[0]) == 4:
                            return (int(parts[0]) * 10000 + int(parts[1]) * 100 + int(parts[2]), raw)
                        if len(parts) == 3:
                            return (int(parts[2]) * 10000 + int(parts[1]) * 100 + int(parts[0]), raw)
                        return (0, raw)
                    row = max(rows, key=summary_date)
                    value = row.get('close')
                    return ticker, Decimal(str(value)) if value not in (None, '') else None
            except Exception:
                pass
            return ticker, None
        prices = await asyncio.gather(*(read_price(item.ticker) for item in portfolio.positions if item.ticker not in price_overrides))
        price_overrides.update({ticker: price for ticker, price in prices if price is not None and price > 0})
        missing_prices = sorted({item.ticker for item in portfolio.positions} - set(price_overrides))
        overview = enrich_provider_portfolio(
            portfolio,
            market_provider,
            price_overrides=price_overrides,
            allow_market_fallback=False,
            pnl_overrides=realtime_pnls,
        )
        capture_result = None
        capture_warning = None
        if os.getenv("SSI_CAPTURE_ENABLED", "true").lower() in {"1", "true", "yes", "on"}:
            try:
                capture_result = capture_ssi_snapshot(
                    account=portfolio.account,
                    requested_account=request.account_no,
                    raw=raw_provider,
                    normalized={**overview, "unrealized_pnl": sum((row["unrealized_pnl"] for row in overview["holdings"] if row["unrealized_pnl"] is not None), Decimal("0"))},
                )
            except OSError:
                capture_warning = "ssi_capture_storage_unavailable"
        provider_warnings: list[str] = []
        if not portfolio.ppmmr_available:
            provider_warnings.append("ssi_ppmmr_unavailable")
        if missing_prices:
            provider_warnings.extend([
                "ssi_latest_close_unavailable:" + ",".join(missing_prices),
                "market_value_and_pnl_exclude_positions_without_price",
            ])
        else:
            provider_warnings.append("ssi_latest_close_used_for_market_value")
        if capture_warning:
            provider_warnings.append(capture_warning)
        return {
            "provider": overview["provider"],
            "account": overview["account"],
            "requested_account": request.account_no,
            "resolved_account": portfolio.account,
            "data_state": "positions_available" if portfolio.positions else "empty_account",
            "provider_fields": {
                "account_balance": portfolio.account_balance_available,
                "positions": portfolio.positions_available,
                "ppmmr": portfolio.ppmmr_available,
            },
            "snapshot": {
                "as_of": datetime.now(UTC),
                "cash": overview["cash"],
                "withdrawable": overview["withdrawable"],
                "total_debt": overview["total_debt"],
                "on_hold_cash": overview["on_hold_cash"],
                "buy_t0": overview["buy_t0"],
                "buy_t1": overview["buy_t1"],
                "buy_t2": overview["buy_t2"],
                "sell_t0": overview["sell_t0"],
                "sell_t1": overview["sell_t1"],
                "sell_t2": overview["sell_t2"],
                "interest_loan": overview["interest_loan"],
                "overdue_fee_loan": overview["overdue_fee_loan"],
                "sell_unmatched": overview["sell_unmatched"],
                "buy_unmatched": overview["buy_unmatched"],
                "advanced_cash_t0": overview["advanced_cash_t0"],
                "advanced_cash_t1": overview["advanced_cash_t1"],
                "hold_subscription": overview["hold_subscription"],
                "dividend": overview["dividend"],
                "investment_asset": overview["investment_asset"],
                "total_assets": overview["total_assets"],
                "total_equity": overview["total_equity"],
                "bank_balance": overview["bank_balance"],
                "collateral_asset": overview["collateral_asset"],
                "equity": overview["equity"],
                "purchasing_power": overview["purchasing_power"],
                "margin_ratio": overview["margin_ratio"],
                "fees": overview["fees"],
                "interest_ssi": overview["interest_ssi"],
                "interest_spv": overview["interest_spv"],
                "loan_value": overview["loan_value"],
                "liability_ssi": overview["liability_ssi"],
                "ee": overview["ee"],
                "ee_cash": overview["ee_cash"],
                "lmv_non_marginable": overview["lmv_non_marginable"],
                "ppmmr": overview["ppmmr"],
                "market_value": overview["market_value"],
                "total_value": overview["total_value"],
                "realized_pnl": Decimal("0"),
                "unrealized_pnl": sum(
                    (
                        row["unrealized_pnl"]
                        for row in overview["holdings"]
                        if row["unrealized_pnl"] is not None
                    ),
                    Decimal("0"),
                ),
                "pnl_complete": not missing_prices,
                "hhi": overview["hhi"],
                "holdings": overview["holdings"],
            },
            "warnings": provider_warnings,
            "capture": {"capture_id": capture_result["capture_id"], "comparison": capture_result["comparison"]} if capture_result else None,
        }
    except (LookupError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("SSI portfolio read failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="SSI portfolio read failed") from exc


def _capture_debug_allowed(internal_key: str | None) -> bool:
    """Require an explicit server-side key before exposing raw captures."""
    configured = os.getenv("SSI_CAPTURE_DEBUG_API_KEY", "").strip()
    return bool(configured and internal_key and secrets.compare_digest(internal_key, configured))


@router.get("/ssi/captures")
def ssi_capture_list(x_internal_key: str | None = Header(default=None)) -> list[dict[str, object]]:
    if not _capture_debug_allowed(x_internal_key):
        raise HTTPException(status_code=404, detail="not found")
    return list_captures()


@router.get("/ssi/captures/{capture_id}")
def ssi_capture_detail(capture_id: str, x_internal_key: str | None = Header(default=None)) -> dict[str, object]:
    if not _capture_debug_allowed(x_internal_key):
        raise HTTPException(status_code=404, detail="not found")
    try:
        capture = read_capture(capture_id)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=404, detail="capture not found") from exc
    return capture


@router.get("/ssi/captures/{left_id}/compare/{right_id}")
def ssi_capture_compare(
    left_id: str,
    right_id: str,
    x_internal_key: str | None = Header(default=None),
) -> dict[str, object]:
    if not _capture_debug_allowed(x_internal_key):
        raise HTTPException(status_code=404, detail="not found")
    try:
        return compare_captures(left_id, right_id)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=404, detail="capture not found") from exc
