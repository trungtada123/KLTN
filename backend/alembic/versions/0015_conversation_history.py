"""Persist browser-capability-scoped conversations and query turns."""

import sqlalchemy as sa
from alembic import op

revision = "0015_conversation_history"
down_revision = "0014_portfolio_signed_balances"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "conversations",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("owner_hash", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_conversations_owner_updated",
        "conversations",
        ["owner_hash", "updated_at"],
    )
    op.create_table(
        "conversation_turns",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("conversation_id", sa.String(length=36), nullable=False),
        sa.Column("client_turn_id", sa.String(length=36), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("resolved_question", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("response", sa.JSON(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("request_context", sa.JSON(), nullable=False),
        sa.Column("request_options", sa.JSON(), nullable=False),
        sa.Column("dataset_snapshot_id", sa.String(length=128), nullable=True),
        sa.CheckConstraint(
            "status IN ('accepted', 'running', 'success', 'partial', 'error', 'cancelled')",
            name="ck_conversation_turn_status",
        ),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "conversation_id", "client_turn_id", name="uq_conversation_turn_client_id"
        ),
    )
    op.create_index(
        "ix_conversation_turns_started",
        "conversation_turns",
        ["conversation_id", "started_at"],
    )
    op.create_index(
        "uq_conversation_turn_active",
        "conversation_turns",
        ["conversation_id"],
        unique=True,
        sqlite_where=sa.text("status IN ('accepted', 'running')"),
        postgresql_where=sa.text("status IN ('accepted', 'running')"),
    )
    with op.batch_alter_table("query_traces") as batch:
        batch.add_column(sa.Column("conversation_id", sa.String(length=36), nullable=True))
        batch.add_column(sa.Column("conversation_turn_id", sa.String(length=36), nullable=True))
        batch.create_foreign_key(
            "fk_query_traces_conversation_id_conversations",
            "conversations",
            ["conversation_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch.create_foreign_key(
            "fk_query_traces_conversation_turn_id_conversation_turns",
            "conversation_turns",
            ["conversation_turn_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    with op.batch_alter_table("query_traces") as batch:
        batch.drop_constraint(
            "fk_query_traces_conversation_turn_id_conversation_turns", type_="foreignkey"
        )
        batch.drop_constraint(
            "fk_query_traces_conversation_id_conversations", type_="foreignkey"
        )
        batch.drop_column("conversation_turn_id")
        batch.drop_column("conversation_id")
    op.drop_index("uq_conversation_turn_active", table_name="conversation_turns")
    op.drop_index("ix_conversation_turns_started", table_name="conversation_turns")
    op.drop_table("conversation_turns")
    op.drop_index("ix_conversations_owner_updated", table_name="conversations")
    op.drop_table("conversations")
