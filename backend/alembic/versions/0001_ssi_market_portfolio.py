"""SSI market and portfolio normalized persistence.

Revision ID: 0001_ssi_market_portfolio
Revises:
"""

from alembic import op
import sqlalchemy as sa

revision = "0001_ssi_market_portfolio"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("email", sa.String(320), unique=True),
        sa.Column("display_name", sa.String(120), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="active"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "provider_credentials",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("service", sa.String(16), nullable=False),
        sa.Column("ciphertext", sa.Text, nullable=False),
        sa.Column("key_version", sa.String(32), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_validated_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("service IN ('fcdata', 'trading')", name="ck_credential_service"),
        sa.UniqueConstraint("user_id", "service", "fingerprint"),
    )
    op.create_index("ix_provider_credentials_user_service", "provider_credentials", ["user_id", "service"])
    op.create_index(
        "uq_provider_credentials_active",
        "provider_credentials",
        ["user_id", "service"],
        unique=True,
        postgresql_where=sa.text("revoked_at IS NULL"),
        sqlite_where=sa.text("revoked_at IS NULL"),
    )
    op.create_table(
        "provider_auth_sessions",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("credential_id", sa.String(36), sa.ForeignKey("provider_credentials.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("service", sa.String(16), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("access_token_ciphertext", sa.Text),
        sa.Column("refresh_token_ciphertext", sa.Text),
        sa.Column("otp_attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_error_code", sa.String(64)),
        sa.CheckConstraint("service IN ('fcdata', 'trading')", name="ck_auth_session_service"),
    )
    op.create_index("ix_provider_auth_sessions_user_expiry", "provider_auth_sessions", ["user_id", "expires_at"])
    op.create_table(
        "instruments",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("ticker", sa.String(16), nullable=False),
        sa.Column("exchange", sa.String(16), nullable=False),
        sa.Column("company_name", sa.String(255), nullable=False),
        sa.Column("sector", sa.String(120), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False, server_default="VND"),
        sa.Column("active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.UniqueConstraint("exchange", "ticker"),
    )
    op.create_table(
        "universe_versions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("slug", sa.String(64), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("effective_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("criteria_json", sa.JSON, nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("status", sa.String(24), nullable=False, server_default="published"),
        sa.UniqueConstraint("slug", "version"),
    )
    op.create_table(
        "universe_memberships",
        sa.Column("universe_version_id", sa.String(36), sa.ForeignKey("universe_versions.id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("instrument_id", sa.String(36), sa.ForeignKey("instruments.id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("rank", sa.Integer, nullable=False),
        sa.Column("inclusion_reason", sa.String(255), nullable=False),
    )
    op.create_table(
        "market_data_revisions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("channel", sa.String(24), nullable=False),
        sa.Column("source_hash", sa.String(64), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("retrieved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("availability_policy", sa.String(64), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.UniqueConstraint("provider", "source_hash"),
    )
    op.create_table(
        "price_bars",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("revision_id", sa.String(36), sa.ForeignKey("market_data_revisions.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("instrument_id", sa.String(36), sa.ForeignKey("instruments.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("timeframe", sa.String(12), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("open", sa.Numeric(24, 6), nullable=False),
        sa.Column("high", sa.Numeric(24, 6), nullable=False),
        sa.Column("low", sa.Numeric(24, 6), nullable=False),
        sa.Column("close", sa.Numeric(24, 6), nullable=False),
        sa.Column("volume", sa.BigInteger, nullable=False),
        sa.Column("value", sa.Numeric(30, 4)),
        sa.Column("timezone", sa.String(64), nullable=False, server_default="Asia/Ho_Chi_Minh"),
        sa.Column("adjustment_type", sa.String(32), nullable=False, server_default="unadjusted"),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("open > 0 AND high > 0 AND low > 0 AND close > 0", name="ck_price_positive"),
        sa.CheckConstraint("low <= open AND low <= close AND high >= open AND high >= close", name="ck_price_ohlc"),
        sa.CheckConstraint("volume >= 0", name="ck_price_volume"),
        sa.UniqueConstraint("revision_id", "instrument_id", "timeframe", "ts"),
    )
    op.create_index("ix_price_bars_instrument_time", "price_bars", ["instrument_id", "timeframe", "ts"])
    op.create_table(
        "quote_events",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("event_id", sa.String(128), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("instrument_id", sa.String(36), sa.ForeignKey("instruments.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("event_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("price", sa.Numeric(24, 6), nullable=False),
        sa.Column("volume", sa.BigInteger, nullable=False),
        sa.Column("channel", sa.String(24), nullable=False, server_default="realtime"),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("price > 0 AND volume >= 0", name="ck_quote_event_values"),
        sa.UniqueConstraint("provider", "event_id"),
    )
    op.create_index("ix_quote_events_instrument_time", "quote_events", ["instrument_id", "event_time"])
    op.create_table(
        "market_fundamentals",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("instrument_id", sa.String(36), sa.ForeignKey("instruments.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revision_hash", sa.String(64), nullable=False),
        sa.Column("market_cap", sa.Numeric(30, 4)), sa.Column("pe", sa.Numeric(16, 8)),
        sa.Column("pb", sa.Numeric(16, 8)), sa.Column("eps", sa.Numeric(24, 8)),
        sa.Column("roe", sa.Numeric(16, 8)), sa.Column("dividend_yield", sa.Numeric(16, 8)),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("provider", "instrument_id", "as_of", "revision_hash"),
    )
    op.create_index("ix_market_fundamentals_instrument_asof", "market_fundamentals", ["instrument_id", "as_of"])
    op.create_table(
        "market_feature_builds",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("feature_set_version", sa.String(32), nullable=False),
        sa.Column("input_revision_set_hash", sa.String(64), nullable=False),
        sa.Column("config_hash", sa.String(64), nullable=False),
        sa.Column("code_commit", sa.String(64), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("feature_set_version", "input_revision_set_hash", "config_hash"),
    )
    op.create_table(
        "market_features",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("feature_build_id", sa.String(36), sa.ForeignKey("market_feature_builds.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("instrument_id", sa.String(36), sa.ForeignKey("instruments.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("timeframe", sa.String(12), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sma20", sa.Numeric(24, 8)), sa.Column("sma50", sa.Numeric(24, 8)), sa.Column("sma200", sa.Numeric(24, 8)),
        sa.Column("rsi14", sa.Numeric(16, 8)), sa.Column("macd", sa.Numeric(24, 8)), sa.Column("signal", sa.Numeric(24, 8)),
        sa.Column("return_1d", sa.Numeric(16, 8)), sa.Column("volatility20", sa.Numeric(16, 8)),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("feature_build_id", "instrument_id", "timeframe", "ts"),
    )
    op.create_index("ix_market_features_instrument_time", "market_features", ["instrument_id", "timeframe", "ts"])
    op.create_table(
        "portfolios",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("provider_account_no", sa.String(64)),
        sa.Column("base_currency", sa.String(3), nullable=False, server_default="VND"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("user_id", "name"),
    )
    op.create_table(
        "portfolio_transactions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("portfolio_id", sa.String(36), sa.ForeignKey("portfolios.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("sequence_no", sa.BigInteger, nullable=False),
        sa.Column("correction_of_id", sa.String(36), sa.ForeignKey("portfolio_transactions.id", ondelete="RESTRICT")),
        sa.Column("instrument_id", sa.String(36), sa.ForeignKey("instruments.id", ondelete="RESTRICT")),
        sa.Column("type", sa.String(24), nullable=False),
        sa.Column("quantity", sa.Numeric(24, 6)), sa.Column("unit_price", sa.Numeric(24, 6)),
        sa.Column("cash_amount", sa.Numeric(30, 4)), sa.Column("fee", sa.Numeric(24, 6), nullable=False, server_default="0"),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("external_id", sa.String(128)),
        sa.CheckConstraint("quantity IS NULL OR quantity > 0", name="ck_portfolio_tx_quantity"),
        sa.CheckConstraint("unit_price IS NULL OR unit_price >= 0", name="ck_portfolio_tx_price"),
        sa.CheckConstraint("fee >= 0", name="ck_portfolio_tx_fee"),
        sa.CheckConstraint(
            "(type IN ('buy', 'sell') AND instrument_id IS NOT NULL AND quantity IS NOT NULL "
            "AND unit_price IS NOT NULL AND cash_amount IS NULL) OR "
            "(type IN ('deposit', 'withdrawal', 'dividend', 'fee') AND instrument_id IS NULL "
            "AND quantity IS NULL AND unit_price IS NULL AND cash_amount IS NOT NULL)",
            name="ck_portfolio_tx_shape",
        ),
        sa.UniqueConstraint("portfolio_id", "sequence_no"), sa.UniqueConstraint("portfolio_id", "external_id"),
    )
    op.create_index("ix_portfolio_transactions_portfolio_time", "portfolio_transactions", ["portfolio_id", "occurred_at"])
    op.create_table(
        "portfolio_snapshots",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("portfolio_id", sa.String(36), sa.ForeignKey("portfolios.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cash", sa.Numeric(30, 4), nullable=False), sa.Column("market_value", sa.Numeric(30, 4), nullable=False),
        sa.Column("total_value", sa.Numeric(30, 4), nullable=False), sa.Column("realized_pnl", sa.Numeric(30, 4), nullable=False),
        sa.Column("unrealized_pnl", sa.Numeric(30, 4), nullable=False), sa.Column("hhi", sa.Numeric(16, 10), nullable=False),
        sa.Column("calculation_version", sa.String(32), nullable=False), sa.Column("ledger_through_sequence", sa.BigInteger, nullable=False),
        sa.Column("ledger_hash", sa.String(64), nullable=False),
        sa.UniqueConstraint("portfolio_id", "as_of", "calculation_version"),
    )
    op.create_table(
        "holding_snapshots",
        sa.Column("snapshot_id", sa.String(36), sa.ForeignKey("portfolio_snapshots.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("instrument_id", sa.String(36), sa.ForeignKey("instruments.id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("quantity", sa.Numeric(24, 6), nullable=False), sa.Column("average_cost", sa.Numeric(24, 6), nullable=False),
        sa.Column("market_price", sa.Numeric(24, 6), nullable=False), sa.Column("market_value", sa.Numeric(30, 4), nullable=False),
        sa.Column("unrealized_pnl", sa.Numeric(30, 4), nullable=False), sa.Column("weight", sa.Numeric(16, 10), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("holding_snapshots")
    op.drop_table("portfolio_snapshots")
    op.drop_index("ix_portfolio_transactions_portfolio_time", table_name="portfolio_transactions")
    op.drop_table("portfolio_transactions")
    op.drop_table("portfolios")
    op.drop_index("ix_market_features_instrument_time", table_name="market_features")
    op.drop_table("market_features")
    op.drop_table("market_feature_builds")
    op.drop_index("ix_price_bars_instrument_time", table_name="price_bars")
    op.drop_table("price_bars")
    op.drop_index("ix_market_fundamentals_instrument_asof", table_name="market_fundamentals")
    op.drop_table("market_fundamentals")
    op.drop_index("ix_quote_events_instrument_time", table_name="quote_events")
    op.drop_table("quote_events")
    op.drop_table("market_data_revisions")
    op.drop_table("universe_memberships")
    op.drop_table("universe_versions")
    op.drop_table("instruments")
    op.drop_index("ix_provider_auth_sessions_user_expiry", table_name="provider_auth_sessions")
    op.drop_table("provider_auth_sessions")
    op.drop_index("ix_provider_credentials_user_service", table_name="provider_credentials")
    op.drop_table("provider_credentials")
    op.drop_table("users")
