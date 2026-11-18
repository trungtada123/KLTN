"""Attach new conversations to verified Astro Fi accounts."""

import sqlalchemy as sa
from alembic import op

revision = "0018_conversation_account_owner"
down_revision = "0017_account_auth"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("conversations") as batch:
        batch.add_column(sa.Column("user_id", sa.String(36), nullable=True))
        batch.create_foreign_key(
            "fk_conversations_user_id", "users", ["user_id"], ["id"], ondelete="RESTRICT"
        )
        batch.create_index("ix_conversations_user_updated", ["user_id", "updated_at"])


def downgrade() -> None:
    with op.batch_alter_table("conversations") as batch:
        batch.drop_index("ix_conversations_user_updated")
        batch.drop_constraint("fk_conversations_user_id", type_="foreignkey")
        batch.drop_column("user_id")
