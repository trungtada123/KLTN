"""Isolated SSI files. Existing snapshots and OHLC are untouched."""

from alembic import op

revision = "0027_ssi_daily"
down_revision = "0026_news_sync"
branch_labels = depends_on = None

DDL = """
CREATE SCHEMA market_ssi;
CREATE TABLE market_ssi.ssi_files (
    sha256 text PRIMARY KEY CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    ticker text NOT NULL, loaded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (sha256,ticker)
);
CREATE TABLE market_ssi.ssi_daily (
    sha256 text NOT NULL, ticker text NOT NULL, session_date date NOT NULL,
    open_raw numeric(24,4) NOT NULL, high_raw numeric(24,4) NOT NULL,
    low_raw numeric(24,4) NOT NULL, close_raw numeric(24,4) NOT NULL,
    open_adjusted numeric(24,4) NOT NULL, high_adjusted numeric(24,4) NOT NULL,
    low_adjusted numeric(24,4) NOT NULL, close_adjusted numeric(24,4) NOT NULL,
    PRIMARY KEY (sha256,session_date),
    CHECK (0 < low_raw AND low_raw <= least(open_raw, close_raw)
           AND greatest(open_raw, close_raw) <= high_raw),
    CHECK (0 < low_adjusted AND low_adjusted <= least(open_adjusted, close_adjusted)
           AND greatest(open_adjusted, close_adjusted) <= high_adjusted),
    FOREIGN KEY (sha256,ticker) REFERENCES market_ssi.ssi_files(sha256,ticker)
);
CREATE VIEW market_ssi.ssi_daily_latest AS
SELECT d.* FROM market_ssi.ssi_daily d JOIN (
  SELECT DISTINCT ON (ticker) ticker,sha256 FROM market_ssi.ssi_files
  ORDER BY ticker,loaded_at DESC,sha256
) f USING (ticker,sha256);
CREATE TABLE market_ssi.ssi_checks (
    checked_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    ticker text NOT NULL, prior_sha text, incoming_sha text NOT NULL,
    latest_session date NOT NULL, new_sessions int NOT NULL,
    adjusted_changes int NOT NULL, raw_changes int NOT NULL,
    first_changed date, last_changed date
);
CREATE INDEX ssi_ticker_latest ON market_ssi.ssi_files(ticker,loaded_at DESC,sha256);
CREATE INDEX ssi_by_symbol_date ON market_ssi.ssi_daily(ticker,session_date);
CREATE TABLE market_ssi.basis_backup (
    revision_id text NOT NULL, instrument_id text NOT NULL, ts timestamptz NOT NULL,
    sha256 text NOT NULL REFERENCES market_ssi.ssi_files, previous text NOT NULL,
    PRIMARY KEY (revision_id,instrument_id,ts)
);
"""


def upgrade():
    for stmt in DDL.strip().rstrip(";").split(";"):
        op.execute(stmt)


def downgrade():
    op.execute("""DO $$ BEGIN
    IF EXISTS (SELECT FROM market_ssi.ssi_files) OR EXISTS (SELECT FROM market_ssi.basis_backup)
    THEN RAISE EXCEPTION 'Archive versions and restore labels before downgrade'; END IF;
    END $$""")
    op.execute("DROP VIEW market_ssi.ssi_daily_latest")
    for name in ("basis_backup", "ssi_daily", "ssi_checks", "ssi_files"):
        op.execute("DROP TABLE market_ssi." + name)
    op.execute("DROP SCHEMA market_ssi")
