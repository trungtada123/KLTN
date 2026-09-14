"""Add immutable dataset manifests and normalized market memberships.

Revision ID: 0002_dataset_snapshots
Revises: 0001_ssi_market_portfolio
"""

from alembic import op
import sqlalchemy as sa


revision = "0002_dataset_snapshots"
down_revision = "0001_ssi_market_portfolio"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # SQLite cannot ALTER TABLE to add a constrained column directly; batch
    # mode rebuilds the table while remaining valid on PostgreSQL.
    with op.batch_alter_table("quote_events") as batch:
        batch.add_column(
            sa.Column(
                "revision_id",
                sa.String(36),
                sa.ForeignKey("market_data_revisions.id", name="fk_quote_events_revision_id", ondelete="RESTRICT"),
                nullable=True,
            )
        )
    with op.batch_alter_table("market_fundamentals") as batch:
        batch.add_column(
            sa.Column(
                "revision_id",
                sa.String(36),
                sa.ForeignKey("market_data_revisions.id", name="fk_market_fundamentals_revision_id", ondelete="RESTRICT"),
                nullable=True,
            )
        )
    op.create_table(
        "dataset_snapshots",
        sa.Column("id", sa.String(128), primary_key=True),
        sa.Column("slug", sa.String(64), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="published"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("slug", "version"),
        sa.UniqueConstraint("content_hash"),
    )
    op.create_table(
        "snapshot_market_revisions",
        sa.Column(
            "snapshot_id",
            sa.String(128),
            sa.ForeignKey("dataset_snapshots.id", ondelete="RESTRICT"),
            primary_key=True,
        ),
        sa.Column(
            "revision_id",
            sa.String(36),
            sa.ForeignKey("market_data_revisions.id", ondelete="RESTRICT"),
            primary_key=True,
        ),
    )
    op.create_table(
        "snapshot_feature_builds",
        sa.Column(
            "snapshot_id",
            sa.String(128),
            sa.ForeignKey("dataset_snapshots.id", ondelete="RESTRICT"),
            primary_key=True,
        ),
        sa.Column(
            "feature_build_id",
            sa.String(36),
            sa.ForeignKey("market_feature_builds.id", ondelete="RESTRICT"),
            primary_key=True,
        ),
    )


def downgrade() -> None:
    op.drop_table("snapshot_feature_builds")
    op.drop_table("snapshot_market_revisions")
    op.drop_table("dataset_snapshots")
    with op.batch_alter_table("market_fundamentals") as batch:
        batch.drop_column("revision_id")
    with op.batch_alter_table("quote_events") as batch:
        batch.drop_column("revision_id")
