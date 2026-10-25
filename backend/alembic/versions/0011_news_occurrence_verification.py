"""Preserve each occurrence's verification context when an exact span is reused."""

import sqlalchemy as sa
from alembic import op

revision = "0011_news_occurrence_context"
down_revision = "0010_news_event_known_at"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "evidence_occurrences", sa.Column("verification_metadata", sa.JSON(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("evidence_occurrences", "verification_metadata")

