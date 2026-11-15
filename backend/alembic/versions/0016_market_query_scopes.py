"""Pin universe membership and source bounds for immutable Market SQL replay."""

import sqlalchemy as sa
from alembic import op

revision = "0016_market_query_scopes"
down_revision = "0015_conversation_history"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "market_query_scopes",
        sa.Column("snapshot_id", sa.String(length=128), nullable=False),
        sa.Column("manifest", sa.JSON(), nullable=False),
        sa.Column("manifest_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["snapshot_id"], ["dataset_snapshots.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("snapshot_id"),
        sa.UniqueConstraint("manifest_hash"),
    )


def downgrade() -> None:
    op.drop_table("market_query_scopes")
