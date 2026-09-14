"""Keep the SSI OTP challenge transaction server-side."""

from alembic import op
import sqlalchemy as sa


revision = "0005_otp_transaction_id"
down_revision = "0004_trace_payload"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "provider_auth_sessions",
        sa.Column("otp_transaction_id", sa.String(128), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("provider_auth_sessions", "otp_transaction_id")
