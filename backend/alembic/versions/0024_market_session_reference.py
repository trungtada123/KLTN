"""Persist SSI reference prices by instrument and market session."""

import sqlalchemy as sa
from alembic import op

revision = "0024_market_session_reference"
down_revision = "0023_news_worker_runtime"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "market_session_references",
        sa.Column("instrument_id", sa.String(36), sa.ForeignKey("instruments.id"), primary_key=True),
        sa.Column("trading_date", sa.Date(), primary_key=True),
        sa.Column("reference_price", sa.Numeric(24, 6), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("market_session_references")
