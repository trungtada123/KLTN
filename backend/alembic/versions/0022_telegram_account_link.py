"""Store Telegram account bindings and their one-time proof."""

import sqlalchemy as sa
from alembic import op

revision = "0022_telegram_account_link"
down_revision = "0021_merge_account_market"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "telegram_account_links",
        sa.Column("bot_id", sa.String(20), nullable=False),
        sa.Column("telegram_user_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", sa.String(36)),
        sa.Column("challenge", sa.String(22)),
        sa.Column("code_hash", sa.String(64)),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("linked_at", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint("bot_id", "telegram_user_id"),
        sa.ForeignKeyConstraint(["user_id"], ["account_logins.user_id"], ondelete="CASCADE"),
        sa.UniqueConstraint("bot_id", "user_id", name="uq_telegram_account_links_bot_owner"),
        sa.UniqueConstraint("challenge"),
        sa.CheckConstraint(
            "(user_id IS NULL AND linked_at IS NULL AND challenge IS NOT NULL "
            "AND code_hash IS NOT NULL AND expires_at IS NOT NULL) OR "
            "(user_id IS NOT NULL AND linked_at IS NOT NULL AND challenge IS NULL "
            "AND code_hash IS NULL AND expires_at IS NULL)",
            name="ck_telegram_account_links_state",
        ),
    )
    op.create_index("ix_telegram_account_links_user_id", "telegram_account_links", ["user_id"])
    op.create_index("ix_telegram_account_links_expires_at", "telegram_account_links", ["expires_at"])


def downgrade() -> None:
    op.drop_table("telegram_account_links")
