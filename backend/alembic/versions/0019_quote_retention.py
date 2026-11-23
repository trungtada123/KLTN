"""Index bounded realtime retention without scanning pinned history quotes."""

from alembic import op

revision = "0019_quote_retention"
down_revision = "0018_full_market"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index("ix_quote_events_retention", "quote_events", ["revision_id", "available_at"])


def downgrade():
    op.drop_index("ix_quote_events_retention", table_name="quote_events")
