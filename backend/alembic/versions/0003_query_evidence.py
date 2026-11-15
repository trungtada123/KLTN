"""Add normalized query trace and evidence tables.

Revision ID: 0003_query_evidence
Revises: 0002_dataset_snapshots
"""

from alembic import op
import sqlalchemy as sa

revision = "0003_query_evidence"
down_revision = "0002_dataset_snapshots"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "query_traces",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("dataset_snapshot_id", sa.String(128), sa.ForeignKey("dataset_snapshots.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("question", sa.Text, nullable=False),
        sa.Column("normalized_query", sa.Text),
        sa.Column("intent", sa.String(32), nullable=False, server_default="market"),
        sa.Column("as_of", sa.DateTime(timezone=True)),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('success', 'partial', 'insufficient_evidence', 'error')", name="ck_query_trace_status"),
    )
    op.create_index("ix_query_traces_user_created", "query_traces", ["user_id", "created_at"])
    op.create_table(
        "claims",
        sa.Column("id", sa.String(96), primary_key=True),
        sa.Column("trace_id", sa.String(64), sa.ForeignKey("query_traces.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("ordinal", sa.Integer, nullable=False),
        sa.Column("statement", sa.Text, nullable=False),
        sa.Column("claim_type", sa.String(32), nullable=False),
        sa.Column("support_status", sa.String(24), nullable=False),
        sa.Column("confidence", sa.Numeric(8, 6)),
        sa.UniqueConstraint("trace_id", "ordinal"),
        sa.UniqueConstraint("trace_id", "id"),
    )
    op.create_table(
        "evidence_spans",
        sa.Column("id", sa.String(96), primary_key=True),
        sa.Column("source_document_id", sa.String(96), nullable=False),
        sa.Column("page", sa.Integer),
        sa.Column("table_id", sa.String(96)),
        sa.Column("row_id", sa.String(96)),
        sa.Column("char_start", sa.Integer),
        sa.Column("char_end", sa.Integer),
        sa.Column("quote", sa.Text, nullable=False),
        sa.Column("locator_hash", sa.String(64), nullable=False),
        sa.UniqueConstraint("source_document_id", "locator_hash"),
    )
    op.create_table(
        "evidence_occurrences",
        sa.Column("id", sa.String(96), primary_key=True),
        sa.Column("trace_id", sa.String(64), sa.ForeignKey("query_traces.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("evidence_span_id", sa.String(96), sa.ForeignKey("evidence_spans.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("retrieval_rank", sa.Integer, nullable=False),
        sa.Column("retrieval_score", sa.Numeric(12, 8)),
        sa.Column("selected_by", sa.String(32)),
        sa.UniqueConstraint("trace_id", "evidence_span_id", "retrieval_rank"),
        sa.UniqueConstraint("trace_id", "id"),
    )
    op.create_table(
        "claim_evidence",
        sa.Column("trace_id", sa.String(64), sa.ForeignKey("query_traces.id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("claim_id", sa.String(96), primary_key=True),
        sa.Column("occurrence_id", sa.String(96), primary_key=True),
        sa.Column("relation", sa.String(24), nullable=False),
        sa.Column("support_score", sa.Numeric(12, 8)),
        sa.ForeignKeyConstraint(["trace_id", "claim_id"], ["claims.trace_id", "claims.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["trace_id", "occurrence_id"], ["evidence_occurrences.trace_id", "evidence_occurrences.id"], ondelete="RESTRICT"),
    )


def downgrade() -> None:
    op.drop_table("claim_evidence")
    op.drop_table("evidence_occurrences")
    op.drop_table("evidence_spans")
    op.drop_table("claims")
    op.drop_index("ix_query_traces_user_created", table_name="query_traces")
    op.drop_table("query_traces")
