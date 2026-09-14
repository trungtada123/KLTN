"""Allow FCData sessions to use system-scoped credentials.

Revision ID: 0006_system_fcdata_sessions
Revises: 0005_otp_transaction_id
"""

from collections.abc import Sequence

from alembic import op


revision: str = "0006_system_fcdata_sessions"
down_revision: str | None = "0005_otp_transaction_id"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("provider_auth_sessions") as batch_op:
        batch_op.alter_column("credential_id", nullable=True)


def downgrade() -> None:
    with op.batch_alter_table("provider_auth_sessions") as batch_op:
        batch_op.alter_column("credential_id", nullable=False)
