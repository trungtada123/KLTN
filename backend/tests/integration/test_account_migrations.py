"""Run the account migrations against legacy chat tables with existing data.

This targets the tables changed by 0017/0018 on SQLite, including real 0015/0016
DDL for conversations and market scopes. The full production migration chain
is checked separately on a PostgreSQL database copy.
"""

from datetime import UTC, datetime
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from app.contexts.query.application.conversation_history import (
    ConversationOwner,
    get_conversation_detail,
    owner_hash,
)
from app.contexts.query.infrastructure.owned_query_traces import owned_query_trace
from app.db.models import ConversationRecord, ConversationTurnRecord, QueryTraceRecord
from sqlalchemy.orm import Session

MIGRATIONS = Path(__file__).resolve().parents[2] / "alembic" / "versions"
GUEST = "browser_guest_" + "a" * 48
TELEGRAM = "telegram_chat_" + "b" * 48


def migration(name):
    spec = spec_from_file_location(name, MIGRATIONS / f"{name}.py")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(connection, revision, direction="upgrade"):
    with Operations.context(MigrationContext.configure(connection)):
        getattr(migration(revision), direction)()


def _legacy_prerequisites(connection):
    metadata = sa.MetaData()
    sa.Table(
        "users",
        metadata,
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("email", sa.String(320), unique=True),
        sa.Column("display_name", sa.String(120), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    sa.Table("dataset_snapshots", metadata, sa.Column("id", sa.String(128), primary_key=True))
    sa.Table(
        "query_traces",
        metadata,
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id")),
        sa.Column("dataset_snapshot_id", sa.String(128)),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("normalized_query", sa.Text()),
        sa.Column("intent", sa.String(32), nullable=False),
        sa.Column("as_of", sa.DateTime(timezone=True)),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("answer", sa.Text(), nullable=False),
        sa.Column("warnings", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    metadata.create_all(connection)
    run(connection, "0015_conversation_history")
    run(connection, "0016_market_query_scopes")


def _legacy_snapshot(connection):
    # Ignore only the newly added nullable owner column when comparing content.
    return {
        table: connection.execute(sa.text(statement)).all()
        for table, statement in {
            "conversations": (
                "SELECT id, owner_hash, title, created_at, updated_at "
                "FROM conversations ORDER BY id"
            ),
            "conversation_turns": "SELECT * FROM conversation_turns ORDER BY id",
            "query_traces": "SELECT * FROM query_traces ORDER BY id",
        }.items()
    }


@pytest.fixture
def legacy_database():
    engine = sa.create_engine("sqlite://")
    now = datetime.now(UTC)
    with engine.begin() as connection:
        _legacy_prerequisites(connection)
        metadata = sa.MetaData()
        metadata.reflect(connection)
        ids = []
        for label, capability in (("Guest", GUEST), ("Telegram", TELEGRAM)):
            conversation_id, turn_id = str(uuid4()), str(uuid4())
            trace_id = f"aq_{label.lower()}_legacy"
            payload = {
                "trace_id": trace_id,
                "owner_scoped": True,
                "status": "success",
                "answer": f"Saved {label} answer",
                "claims": [],
                "warnings": [],
                "dataset_snapshot_id": "financial_report",
            }
            connection.execute(
                metadata.tables["conversations"].insert(),
                {
                    "id": conversation_id,
                    "owner_hash": owner_hash(capability),
                    "title": label,
                    "created_at": now,
                    "updated_at": now,
                },
            )
            connection.execute(
                metadata.tables["conversation_turns"].insert(),
                {
                    "id": turn_id,
                    "conversation_id": conversation_id,
                    "client_turn_id": turn_id,
                    "question": "Saved question",
                    "resolved_question": "Saved resolved question",
                    "status": "success",
                    "started_at": now,
                    "finished_at": now,
                    "response": payload,
                    "request_context": {},
                    "request_options": {},
                },
            )
            connection.execute(
                metadata.tables["query_traces"].insert(),
                {
                    "id": f"tr_{label.lower()}_legacy",
                    "user_id": None,
                    "question": "Public saved question",
                    "normalized_query": "public saved question",
                    "intent": "market",
                    "status": "success",
                    "answer": "Saved market answer",
                    "warnings": [],
                    "created_at": now,
                    "conversation_id": conversation_id,
                    "conversation_turn_id": turn_id,
                },
            )
            ids.append((conversation_id, turn_id, trace_id, capability))
    yield engine, ids
    engine.dispose()


def test_0016_to_0018_preserves_guest_and_telegram_history_and_owned_traces(legacy_database):
    engine, ids = legacy_database
    with engine.begin() as connection:
        before = _legacy_snapshot(connection)
        run(connection, "0017_account_auth")
        run(connection, "0018_conversation_account_owner")
        assert _legacy_snapshot(connection) == before
        inspector = sa.inspect(connection)
        columns = {column["name"]: column for column in inspector.get_columns("conversations")}
        assert columns["user_id"]["nullable"] is True
        indexes = {index["name"] for index in inspector.get_indexes("conversations")}
        assert {"ix_conversations_owner_updated", "ix_conversations_user_updated"} <= indexes
        assert any(
            fk["constrained_columns"] == ["user_id"] and fk["referred_table"] == "users"
            for fk in inspector.get_foreign_keys("conversations")
        )
        login_columns = {column["name"] for column in inspector.get_columns("account_logins")}
        assert login_columns == {"user_id", "username", "password_hash"}
        assert "account_actions" not in inspector.get_table_names()
    with Session(engine) as db:
        for conversation_id, turn_id, trace_id, capability in ids:
            owner = ConversationOwner.from_credentials(capability, None)
            detail = get_conversation_detail(db, owner, conversation_id)
            assert detail["turns"][0]["id"] == turn_id
            assert owned_query_trace(db, trace_id, capability)["answer"].startswith("Saved ")
            assert db.get(ConversationRecord, conversation_id).user_id is None
            assert db.get(ConversationTurnRecord, turn_id).response["trace_id"] == trace_id
            assert (
                db.get(QueryTraceRecord, trace_id.replace("aq_", "tr_")).conversation_id
                == conversation_id
            )


def test_account_migrations_downgrade_before_account_use_preserves_all_legacy_rows(legacy_database):
    engine, _ids = legacy_database
    with engine.begin() as connection:
        before = _legacy_snapshot(connection)
        run(connection, "0017_account_auth")
        run(connection, "0018_conversation_account_owner")
        run(connection, "0018_conversation_account_owner", "downgrade")
        run(connection, "0017_account_auth", "downgrade")
        assert _legacy_snapshot(connection) == before
        inspector = sa.inspect(connection)
        assert "user_id" not in {
            column["name"] for column in inspector.get_columns("conversations")
        }
        assert not any(name.startswith("account_") for name in inspector.get_table_names())
