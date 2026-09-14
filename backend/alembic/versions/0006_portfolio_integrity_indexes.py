"""Add portfolio lookup/index and non-negative snapshot guardrails."""

from alembic import op

revision = "0006_portfolio_integrity_indexes"
down_revision = "0005_otp_transaction_id"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_portfolios_user_provider_account",
        "portfolios",
        ["user_id", "provider_account_no"],
    )
    op.create_index(
        "ix_portfolio_snapshots_latest",
        "portfolio_snapshots",
        ["portfolio_id", "as_of"],
    )
    with op.batch_alter_table("portfolio_snapshots") as batch:
        batch.create_check_constraint(
            "ck_portfolio_snapshot_values",
            "cash >= 0 AND market_value >= 0 AND total_value >= 0",
        )


def downgrade() -> None:
    with op.batch_alter_table("portfolio_snapshots") as batch:
        batch.drop_constraint("ck_portfolio_snapshot_values", type_="check")
    op.drop_index("ix_portfolio_snapshots_latest", table_name="portfolio_snapshots")
    op.drop_index("ix_portfolios_user_provider_account", table_name="portfolios")
