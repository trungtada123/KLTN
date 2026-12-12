"""Track resumable object and vector writes for every News revision."""

import sqlalchemy as sa
from alembic import op

revision = "0026_news_sync"
down_revision = "0025_portfolio_ai_consent"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("source_documents", sa.Column("original_url", sa.String(2048)))
    op.add_column("source_documents", sa.Column("author", sa.String(512)))
    op.create_index("ix_source_documents_url", "source_documents", ["canonical_url"])
    op.create_table(
        "news_sync",
        sa.Column(
            "document_id",
            sa.String(128),
            sa.ForeignKey("news_documents.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("model_version", sa.String(256), primary_key=True),
        sa.Column("object_key", sa.String(1024)),
        sa.Column("stored_at", sa.DateTime(timezone=True)),
        sa.Column("indexed_at", sa.DateTime(timezone=True)),
        sa.Column("chunk_count", sa.Integer()),
        sa.Column("verified_at", sa.DateTime(timezone=True)),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_error", sa.String(128)),
        sa.Column("lease_token", sa.String(32)),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
    )
    op.create_index(
        "ix_news_sync_due",
        "news_sync",
        ["model_version", "status", "next_attempt_at", "document_id"],
    )
    op.create_index(
        "ix_news_sync_audit", "news_sync", ["model_version", "status", "verified_at", "document_id"]
    )


def downgrade() -> None:
    op.drop_table("news_sync")
    op.drop_index("ix_source_documents_url", table_name="source_documents")
    op.drop_column("source_documents", "author")
    op.drop_column("source_documents", "original_url")
