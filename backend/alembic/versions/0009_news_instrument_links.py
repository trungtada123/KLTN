"""Canonical news-to-instrument links without copying instrument metadata."""

import sqlalchemy as sa
from alembic import op

revision = "0009_news_instrument_links"
down_revision = "0008_news_evidence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "news_instruments",
        sa.Column("document_id", sa.String(128), nullable=False),
        sa.Column("instrument_id", sa.String(36), nullable=False),
        sa.Column("mention_type", sa.String(32), nullable=False),
        sa.ForeignKeyConstraint(["document_id"], ["news_documents.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["instrument_id"], ["instruments.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("document_id", "instrument_id"),
    )


def downgrade() -> None:
    op.drop_table("news_instruments")
