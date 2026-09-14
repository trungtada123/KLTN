import asyncio
import os
from dataclasses import asdict
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy.exc import SQLAlchemyError

from app.api.v1.credentials import request_vault
from app.contexts.identity.application.credential_vault import (
    InMemoryCredentialVault,
    ProviderService,
    SqlAlchemyCredentialVault,
)
from app.contexts.market.application.service import MarketService
from app.contexts.market.domain.popular_symbols import (
    POPULAR_COMPANY_NAMES,
    POPULAR_SECTORS,
    POPULAR_SYMBOLS,
)
from app.contexts.market.infrastructure.fixture_provider import FixtureMarketDataProvider
from app.contexts.market.infrastructure.sqlalchemy_provider import SqlAlchemyMarketDataProvider
from app.contexts.market.infrastructure.ssi_client import SsiFcDataClient
from app.contexts.market.infrastructure.ssi_normalizers import (
    SsiPayloadError,
    normalize_daily_summary,
    normalize_master_data,
    normalize_ohlc,
    normalize_securities_summary,
)
from app.core.config import get_settings
from app.db.session import _session_factory

router = APIRouter(prefix="/market", tags=["market"])
Vault = InMemoryCredentialVault | SqlAlchemyCredentialVault
_SSI_OHLC_TIMEFRAMES = {"1m", "3m", "5m", "15m", "30m", "1h", "1d"}


def _fcdata_token(session_id: str, vault: Vault, user_id: str) -> str:
    if not get_settings().ssi_live_enabled:
        raise HTTPException(status_code=503, detail="SSI live mode is disabled")
    token = vault.access_token(session_id, user_id, ProviderService.FCDATA)
    if token is None:
        raise HTTPException(status_code=401, detail="authenticated FCData session is required")
    return token


def _build_provider():
    if os.getenv("MARKET_DATA_MODE", "fixture").lower() == "database":
        settings = get_settings()
        return SqlAlchemyMarketDataProvider(
            lambda: _session_factory(settings.database_url)(),
            snapshot_id=os.getenv("MARKET_DATA_SNAPSHOT_ID") or None,
        )
    return FixtureMarketDataProvider()


provider = _build_provider()
service = MarketService(provider)


def _ensure_market_provider() -> None:
    """Never present fixture rows as SSI data when live mode is requested."""
    if get_settings().ssi_live_enabled and provider.provider_name == "fixture":
        raise HTTPException(
            status_code=503,
            detail="SSI live market ingestion is not configured; refusing fixture fallback",
        )


@router.get("/ssi/securities")
async def ssi_securities(
    session_id: str = Query(min_length=1, max_length=64),
    board: str = Query(default="HOSE", min_length=2, max_length=8),
    vault: Vault = Depends(request_vault),  # noqa: B008
    x_user_id: str | None = Header(default=None),
) -> dict[str, object]:
    """Return normalized SSI instrument metadata; credentials stay server-side."""
    token = _fcdata_token(session_id, vault, x_user_id or "demo-user")
    try:
        payload = await SsiFcDataClient(token).securities_by_board(board.upper())
        instruments = normalize_securities_summary(payload)
        by_ticker = {item.ticker: item for item in instruments}
        ordered = [by_ticker[ticker] for ticker in POPULAR_SYMBOLS if ticker in by_ticker]
        # Never fall back to the provider's first N rows: that list can contain
        # warrants or derivatives and would violate the application's equity
        # universe contract.  A partial allow-list is an explicit upstream
        # data/entitlement failure instead of silently showing the wrong assets.
        if len(ordered) != len(POPULAR_SYMBOLS):
            missing = [ticker for ticker in POPULAR_SYMBOLS if ticker not in by_ticker]
            raise HTTPException(
                status_code=502,
                detail=(
                    "SSI securities response is missing configured symbols: "
                    + ", ".join(missing)
                ),
            )
        instruments = ordered
    except SsiPayloadError as exc:
        raise HTTPException(status_code=502, detail="SSI securities response is invalid") from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="SSI securities request failed") from exc
    return {
        "provider": "ssi-fcdata",
        "board": board.upper(),
        "items": [
            {
                "ticker": item.ticker,
                "exchange": item.exchange,
                "company_name": POPULAR_COMPANY_NAMES.get(item.ticker, item.company_name),
                "sector": POPULAR_SECTORS.get(item.ticker, item.sector),
            }
            for item in instruments
        ],
    }


@router.get("/ssi/master-data")
async def ssi_master_data(
    session_id: str = Query(min_length=1, max_length=64),
    start: datetime | None = Query(default=None),  # noqa: B008
    end: datetime | None = Query(default=None),  # noqa: B008
    page_index: int = Query(default=1, ge=1, le=1000),
    page_size: int = Query(default=1000, ge=1, le=1000),
    vault: Vault = Depends(request_vault),  # noqa: B008
    x_user_id: str | None = Header(default=None),
) -> dict[str, object]:
    """Expose normalized SSI master data without leaking the raw token."""
    token = _fcdata_token(session_id, vault, x_user_id or "demo-user")
    if start is not None and end is not None and end < start:
        raise HTTPException(status_code=422, detail="end must not be before start")
    try:
        payload = await SsiFcDataClient(token).master_data(
            start=start, end=end, page_index=page_index, page_size=page_size
        )
        data = normalize_master_data(payload)
    except SsiPayloadError as exc:
        raise HTTPException(status_code=502, detail="SSI master data response is invalid") from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="SSI master data request failed") from exc
    return {
        "provider": "ssi-fcdata",
        "page_index": page_index,
        "page_size": page_size,
        "data": data,
    }


@router.get("/ssi/securities-summary")
async def ssi_securities_summary(
    session_id: str = Query(min_length=1, max_length=64),
    symbol: str = Query(min_length=1, max_length=16),
    start: datetime = Query(),  # noqa: B008
    end: datetime = Query(),  # noqa: B008
    vault: Vault = Depends(request_vault),  # noqa: B008
    x_user_id: str | None = Header(default=None),
) -> dict[str, object]:
    """Read FCData summary through a server-side authenticated session."""
    token = _fcdata_token(session_id, vault, x_user_id or "demo-user")
    if end < start:
        raise HTTPException(status_code=422, detail="end must not be before start")
    try:
        payload = await SsiFcDataClient(token).securities_summary(symbol, start, end)
        data = normalize_daily_summary(payload, ticker=symbol)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="SSI market data request failed") from exc
    return {
        "provider": "ssi-fcdata",
        "symbol": symbol.upper(),
        "from": start,
        "to": end,
        "data": data,
    }


@router.get("/ssi/quotes")
async def ssi_quotes(
    session_id: str = Query(min_length=1, max_length=64),
    vault: Vault = Depends(request_vault),  # noqa: B008
    x_user_id: str | None = Header(default=None),
) -> dict[str, object]:
    """Fetch the current daily summary for the pinned 50-symbol universe."""
    token = _fcdata_token(session_id, vault, x_user_id or "demo-user")
    symbols = list(POPULAR_SYMBOLS)
    end = datetime.now(UTC)
    start = end - timedelta(days=10)
    client = SsiFcDataClient(token)
    semaphore = asyncio.Semaphore(5)

    async def fetch(symbol: str) -> dict[str, object] | None:
        async with semaphore:
            for attempt in range(3):
                try:
                    payload = await client.securities_summary(symbol, start, end)
                    rows = normalize_daily_summary(payload, ticker=symbol)
                    row = max(rows, key=lambda value: str(value.get("trading_date", "")))
                    return {
                        "ticker": symbol,
                        "price": float(row.get("close", 0)),
                        "change_pct": float(row.get("price_change_percentage", 0)),
                        "volume": float(row.get("volume", 0) or 0),
                        "trading_date": row["trading_date"],
                    }
                except Exception:
                    if attempt < 2:
                        await asyncio.sleep(0.25 * (attempt + 1))
            return None

    fetched = await asyncio.gather(*(fetch(symbol) for symbol in symbols))
    results = [item for item in fetched if item]
    if len(results) != len(symbols):
        returned = {str(item["ticker"]) for item in results}
        missing = [symbol for symbol in symbols if symbol not in returned]
        raise HTTPException(
            status_code=502,
            detail=(
                "SSI quote response is incomplete; missing configured symbols: "
                + ", ".join(missing)
            ),
        )
    return {"provider": "ssi-fcdata", "items": results, "as_of": end}


@router.get("/ssi/asset/{ticker}")
async def ssi_asset(
    ticker: str,
    session_id: str = Query(min_length=1, max_length=64),
    # SSI securitiesSummary accepts a date range. A large default requests
    # the full available history; callers may lower it for faster charts.
    days: int = Query(default=10000, ge=20, le=12000),
    vault: Vault = Depends(request_vault),  # noqa: B008
    x_user_id: str | None = Header(default=None),
) -> dict[str, object]:
    """Return SSI daily history plus deterministic indicators from that history."""
    token = _fcdata_token(session_id, vault, x_user_id or "demo-user")
    symbol = ticker.strip().upper()
    end = datetime.now(UTC)
    start = end - timedelta(days=days + 30)
    try:
        client = SsiFcDataClient(token)
        # securitiesSummary defaults to 10 rows. Walk SSI's documented
        # pageIndex/pageSize contract and deduplicate by trading date.
        rows: list[dict[str, object]] = []
        for page_index in range(1, 13):
            payload = await client.securities_summary(
                symbol, start, end, page_index=page_index, page_size=1000
            )
            page = normalize_daily_summary(payload, ticker=symbol)
            rows.extend(page)
            if len(page) < 1000:
                break
        unique = {str(row.get("trading_date")): row for row in rows}
        rows = list(unique.values())
    except Exception as exc:
        raise HTTPException(status_code=503, detail="SSI asset history request failed") from exc
    def summary_date(row: dict[str, object]) -> datetime:
        raw = str(row.get("trading_date", ""))
        for pattern in ("%Y/%m/%d", "%Y-%m-%d"):
            try:
                return datetime.strptime(raw, pattern).replace(tzinfo=UTC)
            except ValueError:
                continue
        return datetime.min.replace(tzinfo=UTC)

    ordered = sorted(rows, key=summary_date)
    closes = [float(row["close"]) for row in ordered if row.get("close") is not None]
    if not closes:
        raise HTTPException(status_code=502, detail="SSI asset response has no close prices")

    def sma(period: int) -> float | None:
        return sum(closes[-period:]) / period if len(closes) >= period else None

    return {
        "provider": "ssi-fcdata",
        "ticker": symbol,
        "history": ordered,
        "technicals": {
            "sma20": sma(20),
            "sma50": sma(50),
            "sma200": sma(200),
            "return_period": closes[-1] / closes[0] - 1 if len(closes) > 1 else 0,
        },
        "fundamentals": None,
        "coverage": {
            "price_history": "ssi_fcdata",
            "realtime_quote": "ssi_fcdata_polling",
            "technicals": "calculated_from_ssi_ohlcv",
            "fundamentals": "unavailable_without_verified_ssi_contract",
            "advanced": "unavailable_without_verified_ssi_contract",
        },
        "fundamentals_note": (
            "SSI fundamentals contract chưa được xác minh; không dựng dữ liệu giả."
        ),
        "as_of": end,
    }


@router.get("/ssi/ohlc")
async def ssi_ohlc(
    session_id: str = Query(min_length=1, max_length=64),
    ticker: str = Query(min_length=1, max_length=16),
    start: datetime = Query(),  # noqa: B008
    end: datetime = Query(),  # noqa: B008
    timeframe: str = Query(default="1d", min_length=1, max_length=8),
    vault: Vault = Depends(request_vault),  # noqa: B008
    x_user_id: str | None = Header(default=None),
) -> dict[str, object]:
    """Return normalized historical bars from an authenticated FCData session."""
    token = _fcdata_token(session_id, vault, x_user_id or "demo-user")
    if end < start:
        raise HTTPException(status_code=422, detail="end must not be before start")
    normalized_timeframe = timeframe.lower()
    if normalized_timeframe not in _SSI_OHLC_TIMEFRAMES:
        raise HTTPException(
            status_code=422,
            detail="timeframe must be one of 1m, 3m, 5m, 15m, 30m, 1h, 1d",
        )
    try:
        client = SsiFcDataClient(token)
        payload = await client.ohlc(ticker, start, end, normalized_timeframe)
        bars = normalize_ohlc(payload, ticker=ticker, available_at=datetime.now(UTC))
    except SsiPayloadError as exc:
        raise HTTPException(status_code=502, detail="SSI OHLC response is invalid") from exc
    except Exception as exc:
        # Some FCData credentials are entitled to securitiesSummary but not
        # the separate OHLC resource.  For daily charts, use that official
        # daily contract as a transparent provider fallback; never synthesize
        # bars and never apply this fallback to intraday timeframes.
        if normalized_timeframe != "1d":
            raise HTTPException(status_code=503, detail="SSI market data request failed") from exc
        try:
            summary = await SsiFcDataClient(token).securities_summary(ticker, start, end)
            rows = normalize_daily_summary(summary, ticker=ticker)
            available_at = datetime.now(UTC)
            bars = []
            for row in rows:
                trading_date = str(row.get("trading_date", ""))
                try:
                    timestamp = datetime.strptime(trading_date, "%Y/%m/%d").replace(tzinfo=UTC)
                except ValueError:
                    timestamp = datetime.fromisoformat(trading_date.replace("Z", "+00:00"))
                bars.append(
                    {
                        "timestamp": timestamp,
                        "open": row.get("open"),
                        "high": row.get("high"),
                        "low": row.get("low"),
                        "close": row.get("close"),
                        "volume": row.get("volume", 0),
                        "available_at": available_at,
                    }
                )
        except Exception as fallback_exc:
            raise HTTPException(
                status_code=503, detail="SSI market data request failed"
            ) from fallback_exc
    return {
        "provider": "ssi-fcdata",
        "ticker": ticker.upper(),
        "timeframe": normalized_timeframe,
        "bars": [
            bar if isinstance(bar, dict) else {
                "timestamp": bar.timestamp,
                "open": bar.open,
                "high": bar.high,
                "low": bar.low,
                "close": bar.close,
                "volume": bar.volume,
                "available_at": bar.available_at,
            }
            for bar in bars
        ],
    }


@router.get("/ssi/indexes")
async def ssi_indexes(
    session_id: str = Query(min_length=1, max_length=64),
    board: str | None = Query(default=None, min_length=2, max_length=8),
    vault: Vault = Depends(request_vault),  # noqa: B008
    x_user_id: str | None = Header(default=None),
) -> dict[str, object]:
    token = _fcdata_token(session_id, vault, x_user_id or "demo-user")
    try:
        payload = await SsiFcDataClient(token).index_list(board=board)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="SSI index list request failed") from exc
    return {"provider": "ssi-fcdata", "board": board.upper() if board else None, "data": payload}


@router.get("/ssi/index-summary")
async def ssi_index_summary(
    session_id: str = Query(min_length=1, max_length=64),
    index: str | None = Query(default=None, min_length=1, max_length=16),
    board: str | None = Query(default=None, min_length=2, max_length=8),
    trading_date: datetime | None = Query(default=None),  # noqa: B008
    vault: Vault = Depends(request_vault),  # noqa: B008
    x_user_id: str | None = Header(default=None),
) -> dict[str, object]:
    if bool(index) == bool(board):
        raise HTTPException(status_code=422, detail="provide exactly one of index or board")
    token = _fcdata_token(session_id, vault, x_user_id or "demo-user")
    try:
        payload = await SsiFcDataClient(token).index_summary(
            index=index, board=board, trading_date=trading_date
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="SSI index summary request failed") from exc
    return {"provider": "ssi-fcdata", "index": index, "board": board, "data": payload}


@router.get("/universe")
def universe() -> dict[str, object]:
    try:
        _ensure_market_provider()
        return service.universe()
    except (LookupError, IndexError, SQLAlchemyError) as exc:
        raise HTTPException(status_code=503, detail="market snapshot is not ready") from exc


@router.get("/quotes")
def quotes() -> dict[str, object]:
    try:
        _ensure_market_provider()
        result = service.universe()
        result["channel"] = (
            "realtime_fixture" if provider.provider_name == "fixture" else "realtime"
        )
        result["freshness"] = provider.as_of
        result["events"] = [asdict(provider.latest(item["ticker"])) for item in result["items"]]
        return result
    except (LookupError, IndexError, SQLAlchemyError) as exc:
        raise HTTPException(status_code=503, detail="market snapshot is not ready") from exc


@router.get("/{ticker}/history")
def history(
    ticker: str,
    start: datetime | None = Query(default=None),  # noqa: B008
    end: datetime | None = Query(default=None),  # noqa: B008
) -> dict[str, object]:
    try:
        _ensure_market_provider()
        return service.history(ticker, start, end)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="ticker is not in the active universe") from exc
    except (LookupError, IndexError, SQLAlchemyError) as exc:
        raise HTTPException(status_code=503, detail="market snapshot is not ready") from exc


@router.get("/{ticker}")
def detail(ticker: str) -> dict[str, object]:
    try:
        _ensure_market_provider()
        return service.detail(ticker)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="ticker is not in the active universe") from exc
    except (LookupError, IndexError, SQLAlchemyError) as exc:
        raise HTTPException(status_code=503, detail="market snapshot is not ready") from exc
