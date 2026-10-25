import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest
from app.integrations.telegram.state import (
    InvalidTransition,
    PollingLock,
    QueueFull,
    SQLiteTelegramState,
    WatchlistResult,
    resolve_runtime_path,
)


def test_queue_is_bounded_idempotent_and_persists_lifecycle(tmp_path) -> None:
    path = tmp_path / ".runtime" / "telegram" / "state.sqlite3"
    state = SQLiteTelegramState(path, max_queue_size=1)

    assert state.get_offset() is None
    assert state.enqueue_update(8, {"message": {"text": "hello"}}, now=10)
    assert state.offset_at(now=10) == 9
    assert not state.enqueue_update(8, {"message": {"text": "duplicate"}}, now=11)
    with pytest.raises(QueueFull):
        state.enqueue_update(9, {"message": {"text": "backpressure"}}, now=12)
    assert state.offset_at(now=12) == 9

    claimed = state.claim_next(now=13)
    assert claimed is not None
    assert claimed.update_id == claimed["update_id"] == 8
    assert claimed.payload["message"]["text"] == "hello"
    assert claimed.status == "running"
    assert claimed.attempts == 1
    state.complete_update(8, now=14)
    completed = state.get_update(8)
    assert completed.status == "completed"
    assert completed.payload == {}
    assert state.pending_count() == 0
    with pytest.raises(InvalidTransition):
        state.complete_update(8, now=15)


def test_control_updates_have_two_reserved_queue_slots(tmp_path) -> None:
    state = SQLiteTelegramState(tmp_path / "state.sqlite3", max_queue_size=2)
    state.enqueue_update(1, {"message": {"text": "Show FPT"}}, now=10)
    state.enqueue_update(2, {"message": {"text": "Show VCB"}}, now=10)

    with pytest.raises(QueueFull):
        state.enqueue_update(3, {"message": {"text": "Show SSI"}}, now=10)
    assert state.offset_at(now=10) == 3

    assert state.enqueue_update(3, {"message": {"text": "/cancel"}}, now=10)
    with pytest.raises(QueueFull):
        state.enqueue_update(4, {"message": {"text": "Show SSI"}}, now=10)
    assert state.offset_at(now=10) == 4

    assert state.enqueue_update(4, {"message": {"text": "/reset"}}, now=10)
    with pytest.raises(QueueFull):
        state.enqueue_update(5, {"message": {"text": "/cancel"}}, now=10)
    assert state.offset_at(now=10) == 5
    assert state.pending_count() == 4


def test_new_command_and_new_question_callback_use_control_capacity(tmp_path) -> None:
    state = SQLiteTelegramState(tmp_path / "state.sqlite3", max_queue_size=1)
    state.enqueue_update(1, {"message": {"text": "Analyze FPT"}}, now=10)

    assert state.enqueue_update(2, {"message": {"text": "/new"}}, now=11)
    assert state.enqueue_update(
        3,
        {"callback_query": {"data": "astro:new_question"}},
        now=12,
    )

    first_control = state.claim_control_next(now=13)
    assert first_control is not None
    assert first_control.update_id == 2
    assert first_control.priority
    second_control = state.claim_control_next(now=14)
    assert second_control is not None
    assert second_control.update_id == 3
    assert second_control.priority


def test_control_cancels_only_earlier_queued_query_in_same_chat(tmp_path) -> None:
    state = SQLiteTelegramState(tmp_path / "state.sqlite3")

    def message(chat_id: int, text: str) -> dict:
        return {
            "message": {
                "from": {"id": chat_id},
                "chat": {"id": chat_id, "type": "private"},
                "text": text,
            }
        }

    # IDs intentionally do not reflect ordering: Telegram can reset them.
    state.enqueue_update(900, message(501, "Analyze FPT"), now=10)
    state.enqueue_update(4, message(501, "/cancel"), now=11)
    state.enqueue_update(901, message(501, "Analyze VCB"), now=12)
    state.enqueue_update(902, message(502, "Analyze SSI"), now=9)
    control = state.claim_control_next(now=13)
    assert control.update_id == 4

    assert state.cancel_pending_queries(501, before_update_id=4, now=14) == 1
    old_query = state.get_update(900)
    assert old_query.status == "failed"
    assert old_query.failure_code == "cancelled"
    assert old_query.payload == {}
    assert state.get_update(4).status == "running"
    assert state.get_update(901).status == "received"
    assert state.get_update(902).status == "received"
    assert state.pending_count() == 3


def test_restart_fails_running_work_but_keeps_received_work_replayable(tmp_path) -> None:
    path = tmp_path / "state.sqlite3"
    before_restart = SQLiteTelegramState(path)
    before_restart.enqueue_update(40, {"text": "in-flight"}, now=1)
    before_restart.enqueue_update(41, {"text": "waiting"}, now=2)
    assert before_restart.claim_update(40, now=3).status == "running"

    after_restart = SQLiteTelegramState(path)
    assert after_restart.recover_interrupted(now=4) == 1
    interrupted = after_restart.get_update(40)
    assert interrupted.status == "failed"
    assert interrupted.failure_code == "interrupted_on_restart"
    assert interrupted.payload == {}
    assert after_restart.claim_next(now=5).update_id == 41
    after_restart.complete_update(41, now=6)
    assert after_restart.offset_at(now=6) == 42


def test_offset_tracks_last_durably_accepted_update_in_delivery_order(tmp_path) -> None:
    state = SQLiteTelegramState(tmp_path / "state.sqlite3")
    state.enqueue_update(100, {"n": 1})
    assert state.next_offset == 101
    # Telegram can restart update IDs at a random value after a quiet week.
    state.enqueue_update(12, {"n": 2})
    assert state.next_offset == 13


def test_stale_offset_rebaselines_before_telegram_randomizes_update_ids(tmp_path) -> None:
    state = SQLiteTelegramState(tmp_path / "state.sqlite3")
    state.enqueue_update(900_000, {"n": 1}, now=100)

    assert state.offset_at(now=100 + 6 * 24 * 60 * 60 - 1) == 900_001
    assert state.offset_at(now=100 + 6 * 24 * 60 * 60) is None

    # A duplicate response is already durable, so accepting it can refresh the
    # cursor and safely acknowledge the unconfirmed copy without storing text.
    assert not state.enqueue_update(900_000, {"n": 1}, now=100 + 6 * 24 * 60 * 60)
    assert state.offset_at(now=100 + 6 * 24 * 60 * 60) == 900_001


def test_control_updates_are_claimed_ahead_of_normal_queue_items(tmp_path) -> None:
    state = SQLiteTelegramState(tmp_path / "state.sqlite3")
    state.enqueue_update(10, {"message": {"text": "Show FPT"}})
    state.enqueue_update(11, {"message": {"text": "/reset@AstroFiBot"}})
    state.enqueue_update(
        12,
        {"callback_query": {"data": "astro:cancel:abcdef012345"}},
    )
    state.enqueue_update(13, {"message": {"text": "/cancel"}})

    first_control = state.claim_control_next()
    assert first_control.update_id == 11
    assert first_control.priority
    assert state.claim_next().update_id == 12
    assert state.claim_next().update_id == 13
    assert state.claim_next().update_id == 10


def test_schema_v1_migrates_to_priority_queue_without_losing_state(tmp_path) -> None:
    path = tmp_path / "state.sqlite3"
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE telegram_updates (
            update_id INTEGER PRIMARY KEY,
            payload_json TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('received', 'running', 'completed', 'failed')),
            attempts INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            failure_code TEXT
        );
        CREATE INDEX ix_telegram_updates_status_order ON telegram_updates(status, update_id);
        CREATE TABLE telegram_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        INSERT INTO telegram_meta(key, value) VALUES ('last_update_id', '30');
        PRAGMA user_version = 1;
        """
    )
    connection.close()

    state = SQLiteTelegramState(path)
    state.enqueue_update(31, {"message": {"text": "/cancel"}})
    assert state.claim_control_next().update_id == 31


def test_watchlists_are_per_user_ordered_and_bounded(tmp_path) -> None:
    state = SQLiteTelegramState(tmp_path / "state.sqlite3", watchlist_limit=2)

    assert state.add_watchlist_ticker(101, "fpt") == WatchlistResult.ADDED
    assert state.add_watchlist_ticker(101, "VCB") == WatchlistResult.ADDED
    assert state.add_watchlist_ticker(101, "FPT") == WatchlistResult.ALREADY_PRESENT
    assert state.add_watchlist_ticker(101, "HPG") == WatchlistResult.LIMIT_REACHED
    assert state.list_watchlist(101) == ("FPT", "VCB")
    assert state.list_watchlist(202) == ()
    assert state.remove_watchlist_ticker(101, "fpt")
    assert state.list_watchlist(101) == ("VCB",)
    assert state.clear_watchlist(101) == 1
    assert state.list_watchlist(101) == ()


def test_context_expires_and_can_be_reset(tmp_path) -> None:
    state = SQLiteTelegramState(tmp_path / "state.sqlite3", context_ttl_seconds=10)
    state.set_last_ticker("telegram:100", "fpt", now=100)

    assert state.get_last_ticker("telegram:100", now=109) == "FPT"
    assert state.get_last_ticker("telegram:100", now=110) is None
    state.set_last_ticker("telegram:100", "VCB", now=120)
    assert state.clear_context("telegram:100")
    assert state.get_last_ticker("telegram:100", now=121) is None


def test_prune_removes_terminal_history_and_stale_context_but_keeps_cursor(tmp_path) -> None:
    state = SQLiteTelegramState(
        tmp_path / "state.sqlite3",
        context_ttl_seconds=5,
        update_retention_seconds=10,
    )
    state.enqueue_update(55, {"message": {}}, now=1)
    state.claim_next(now=2)
    state.complete_update(55, now=3)
    state.set_last_ticker(2, "FPT", now=1)

    assert state.prune(now=20) == {"updates": 1, "contexts": 1}
    assert state.get_update(55) is None
    assert state.get_last_ticker(2, now=20) is None
    assert state.offset_at(now=20) == 56


def test_concurrent_duplicate_update_insert_is_idempotent(tmp_path) -> None:
    state = SQLiteTelegramState(tmp_path / "state.sqlite3")

    def enqueue(_: int) -> bool:
        return state.enqueue_update(700, {"message": {"text": "one"}})

    with ThreadPoolExecutor(max_workers=8) as pool:
        inserted = list(pool.map(enqueue, range(8)))

    assert inserted.count(True) == 1
    assert inserted.count(False) == 7
    assert state.pending_count() == 1


def test_polling_lock_excludes_second_local_owner_and_releases_cleanly(tmp_path) -> None:
    lock_path = tmp_path / "state.lock"
    first = PollingLock(lock_path)
    second = PollingLock(lock_path)

    assert first.acquire()
    assert not second.acquire()
    first.release()
    assert second.acquire()
    second.release()


def test_explicit_runtime_path_resolves_under_given_root(tmp_path) -> None:
    assert resolve_runtime_path(tmp_path, ".runtime/telegram/state.sqlite3") == (
        tmp_path.resolve() / ".runtime" / "telegram" / "state.sqlite3"
    )


def test_private_backend_conversation_binding_is_scoped_and_survives_restart(tmp_path) -> None:
    path = tmp_path / "telegram.sqlite3"
    capability = "A" * 43
    first = SQLiteTelegramState(path)
    pending = first.ensure_backend_conversation("42", capability, now=1)

    assert pending.conversation_id is None
    assert pending.capability == capability
    first.set_backend_conversation_id(
        "42", "00000000-0000-0000-0000-000000000042", capability, now=2
    )

    restarted = SQLiteTelegramState(path)
    restored = restarted.get_backend_conversation("42")
    other_user = restarted.get_backend_conversation("99")

    assert restored is not None
    assert restored.conversation_id == "00000000-0000-0000-0000-000000000042"
    assert restored.capability == capability
    assert other_user is None
    assert restarted.clear_backend_conversation("42")
    replacement = restarted.ensure_backend_conversation("42", "B" * 43, now=3)
    assert replacement.conversation_id is None
    assert replacement.capability == "B" * 43


def test_private_backend_conversation_rejects_invalid_capability(tmp_path) -> None:
    state = SQLiteTelegramState(tmp_path / "telegram.sqlite3")
    with pytest.raises(ValueError):
        state.ensure_backend_conversation("42", "short")
