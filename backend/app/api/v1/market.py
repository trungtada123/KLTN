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
from app.contexts.market.domain.models import Instrument
from app.contexts.market.application.service import calculate_technicals
from app.core.config import get_settings
from app.db.session import _session_factory

router = APIRouter(prefix="/market", tags=["market"])
Vault = InMemoryCredentialVault | SqlAlchemyCredentialVault
_SSI_OHLC_TIMEFRAMES = {"1m", "3m", "5m", "15m", "30m", "1h", "1d"}


@router.get("/ingestion-status")
def ingestion_status() -> dict[str, object]:
    """Report observed SSI coverage, without credentials or account data."""
    from sqlalchemy import func, select
    from app.api.v1.credentials import _global_fcdata_credentials
    from app.contexts.market.infrastructure.ssi_client import SsiContractError
    from app.db.models import MarketDataRevisionRecord, PriceBarRecord, QuoteEventRecord

    settings = get_settings()
    try:
        configured = _global_fcdata_credentials() is not None
    except SsiContractError:
        configured = False
    with _session_factory(settings.database_url)() as db:
        bars = db.scalar(select(func.count(PriceBarRecord.id)).join(
            MarketDataRevisionRecord,
            MarketDataRevisionRecord.id == PriceBarRecord.revision_id,
        ).where(MarketDataRevisionRecord.provider.like("ssi-fcdata%"))) or 0
        quotes = db.scalar(select(func.count(QuoteEventRecord.id)).where(
            QuoteEventRecord.provider.like("ssi-fcdata%")
        )) or 0
        last_quote = db.scalar(select(func.max(QuoteEventRecord.event_time)).where(
            QuoteEventRecord.provider.like("ssi-fcdata%")
        ))
    return {
        "provider": "ssi-fcdata",
        "protocol": settings.ssi_fcdata_protocol,
        "live_enabled": settings.ssi_live_enabled,
        "credentials_configured": configured,
        "status": "awaiting_credentials" if not configured else (
            "data_available" if bars and quotes else "awaiting_data"
        ),
        "history_bars": bars,
        "quote_events": quotes,
        "last_quote_event_at": last_quote,
        "fixture_fallback": False,
    }


def _persisted_ssi_quotes() -> dict[str, object] | None:
    """Use captured SSI trade updates; REST-only rows keep their own channel."""
    from sqlalchemy import func, select
    from zoneinfo import ZoneInfo
    from app.db.models import InstrumentRecord, PriceBarRecord, QuoteEventRecord, MarketDataRevisionRecord

    now = datetime.now(UTC)
    vn = ZoneInfo("Asia/Ho_Chi_Minh")
    with _session_factory(get_settings().database_url)() as db:
        ranked = select(QuoteEventRecord.id.label("id"), func.row_number().over(
            partition_by=QuoteEventRecord.instrument_id,
            order_by=(QuoteEventRecord.event_time.desc(), QuoteEventRecord.available_at.desc()),
        ).label("rank")).where(
            QuoteEventRecord.provider.like("ssi-fcdata%"),
            QuoteEventRecord.available_at <= now,
            QuoteEventRecord.event_time <= now,
        ).subquery()
        rows = db.execute(select(QuoteEventRecord, InstrumentRecord.ticker).join(
            ranked, ranked.c.id == QuoteEventRecord.id,
        ).join(InstrumentRecord, InstrumentRecord.id == QuoteEventRecord.instrument_id).where(
            ranked.c.rank == 1, InstrumentRecord.ticker.in_(POPULAR_SYMBOLS),
        )).all()
        if not rows:
            return None
        items = []
        for quote, ticker in rows:
            event_at = quote.event_time.replace(tzinfo=UTC) if quote.event_time.tzinfo is None else quote.event_time
            available_at = quote.available_at.replace(tzinfo=UTC) if quote.available_at.tzinfo is None else quote.available_at
            day = event_at.astimezone(vn).replace(hour=0, minute=0, second=0, microsecond=0)
            prior = db.scalar(select(PriceBarRecord.close).join(
                MarketDataRevisionRecord, MarketDataRevisionRecord.id == PriceBarRecord.revision_id,
            ).where(
                PriceBarRecord.instrument_id == quote.instrument_id,
                MarketDataRevisionRecord.provider.like("ssi-fcdata%"),
                MarketDataRevisionRecord.status == "published",
                PriceBarRecord.ts < day, PriceBarRecord.available_at <= now,
            ).order_by(PriceBarRecord.ts.desc(), PriceBarRecord.available_at.desc()).limit(1))
            items.append({
                "ticker": ticker, "price": float(quote.price), "volume": quote.volume,
                "change_pct": float((quote.price / prior - 1) * 100) if prior else None,
                "trading_date": event_at.astimezone(vn).date().isoformat(),
                "event_at": event_at, "available_at": available_at,
                "channel": quote.channel,
            })
        order = {symbol: index for index, symbol in enumerate(POPULAR_SYMBOLS)}
        items.sort(key=lambda item: order[item["ticker"]])
        return {
            "provider": "ssi-fcdata", "items": items, "as_of": max(item["available_at"] for item in items),
            "coverage": {"symbols": len(items), "requested_symbols": len(POPULAR_SYMBOLS)},
        }


def _fcdata_token(session_id: str, vault: Vault, user_id: str) -> str:
    if not get_settings().ssi_live_enabled:
        raise HTTPException(status_code=503, detail="SSI live mode is disabled")
    token = vault.access_token(session_id, user_id, ProviderService.FCDATA)
    if token is None:
        raise HTTPException(status_code=401, detail="authenticated FCData session is required")
    return token


def _build_provider():
    if os.getenv("MARKET_DATA_MODE", get_settings().market_data_mode).lower() == "database":
        settings = get_settings()
        return SqlAlchemyMarketDataProvider(
            lambda: _session_factory(settings.database_url)(),
            snapshot_id=os.getenv("MARKET_DATA_SNAPSHOT_ID") or None,
        )
    return FixtureMarketDataProvider()


provider = _build_provider()
service = MarketService(provider)


def _ensure_market_provider() -> None:
    """Validate the selected market mode without hiding the explicit fixture.

    SSI live authentication and fixture market snapshots are independent
    capabilities. During development the project intentionally uses
    ``MARKET_DATA_MODE=fixture`` while Trading/FCData live integration is
    enabled, so do not turn the configured fixture into a misleading 503.
    """
    if os.getenv("MARKET_DATA_MODE", get_settings().market_data_mode).lower() == "live" and provider.provider_name == "fixture":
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
        client = SsiFcDataClient(token)
        try:
            payload = await client.securities_by_board(board.upper())
            instruments = normalize_securities_summary(payload)
        except Exception:
            # Some FCData entitlements expose securitiesSummary but not the
            # board catalogue. Build metadata only from symbols that SSI
            # actually answers for; never substitute fixture rows.
            end = datetime.now(UTC)
            start = end - timedelta(days=10)

            async def one(symbol: str) -> Instrument | None:
                try:
                    summary = await client.securities_summary(symbol, start, end)
                    rows = normalize_daily_summary(summary, ticker=symbol)
                    if not rows:
                        return None
                    return Instrument(
                        ticker=symbol,
                        exchange=board.upper(),
                        company_name=POPULAR_COMPANY_NAMES.get(symbol, symbol),
                        sector=POPULAR_SECTORS.get(symbol, "Unknown"),
                    )
                except Exception:
                    return None

            instruments = [item for item in await asyncio.gather(*(one(s) for s in POPULAR_SYMBOLS)) if item]
        by_ticker = {item.ticker: item for item in instruments}
        ordered = [by_ticker[ticker] for ticker in POPULAR_SYMBOLS if ticker in by_ticker]
        instruments = ordered
    except SsiPayloadError as exc:
        raise HTTPException(status_code=502, detail="SSI securities response is invalid") from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="SSI securities request failed") from exc
    if not instruments:
        raise HTTPException(status_code=502, detail="SSI returned no configured equity symbols")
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
    # The background worker owns the stream; browsers read its latest captured
    # updates instead of issuing fifty upstream REST requests on every refresh.
    try:
        captured = _persisted_ssi_quotes()
    except SQLAlchemyError:
        captured = None
    if captured is not None:
        return captured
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
    if not results:
        raise HTTPException(status_code=502, detail="SSI returned no market quotes")
    return {"provider": "ssi-fcdata", "items": results, "as_of": end}


@router.get("/ssi/asset/{ticker}")
async def ssi_asset(
    ticker: str,
    session_id: str = Query(min_length=1, max_length=64),
    # Keep the default within the range currently allowed by the SSI
    # entitlement. Larger ranges can return 503 even when the symbol exists.
    days: int = Query(default=1000, ge=20, le=12000),
    vault: Vault = Depends(request_vault),  # noqa: B008
    x_user_id: str | None = Header(default=None),
) -> dict[str, object]:
    """Return SSI daily history plus deterministic indicators from that history."""
    token = _fcdata_token(session_id, vault, x_user_id or "demo-user")
    symbol = ticker.strip().upper()
    end = datetime.now(UTC)
    start = end - timedelta(days=days + 30)
    client = SsiFcDataClient(token)
    bars = []
    try:
        # OHLC is the authoritative chart contract. securitiesSummary is a
        # daily quote summary and may omit or rename one of the four prices.
        bars = normalize_ohlc(
            await client.ohlc(symbol, start, end, "1d"),
            ticker=symbol,
            available_at=end,
        )
    except Exception:
        # Some accounts are entitled to securitiesSummary but not /data/ohlc.
        # Keep that fallback strict: incomplete rows must never become zeroes.
        try:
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
            normalized_rows = [
                {**row, "tradingDate": row.get("trading_date")}
                for row in unique.values()
            ]
            bars = normalize_ohlc(
                {"data": normalized_rows},
                ticker=symbol,
                available_at=end,
            )
        except Exception as exc:
            raise HTTPException(status_code=503, detail="SSI asset history request failed") from exc

    ordered = sorted(bars, key=lambda bar: bar.timestamp)
    if not ordered:
        raise HTTPException(status_code=502, detail="SSI asset response has no close prices")

    technicals = calculate_technicals(ordered)
    history = [
        {
            "symbol": bar.ticker,
            "trading_date": bar.timestamp.strftime("%Y-%m-%d"),
            "open": str(bar.open),
            "high": str(bar.high),
            "low": str(bar.low),
            "close": str(bar.close),
            "volume": str(bar.volume),
        }
        for bar in ordered
    ]
    closes = [float(bar.close) for bar in ordered]
    latest = ordered[-1]
    previous = ordered[-2] if len(ordered) > 1 else None

    return {
        "provider": "ssi-fcdata",
        "ticker": symbol,
        "history": history,
        "technicals": {
            "sma20": technicals.sma20,
            "sma50": technicals.sma50,
            "sma200": technicals.sma200,
            "rsi14": technicals.rsi14,
            "macd": technicals.macd,
            "signal": technicals.signal,
            "return_1d": technicals.return_1d,
            "volatility20": technicals.volatility20,
            "return_period": closes[-1] / closes[0] - 1 if len(closes) > 1 else 0,
        },
        "latest": latest,
        "change": latest.close - previous.close if previous else None,
        "change_pct": ((latest.close / previous.close - 1) * 100) if previous else None,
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
        if isinstance(payload, dict) and payload.get("code") == 204 and payload.get("data") == []:
            bars = []
        else:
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
        events = [provider.latest(item["ticker"]) for item in result["items"]]
        result["freshness"] = max((event.available_at for event in events), default=None)
        result["events"] = [asdict(event) for event in events]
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
