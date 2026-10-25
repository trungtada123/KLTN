"""Keep SSI evidence and unknown realized PnL in immutable portfolio snapshots."""

import sqlalchemy as sa
from alembic import op

revision = "0012_portfolio_sources"
down_revision = "0011_news_occurrence_context"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("portfolio_snapshots") as batch:
        batch.add_column(sa.Column("source_metadata", sa.JSON(), nullable=True))
        batch.alter_column("realized_pnl", existing_type=sa.Numeric(30, 4), nullable=True)


def downgrade() -> None:
    # Unknown values cannot be silently converted to invented realized profits.
    connection = op.get_bind()
    if connection.execute(
        sa.text("SELECT COUNT(*) FROM portfolio_snapshots WHERE realized_pnl IS NULL")
    ).scalar():
        raise RuntimeError("Cannot remove unknown realized PnL without an explicit data migration")
    with op.batch_alter_table("portfolio_snapshots") as batch:
        batch.drop_column("source_metadata")
        batch.alter_column("realized_pnl", existing_type=sa.Numeric(30, 4), nullable=False)
