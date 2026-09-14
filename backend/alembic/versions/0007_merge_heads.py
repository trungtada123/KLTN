"""Merge the FCData-session and portfolio-integrity migration heads."""

from alembic import op


revision = "0007_merge_heads"
down_revision = ("0006_system_fcdata_sessions", "0006_portfolio_integrity_indexes")
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Merge-only revision; both parent migrations have already run.
    pass


def downgrade() -> None:
    # Downgrading the merge restores the two parent heads.
    pass
