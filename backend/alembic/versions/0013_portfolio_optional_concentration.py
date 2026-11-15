"""An empty portfolio has no defined equity concentration index."""

import sqlalchemy as sa
from alembic import op

revision = "0013_portfolio_optional_hhi"
down_revision = "0012_portfolio_sources"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("portfolio_snapshots") as batch:
        batch.alter_column("hhi", existing_type=sa.Numeric(16, 10), nullable=True)


def downgrade() -> None:
    connection = op.get_bind()
    if connection.execute(
        sa.text("SELECT COUNT(*) FROM portfolio_snapshots WHERE hhi IS NULL")
    ).scalar():
        raise RuntimeError("Undefined concentration cannot be replaced with a fabricated value")
    with op.batch_alter_table("portfolio_snapshots") as batch:
        batch.alter_column("hhi", existing_type=sa.Numeric(16, 10), nullable=False)
