import asyncio
import logging
import os
import secrets
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Literal

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import exists, select
from sqlalchemy.exc import SQLAlchemyError

from app.api.v1.conversation_access import PrivateConversationRoute
from app.api.v1.credentials import request_vault, require_trading_vault
from app.api.v1.market import provider as market_provider
from app.contexts.identity.application.credential_vault import (
    InMemoryCredentialVault,
    ProviderService,
    SqlAlchemyCredentialVault,
)
from app.contexts.identity.application.portfolio_ai_consent import (
    portfolio_ai_allowed,
    set_portfolio_ai_consent,
)
from app.contexts.market.infrastructure.ssi_client import SsiTradingClient
from app.contexts.portfolio.application.analysis import (
    analyze_portfolio,
    price_scenario,
    render_portfolio_answer,
)
from app.contexts.portfolio.application.holding_news import holding_news_window, read_holding_news
from app.contexts.portfolio.application.ingestion import persist_provider_snapshot
from app.contexts.portfolio.application.live_service import enrich_provider_portfolio
from app.contexts.portfolio.application.question_interpreter import (
    IntentName,
    PortfolioIntent,
    interpret_portfolio_question,
)
from app.contexts.portfolio.application.service import PortfolioService
from app.contexts.portfolio.domain.provider_models import normalize_trading_portfolio
from app.contexts.portfolio.infrastructure.fixture_provider import FixturePortfolioProvider
from app.contexts.portfolio.infrastructure.sample_provider import SampleCase, sample_overview
from app.contexts.portfolio.infrastructure.sqlalchemy_reader import SqlAlchemyPortfolioReader
from app.contexts.portfolio.infrastructure.ssi_capture import (
    capture_ssi_snapshot,
    compare_captures,
    list_captures,
    read_capture,
)
from app.contexts.portfolio.infrastructure.ssi_quotes import collect_ssi_quotes
from app.core.account_identity import account_user_id
from app.core.config import get_settings
from app.core.session_identity import get_private_user, private_response_headers
from app.db.models import PortfolioRecord, PortfolioSnapshotRecord
from app.db.session import _session_factory, get_db

router = APIRouter(
    prefix="/portfolio", tags=["portfolio"], route_class=PrivateConversationRoute
)
logger = logging.getLogger(__name__)
fixture = FixturePortfolioProvider()
service = PortfolioService(fixture.transactions())
database_reader = SqlAlchemyPortfolioReader(lambda: _session_factory(get_settings().database_url)())
Vault = InMemoryCredentialVault | SqlAlchemyCredentialVault


def _decimal_wire(value: Any) -> Any:
    """Preserve financial Decimal precision across JSON serialization."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {key: _decimal_wire(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_decimal_wire(item) for item in value]
    return value


class SsiPortfolioImportRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=64)
    account_no: str = Field(min_length=1, max_length=64)


class SsiAccount(BaseModel):
    account_no: str
    account_type: str | None = None


class SsiLiveOverviewRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=64)
    account_no: str = Field(min_length=1, max_length=64)


class PortfolioScenarioRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ticker: str = Field(pattern=r"^[A-Z][A-Z0-9]{1,9}$")
    change_percent: Decimal = Field(ge=-100, le=1000000, allow_inf_nan=False)


class PortfolioAnalysisRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Literal["sample", "live", "saved"]
    sample_case: SampleCase = "complete"
    session_id: str | None = Field(default=None, min_length=1, max_length=64)
    account_no: str | None = Field(default=None, min_length=1, max_length=64)
    portfolio_id: str | None = Field(default=None, min_length=1, max_length=36)
    as_of: datetime | None = None
    question: str | None = Field(default=None, min_length=1, max_length=1000)
    intents: list[IntentName] = Field(default_factory=lambda: ["overview"], max_length=5)
    scenario: PortfolioScenarioRequest | None = None
    previous_intent: PortfolioIntent | None = None
    include_news: bool = False
    news_days: int = Field(default=30, ge=1, le=365)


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
            "accounts",
            raw_items.get(
                "accountList",
                raw_items.get("data", raw_items.get("Data", raw_items.get("items", []))),
            ),
        )
    if not isinstance(raw_items, list):
        raise ValueError("SSI account response has an invalid shape")
    accounts: list[SsiAccount] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        account_no = item.get(
            "accountNo", item.get("AccountNo", item.get("account", item.get("Account")))
        )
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


def _validate_account_identity(raw: dict[str, object], requested_account: str) -> None:
    def walk(value: object):
        if isinstance(value, dict):
            for key, item in value.items():
                if key.lower() == "accountno" and item not in (None, ""):
                    if str(item).strip() != requested_account:
                        raise ValueError("SSI response belongs to a different account")
                elif isinstance(item, (dict, list)):
                    walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(raw)


async def _read_ssi_payloads(
    client: SsiTradingClient,
    requested_account: str,
    client_id: str,
    *,
    query_summary: bool | None = None,
):
    result = await asyncio.gather(
        client.balance(requested_account, client_id=client_id),
        client.positions(
            requested_account,
            client_id=client_id,
            **({"query_summary": query_summary} if query_summary is not None else {}),
        ),
        # clientId is optional on PPMMR in SSI's current contract. The
        # accountNo-only request has been verified against live subaccounts.
        client.ppmmr_account(requested_account),
        return_exceptions=True,
    )
    for value in result:
        if isinstance(value, asyncio.CancelledError):
            raise value
    balance, positions, ppmmr = result
    for required in (balance, positions):
        if isinstance(required, httpx.HTTPStatusError) and required.response.status_code == 401:
            raise required
    if isinstance(balance, Exception) or isinstance(positions, Exception):
        raise RuntimeError("SSI required portfolio endpoint is unavailable")
    if not isinstance(balance, dict):
        raise ValueError("SSI accountBalance was not loaded")
    if not isinstance(positions, dict):
        raise ValueError("SSI positions were not loaded")
    raw = {
        "accountBalance": balance,
        "position": positions,
        "ppmmrAccount": ppmmr if isinstance(ppmmr, dict) else {"error_type": type(ppmmr).__name__},
    }
    _validate_account_identity(raw, requested_account)
    return raw


async def _read_combined_ssi_portfolio(
    client: SsiTradingClient, requested_account: str, client_id: str
):
    """Read exactly one subaccount; Cash/Margin PPMMR totals are not merged."""
    portfolio, _raw = await _read_combined_ssi_portfolio_with_raw(
        client, requested_account, client_id
    )
    return portfolio


async def _read_combined_ssi_portfolio_with_raw(
    client: SsiTradingClient, requested_account: str, client_id: str
):
    raw = await _read_ssi_payloads(client, requested_account, client_id)
    portfolio = normalize_trading_portfolio(
        raw["accountBalance"],
        raw["position"],
        source="ssi-trading",
        ppmmr_payload=raw["ppmmrAccount"],
    )
    if portfolio.account != requested_account:
        raise ValueError("SSI account identity was not verified")
    return portfolio, raw


async def _selected_account(client: SsiTradingClient, account_no: str) -> SsiAccount:
    accounts = _normalize_ssi_accounts(await client.account_info())
    matches = [item for item in accounts if item.account_no == account_no]
    if len(matches) != 1:
        raise ValueError("Selected SSI account is not available in this session")
    return matches[0]


def _receipt_times(raw: dict[str, object]) -> dict[str, datetime | None]:
    result = {}
    for endpoint, payload in raw.items():
        value = payload.get("receivedTime") if isinstance(payload, dict) else None
        try:
            result[endpoint] = (
                datetime.fromtimestamp(int(value) / 1000, UTC) if value is not None else None
            )
        except (TypeError, ValueError, OverflowError, OSError):
            result[endpoint] = None
    return result


def _fcdata_token(vault: Vault, user_id: str) -> str | None:
    session_finder = getattr(vault, "latest_authenticated_session_id", None)
    if not callable(session_finder):
        return None
    session_id = session_finder(user_id, ProviderService.FCDATA)
    if not isinstance(session_id, str) or not session_id:
        return None
    return vault.access_token(session_id, user_id, ProviderService.FCDATA)


async def _equity_valuation(
    portfolio, token: str, *, fcdata_token: str | None = None
) -> dict[str, object]:
    tickers = {position.ticker for position in portfolio.positions}
    quotes = await collect_ssi_quotes(
        token, tickers, stream_url=get_settings().ssi_stream_url, market_token=fcdata_token
    )
    overview: dict[str, Any] = enrich_provider_portfolio(
        portfolio,
        market_provider,
        price_overrides={ticker: quote.price for ticker, quote in quotes.items()},
        quote_metadata={ticker: quote.metadata() for ticker, quote in quotes.items()},
        allow_market_fallback=False,
    )
    warnings = list(overview.get("warnings", []))
    if not portfolio.ppmmr_available:
        warnings.append("ssi_ppmmr_unavailable")
    missing = sorted(tickers - quotes.keys())
    if missing:
        warnings.append("ssi_latest_close_unavailable:" + ",".join(missing))
    if any(quote.source == "ssi-securities-summary" for quote in quotes.values()):
        warnings.append("ssi_daily_summary_price_used")
    today = datetime.now(UTC).astimezone(timezone(timedelta(hours=7))).date()
    if any((today - quote.trading_date).days > 7 for quote in quotes.values()):
        warnings.append("ssi_quote_older_than_seven_days")
    overview["warnings"] = list(dict.fromkeys(warnings))
    return overview


@router.get("/overview")
def overview(
    response: Response,
    http_request: Request,
    as_of: datetime | None = Query(default=None),  # noqa: B008
    account_no: str | None = Query(default=None, max_length=64),
    portfolio_id: str | None = Query(default=None, max_length=36),
    x_user_id: str | None = Header(default=None),
) -> dict[str, object]:
    private_response_headers(response)
    if os.getenv("PORTFOLIO_DATA_MODE", "fixture").lower() == "database":
        try:
            return _decimal_wire(
                database_reader.overview(
                    get_private_user(http_request),
                    as_of=as_of,
                    account_no=account_no,
                    portfolio_id=portfolio_id,
                )
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except SQLAlchemyError as exc:
            raise HTTPException(status_code=503, detail="portfolio snapshot is not ready") from exc
    if get_settings().account_auth_enabled:
        get_private_user(http_request)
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
    response: Response,
    session_id: str = Query(min_length=1, max_length=64),
    vault: Vault = Depends(request_vault),  # noqa: B008
    user_id: str = Depends(get_private_user),  # noqa: B008
) -> list[SsiAccount]:
    """Discover SSI sub-accounts for an authenticated Trading session.

    The access token is resolved only on the server. The browser receives
    account identifiers and types, never the token or credential ciphertext.
    """
    if not get_settings().ssi_live_enabled:
        raise HTTPException(status_code=503, detail="SSI live mode is disabled")
    private_response_headers(response)
    require_trading_vault(vault)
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


@router.get("/chat/accounts")
async def portfolio_chat_accounts(
    request: Request,
    response: Response,
    vault: Vault = Depends(request_vault),  # noqa: B008
    user_id: str = Depends(get_private_user),  # noqa: B008
    db=Depends(get_db),  # noqa: B008
) -> dict:
    private_response_headers(response)
    if account_user_id(request, db) != user_id:
        raise HTTPException(401, "Đăng nhập Astro Fi để dùng danh mục.")
    session_id = vault.latest_authenticated_session_id(user_id, ProviderService.TRADING)
    if session_id:
        accounts = await ssi_accounts(response, session_id, vault, user_id)
        return {"source": "live", "accounts": [
            row for row in accounts if (row.account_type or "").upper() in {"CASH", "MARGIN"}
        ]}
    return {"source": "saved", "accounts": [
        SsiAccount(account_no=number) for number in saved_ssi_account_numbers(db, user_id)
    ]}


class PortfolioConsent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allowed: bool = Field(strict=True)


@router.get("/chat/consent", response_model=PortfolioConsent)
def portfolio_chat_consent(
    request: Request, user_id: str = Depends(get_private_user), db=Depends(get_db),  # noqa: B008
) -> PortfolioConsent:
    if account_user_id(request, db) != user_id:
        raise HTTPException(401, "Đăng nhập Astro Fi để quản lý quyền phân tích danh mục.")
    return PortfolioConsent(allowed=portfolio_ai_allowed(db, user_id))


@router.put("/chat/consent", response_model=PortfolioConsent)
def update_portfolio_chat_consent(
    body: PortfolioConsent,
    request: Request, user_id: str = Depends(get_private_user), db=Depends(get_db),  # noqa: B008
) -> PortfolioConsent:
    if account_user_id(request, db) != user_id:
        raise HTTPException(401, "Đăng nhập Astro Fi để quản lý quyền phân tích danh mục.")
    if request.headers.get("X-AstroFi-Expected-Account") != user_id:
        raise HTTPException(409, "Phiên đăng nhập đã thay đổi. Bạn mở lại hộp xác nhận.")
    set_portfolio_ai_consent(db, user_id, body.allowed)
    return body


def saved_ssi_account_numbers(db, user_id: str) -> list[str]:
    return list(db.scalars(
        select(PortfolioRecord.provider_account_no).where(
            PortfolioRecord.user_id == user_id,
            PortfolioRecord.provider_account_no.is_not(None),
            exists().where(
                PortfolioSnapshotRecord.portfolio_id == PortfolioRecord.id,
                PortfolioSnapshotRecord.as_of <= datetime.now(UTC),
            ),
        ).distinct().order_by(PortfolioRecord.provider_account_no)
    ))


@router.post("/import/ssi")
async def import_ssi_portfolio(
    request: SsiPortfolioImportRequest,
    response: Response,
    db=Depends(get_db),  # noqa: B008
    vault: Vault = Depends(request_vault),  # noqa: B008
    user_id: str = Depends(get_private_user),  # noqa: B008
) -> dict[str, object]:
    """Import one SSI account snapshot after a server-side live session.

    This route is deliberately disabled unless live mode is explicitly
    enabled. Fixture OTP sessions never expose an access token through the
    vault, preventing accidental requests with a fake token.
    """
    if not get_settings().ssi_live_enabled:
        raise HTTPException(status_code=503, detail="SSI live mode is disabled")
    private_response_headers(response)
    require_trading_vault(vault)
    access_token = vault.access_token(request.session_id, user_id, ProviderService.TRADING)
    if access_token is None:
        raise HTTPException(status_code=401, detail="authenticated Trading session is required")
    client = SsiTradingClient(access_token)
    stored = vault.get(user_id, ProviderService.TRADING)
    if stored is None:
        raise HTTPException(status_code=401, detail="Trading credentials are not configured")
    client_id = stored[1].consumer_id
    try:
        account = await _selected_account(client, request.account_no)
        if (account.account_type or "").upper() not in {"CASH", "MARGIN"}:
            raise ValueError(
                "Derivative snapshots need separate storage; equity import was not applied"
            )
        portfolio, raw_provider = await _read_combined_ssi_portfolio_with_raw(
            client, request.account_no, client_id
        )
        valuation = await _equity_valuation(
            portfolio, access_token, fcdata_token=_fcdata_token(vault, user_id)
        )
        snapshot_at = datetime.now(UTC)
        valuation.update(
            {
                "as_of": snapshot_at,
                "provider_received_at": _receipt_times(raw_provider),
                "realized_pnl": None,
            }
        )
        result = persist_provider_snapshot(
            db,
            user_id=user_id,
            portfolio=portfolio,
            market=market_provider,
            as_of=snapshot_at,
            valuation=valuation,
            portfolio_name=f"SSI Trading:{request.account_no}",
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
    user_id: str = Depends(get_private_user),  # noqa: B008
) -> dict[str, object]:
    """Return account-scoped provider facts and separately calculated values."""
    if not get_settings().ssi_live_enabled:
        raise HTTPException(status_code=503, detail="SSI live mode is disabled")
    private_response_headers(response)
    require_trading_vault(vault)
    token = vault.access_token(request.session_id, user_id, ProviderService.TRADING)
    stored = vault.get(user_id, ProviderService.TRADING)
    if token is None or stored is None:
        raise HTTPException(status_code=401, detail="authenticated Trading session is required")
    try:
        client = SsiTradingClient(token)
        account = await _selected_account(client, request.account_no)
        kind = (account.account_type or "").upper()
        provider_fields = {"account_balance": True, "positions": True, "ppmmr": False}
        overview: dict[str, Any]
        if kind == "DERIVATIVE":
            from app.contexts.portfolio.domain.derivative_models import (
                normalize_derivative_portfolio,
            )

            raw = await _read_ssi_payloads(
                client, request.account_no, stored[1].consumer_id, query_summary=False
            )
            overview = normalize_derivative_portfolio(
                raw, requested_account=request.account_no, position_scope="provider_detail"
            )
            provider_fields["ppmmr"] = overview.get("derivative", {}).get("ppmmr_available", False)
        elif kind in {"CASH", "MARGIN"}:
            portfolio, raw = await _read_combined_ssi_portfolio_with_raw(
                client, request.account_no, stored[1].consumer_id
            )
            overview = await _equity_valuation(
                portfolio, token, fcdata_token=_fcdata_token(vault, user_id)
            )
            provider_fields["ppmmr"] = portfolio.ppmmr_available
        else:
            raise ValueError("SSI account type is unsupported; no equity valuation was applied")
        collected_at = datetime.now(UTC)
        snapshot = {
            key: value
            for key, value in overview.items()
            if key not in {"provider", "account", "warnings"}
        }
        snapshot.update(
            {
                "as_of": collected_at,
                "collected_at": collected_at,
                "provider_received_at": _receipt_times(raw),
                "realized_pnl": None,
            }
        )
        warnings = list(overview.get("warnings", []))
        capture_result = None
        if not get_settings().account_auth_enabled and os.getenv(
            "SSI_CAPTURE_ENABLED", "false"
        ).lower() in {"1", "true", "yes", "on"}:
            try:
                capture_result = capture_ssi_snapshot(
                    account=request.account_no,
                    requested_account=request.account_no,
                    raw=raw,
                    normalized=snapshot,
                )
            except OSError:
                warnings.append("ssi_capture_storage_unavailable")
        holdings = snapshot.get("holdings", [])
        return _decimal_wire(
            {
                "provider": "ssi-trading",
                "account": request.account_no,
                "requested_account": request.account_no,
                "resolved_account": request.account_no,
                "account_type": account.account_type,
                "data_state": "derivative_account"
                if kind == "DERIVATIVE"
                else "positions_available"
                if holdings
                else "empty_account",
                "provider_fields": provider_fields,
                "snapshot": snapshot,
                "warnings": list(dict.fromkeys(warnings)),
                "capture": {
                    "capture_id": capture_result["capture_id"],
                    "comparison": capture_result["comparison"],
                }
                if capture_result
                else None,
            }
        )
    except HTTPException:
        raise
    except (LookupError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("SSI portfolio read failed (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="SSI portfolio read failed") from exc


@router.get("/sample")
def sample_portfolio(
    response: Response,
    case: SampleCase = "complete",
    user_id: str = Depends(get_private_user),  # noqa: B008
) -> dict[str, object]:
    private_response_headers(response)
    return _decimal_wire(sample_overview(case))


async def _analysis_overview(
    body: PortfolioAnalysisRequest,
    response: Response,
    vault: Vault,
    user_id: str,
) -> dict[str, Any]:
    if body.source == "sample":
        return sample_overview(body.sample_case)
    if body.source == "live":
        if not body.session_id or not body.account_no:
            raise HTTPException(
                status_code=422, detail="Chọn phiên SSI và tiểu khoản để phân tích."
            )
        return await ssi_live_overview(
            SsiLiveOverviewRequest(session_id=body.session_id, account_no=body.account_no),
            response,
            vault,
            user_id,
        )
    if not body.portfolio_id and not body.account_no:
        raise HTTPException(status_code=422, detail="Chọn bản lưu hoặc tiểu khoản để xem lại.")
    try:
        return database_reader.overview(
            user_id,
            portfolio_id=body.portfolio_id,
            account_no=body.account_no,
            as_of=body.as_of,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Bản lưu chưa có cho phiên hiện tại.") from exc
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Chưa đọc được bản lưu danh mục.") from exc


@router.post("/analysis")
async def portfolio_analysis(
    body: PortfolioAnalysisRequest,
    response: Response,
    vault: Vault = Depends(request_vault),  # noqa: B008
    user_id: str = Depends(get_private_user),  # noqa: B008
    db=Depends(get_db),  # noqa: B008
) -> dict[str, object]:
    """Analyze one owner-scoped snapshot; the model only interprets the question."""
    private_response_headers(response)
    source = await _analysis_overview(body, response, vault, user_id)
    analysis = analyze_portfolio(source)
    interpretation = None
    intents = body.intents
    scenario_request = body.scenario
    if body.question is not None:
        interpretation = await interpret_portfolio_question(
            body.question,
            user_id,
            previous_intent=body.previous_intent,
        )
        if interpretation.status == "ready":
            intents = interpretation.intents
            if "price_scenario" in intents:
                scenario_request = PortfolioScenarioRequest.model_validate(
                    interpretation.model_dump(include={"ticker", "change_percent"})
                )
        else:
            intents = []
            scenario_request = None
    scenario = None
    if scenario_request is not None:
        scenario = price_scenario(
            source,
            scenario_request.ticker,
            scenario_request.change_percent,
        )
    news = None
    if body.include_news or "news" in intents:
        try:
            now = datetime.now(UTC)
            start, end = holding_news_window(body.question, days=body.news_days, now=now)
            news = read_holding_news(
                db,
                source["snapshot"],
                now=now,
                window_start=start,
                window_end=end,
            )
        except ValueError as exc:
            news = {"status": "needs_clarification", "items": [], "message": str(exc)}
        except SQLAlchemyError:
            db.rollback()
            news = {
                "status": "unavailable",
                "items": [],
                "scope": "saved_news",
                "checked_at": datetime.now(UTC),
            }
    answer = render_portfolio_answer(analysis, intents, scenario)
    if interpretation is not None and interpretation.status != "ready":
        answer = interpretation.clarification or "Bạn chọn phần phân tích muốn xem bên dưới nhé."
    if news is not None:
        window_label = f"trong {body.news_days} ngày"
        if news.get("window_start") and news.get("window_end"):
            from zoneinfo import ZoneInfo

            local_zone = ZoneInfo("Asia/Ho_Chi_Minh")
            start_label = news["window_start"].astimezone(local_zone).strftime("%d/%m/%Y %H:%M")
            end_label = news["window_end"].astimezone(local_zone).strftime("%d/%m/%Y %H:%M")
            window_label = f"từ {start_label} đến {end_label} (giờ Việt Nam)"
        if news["status"] == "ready":
            answer += f"\n\nTìm được {len(news['items'])} tin đã lưu {window_label}."
        elif news["status"] == "empty":
            answer += f"\n\nChưa tìm thấy tin đã lưu của các mã đang nắm {window_label}."
        elif news["status"] == "needs_clarification":
            answer += "\n\n" + news["message"]
        else:
            answer += "\n\nChưa đọc được kho tin trong lượt này."
    return _decimal_wire(
        {
            "overview": source,
            "analysis": analysis,
            "interpretation": interpretation.model_dump(mode="json") if interpretation else None,
            "scenario": scenario,
            "news": news,
            "answer": answer.strip(),
        }
    )


def _capture_debug_allowed(internal_key: str | None) -> bool:
    """Require an explicit server-side key before exposing raw captures."""
    if get_settings().account_auth_enabled:
        return False
    configured = os.getenv("SSI_CAPTURE_DEBUG_API_KEY", "").strip()
    return bool(configured and internal_key and secrets.compare_digest(internal_key, configured))


@router.get("/ssi/captures")
def ssi_capture_list(x_internal_key: str | None = Header(default=None)) -> list[dict[str, object]]:
    if not _capture_debug_allowed(x_internal_key):
        raise HTTPException(status_code=404, detail="not found")
    return list_captures()


@router.get("/ssi/captures/{capture_id}")
def ssi_capture_detail(
    capture_id: str, x_internal_key: str | None = Header(default=None)
) -> dict[str, object]:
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
