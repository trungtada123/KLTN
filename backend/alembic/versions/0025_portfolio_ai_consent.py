"""Remember the account's consent to send portfolio context to Gemini."""

import sqlalchemy as sa
from alembic import op

revision = "0025_portfolio_ai_consent"
down_revision = "0024_market_session_reference"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "account_logins", sa.Column("portfolio_ai_consented_at", sa.DateTime(timezone=True)),
    )


def downgrade() -> None:
    op.drop_column("account_logins", "portfolio_ai_consented_at")
