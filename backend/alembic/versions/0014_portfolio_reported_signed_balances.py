"""SSI may report signed cash/equity; preserve them without zero substitution."""

import sqlalchemy as sa
from alembic import op

revision = "0014_portfolio_signed_balances"
down_revision = "0013_portfolio_optional_hhi"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("portfolio_snapshots") as batch:
        batch.drop_constraint("ck_portfolio_snapshot_values", type_="check")
        batch.create_check_constraint("ck_portfolio_snapshot_values", "market_value >= 0")


def downgrade() -> None:
    connection = op.get_bind()
    count = connection.execute(
        sa.text("SELECT COUNT(*) FROM portfolio_snapshots WHERE cash < 0 OR total_value < 0")
    ).scalar()
    if count:
        raise RuntimeError("Signed provider balances cannot be replaced with fabricated zeros")
    with op.batch_alter_table("portfolio_snapshots") as batch:
        batch.drop_constraint("ck_portfolio_snapshot_values", type_="check")
        batch.create_check_constraint(
            "ck_portfolio_snapshot_values", "cash >= 0 AND market_value >= 0 AND total_value >= 0"
        )
