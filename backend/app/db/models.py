from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def new_id() -> str:
    return str(uuid4())


class Base(DeclarativeBase):
    pass


class AdminSessionRecord(Base):
    __tablename__ = "admin_sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    csrf_token: Mapped[str] = mapped_column(String(64))
    auth_version: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class AdminAuditRecord(Base):
    __tablename__ = "admin_audit"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    actor: Mapped[str | None] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(40))
    outcome: Mapped[str] = mapped_column(String(24))
    targets: Mapped[list[str]] = mapped_column(JSON, default=list)


class AdminLoginGateRecord(Base):
    __tablename__ = "admin_login_gate"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    window_started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0)


class NewsWorkerRuntimeRecord(Base):
    __tablename__ = "news_worker_runtime"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    worker_id: Mapped[str | None] = mapped_column(String(32))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cycle_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    interval_seconds: Mapped[int | None] = mapped_column(Integer)
    next_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    request_id: Mapped[str | None] = mapped_column(String(32))
    request_status: Mapped[str | None] = mapped_column(String(16))
    requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    request_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    request_completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    request_outcome: Mapped[str | None] = mapped_column(String(16))


class MarketRuntimeRecord(Base):
    __tablename__ = "market_runtime"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    data: Mapped[dict] = mapped_column(JSON, default=dict)


class MarketSymbolSyncRecord(Base):
    __tablename__ = "market_symbol_sync"
    instrument_id: Mapped[str] = mapped_column(ForeignKey("instruments.id"), primary_key=True)
    status: Mapped[str] = mapped_column(String(24), default="pending")
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_full_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_history_end: Mapped[str | None] = mapped_column(String(10))
    error_code: Mapped[str | None] = mapped_column(String(80))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    rows: Mapped[int] = mapped_column(Integer, default=0)
    revision_id: Mapped[str | None] = mapped_column(ForeignKey("market_data_revisions.id"))
    feature_build_id: Mapped[str | None] = mapped_column(ForeignKey("market_feature_builds.id"))
    quality: Mapped[dict] = mapped_column(JSON, default=dict)


class MarketFullSnapshotRecord(Base):
    __tablename__ = "market_full_snapshots"
    snapshot_id: Mapped[str] = mapped_column(ForeignKey("dataset_snapshots.id"), primary_key=True)
    universe_id: Mapped[str] = mapped_column(ForeignKey("universe_versions.id"))
    manifest: Mapped[dict] = mapped_column(JSON)


class MarketLatestQuoteRecord(Base):
    __tablename__ = "market_latest_quotes"
    instrument_id: Mapped[str] = mapped_column(ForeignKey("instruments.id"), primary_key=True)
    event_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    price: Mapped[Decimal] = mapped_column(Numeric(24, 6))
    volume: Mapped[int] = mapped_column(BigInteger)
    ref_price: Mapped[Decimal | None] = mapped_column(Numeric(24, 6))
    channel: Mapped[str] = mapped_column(String(24))


class MarketSessionReferenceRecord(Base):
    __tablename__ = "market_session_references"
    instrument_id: Mapped[str] = mapped_column(ForeignKey("instruments.id"), primary_key=True)
    trading_date: Mapped[date] = mapped_column(Date, primary_key=True)
    reference_price: Mapped[Decimal] = mapped_column(Numeric(24, 6))
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class UserRecord(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    email: Mapped[str | None] = mapped_column(String(320), unique=True)
    display_name: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(24), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AccountLoginRecord(Base):
    __tablename__ = "account_logins"

    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    username: Mapped[str] = mapped_column(String(40), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    portfolio_ai_consented_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AccountSessionRecord(Base):
    __tablename__ = "account_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("account_logins.user_id", ondelete="CASCADE"), index=True
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class AccountRateRecord(Base):
    __tablename__ = "account_rate_limits"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    attempts: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class TelegramAccountLinkRecord(Base):
    __tablename__ = "telegram_account_links"
    __table_args__ = (
        UniqueConstraint("bot_id", "user_id", name="uq_telegram_account_links_bot_owner"),
        CheckConstraint(
            "(user_id IS NULL AND linked_at IS NULL AND challenge IS NOT NULL "
            "AND code_hash IS NOT NULL AND expires_at IS NOT NULL) OR "
            "(user_id IS NOT NULL AND linked_at IS NOT NULL AND challenge IS NULL "
            "AND code_hash IS NULL AND expires_at IS NULL)",
            name="ck_telegram_account_links_state",
        ),
    )

    bot_id: Mapped[str] = mapped_column(String(20), primary_key=True)
    telegram_user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[str | None] = mapped_column(
        ForeignKey("account_logins.user_id", ondelete="CASCADE"), index=True
    )
    challenge: Mapped[str | None] = mapped_column(String(22), unique=True)
    code_hash: Mapped[str | None] = mapped_column(String(64))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    linked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProviderCredentialRecord(Base):
    __tablename__ = "provider_credentials"
    __table_args__ = (
        UniqueConstraint("user_id", "service", "fingerprint"),
        CheckConstraint("service IN ('fcdata', 'trading')", name="ck_credential_service"),
        Index("ix_provider_credentials_user_service", "user_id", "service"),
        Index(
            "uq_provider_credentials_active",
            "user_id",
            "service",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
            sqlite_where=text("revoked_at IS NULL"),
        ),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    service: Mapped[str] = mapped_column(String(16))
    ciphertext: Mapped[str] = mapped_column(Text)
    key_version: Mapped[str] = mapped_column(String(32))
    fingerprint: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_validated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProviderAuthSessionRecord(Base):
    __tablename__ = "provider_auth_sessions"
    __table_args__ = (
        CheckConstraint("service IN ('fcdata', 'trading')", name="ck_auth_session_service"),
        Index("ix_provider_auth_sessions_user_expiry", "user_id", "expires_at"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    credential_id: Mapped[str | None] = mapped_column(
        ForeignKey("provider_credentials.id", ondelete="RESTRICT"), nullable=True
    )
    service: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(32))
    access_token_ciphertext: Mapped[str | None] = mapped_column(Text)
    refresh_token_ciphertext: Mapped[str | None] = mapped_column(Text)
    otp_attempts: Mapped[int] = mapped_column(Integer, default=0)
    otp_transaction_id: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_error_code: Mapped[str | None] = mapped_column(String(64))


class InstrumentRecord(Base):
    __tablename__ = "instruments"
    __table_args__ = (UniqueConstraint("exchange", "ticker"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    ticker: Mapped[str] = mapped_column(String(16))
    exchange: Mapped[str] = mapped_column(String(16))
    company_name: Mapped[str] = mapped_column(String(255))
    sector: Mapped[str] = mapped_column(String(120))
    currency: Mapped[str] = mapped_column(String(3), default="VND")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    market_sync: Mapped[MarketSymbolSyncRecord | None] = relationship(
        'MarketSymbolSyncRecord',uselist=False,viewonly=True,lazy='raise'
    )


class UniverseVersionRecord(Base):
    __tablename__ = "universe_versions"
    __table_args__ = (UniqueConstraint("slug", "version"), UniqueConstraint("content_hash"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    slug: Mapped[str] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(Integer)
    effective_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    criteria_json: Mapped[dict[str, object]] = mapped_column(JSON)
    content_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24), default="published")


class UniverseMembershipRecord(Base):
    __tablename__ = "universe_memberships"
    universe_version_id: Mapped[str] = mapped_column(
        ForeignKey("universe_versions.id", ondelete="RESTRICT"), primary_key=True
    )
    instrument_id: Mapped[str] = mapped_column(
        ForeignKey("instruments.id", ondelete="RESTRICT"), primary_key=True
    )
    rank: Mapped[int] = mapped_column(Integer)
    inclusion_reason: Mapped[str] = mapped_column(String(255))


class MarketDataRevisionRecord(Base):
    __tablename__ = "market_data_revisions"
    __table_args__ = (
        UniqueConstraint("provider", "source_hash"),
        UniqueConstraint("content_hash"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    provider: Mapped[str] = mapped_column(String(32))
    channel: Mapped[str] = mapped_column(String(24))
    source_hash: Mapped[str] = mapped_column(String(64))
    content_hash: Mapped[str] = mapped_column(String(64))
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    availability_policy: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24))


class MarketEtlRunRecord(Base):
    __tablename__ = "market_etl_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('running','complete','partial','failed')", name="ck_market_etl_status"
        ),
        Index("ix_market_etl_started", "started_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    provider: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    requested_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    requested_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    requested_tickers: Mapped[list] = mapped_column(JSON)
    quality: Mapped[dict] = mapped_column(JSON, default=dict)
    received_count: Mapped[int] = mapped_column(Integer, default=0)
    accepted_count: Mapped[int] = mapped_column(Integer, default=0)
    rejected_count: Mapped[int] = mapped_column(Integer, default=0)
    duplicate_count: Mapped[int] = mapped_column(Integer, default=0)
    bars_inserted: Mapped[int] = mapped_column(Integer, default=0)
    revision_id: Mapped[str | None] = mapped_column(ForeignKey("market_data_revisions.id"))
    snapshot_id: Mapped[str | None] = mapped_column(ForeignKey("dataset_snapshots.id"))
    error_code: Mapped[str | None] = mapped_column(String(80))


class PriceBarRecord(Base):
    __tablename__ = "price_bars"
    __table_args__ = (
        UniqueConstraint("revision_id", "instrument_id", "timeframe", "ts"),
        CheckConstraint(
            "open > 0 AND high > 0 AND low > 0 AND close > 0", name="ck_price_positive"
        ),
        CheckConstraint(
            "low <= open AND low <= close AND high >= open AND high >= close", name="ck_price_ohlc"
        ),
        CheckConstraint("volume >= 0", name="ck_price_volume"),
        Index("ix_price_bars_instrument_time", "instrument_id", "timeframe", "ts"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    revision_id: Mapped[str] = mapped_column(
        ForeignKey("market_data_revisions.id", ondelete="RESTRICT")
    )
    instrument_id: Mapped[str] = mapped_column(ForeignKey("instruments.id", ondelete="RESTRICT"))
    timeframe: Mapped[str] = mapped_column(String(12))
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    open: Mapped[Decimal] = mapped_column(Numeric(24, 6))
    high: Mapped[Decimal] = mapped_column(Numeric(24, 6))
    low: Mapped[Decimal] = mapped_column(Numeric(24, 6))
    close: Mapped[Decimal] = mapped_column(Numeric(24, 6))
    volume: Mapped[int] = mapped_column(BigInteger)
    value: Mapped[Decimal | None] = mapped_column(Numeric(30, 4))
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Ho_Chi_Minh")
    adjustment_type: Mapped[str] = mapped_column(String(32), default="unadjusted")
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class QuoteEventRecord(Base):
    __tablename__ = "quote_events"
    __table_args__ = (
        UniqueConstraint("provider", "event_id"),
        CheckConstraint("price > 0 AND volume >= 0", name="ck_quote_event_values"),
        Index("ix_quote_events_instrument_time", "instrument_id", "event_time"),
        Index("ix_quote_events_retention", "revision_id", "available_at"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(128))
    provider: Mapped[str] = mapped_column(String(32))
    revision_id: Mapped[str | None] = mapped_column(
        ForeignKey("market_data_revisions.id", ondelete="RESTRICT")
    )
    instrument_id: Mapped[str] = mapped_column(ForeignKey("instruments.id", ondelete="RESTRICT"))
    event_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    price: Mapped[Decimal] = mapped_column(Numeric(24, 6))
    volume: Mapped[int] = mapped_column(BigInteger)
    channel: Mapped[str] = mapped_column(String(24), default="realtime")
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class MarketFundamentalRecord(Base):
    __tablename__ = "market_fundamentals"
    __table_args__ = (
        UniqueConstraint("provider", "instrument_id", "as_of", "revision_hash"),
        Index("ix_market_fundamentals_instrument_asof", "instrument_id", "as_of"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    provider: Mapped[str] = mapped_column(String(32))
    revision_id: Mapped[str | None] = mapped_column(
        ForeignKey("market_data_revisions.id", ondelete="RESTRICT")
    )
    instrument_id: Mapped[str] = mapped_column(ForeignKey("instruments.id", ondelete="RESTRICT"))
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revision_hash: Mapped[str] = mapped_column(String(64))
    market_cap: Mapped[Decimal | None] = mapped_column(Numeric(30, 4))
    pe: Mapped[Decimal | None] = mapped_column(Numeric(16, 8))
    pb: Mapped[Decimal | None] = mapped_column(Numeric(16, 8))
    eps: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    roe: Mapped[Decimal | None] = mapped_column(Numeric(16, 8))
    dividend_yield: Mapped[Decimal | None] = mapped_column(Numeric(16, 8))
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class MarketFeatureBuildRecord(Base):
    __tablename__ = "market_feature_builds"
    __table_args__ = (
        UniqueConstraint("feature_set_version", "input_revision_set_hash", "config_hash"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    feature_set_version: Mapped[str] = mapped_column(String(32))
    input_revision_set_hash: Mapped[str] = mapped_column(String(64))
    config_hash: Mapped[str] = mapped_column(String(64))
    code_commit: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MarketFeatureRecord(Base):
    __tablename__ = "market_features"
    __table_args__ = (
        UniqueConstraint("feature_build_id", "instrument_id", "timeframe", "ts"),
        Index("ix_market_features_instrument_time", "instrument_id", "timeframe", "ts"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    feature_build_id: Mapped[str] = mapped_column(
        ForeignKey("market_feature_builds.id", ondelete="RESTRICT")
    )
    instrument_id: Mapped[str] = mapped_column(ForeignKey("instruments.id", ondelete="RESTRICT"))
    timeframe: Mapped[str] = mapped_column(String(12))
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    sma20: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    sma50: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    sma200: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    rsi14: Mapped[Decimal | None] = mapped_column(Numeric(16, 8))
    macd: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    signal: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    return_1d: Mapped[Decimal | None] = mapped_column(Numeric(16, 8))
    volatility20: Mapped[Decimal | None] = mapped_column(Numeric(16, 8))
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DatasetSnapshotRecord(Base):
    """Immutable manifest for a point-in-time collection of canonical data.

    The snapshot stores only identity and hashes. Market rows remain owned by
    their revision tables and are linked through the association tables below,
    avoiding a second copy of OHLCV or feature values.
    """

    __tablename__ = "dataset_snapshots"
    __table_args__ = (
        UniqueConstraint("slug", "version"),
        UniqueConstraint("content_hash"),
    )
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    slug: Mapped[str] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(Integer)
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    content_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24), default="published")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SnapshotMarketRevisionRecord(Base):
    """Many-to-many membership without duplicating market revisions."""

    __tablename__ = "snapshot_market_revisions"
    snapshot_id: Mapped[str] = mapped_column(
        ForeignKey("dataset_snapshots.id", ondelete="RESTRICT"), primary_key=True
    )
    revision_id: Mapped[str] = mapped_column(
        ForeignKey("market_data_revisions.id", ondelete="RESTRICT"), primary_key=True
    )


class SnapshotFeatureBuildRecord(Base):
    """Feature-build membership for reproducible technical indicators."""

    __tablename__ = "snapshot_feature_builds"
    snapshot_id: Mapped[str] = mapped_column(
        ForeignKey("dataset_snapshots.id", ondelete="RESTRICT"), primary_key=True
    )
    feature_build_id: Mapped[str] = mapped_column(
        ForeignKey("market_feature_builds.id", ondelete="RESTRICT"), primary_key=True
    )


class PortfolioRecord(Base):
    __tablename__ = "portfolios"
    __table_args__ = (
        UniqueConstraint("user_id", "name"),
        Index("ix_portfolios_user_provider_account", "user_id", "provider_account_no"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    name: Mapped[str] = mapped_column(String(120))
    # Stable provider account identity; snapshots reference the portfolio and
    # therefore do not repeat this value on every row.
    provider_account_no: Mapped[str | None] = mapped_column(String(64))
    base_currency: Mapped[str] = mapped_column(String(3), default="VND")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PortfolioTransactionRecord(Base):
    __tablename__ = "portfolio_transactions"
    __table_args__ = (
        UniqueConstraint("portfolio_id", "sequence_no"),
        UniqueConstraint("portfolio_id", "external_id"),
        CheckConstraint("quantity IS NULL OR quantity > 0", name="ck_portfolio_tx_quantity"),
        CheckConstraint("unit_price IS NULL OR unit_price >= 0", name="ck_portfolio_tx_price"),
        CheckConstraint("fee >= 0", name="ck_portfolio_tx_fee"),
        CheckConstraint(
            "(type IN ('buy', 'sell') AND instrument_id IS NOT NULL AND quantity IS NOT NULL "
            "AND unit_price IS NOT NULL AND cash_amount IS NULL) OR "
            "(type IN ('deposit', 'withdrawal', 'dividend', 'fee') AND instrument_id IS NULL "
            "AND quantity IS NULL AND unit_price IS NULL AND cash_amount IS NOT NULL)",
            name="ck_portfolio_tx_shape",
        ),
        Index("ix_portfolio_transactions_portfolio_time", "portfolio_id", "occurred_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    portfolio_id: Mapped[str] = mapped_column(ForeignKey("portfolios.id", ondelete="RESTRICT"))
    sequence_no: Mapped[int] = mapped_column(BigInteger)
    correction_of_id: Mapped[str | None] = mapped_column(
        ForeignKey("portfolio_transactions.id", ondelete="RESTRICT")
    )
    instrument_id: Mapped[str | None] = mapped_column(
        ForeignKey("instruments.id", ondelete="RESTRICT")
    )
    type: Mapped[str] = mapped_column(String(24))
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(24, 6))
    unit_price: Mapped[Decimal | None] = mapped_column(Numeric(24, 6))
    cash_amount: Mapped[Decimal | None] = mapped_column(Numeric(30, 4))
    fee: Mapped[Decimal] = mapped_column(Numeric(24, 6), default=0)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    external_id: Mapped[str | None] = mapped_column(String(128))


class PortfolioSnapshotRecord(Base):
    __tablename__ = "portfolio_snapshots"
    __table_args__ = (
        UniqueConstraint("portfolio_id", "as_of", "calculation_version"),
        Index("ix_portfolio_snapshots_latest", "portfolio_id", "as_of"),
        CheckConstraint(
            "market_value >= 0",
            name="ck_portfolio_snapshot_values",
        ),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    portfolio_id: Mapped[str] = mapped_column(ForeignKey("portfolios.id", ondelete="RESTRICT"))
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    cash: Mapped[Decimal] = mapped_column(Numeric(30, 4))
    market_value: Mapped[Decimal] = mapped_column(Numeric(30, 4))
    total_value: Mapped[Decimal] = mapped_column(Numeric(30, 4))
    realized_pnl: Mapped[Decimal | None] = mapped_column(Numeric(30, 4))
    unrealized_pnl: Mapped[Decimal] = mapped_column(Numeric(30, 4))
    hhi: Mapped[Decimal | None] = mapped_column(Numeric(16, 10))
    calculation_version: Mapped[str] = mapped_column(String(32))
    # Immutable provider facts, quote evidence and reconciliation accompany the
    # numerical projection; readers must not reconstruct them from current prices.
    source_metadata: Mapped[dict[str, object] | None] = mapped_column(JSON, nullable=True)
    ledger_through_sequence: Mapped[int] = mapped_column(BigInteger)
    ledger_hash: Mapped[str] = mapped_column(String(64))


class HoldingSnapshotRecord(Base):
    __tablename__ = "holding_snapshots"
    __table_args__ = (
        ForeignKeyConstraint(["instrument_id"], ["instruments.id"], ondelete="RESTRICT"),
    )
    snapshot_id: Mapped[str] = mapped_column(
        ForeignKey("portfolio_snapshots.id", ondelete="CASCADE"), primary_key=True
    )
    instrument_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    quantity: Mapped[Decimal] = mapped_column(Numeric(24, 6))
    average_cost: Mapped[Decimal] = mapped_column(Numeric(24, 6))
    market_price: Mapped[Decimal] = mapped_column(Numeric(24, 6))
    market_value: Mapped[Decimal] = mapped_column(Numeric(30, 4))
    unrealized_pnl: Mapped[Decimal] = mapped_column(Numeric(30, 4))
    weight: Mapped[Decimal] = mapped_column(Numeric(16, 10))


class QueryTraceRecord(Base):
    """Immutable query audit envelope; source facts live outside the trace."""

    __tablename__ = "query_traces"
    __table_args__ = (
        Index("ix_query_traces_user_created", "user_id", "created_at"),
        CheckConstraint(
            "status IN ('success', 'partial', 'insufficient_evidence', 'error')",
            name="ck_query_trace_status",
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    conversation_id: Mapped[str | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True
    )
    conversation_turn_id: Mapped[str | None] = mapped_column(
        ForeignKey("conversation_turns.id", ondelete="SET NULL"), nullable=True
    )
    dataset_snapshot_id: Mapped[str | None] = mapped_column(
        ForeignKey("dataset_snapshots.id", ondelete="RESTRICT")
    )
    question: Mapped[str] = mapped_column(Text)
    normalized_query: Mapped[str | None] = mapped_column(Text)
    intent: Mapped[str] = mapped_column(String(32), default="market")
    as_of: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(24))
    answer: Mapped[str] = mapped_column(Text)
    warnings: Mapped[list[str]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ConversationRecord(Base):
    """A durable chat owned by an account or a browser/Telegram capability."""

    __tablename__ = "conversations"
    __table_args__ = (
        Index("ix_conversations_owner_updated", "owner_hash", "updated_at"),
        Index("ix_conversations_user_updated", "user_id", "updated_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", name="fk_conversations_user_id", ondelete="RESTRICT"),
        nullable=True,
    )
    # A domain-scoped digest for account chats and a capability digest for guest chats.
    owner_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )


class ConversationTurnRecord(Base):
    """User query lifecycle and the answer envelope shown for one chat turn."""

    __tablename__ = "conversation_turns"
    __table_args__ = (
        UniqueConstraint(
            "conversation_id", "client_turn_id", name="uq_conversation_turn_client_id"
        ),
        CheckConstraint(
            "status IN ('accepted', 'running', 'success', 'partial', 'error', 'cancelled')",
            name="ck_conversation_turn_status",
        ),
        Index("ix_conversation_turns_started", "conversation_id", "started_at"),
        Index(
            "uq_conversation_turn_active",
            "conversation_id",
            unique=True,
            sqlite_where=text("status IN ('accepted', 'running')"),
            postgresql_where=text("status IN ('accepted', 'running')"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    # The caller's UUID is also the public turn id, so browser retries and reloads
    # reconcile against the same durable record.
    client_turn_id: Mapped[str] = mapped_column(String(36), nullable=False)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    resolved_question: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    response: Mapped[dict[str, object] | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(Text)
    request_context: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    request_options: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    dataset_snapshot_id: Mapped[str | None] = mapped_column(String(128))


class ClaimRecord(Base):
    __tablename__ = "claims"
    __table_args__ = (
        UniqueConstraint("trace_id", "ordinal"),
        UniqueConstraint("trace_id", "id"),
    )
    id: Mapped[str] = mapped_column(String(96), primary_key=True)
    trace_id: Mapped[str] = mapped_column(ForeignKey("query_traces.id", ondelete="RESTRICT"))
    ordinal: Mapped[int] = mapped_column(Integer)
    statement: Mapped[str] = mapped_column(Text)
    claim_type: Mapped[str] = mapped_column(String(32))
    support_status: Mapped[str] = mapped_column(String(24))
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(8, 6))
    payload: Mapped[dict[str, object] | None] = mapped_column(JSON)


class EvidenceSpanRecord(Base):
    """Canonical source span. It is stored once and reused by many traces."""

    __tablename__ = "evidence_spans"
    __table_args__ = (UniqueConstraint("source_document_id", "locator_hash"),)
    id: Mapped[str] = mapped_column(String(96), primary_key=True)
    source_document_id: Mapped[str] = mapped_column(String(96))
    page: Mapped[int | None] = mapped_column(Integer)
    table_id: Mapped[str | None] = mapped_column(String(96))
    row_id: Mapped[str | None] = mapped_column(String(96))
    char_start: Mapped[int | None] = mapped_column(Integer)
    char_end: Mapped[int | None] = mapped_column(Integer)
    quote: Mapped[str] = mapped_column(Text)
    locator_hash: Mapped[str] = mapped_column(String(64))
    source_metadata: Mapped[dict[str, object] | None] = mapped_column(JSON)


class EvidenceOccurrenceRecord(Base):
    __tablename__ = "evidence_occurrences"
    __table_args__ = (
        UniqueConstraint("trace_id", "evidence_span_id", "retrieval_rank"),
        UniqueConstraint("trace_id", "id"),
    )
    id: Mapped[str] = mapped_column(String(96), primary_key=True)
    trace_id: Mapped[str] = mapped_column(ForeignKey("query_traces.id", ondelete="RESTRICT"))
    evidence_span_id: Mapped[str] = mapped_column(
        ForeignKey("evidence_spans.id", ondelete="RESTRICT")
    )
    retrieval_rank: Mapped[int] = mapped_column(Integer)
    retrieval_score: Mapped[Decimal | None] = mapped_column(Numeric(12, 8))
    selected_by: Mapped[str | None] = mapped_column(String(32))
    verification_metadata: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class ClaimEvidenceRecord(Base):
    __tablename__ = "claim_evidence"
    __table_args__ = (
        ForeignKeyConstraint(
            ["trace_id", "claim_id"], ["claims.trace_id", "claims.id"], ondelete="RESTRICT"
        ),
        ForeignKeyConstraint(
            ["trace_id", "occurrence_id"],
            ["evidence_occurrences.trace_id", "evidence_occurrences.id"],
            ondelete="RESTRICT",
        ),
    )
    trace_id: Mapped[str] = mapped_column(
        ForeignKey("query_traces.id", ondelete="RESTRICT"), primary_key=True
    )
    claim_id: Mapped[str] = mapped_column(primary_key=True)
    occurrence_id: Mapped[str] = mapped_column(primary_key=True)
    relation: Mapped[str] = mapped_column(String(24))
    support_score: Mapped[Decimal | None] = mapped_column(Numeric(12, 8))


class MarketQueryScopeRecord(Base):
    """Immutable SQL scope manifest; legacy dataset snapshots have no inferred mapping."""

    __tablename__ = "market_query_scopes"
    snapshot_id: Mapped[str] = mapped_column(
        ForeignKey("dataset_snapshots.id", ondelete="RESTRICT"), primary_key=True
    )
    manifest: Mapped[dict[str, object]] = mapped_column(JSON)
    manifest_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
