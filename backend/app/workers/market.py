"""SSI v3/v2 historical ingestion and authenticated market-stream worker.

This worker uses only SSI data. Historical bars come from the configured SSI
REST contract; v3 streaming requires a matching, unexpired OTP-authenticated
session. Missing credentials keep the worker idle and never activate fixtures.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import tempfile
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.contexts.identity.application.credential_vault import (
    CredentialCipher,
    ProviderService,
    SqlAlchemyCredentialVault,
    SsiCredentials,
    credential_fingerprint,
)
from app.contexts.market.application.service import calculate_technicals
from app.contexts.market.application.technical_series import technical_series
from app.contexts.market.application.etl_runs import begin_run, finish_run
from app.contexts.market.application.snapshots import publish_market_snapshot
from app.contexts.market.domain.models import PriceBar, QuoteEvent
from app.contexts.market.domain.popular_symbols import POPULAR_SYMBOLS
from app.contexts.market.infrastructure.ssi_client import (
    SsiApiCredentialMapping,
    SsiAuthClient,
    SsiContractError,
    SsiEndpointMap,
    extract_token_expiry,
    extract_token_response,
)
from app.contexts.market.infrastructure.ssi_normalizers import (
    SsiPayloadError,
    normalize_ohlc,
)
from app.contexts.market.infrastructure.ssi_v2_client import (
    DEFAULT_BASE_URL,
    SsiV2FcDataClient,
    SsiV2HttpError,
    SsiV2UnsupportedError,
)
from app.contexts.market.infrastructure.ssi_v3_market import (
    SsiV3MarketContractError,
    SsiV3MarketDataAdapter,
)
from app.core.config import Settings
from app.db.models import (
    DatasetSnapshotRecord,
    InstrumentRecord,
    MarketDataRevisionRecord,
    MarketFeatureBuildRecord,
    MarketFeatureRecord,
    MarketEtlRunRecord,
    PriceBarRecord,
    ProviderAuthSessionRecord,
    ProviderCredentialRecord,
    QuoteEventRecord,
    UniverseMembershipRecord,
    UniverseVersionRecord,
)

logger = logging.getLogger(__name__)
_VN = ZoneInfo("Asia/Ho_Chi_Minh")
_PROVIDER = "ssi-fcdata-v2"
_V3_PROVIDER = "ssi-fcdata-v3"
_FEATURE_SET_VERSION = "technical-v1"
_FEATURE_CONFIG_HASH = hashlib.sha256(
    json.dumps({"feature_set_version": _FEATURE_SET_VERSION}, sort_keys=True).encode()
).hexdigest()
_DEFAULT_STATUS_PATH = Path(__file__).resolve().parents[3] / ".runtime" / "ssi-market-status.json"


class MarketWorkerConfigurationError(RuntimeError):
    """SSI worker is disabled or not configured for the verified protocol."""


class MarketWorkerCredentialsMissing(MarketWorkerConfigurationError):
    """The system-level SSI FCData ConsumerID pair has not been configured."""


class MarketWorkerDataError(RuntimeError):
    """SSI data could not be normalized or persisted as a complete fact."""


def _content_hash(value: object) -> str:
    canonical = json.dumps(value, default=str, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _status_path(value: str | Path | None) -> Path:
    if value is None:
        return _DEFAULT_STATUS_PATH
    path = Path(value)
    return path if path.is_absolute() else Path(__file__).resolve().parents[3] / path


def _write_status(path: Path, status: dict[str, Any]) -> None:
    """Atomically replace the local operational status file; never write credentials."""
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(status, ensure_ascii=False, sort_keys=True, default=str) + "\n"
    temporary: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f"{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temporary = stream.name
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)


def _protocol(settings: Settings) -> str:
    value = str(getattr(settings, "ssi_fcdata_protocol", "v3")).strip().lower()
    if value in {"legacy_v2", "v2"}:
        return "v2"
    if value == "v3":
        return value
    raise MarketWorkerConfigurationError("SSI_FCDATA_PROTOCOL must be v3 or v2.")


def _provider(protocol: str) -> str:
    return _V3_PROVIDER if protocol == "v3" else _PROVIDER


def _base_status(
    *,
    state: str,
    tickers: list[str],
    now: datetime | None = None,
    protocol: str = "v2",
) -> dict[str, Any]:
    normalized_protocol = "v2" if protocol in {"legacy_v2", "v2"} else protocol
    return {
        "provider": _provider(normalized_protocol),
        "protocol": normalized_protocol,
        "state": state,
        "updated_at": (now or datetime.now(UTC)).isoformat(),
        "supported_tickers": tickers,
        "requested_ticker_count": len(tickers),
        "history_days": None,
        "history_bars": 0,
        "history_revision_id": None,
        "dataset_snapshot_id": None,
        "failed_tickers": [],
        "quote_events_inserted": 0,
        "stream_events_inserted": 0,
        "latest_quote_event_at": None,
        "latest_quote_received_at": None,
        "last_error": None,
        "fixture_fallback": False,
        "realtime_state": "not_started",
    }


def _safe_error(error: Exception) -> str:
    if isinstance(error, MarketWorkerCredentialsMissing):
        return str(error)
    if isinstance(error, MarketWorkerConfigurationError):
        return str(error)
    if isinstance(error, SsiV2HttpError):
        return f"SSI FCData v2 returned HTTP {error.status_code}."
    if isinstance(error, httpx.HTTPStatusError):
        return f"SSI returned HTTP {error.response.status_code}."
    if isinstance(error, SsiV3MarketContractError):
        return str(error)
    if isinstance(error, SsiContractError):
        return "SSI v3 authentication response did not match its documented contract."
    if isinstance(error, SsiPayloadError):
        return "SSI FCData response did not match the expected market data fields."
    if isinstance(error, SQLAlchemyError):
        return "Market database is unavailable or its migrations are not current."
    if isinstance(error, httpx.RequestError):
        return "SSI FCData network request failed."
    if isinstance(error, SsiV2UnsupportedError):
        return str(error)
    if isinstance(error, ValueError):
        return str(error)
    # Keep exception messages out of the status file. HTTP/driver exceptions can
    # include request URLs and local configuration details.
    return f"{type(error).__name__} while syncing SSI FCData."


def _fresh_settings() -> Settings:
    # Do not use get_settings(): its lru_cache would hide new credentials added
    # to the ignored repository .env while this worker is waiting.
    return Settings()


def _quality_reason(error: Exception) -> str:
    """Emit a bounded reason code, never raw provider/HTTP/credential text."""
    message = str(error).lower()
    for fragment, code in (
        ('not finite', 'non_finite_number'),
        ('missing', 'missing_required_field'),
        ('malformed row', 'malformed_row'),
        ('conflicting duplicate', 'conflicting_duplicate'),
        ('future data', 'future_timestamp'),
        ('outside the requested range', 'out_of_range'),
        ('different symbol', 'wrong_symbol'),
        ('different ticker', 'wrong_symbol'),
        ('no rows', 'empty_history'),
        ('no daily history', 'empty_history'),
        ('pagination', 'invalid_pagination'),
        ('ohlc range', 'invalid_ohlc'),
        ('volume', 'invalid_volume'),
        ('not numeric', 'invalid_numeric'),
    ):
        if fragment in message:
            return code
    return 'provider_timeout' if isinstance(error, (TimeoutError, httpx.TimeoutException)) else 'source_error'


def _credentials(settings: Settings) -> tuple[str, str]:
    protocol = _protocol(settings)
    if not settings.ssi_live_enabled:
        raise MarketWorkerConfigurationError("Set SSI_LIVE_ENABLED=true to start SSI ingestion.")
    if protocol == "v3":
        api_key = str(getattr(settings, "ssi_fcdata_api_key", "")).strip()
        api_secret = str(getattr(settings, "ssi_fcdata_api_secret", "")).strip()
        if not api_key or not api_secret:
            raise MarketWorkerCredentialsMissing("SSI v3 API Key/API Secret are not configured.")
        return api_key, api_secret
    consumer_id = str(getattr(settings, "ssi_fcdata_consumer_id", "")).strip()
    consumer_secret = str(getattr(settings, "ssi_fcdata_consumer_secret", "")).strip()
    if not consumer_id or not consumer_secret:
        raise MarketWorkerCredentialsMissing("SSI v2 ConsumerID/ConsumerSecret are not configured.")
    return consumer_id, consumer_secret


async def _issue_token(settings: Settings | None = None) -> tuple[Settings, str]:
    current = settings or _fresh_settings()
    api_id, api_secret = _credentials(current)
    if _protocol(current) == "v2":
        payload = await SsiV2FcDataClient.issue_token(
            api_id,
            api_secret,
            base_url=str(getattr(current, "ssi_fcdata_base_url", DEFAULT_BASE_URL)),
        )
        token = payload.get("data", {}).get("accessToken")
        if not isinstance(token, str) or not token:
            raise MarketWorkerDataError("SSI FCData v2 did not return an access token.")
        return current, token

    credentials = SsiCredentials(
        consumer_id=str(getattr(current, "ssi_fcdata_consumer_id", "")).strip(),
        consumer_secret=str(getattr(current, "ssi_fcdata_consumer_secret", "")).strip(),
        public_key=str(getattr(current, "ssi_fcdata_public_key", "")).strip(),
        private_key=str(getattr(current, "ssi_fcdata_private_key", "")).strip(),
        api_key=api_id,
        api_secret=api_secret,
    )
    endpoints = SsiEndpointMap(
        api_base_url=str(getattr(current, "ssi_api_base_url", "https://api.ssi.com.vn"))
    )
    payload = await SsiAuthClient(endpoints).issue_token(
        credentials, mapping=SsiApiCredentialMapping.documented_contract()
    )
    try:
        token, _refresh = extract_token_response(payload)
    except SsiContractError as exc:
        raise MarketWorkerDataError("SSI v3 did not return a market-data access token.") from exc
    return current, token


def _new_market_client(protocol: str, settings: Settings, token: str) -> Any:
    if protocol == "v2":
        return SsiV2FcDataClient(
            token,
            base_url=str(getattr(settings, "ssi_fcdata_base_url", DEFAULT_BASE_URL)),
        )
    return SsiV3MarketDataAdapter(
        token,
        base_url=str(getattr(settings, "ssi_api_base_url", "https://api.ssi.com.vn")),
    )


def _settings_trading_credentials(settings: Settings) -> SsiCredentials:
    return SsiCredentials(
        consumer_id=str(getattr(settings, "ssi_fcdata_consumer_id", "")).strip(),
        consumer_secret=str(getattr(settings, "ssi_fcdata_consumer_secret", "")).strip(),
        public_key=str(getattr(settings, "ssi_fcdata_public_key", "")).strip(),
        private_key=str(getattr(settings, "ssi_fcdata_private_key", "")).strip(),
        api_key=str(getattr(settings, "ssi_fcdata_api_key", "")).strip() or None,
        api_secret=str(getattr(settings, "ssi_fcdata_api_secret", "")).strip() or None,
    )


def _otp_session_secret(
    engine: Any,
    settings: Settings,
    *,
    user_id: str = "demo-user",
) -> tuple[str | None, str | None, str | None]:
    """Read matching encrypted access/refresh tokens without returning records."""
    key = str(getattr(settings, "credential_encryption_key", "")).strip()
    if not key:
        return None, None, None
    configured = _settings_trading_credentials(settings)
    fingerprint = credential_fingerprint(configured)
    try:
        with Session(engine, autoflush=False, expire_on_commit=False) as session:
            vault = SqlAlchemyCredentialVault(session, CredentialCipher(key))
            stored = vault.get(user_id, ProviderService.TRADING)
            if stored is None or stored[0].fingerprint != fingerprint:
                return None, None, None
            credential = session.scalar(
                select(ProviderCredentialRecord).where(
                    ProviderCredentialRecord.user_id == user_id,
                    ProviderCredentialRecord.service == ProviderService.TRADING.value,
                    ProviderCredentialRecord.fingerprint == fingerprint,
                    ProviderCredentialRecord.revoked_at.is_(None),
                )
            )
            if credential is None:
                return None, None, None
            records = session.scalars(
                select(ProviderAuthSessionRecord)
                .where(
                    ProviderAuthSessionRecord.user_id == user_id,
                    ProviderAuthSessionRecord.service == ProviderService.TRADING.value,
                    ProviderAuthSessionRecord.credential_id == credential.id,
                    ProviderAuthSessionRecord.status == "authenticated",
                )
                .order_by(ProviderAuthSessionRecord.created_at.desc())
            ).all()
            for record in records:
                access_token = vault.access_token(
                    record.id, user_id, service=ProviderService.TRADING
                )
                if access_token:
                    return record.id, access_token, None
                refresh_token = vault.refresh_token(
                    record.id, user_id, service=ProviderService.TRADING
                )
                if refresh_token:
                    return record.id, None, refresh_token
    except Exception:
        # Configuration, database, and encryption failures should wait for
        # operator action; never include their details or encrypted values.
        return None, None, None
    return None, None, None


async def _otp_stream_token(engine: Any, settings: Settings) -> str | None:
    session_id, access_token, refresh_token = _otp_session_secret(engine, settings)
    if access_token:
        return access_token
    if not session_id or not refresh_token:
        return None
    try:
        endpoints = SsiEndpointMap(
            api_base_url=str(getattr(settings, "ssi_api_base_url", "https://api.ssi.com.vn"))
        )
        payload = await SsiAuthClient(endpoints).refresh_token(refresh_token)
        new_access_token, new_refresh_token = extract_token_response(payload)
        expires_at = extract_token_expiry(payload)
        with Session(engine, autoflush=False, expire_on_commit=False) as session:
            vault = SqlAlchemyCredentialVault(
                session,
                CredentialCipher(str(getattr(settings, "credential_encryption_key", ""))),
            )
            vault.authenticate_session(
                session_id,
                "demo-user",
                new_access_token,
                new_refresh_token,
                expires_at=expires_at,
                allow_expired=True,
            )
        return new_access_token
    except Exception:
        return None


def _v3_stream_url(settings: Settings) -> str:
    value = str(getattr(settings, "ssi_stream_url", "wss://stream.ssi.com.vn")).strip()
    if value.rstrip("/").lower() == "wss://stream.ssi.com.vn":
        return "wss://stream.ssi.com.vn/ws/v3"
    return value


def _select_tickers(tickers: list[str] | tuple[str, ...] | None) -> tuple[str, ...]:
    if tickers is None:
        return POPULAR_SYMBOLS
    requested = tuple(
        dict.fromkeys(str(item).strip().upper() for item in tickers if str(item).strip())
    )
    if not requested:
        raise ValueError("at least one ticker is required")
    unsupported = sorted(set(requested) - set(POPULAR_SYMBOLS))
    if unsupported:
        raise ValueError(f"tickers outside the supported SSI universe: {', '.join(unsupported)}")
    order = {ticker: index for index, ticker in enumerate(POPULAR_SYMBOLS)}
    return tuple(sorted(requested, key=order.__getitem__))


def _market_time(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=_VN)
    return value.astimezone(_VN)


def _master_rows_by_ticker(rows: list[dict[str, Any]]) -> dict[str, dict[str, str]]:
    result: dict[str, dict[str, str]] = {}
    for row in rows:
        ticker = str(row.get("symbol") or row.get("Symbol") or "").strip().upper()
        exchange = (
            str(
                row.get("exchange")
                or row.get("Market")
                or row.get("market")
                or row.get("board")
                or row.get("Board")
                or ""
            )
            .strip()
            .upper()
        )
        name = str(
            row.get("securityName")
            or row.get("StockName")
            or row.get("SymbolName")
            or row.get("symbolNameVi")
            or row.get("SymbolNameVi")
            or ""
        ).strip()
        if not ticker or not exchange:
            continue
        if ticker in result and result[ticker]["exchange"] != exchange:
            raise MarketWorkerDataError(
                f"SSI security master returned duplicate exchange rows for {ticker}."
            )
        result[ticker] = {"exchange": exchange, "name": name or ticker}
    return result


def _universe_rows(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if not isinstance(payload, dict):
        return []
    rows = payload.get("data", payload.get("Data", []))
    if isinstance(rows, list):
        return [row for row in rows if isinstance(row, dict)]
    return []


async def _fetch_ssi_universe(client: Any) -> dict[str, dict[str, str]]:
    boards = ("HOSE", "HNX", "UPCOM")
    responses = await asyncio.gather(*(client.securities_by_board(board) for board in boards))
    raw_rows = [row for payload in responses for row in _universe_rows(payload)]
    found = _master_rows_by_ticker(raw_rows)
    missing = sorted(set(POPULAR_SYMBOLS) - found.keys())
    if missing:
        raise MarketWorkerDataError(
            f"SSI security master omitted supported tickers: {', '.join(missing)}"
        )
    return {ticker: found[ticker] for ticker in POPULAR_SYMBOLS}


def _seed_ssi_universe(
    session: Session,
    provider_universe: dict[str, dict[str, str]],
    *,
    provider: str = _PROVIDER,
) -> str:
    """Upsert provider-confirmed instrument metadata and version its allow-list."""
    if set(provider_universe) != set(POPULAR_SYMBOLS):
        raise MarketWorkerDataError("SSI security master coverage is incomplete.")

    records = session.scalars(
        select(InstrumentRecord).where(InstrumentRecord.ticker.in_(POPULAR_SYMBOLS))
    ).all()
    by_ticker: dict[str, InstrumentRecord] = {}
    for row in records:
        if row.ticker in by_ticker:
            raise MarketWorkerDataError(
                f"market database has duplicate instruments for {row.ticker}."
            )
        by_ticker[row.ticker] = row

    for ticker in POPULAR_SYMBOLS:
        metadata = provider_universe[ticker]
        exchange = metadata["exchange"]
        if exchange not in {"HOSE", "HNX", "UPCOM"}:
            raise MarketWorkerDataError(
                f"SSI security master returned unsupported market for {ticker}."
            )
        name = metadata["name"].strip() or ticker
        record = by_ticker.get(ticker)
        if record is None:
            record = InstrumentRecord(
                id=str(uuid4()),
                ticker=ticker,
                exchange=exchange,
                company_name=name,
                sector="Unclassified",
                currency="VND",
                active=True,
            )
            session.add(record)
            session.flush()
            by_ticker[ticker] = record
        else:
            record.exchange = exchange
            record.company_name = name
            # SSI's verified security-list contract does not carry sector data.
            record.sector = "Unclassified"
            record.currency = "VND"
            record.active = True

    universe_payload = [
        {"ticker": ticker, **provider_universe[ticker], "rank": index}
        for index, ticker in enumerate(POPULAR_SYMBOLS, start=1)
    ]
    universe_hash = _content_hash({"provider": provider, "symbols": universe_payload})
    universe = session.scalar(
        select(UniverseVersionRecord).where(
            UniverseVersionRecord.slug == "ssi-supported-50",
            UniverseVersionRecord.content_hash == universe_hash,
        )
    )
    if universe is None:
        latest_version = (
            session.scalar(
                select(func.max(UniverseVersionRecord.version)).where(
                    UniverseVersionRecord.slug == "ssi-supported-50"
                )
            )
            or 0
        )
        universe = UniverseVersionRecord(
            id=str(uuid4()),
            slug="ssi-supported-50",
            version=int(latest_version) + 1,
            effective_at=datetime.now(UTC),
            criteria_json={
                "source": provider,
                "selection": "application-supported-symbol-allowlist",
                "universe_size": len(POPULAR_SYMBOLS),
            },
            content_hash=universe_hash,
            status="published",
        )
        session.add(universe)
        session.flush()
        for rank, ticker in enumerate(POPULAR_SYMBOLS, start=1):
            session.add(
                UniverseMembershipRecord(
                    universe_version_id=universe.id,
                    instrument_id=by_ticker[ticker].id,
                    rank=rank,
                    inclusion_reason="SSI provider-confirmed supported market ticker",
                )
            )
    session.commit()
    return universe.id


async def _fetch_one_history(
    client: SsiV2FcDataClient,
    ticker: str,
    start: datetime,
    end: datetime,
    available_at: datetime,
    metrics: dict | None = None,
) -> list[PriceBar]:
    for attempt in range(3):
        try:
            payload = await client.ohlc(ticker, start, end, "1d")
            if metrics is not None:
                rows = payload.get('data', []) if isinstance(payload, dict) else payload
                if isinstance(rows, dict):
                    rows = next((rows[k] for k in ('ohlc','OHLC','items','Items','bars','Bars')
                                 if isinstance(rows.get(k), list)), [])
                metrics['received_count'] = len(rows) if isinstance(rows, list) else 0
            bars = normalize_ohlc(payload, ticker=ticker, available_at=available_at)
            ordered = _deduplicate_history_bars(ticker, bars)
            if any(bar.ticker != ticker for bar in ordered):
                raise MarketWorkerDataError(
                    f"SSI history returned a different ticker for {ticker}."
                )
            if any(bar.timestamp > available_at for bar in ordered):
                raise MarketWorkerDataError(f"SSI history returned future data for {ticker}.")
            start_day = _market_time(start).date()
            end_day = _market_time(end).date()
            if any(
                not start_day <= _market_time(bar.timestamp).date() <= end_day for bar in ordered
            ):
                raise MarketWorkerDataError(
                    f"SSI history returned rows outside the requested range for {ticker}."
                )
            if metrics is not None:
                metrics['accepted_count'] = len(ordered)
                metrics['duplicate_count'] = len(bars)-len(ordered)
            return ordered
        except SsiV2HttpError as exc:
            if exc.status_code in {401, 403} or attempt == 2:
                raise
        except (SsiPayloadError, MarketWorkerDataError):
            raise
        except (httpx.RequestError, TimeoutError):
            if attempt == 2:
                raise
        await asyncio.sleep(0.5 * (attempt + 1))
    raise MarketWorkerDataError(f"SSI history failed for {ticker}.")


async def _fetch_histories(
    client: SsiV2FcDataClient,
    tickers: tuple[str, ...],
    *,
    history_days: int,
    available_at: datetime,
    quality: dict | None = None,
) -> tuple[dict[str, list[PriceBar]], dict[str, str]]:
    end = _market_time(available_at)
    start = end - timedelta(days=history_days)
    semaphore = asyncio.Semaphore(4)
    histories: dict[str, list[PriceBar]] = {}
    failures: dict[str, str] = {}

    async def one(ticker: str) -> None:
        async with semaphore:
            metrics = {'received_count':0, 'accepted_count':0, 'rejected_count':0,
                       'duplicate_count':0, 'status':'failed', 'reason':None}
            if quality is not None:
                quality[ticker] = metrics
            try:
                bars = await _fetch_one_history(client, ticker, start, end, available_at, metrics)
                if not bars:
                    raise MarketWorkerDataError(
                        f"SSI returned no daily history for {ticker} in the requested range."
                    )
                histories[ticker] = bars
                metrics['status'] = 'accepted'
            except Exception as exc:
                failures[ticker] = _safe_error(exc)
                metrics['received_count'] = max(metrics['received_count'],
                    getattr(client, 'history_received_counts', {}).get(ticker, 0))
                metrics.update(accepted_count=0, rejected_count=metrics['received_count'],
                               duplicate_count=0, reason=_quality_reason(exc))

    await asyncio.gather(*(one(ticker) for ticker in tickers))
    return histories, failures


def _next_sqlite_id(session: Session, model: type[Any]) -> int | None:
    if session.get_bind().dialect.name != "sqlite":
        return None
    current = session.scalar(select(func.max(model.id)))
    return int(current or 0) + 1


def _timestamp_key(value: datetime) -> str:
    """Compare DB timestamps consistently when SQLite drops timezone metadata."""
    aware = value.replace(tzinfo=_VN) if value.tzinfo is None else value
    return aware.astimezone(UTC).isoformat()


def _stored_timestamp_key(value: datetime) -> str:
    # Canonical historical persistence writes UTC; SQLite drops tzinfo.
    return (value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)).isoformat()


def _deduplicate_history_bars(ticker: str, bars: list[PriceBar]) -> list[PriceBar]:
    """Collapse identical daily facts and reject conflicting facts for one date."""
    normalized_ticker = ticker.strip().upper()
    unique: dict[str, PriceBar] = {}
    for bar in bars:
        if bar.ticker.strip().upper() != normalized_ticker:
            raise MarketWorkerDataError(
                f"SSI history returned a different ticker for {normalized_ticker}."
            )
        key = _timestamp_key(bar.timestamp)
        previous = unique.get(key)
        if previous is None:
            unique[key] = bar
            continue
        previous_fact = (
            previous.ticker.strip().upper(),
            previous.open,
            previous.high,
            previous.low,
            previous.close,
            previous.volume,
            previous.value,
        )
        current_fact = (
            bar.ticker.strip().upper(),
            bar.open,
            bar.high,
            bar.low,
            bar.close,
            bar.volume,
            bar.value,
        )
        if previous_fact != current_fact:
            raise MarketWorkerDataError(
                f"SSI history returned conflicting duplicate bars for {normalized_ticker}."
            )
    return sorted(unique.values(), key=lambda bar: bar.timestamp)


def _persist_history(
    session: Session,
    *,
    histories: dict[str, list[PriceBar]],
    tickers: tuple[str, ...],
    history_days: int,
    retrieved_at: datetime,
    failed_tickers: dict[str, str],
    provider: str = _PROVIDER,
    protocol: str = "v2",
    publish: bool = True,
) -> dict[str, Any]:
    # Protect direct persistence callers as well as the provider fetch boundary.
    # Identical repeats collapse; conflicting rows for one provider timestamp fail.
    histories = {
        ticker: _deduplicate_history_bars(ticker, histories[ticker])
        for ticker in tickers
        if histories.get(ticker)
    }
    successful_tickers = tuple(ticker for ticker in tickers if histories.get(ticker))
    if not successful_tickers:
        raise MarketWorkerDataError("SSI FCData returned no usable historical bars.")
    missing_instruments = sorted(
        set(successful_tickers)
        - set(
            session.scalars(
                select(InstrumentRecord.ticker).where(
                    InstrumentRecord.ticker.in_(successful_tickers)
                )
            ).all()
        )
    )
    if missing_instruments:
        raise MarketWorkerDataError(
            f"SSI instruments are not seeded: {', '.join(missing_instruments)}."
        )
    instrument_rows = session.scalars(
        select(InstrumentRecord).where(InstrumentRecord.ticker.in_(successful_tickers))
    ).all()
    instruments = {row.ticker: row for row in instrument_rows}

    normalized_rows = [
        {
            "ticker": ticker,
            "bars": [
                [
                    _timestamp_key(bar.timestamp),
                    str(bar.open),
                    str(bar.high),
                    str(bar.low),
                    str(bar.close),
                    bar.volume,
                    str(bar.value) if bar.value is not None else None,
                ]
                for bar in histories[ticker]
            ],
        }
        for ticker in successful_tickers
    ]
    source_hash = _content_hash(
        {
            "provider": provider,
            "protocol": protocol,
            "history_days": history_days,
            "requested_tickers": list(tickers),
            "successful_tickers": list(successful_tickers),
            "failed_tickers": sorted(failed_tickers),
            "rows": normalized_rows,
        }
    )
    revision = session.scalar(
        select(MarketDataRevisionRecord).where(
            MarketDataRevisionRecord.provider == provider,
            MarketDataRevisionRecord.source_hash == source_hash,
        )
    )
    complete = not failed_tickers and len(successful_tickers) == len(tickers)
    if revision is None:
        revision = MarketDataRevisionRecord(
            id="mdr_" + source_hash[:28],
            provider=provider,
            channel="historical",
            source_hash=source_hash,
            content_hash=source_hash,
            retrieved_at=retrieved_at,
            availability_policy="observed_at_retrieval",
            status="published" if complete else "staged",
        )
        session.add(revision)
        session.flush()

    feature_build = session.scalar(
        select(MarketFeatureBuildRecord).where(
            MarketFeatureBuildRecord.feature_set_version == _FEATURE_SET_VERSION,
            MarketFeatureBuildRecord.input_revision_set_hash == source_hash,
            MarketFeatureBuildRecord.config_hash == _FEATURE_CONFIG_HASH,
        )
    )
    if feature_build is None:
        feature_build_id = (
            "mfb_" + _content_hash({"revision": source_hash, "config": _FEATURE_CONFIG_HASH})[:28]
        )
        feature_build = MarketFeatureBuildRecord(
            id=feature_build_id,
            feature_set_version=_FEATURE_SET_VERSION,
            input_revision_set_hash=source_hash,
            config_hash=_FEATURE_CONFIG_HASH,
            code_commit="ssi-market-worker-v1",
            status="published" if complete else "staged",
            published_at=retrieved_at if complete else None,
        )
        session.add(feature_build)
        session.flush()

    instrument_ids = [instruments[ticker].id for ticker in successful_tickers]
    bar_rows = session.execute(
        select(PriceBarRecord.instrument_id, PriceBarRecord.ts).where(
            PriceBarRecord.revision_id == revision.id,
            PriceBarRecord.timeframe == "1D",
            PriceBarRecord.instrument_id.in_(instrument_ids),
        )
    ).all()
    existing_bars = {(row.instrument_id, _stored_timestamp_key(row.ts)) for row in bar_rows}
    feature_rows = session.execute(
        select(MarketFeatureRecord.instrument_id, MarketFeatureRecord.ts).where(
            MarketFeatureRecord.feature_build_id == feature_build.id,
            MarketFeatureRecord.timeframe == "1D",
            MarketFeatureRecord.instrument_id.in_(instrument_ids),
        )
    ).all()
    existing_features = {(row.instrument_id, _stored_timestamp_key(row.ts)) for row in feature_rows}

    bar_id = _next_sqlite_id(session, PriceBarRecord)
    feature_id = _next_sqlite_id(session, MarketFeatureRecord)
    bars_inserted = 0
    features_inserted = 0
    for ticker in successful_tickers:
        instrument = instruments[ticker]
        ordered = sorted(histories[ticker], key=lambda bar: bar.timestamp)
        indicators = technical_series(ordered) if any(
            (instrument.id, _timestamp_key(bar.timestamp)) not in existing_features for bar in ordered
        ) else []
        new_bars: list[PriceBarRecord] = []
        new_features: list[MarketFeatureRecord] = []
        for index, bar in enumerate(ordered):
            key = (instrument.id, _timestamp_key(bar.timestamp))
            if key not in existing_bars:
                values: dict[str, Any] = {
                    "revision_id": revision.id,
                    "instrument_id": instrument.id,
                    "timeframe": "1D",
                    "ts": _market_time(bar.timestamp).astimezone(UTC),
                    "open": bar.open,
                    "high": bar.high,
                    "low": bar.low,
                    "close": bar.close,
                    "volume": bar.volume,
                    "value": bar.value,
                    "timezone": "Asia/Ho_Chi_Minh",
                    "adjustment_type": "unadjusted",
                    "available_at": bar.available_at,
                }
                if bar_id is not None:
                    values["id"] = bar_id
                    bar_id += 1
                new_bars.append(PriceBarRecord(**values))
                existing_bars.add(key)
                bars_inserted += 1
            if key not in existing_features:
                technicals = indicators[index]
                values = {
                    "feature_build_id": feature_build.id,
                    "instrument_id": instrument.id,
                    "timeframe": "1D",
                    "ts": _market_time(bar.timestamp).astimezone(UTC),
                    "sma20": technicals.sma20,
                    "sma50": technicals.sma50,
                    "sma200": technicals.sma200,
                    "rsi14": technicals.rsi14,
                    "macd": technicals.macd,
                    "signal": technicals.signal,
                    "return_1d": technicals.return_1d,
                    "volatility20": technicals.volatility20,
                    "available_at": bar.available_at,
                }
                if feature_id is not None:
                    values["id"] = feature_id
                    feature_id += 1
                new_features.append(MarketFeatureRecord(**values))
                existing_features.add(key)
                features_inserted += 1
        if new_bars:
            session.add_all(new_bars)
        if new_features:
            session.add_all(new_features)

    # Worker sessions disable autoflush; snapshot publication queries the rows
    # just staged above, so make them visible in this transaction first.
    session.flush()

    snapshot_id: str | None = None
    dataset_slug = f"market-ssi-{protocol}"
    if complete and publish:
        snapshot_id = dataset_slug + "-" + source_hash[:24]
        existing_snapshot = session.get(DatasetSnapshotRecord, snapshot_id)
        if existing_snapshot is None:
            latest_version = (
                session.scalar(
                    select(func.max(DatasetSnapshotRecord.version)).where(
                        DatasetSnapshotRecord.slug == dataset_slug
                    )
                )
                or 0
            )
            publish_market_snapshot(
                session,
                snapshot_id=snapshot_id,
                revision_id=revision.id,
                feature_build_id=feature_build.id,
                as_of=retrieved_at,
                slug=dataset_slug,
                version=int(latest_version) + 1,
            )
    session.commit()
    return {
        "revision_id": revision.id,
        "feature_build_id": feature_build.id,
        "dataset_snapshot_id": snapshot_id,
        "history_bars": sum(len(histories[ticker]) for ticker in successful_tickers),
        "bars_inserted": bars_inserted,
        "features_inserted": features_inserted,
        "successful_tickers": list(successful_tickers),
        "failed_tickers": dict(failed_tickers),
        "coverage_complete": complete,
    }


def _parse_ssi_event_time(trading_date: object, event_time: object) -> datetime:
    if not isinstance(trading_date, str) or not isinstance(event_time, str):
        raise ValueError("SSI X-Trade update is missing TradingDate or Time.")
    try:
        day = datetime.strptime(trading_date.strip(), "%d/%m/%Y").date()
        clock = time.fromisoformat(event_time.strip())
    except ValueError as exc:
        raise ValueError("SSI X-Trade update has invalid TradingDate or Time.") from exc
    return datetime.combine(day, clock, tzinfo=_VN).astimezone(UTC)


def _stream_trade(
    event: Any,
    supported: set[str],
    *,
    provider: str = _PROVIDER,
) -> tuple[str, QuoteEvent, str] | None:
    if str(getattr(event, "data_type", "")).upper() != "X-TRADE":
        return None
    content = getattr(event, "content", None)
    if not isinstance(content, dict):
        raise ValueError("SSI X-Trade update had an invalid shape.")
    ticker = str(content.get("Symbol") or "").strip().upper()
    if ticker not in supported:
        return None
    if str(content.get("RType") or "").strip().upper() != "X-TRADE":
        raise ValueError("SSI stream update is not an X-Trade event.")
    event_time = _parse_ssi_event_time(content.get("TradingDate"), content.get("Time"))
    received_at = getattr(event, "received_at", None)
    if not isinstance(received_at, datetime):
        raise ValueError("SSI stream update has no receive timestamp.")
    if received_at.tzinfo is None:
        received_at = received_at.replace(tzinfo=UTC)
    else:
        received_at = received_at.astimezone(UTC)
    if event_time > received_at + timedelta(seconds=5):
        raise ValueError("SSI stream update has a future provider timestamp.")
    try:
        price = Decimal(str(content.get("LastPrice")))
        volume_value = Decimal(str(content.get("TotalVol")))
        last_volume = Decimal(str(content.get("LastVol")))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("SSI X-Trade update has invalid LastPrice, LastVol, or TotalVol.") from exc
    if (
        not price.is_finite()
        or price <= 0
        or not volume_value.is_finite()
        or volume_value < 0
        or volume_value != volume_value.to_integral_value()
        or not last_volume.is_finite()
        or last_volume < 0
        or last_volume != last_volume.to_integral_value()
    ):
        raise ValueError("SSI X-Trade price and volumes must be finite and non-negative.")
    # QuoteEvent.volume is presented by the dashboard as the trading-day
    # cumulative volume. LastVol is only the size of this single execution.
    volume = int(volume_value)
    quote = QuoteEvent(
        ticker=ticker,
        event_time=event_time,
        price=price,
        volume=volume,
        available_at=received_at,
        channel="signalr_x_trade",
    )
    event_id = _content_hash(
        {
            "provider": provider,
            "channel": quote.channel,
            "ticker": ticker,
            "event_time": event_time.isoformat(),
            "price": str(price),
            "volume": volume,
            "last_volume": int(last_volume),
        }
    )
    return ticker, quote, event_id


def _parse_v3_trade_time(value: object) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("SSI v3 trade update is missing provider event time.")
    raw = value.strip()
    parsed: datetime | None = None
    for candidate in (raw, raw.replace("Z", "+00:00")):
        try:
            parsed = datetime.fromisoformat(candidate)
            break
        except ValueError:
            pass
    if parsed is None:
        for pattern in ("%Y/%m/%d %H:%M:%S.%f", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
            try:
                parsed = datetime.strptime(raw, pattern)
                break
            except ValueError:
                continue
    if parsed is None:
        raise ValueError("SSI v3 trade update has invalid provider event time.")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_VN)
    return parsed.astimezone(UTC)


def _stream_v3_trade(
    event: Any,
    supported: set[str],
    *,
    provider: str = _V3_PROVIDER,
) -> tuple[str, QuoteEvent, str] | None:
    topic = str(getattr(event, "topic", "")).strip().lower()
    content = getattr(event, "content", None)
    if not isinstance(content, dict) and not hasattr(content, "get"):
        raise ValueError("SSI v3 market update had an invalid shape.")
    ticker = str(content.get("s") or "").strip().upper()
    if ticker not in supported:
        return None
    if topic != f"trade.{ticker.lower()}":
        raise ValueError("SSI v3 market update topic does not match its symbol.")
    event_time = _parse_v3_trade_time(content.get("t"))
    received_at = getattr(event, "received_at", None)
    if not isinstance(received_at, datetime):
        raise ValueError("SSI v3 market update has no receive timestamp.")
    received_at = received_at.replace(tzinfo=UTC) if received_at.tzinfo is None else received_at
    received_at = received_at.astimezone(UTC)
    if event_time > received_at + timedelta(seconds=5):
        raise ValueError("SSI v3 market update has a future provider timestamp.")
    try:
        price = Decimal(str(content.get("p")))
        matched_volume = Decimal(str(content.get("q")))
        total_volume = Decimal(str(content.get("v")))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("SSI v3 trade price and volume fields are invalid.") from exc
    if (
        not price.is_finite()
        or price <= 0
        or not matched_volume.is_finite()
        or matched_volume < 0
        or matched_volume != matched_volume.to_integral_value()
        or not total_volume.is_finite()
        or total_volume < 0
        or total_volume != total_volume.to_integral_value()
    ):
        raise ValueError("SSI v3 trade price and volumes must be finite and non-negative.")
    quote = QuoteEvent(
        ticker=ticker,
        event_time=event_time,
        price=price,
        volume=int(total_volume),
        available_at=received_at,
        channel="ssi_v3_trade",
    )
    event_id = _content_hash(
        {
            "provider": provider,
            "channel": quote.channel,
            "ticker": ticker,
            "event_time": event_time.isoformat(),
            "price": str(price),
            "volume": int(total_volume),
            "matched_volume": int(matched_volume),
            "side": content.get("si"),
        }
    )
    return ticker, quote, event_id


def _persist_quotes(
    session: Session,
    quotes: list[tuple[str, QuoteEvent, str]],
    *,
    provider: str = _PROVIDER,
    commit: bool = True,
) -> int:
    if not quotes:
        return 0
    tickers = sorted({ticker for ticker, _quote, _event_id in quotes})
    instrument_rows = session.scalars(
        select(InstrumentRecord).where(InstrumentRecord.ticker.in_(tickers))
    ).all()
    instruments = {row.ticker: row for row in instrument_rows}
    unknown = sorted(set(tickers) - instruments.keys())
    if unknown:
        raise MarketWorkerDataError(
            f"SSI quotes reference unseeded instruments: {', '.join(unknown)}."
        )
    event_ids = [event_id for _ticker, _quote, event_id in quotes]
    existing = set(
        session.scalars(
            select(QuoteEventRecord.event_id).where(
                QuoteEventRecord.provider == provider,
                QuoteEventRecord.event_id.in_(event_ids),
            )
        ).all()
    )
    next_id = _next_sqlite_id(session, QuoteEventRecord)
    records: list[QuoteEventRecord] = []
    for ticker, quote, event_id in quotes:
        if event_id in existing:
            continue
        values: dict[str, Any] = {
            "event_id": event_id,
            "provider": provider,
            "revision_id": None,
            "instrument_id": instruments[ticker].id,
            "event_time": quote.event_time,
            "price": quote.price,
            "volume": quote.volume,
            "channel": quote.channel,
            "available_at": quote.available_at,
        }
        if next_id is not None:
            values["id"] = next_id
            next_id += 1
        records.append(QuoteEventRecord(**values))
        existing.add(event_id)
    if records:
        session.add_all(records)
        if commit:
            session.commit()
        else:
            session.flush()
    return len(records)


def _parse_market_date(value: object, field: str) -> datetime.date:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"SSI {field} is missing.")
    raw = value.strip()
    parsed: datetime | None = None
    for pattern in ("%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y"):
        try:
            parsed = datetime.strptime(raw, pattern)
            break
        except ValueError:
            continue
    if parsed is None:
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"SSI {field} has an invalid format.") from exc
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(_VN)
    return parsed.date()


def _summary_value(row: dict[str, Any], *names: str) -> Any:
    for name in names:
        if row.get(name) is not None:
            return row[name]
    return None


async def _fetch_daily_quote_snapshots(
    client: Any,
    tickers: tuple[str, ...],
    *,
    available_at: datetime,
    provider: str = _PROVIDER,
) -> tuple[list[tuple[str, QuoteEvent, str]], dict[str, str]]:
    now_local = _market_time(available_at)
    start = now_local - timedelta(days=14)
    semaphore = asyncio.Semaphore(4)
    results: dict[str, tuple[str, QuoteEvent, str]] = {}
    failures: dict[str, str] = {}

    async def one(ticker: str) -> None:
        async with semaphore:
            try:
                payload = await client.securities_summary(
                    ticker, start, now_local, page_index=1, page_size=1000
                )
                rows = payload.get("data") if isinstance(payload, dict) else None
                if not isinstance(rows, list):
                    failures[ticker] = "SSI securitiesSummary response contained no rows."
                    return
                candidates: list[tuple[datetime, Decimal, int]] = []
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    row_symbol = (
                        str(_summary_value(row, "symbol", "Symbol", "ticker", "Ticker") or ticker)
                        .strip()
                        .upper()
                    )
                    if row_symbol != ticker:
                        raise ValueError(
                            f"SSI securitiesSummary returned a different symbol for {ticker}."
                        )
                    try:
                        day = _parse_market_date(
                            _summary_value(row, "tradingDate", "TradingDate"), "tradingDate"
                        )
                        close = Decimal(
                            str(_summary_value(row, "close", "Close", "closePrice", "ClosePrice"))
                        )
                        volume_value = Decimal(
                            str(
                                _summary_value(
                                    row,
                                    "volume",
                                    "Volume",
                                    "totalMatch",
                                    "TotalMatch",
                                    "totalVolume",
                                    "TotalVolume",
                                )
                            )
                        )
                    except (ValueError, InvalidOperation, TypeError) as exc:
                        raise ValueError(
                            "SSI securitiesSummary snapshot has invalid date, close, or volume."
                        ) from exc
                    if not close.is_finite() or close <= 0:
                        raise ValueError("SSI securitiesSummary close must be finite and positive.")
                    if (
                        not volume_value.is_finite()
                        or volume_value < 0
                        or volume_value != volume_value.to_integral_value()
                    ):
                        raise ValueError(
                            "SSI summary total match volume must be a non-negative integer."
                        )
                    if day <= now_local.date() and day >= now_local.date() - timedelta(days=14):
                        event_time = datetime.combine(day, time.min, tzinfo=_VN).astimezone(UTC)
                        candidates.append((event_time, close, int(volume_value)))
                if not candidates:
                    failures[ticker] = "SSI returned no recent daily market snapshot."
                    return
                event_time, close, total_volume = max(candidates, key=lambda item: item[0])
                quote = QuoteEvent(
                    ticker=ticker,
                    event_time=event_time,
                    price=close,
                    volume=total_volume,
                    available_at=available_at,
                    channel="daily_summary_snapshot",
                )
                event_id = _content_hash(
                    {
                        "provider": provider,
                        "channel": quote.channel,
                        "ticker": ticker,
                        "event_time": quote.event_time.isoformat(),
                        "price": str(quote.price),
                        "volume": quote.volume,
                    }
                )
                results[ticker] = (ticker, quote, event_id)
            except Exception as exc:
                failures[ticker] = _safe_error(exc)

    await asyncio.gather(*(one(ticker) for ticker in tickers))
    return [results[ticker] for ticker in tickers if ticker in results], failures


async def _fetch_provider_universe(client: Any) -> dict[str, dict[str, str]]:
    return await _fetch_ssi_universe(client)


async def _sync_history(
    engine: Any,
    client: Any,
    tickers: tuple[str, ...],
    *,
    history_days: int,
    protocol: str = "v2",
    provider: str = _PROVIDER,
    etl_run_id: str | None = None,
) -> dict[str, Any]:
    run_id = etl_run_id or begin_run(engine, provider=provider, tickers=tickers, history_days=history_days)
    quality: dict = {}
    try:
        with Session(engine) as db:
            requested_end = db.get(MarketEtlRunRecord, run_id).requested_end
            if requested_end.tzinfo is None:
                requested_end = requested_end.replace(tzinfo=UTC)
        histories, failures = await _fetch_histories(
            client, tickers, history_days=history_days, available_at=requested_end, quality=quality
        )
        retrieved_at = datetime.now(UTC)
        histories = {ticker:[replace(bar, available_at=retrieved_at) for bar in bars]
                     for ticker,bars in histories.items()}
        with Session(engine, autoflush=False, expire_on_commit=False) as session:
            result = _persist_history(session, histories=histories, tickers=tickers,
                history_days=history_days, retrieved_at=retrieved_at, failed_tickers=failures,
                provider=provider, protocol=protocol)
        finish_run(engine, run_id, result=result, quality=quality)
        return {**result, 'etl_run_id':run_id, 'quality':quality}
    except BaseException as exc:
        finish_run(engine, run_id, quality=quality, error_code=type(exc).__name__)
        raise


async def _sync_initial_quotes(
    engine: Any,
    client: Any,
    tickers: tuple[str, ...],
    *,
    provider: str = _PROVIDER,
) -> dict[str, Any]:
    available_at = datetime.now(UTC)
    quotes, failures = await _fetch_daily_quote_snapshots(
        client, tickers, available_at=available_at, provider=provider
    )
    with Session(engine, autoflush=False, expire_on_commit=False) as session:
        inserted = _persist_quotes(session, quotes, provider=provider)
    return {
        "quote_events_inserted": inserted,
        "quote_tickers": sorted({ticker for ticker, _quote, _event_id in quotes}),
        "quote_failures": failures,
        "latest_quote_event_at": max(
            (quote.event_time for _ticker, quote, _event_id in quotes), default=None
        ),
        "latest_quote_received_at": available_at if quotes else None,
    }


async def _collect_one_attempt(
    *,
    engine: Any,
    history_days: int,
    tickers: tuple[str, ...],
    status_path: Path,
    settings: Settings,
    token: str | None = None,
    protocol: str | None = None,
    provider: str | None = None,
    etl_run_id: str | None = None,
) -> dict[str, Any]:
    _credentials(settings)
    protocol = protocol or _protocol(settings)
    provider = provider or _provider(protocol)
    if not token:
        _settings, token = await _issue_token(settings)
    client = _new_market_client(protocol, settings, token)
    universe = await _fetch_provider_universe(client)
    current_status = _base_status(state="syncing", tickers=list(tickers), protocol=protocol)
    current_status["history_days"] = history_days
    _write_status(status_path, current_status)
    with Session(engine, autoflush=False, expire_on_commit=False) as session:
        universe_id = _seed_ssi_universe(session, universe, provider=provider)
    current_status["universe_version_id"] = universe_id
    history = await _sync_history(
        engine,
        client,
        tickers,
        history_days=history_days,
        protocol=protocol,
        provider=provider,
        etl_run_id=etl_run_id,
    )
    quotes = await _sync_initial_quotes(engine, client, tickers, provider=provider)
    current_status.update(history)
    current_status.update(quotes)
    current_status["state"] = (
        "ready" if history["coverage_complete"] and not quotes["quote_failures"] else "partial"
    )
    current_status["realtime_state"] = "not_started"
    current_status["failed_tickers"] = {
        **history["failed_tickers"],
        **quotes["quote_failures"],
    }
    current_status["updated_at"] = datetime.now(UTC).isoformat()
    current_status["last_error"] = None
    _write_status(status_path, current_status)
    return current_status


async def _run_one_attempt(**kwargs) -> dict[str, Any]:
    settings = kwargs['settings']
    provider = kwargs.get('provider') or _provider(kwargs.get('protocol') or _protocol(settings))
    run_id = begin_run(kwargs['engine'], provider=provider, tickers=kwargs['tickers'],
                       history_days=kwargs['history_days'])
    try:
        return await _collect_one_attempt(**kwargs, etl_run_id=run_id)
    except BaseException as exc:
        finish_run(kwargs['engine'], run_id, error_code=type(exc).__name__)
        raise


async def _periodic_history_sync(
    *,
    engine: Any,
    history_days: int,
    tickers: tuple[str, ...],
    status_path: Path,
    status: dict[str, Any],
    protocol: str = "v2",
    provider: str = _PROVIDER,
) -> None:
    """Refresh daily SSI history without blocking the long-lived trade stream."""
    delay = 24 * 60 * 60 if status.get("coverage_complete") else 60 * 60
    while True:
        await asyncio.sleep(delay)
        refresh_run_id = None
        try:
            refresh_run_id = begin_run(engine, provider=provider, tickers=tickers, history_days=history_days)
            fresh_settings, token = await _issue_token()
            client = _new_market_client(protocol, fresh_settings, token)
            result = await _sync_history(
                engine,
                client,
                tickers,
                history_days=history_days,
                protocol=protocol,
                provider=provider,
                etl_run_id=refresh_run_id,
            )
            status.update(result)
            status["history_refreshed_at"] = datetime.now(UTC).isoformat()
            status["updated_at"] = status["history_refreshed_at"]
            status["last_error"] = None
            if status.get("state") not in {
                "stopped",
                "retrying",
                "waiting_for_otp",
                "connecting",
            }:
                status["state"] = "streaming"
            status["failed_tickers"] = {
                **result["failed_tickers"],
                **status.get("quote_failures", {}),
            }
            _write_status(status_path, status)
            delay = 24 * 60 * 60 if result.get("coverage_complete") else 60 * 60
        except asyncio.CancelledError:
            if refresh_run_id is not None:
                finish_run(engine, refresh_run_id, error_code="CancelledError")
            raise
        except Exception as exc:
            if refresh_run_id is not None:
                finish_run(engine, refresh_run_id, error_code=type(exc).__name__)
            status["last_error"] = _safe_error(exc)
            status["history_refresh_error_at"] = datetime.now(UTC).isoformat()
            status["updated_at"] = status["history_refresh_error_at"]
            _write_status(status_path, status)
            logger.warning("SSI history refresh will retry: %s", status["last_error"])
            delay = 60 * 60


async def _run_v3_stream_until_stopped(
    *,
    engine: Any,
    settings: Settings,
    tickers: tuple[str, ...],
    status: dict[str, Any],
    status_path: Path,
    interval_seconds: int,
    provider: str,
) -> None:
    """Wait for OTP, then run the documented SSI v3 market stream."""
    from app.contexts.market.infrastructure.ssi_v3_stream import (
        SsiV3MarketStream,
        SsiV3StreamAuthenticationError,
    )

    async def token_provider() -> str:
        fresh_settings = _fresh_settings()
        token = await _otp_stream_token(engine, fresh_settings)
        if not token:
            raise SsiV3StreamAuthenticationError(
                "An OTP-authenticated SSI v3 session is required for market streaming"
            )
        return token

    async def on_event(event: Any) -> None:
        try:
            parsed = _stream_v3_trade(event, set(tickers), provider=provider)
            if parsed is None:
                return
            with Session(engine, autoflush=False, expire_on_commit=False) as session:
                inserted = _persist_quotes(session, [parsed], provider=provider)
            if inserted:
                status["stream_events_inserted"] = (
                    int(status.get("stream_events_inserted", 0)) + inserted
                )
                status["latest_quote_event_at"] = parsed[1].event_time
                status["latest_quote_received_at"] = parsed[1].available_at
                status["realtime_state"] = "streaming"
                status["state"] = "streaming"
                status["updated_at"] = datetime.now(UTC).isoformat()
                status["last_error"] = None
                _write_status(status_path, status)
        except Exception as exc:
            status["last_error"] = _safe_error(exc)
            status["updated_at"] = datetime.now(UTC).isoformat()
            _write_status(status_path, status)
            raise

    stream_url = _v3_stream_url(settings)
    while True:
        fresh_settings = _fresh_settings()
        token = await _otp_stream_token(engine, fresh_settings)
        if not token:
            status["state"] = "waiting_for_otp"
            status["realtime_state"] = "waiting_for_otp"
            status["last_error"] = (
                "An unexpired OTP-authenticated SSI v3 session is required for market streaming."
            )
            status["updated_at"] = datetime.now(UTC).isoformat()
            _write_status(status_path, status)
            await asyncio.sleep(interval_seconds)
            continue

        status["state"] = "connecting"
        status["realtime_state"] = "connecting"
        status["last_error"] = None
        status["updated_at"] = datetime.now(UTC).isoformat()
        _write_status(status_path, status)
        stream = SsiV3MarketStream(token_provider, stream_url=stream_url)
        try:
            await stream.run(tickers, on_event)
            status["state"] = "waiting_for_otp"
            status["realtime_state"] = "waiting_for_otp"
        except asyncio.CancelledError:
            raise
        except SsiV3StreamAuthenticationError:
            status["state"] = "waiting_for_otp"
            status["realtime_state"] = "waiting_for_otp"
            status["last_error"] = (
                "The SSI v3 stream session expired; authenticate again through Connections."
            )
        except Exception as exc:
            status["state"] = "retrying"
            status["realtime_state"] = "retrying"
            status["last_error"] = _safe_error(exc)
            logger.warning("SSI v3 market stream will retry: %s", status["last_error"])
        status["updated_at"] = datetime.now(UTC).isoformat()
        _write_status(status_path, status)
        await asyncio.sleep(interval_seconds)


async def _run_v2_stream_until_stopped(
    *,
    engine: Any,
    settings: Settings,
    tickers: tuple[str, ...],
    status: dict[str, Any],
    status_path: Path,
    provider: str,
) -> None:
    from app.contexts.market.infrastructure.ssi_signalr import SsiSignalRClient

    async def token_provider() -> str:
        fresh_settings, fresh_token = await _issue_token(_fresh_settings())
        if _protocol(fresh_settings) != "v2":
            raise MarketWorkerConfigurationError("SSI protocol changed while worker was running.")
        return fresh_token

    async def on_event(event: Any) -> None:
        try:
            parsed = _stream_trade(event, set(tickers), provider=provider)
            if parsed is None:
                return
            with Session(engine, autoflush=False, expire_on_commit=False) as session:
                inserted = _persist_quotes(session, [parsed], provider=provider)
            if inserted:
                status["stream_events_inserted"] = (
                    int(status.get("stream_events_inserted", 0)) + inserted
                )
                status["latest_quote_event_at"] = parsed[1].event_time
                status["latest_quote_received_at"] = parsed[1].available_at
                status["realtime_state"] = "streaming"
                status["state"] = "streaming"
                status["updated_at"] = datetime.now(UTC).isoformat()
                status["last_error"] = None
                _write_status(status_path, status)
        except Exception as exc:
            status["last_error"] = _safe_error(exc)
            status["updated_at"] = datetime.now(UTC).isoformat()
            _write_status(status_path, status)
            raise

    stream_url = str(
        getattr(settings, "ssi_fcdata_stream_url", "https://fc-datahub.ssi.com.vn/v2.0")
    )
    stream = SsiSignalRClient(token_provider, stream_url=stream_url)
    channel = "X-TRADE:" + "-".join(tickers)
    while True:
        status["state"] = "connecting"
        status["realtime_state"] = "connecting"
        status["updated_at"] = datetime.now(UTC).isoformat()
        _write_status(status_path, status)
        try:
            await stream.run(channel, on_event)
            status["state"] = "retrying"
            status["realtime_state"] = "retrying"
            status["last_error"] = "SSI v2 market stream stopped and will reconnect."
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            status["state"] = "retrying"
            status["realtime_state"] = "retrying"
            status["last_error"] = _safe_error(exc)
            logger.warning("SSI v2 market stream will retry: %s", status["last_error"])
        status["updated_at"] = datetime.now(UTC).isoformat()
        _write_status(status_path, status)
        await asyncio.sleep(30)


async def _run_with_history_refresh(
    *,
    engine: Any,
    settings: Settings,
    history_days: int,
    tickers: tuple[str, ...],
    status_path: Path,
    status: dict[str, Any],
    protocol: str,
    provider: str,
    interval_seconds: int,
) -> None:
    history_task = asyncio.create_task(
        _periodic_history_sync(
            engine=engine,
            history_days=history_days,
            tickers=tickers,
            status_path=status_path,
            status=status,
            protocol=protocol,
            provider=provider,
        )
    )
    try:
        if protocol == "v3":
            await _run_v3_stream_until_stopped(
                engine=engine,
                settings=settings,
                tickers=tickers,
                status=status,
                status_path=status_path,
                interval_seconds=interval_seconds,
                provider=provider,
            )
        else:
            await _run_v2_stream_until_stopped(
                engine=engine,
                settings=settings,
                tickers=tickers,
                status=status,
                status_path=status_path,
                provider=provider,
            )
    finally:
        history_task.cancel()
        try:
            await history_task
        except asyncio.CancelledError:
            pass


async def run_market_worker(
    interval_seconds: int = 30,
    *,
    once: bool = False,
    history_days: int = 1000,
    tickers: list[str] | tuple[str, ...] | None = None,
    status_path: str | Path | None = None,
) -> dict[str, Any] | None:
    """Ingest SSI daily history/summary and the protocol's authenticated stream.

    ``once`` performs only a bounded history/summary synchronization. In
    continuous v3 mode the worker reports waiting_for_otp until Connections
    authenticates an unexpired token for the matching configured credentials.
    """
    if interval_seconds < 1:
        raise ValueError("interval_seconds must be positive")
    if not 1 <= history_days <= 1000:
        raise ValueError("history_days must be between 1 and 1000")
    selected = _select_tickers(tickers)
    path = _status_path(status_path)
    while True:
        settings = _fresh_settings()
        try:
            protocol = _protocol(settings)
        except MarketWorkerConfigurationError:
            protocol = str(getattr(settings, "ssi_fcdata_protocol", "v3")).strip().lower()
            if protocol not in {"v2", "legacy_v2", "v3"}:
                protocol = "v3"
        provider = _provider("v2" if protocol == "legacy_v2" else protocol)
        base = _base_status(state="starting", tickers=list(selected), protocol=protocol)
        base["history_days"] = history_days
        engine = None
        try:
            _credentials(settings)
        except MarketWorkerConfigurationError as exc:
            base["state"] = "waiting_for_configuration"
            base["last_error"] = _safe_error(exc)
            _write_status(path, base)
            if once:
                return base
            await asyncio.sleep(interval_seconds)
            continue

        try:
            engine = create_engine(settings.database_url, pool_pre_ping=True)
            base.update(
                await _run_one_attempt(
                    engine=engine,
                    history_days=history_days,
                    tickers=selected,
                    status_path=path,
                    settings=settings,
                    protocol="v2" if protocol == "legacy_v2" else protocol,
                    provider=provider,
                )
            )

            if once:
                return base
            base["realtime_state"] = "starting"
            _write_status(path, base)
            await _run_with_history_refresh(
                engine=engine,
                settings=settings,
                history_days=history_days,
                tickers=selected,
                status_path=path,
                status=base,
                protocol="v2" if protocol == "legacy_v2" else protocol,
                provider=provider,
                interval_seconds=interval_seconds,
            )
            # The stream adapter runs until cancellation or a terminal error.
            raise RuntimeError("SSI market stream stopped.")
        except asyncio.CancelledError:
            base["state"] = "stopped"
            base["updated_at"] = datetime.now(UTC).isoformat()
            _write_status(path, base)
            raise
        except Exception as exc:
            base["state"] = "retrying"
            base["last_error"] = _safe_error(exc)
            base["updated_at"] = datetime.now(UTC).isoformat()
            _write_status(path, base)
            logger.warning("SSI market worker will retry: %s", base["last_error"])
            if once:
                return base
            await asyncio.sleep(interval_seconds)
        finally:
            if engine is not None:
                engine.dispose()
