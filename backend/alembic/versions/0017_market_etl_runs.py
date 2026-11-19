"""Durable per-attempt daily market ETL receipts."""

import sqlalchemy as sa
from alembic import op

revision = "0017_market_etl_runs"
down_revision = "0016_market_query_scopes"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "market_etl_runs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("requested_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("requested_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("requested_tickers", sa.JSON(), nullable=False),
        sa.Column("quality", sa.JSON(), nullable=False),
        *(
            sa.Column(name, sa.Integer(), nullable=False)
            for name in [
                "received_count",
                "accepted_count",
                "rejected_count",
                "duplicate_count",
                "bars_inserted",
            ]
        ),
        sa.Column("revision_id", sa.String(36), sa.ForeignKey("market_data_revisions.id")),
        sa.Column("snapshot_id", sa.String(128), sa.ForeignKey("dataset_snapshots.id")),
        sa.Column("error_code", sa.String(80)),
        sa.CheckConstraint(
            "status IN ('running','complete','partial','failed')", name="ck_market_etl_status"
        ),
    )
    op.create_index("ix_market_etl_started", "market_etl_runs", ["started_at"])


def downgrade():
    op.drop_table("market_etl_runs")
