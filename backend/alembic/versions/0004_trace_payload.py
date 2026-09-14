"""Persist rendered trace payload fields.

Revision ID: 0004_trace_payload
Revises: 0003_query_evidence
"""

from alembic import op
import sqlalchemy as sa

revision = "0004_trace_payload"
down_revision = "0003_query_evidence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("query_traces", sa.Column("answer", sa.Text, nullable=True))
    op.add_column(
        "query_traces", sa.Column("warnings", sa.JSON, nullable=False, server_default="[]")
    )
    op.execute("UPDATE query_traces SET answer = '' WHERE answer IS NULL")
    # SQLite needs Alembic batch mode to rebuild the table when changing
    # nullability; PostgreSQL also accepts this path.
    with op.batch_alter_table("query_traces") as batch:
        batch.alter_column("answer", nullable=False)


def downgrade() -> None:
    op.drop_column("query_traces", "warnings")
    op.drop_column("query_traces", "answer")
