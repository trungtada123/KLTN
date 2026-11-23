"""Join the account and whole-market migration branches."""

revision = "0021_merge_account_market"
down_revision = ("0018_conversation_account_owner", "0020_admin_console")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
