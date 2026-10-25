"""Pin event annotation knowledge time in news snapshot manifests."""

import sqlalchemy as sa
from alembic import op

revision = "0010_news_event_known_at"
down_revision = "0009_news_instrument_links"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "snapshot_news_documents",
        sa.Column("event_known_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("snapshot_news_documents", "event_known_at")
