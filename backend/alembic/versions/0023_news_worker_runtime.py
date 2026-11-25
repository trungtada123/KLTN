"""Track RSS worker liveness and one durable Admin refresh request."""

import sqlalchemy as sa
from alembic import op

revision = "0023_news_worker_runtime"
down_revision = "0022_telegram_account_link"
branch_labels = None
depends_on = None


def upgrade() -> None:
    runtime = op.create_table(
        "news_worker_runtime",
        sa.Column("id", sa.String(16), primary_key=True),
        sa.Column("worker_id", sa.String(32)),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True)),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("cycle_started_at", sa.DateTime(timezone=True)),
        sa.Column("last_started_at", sa.DateTime(timezone=True)),
        sa.Column("interval_seconds", sa.Integer()),
        sa.Column("next_due_at", sa.DateTime(timezone=True)),
        sa.Column("request_id", sa.String(32)),
        sa.Column("request_status", sa.String(16)),
        sa.Column("requested_at", sa.DateTime(timezone=True)),
        sa.Column("request_started_at", sa.DateTime(timezone=True)),
        sa.Column("request_completed_at", sa.DateTime(timezone=True)),
        sa.Column("request_outcome", sa.String(16)),
    )
    op.bulk_insert(runtime, [{"id": "rss"}])


def downgrade() -> None:
    op.drop_table("news_worker_runtime")
