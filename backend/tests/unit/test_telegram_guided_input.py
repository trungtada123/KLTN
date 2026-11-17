import pytest
from app.integrations.telegram.commands import parse_callback_data, parse_command
from app.integrations.telegram.interaction import begin_guided, cancel_guided, resolve_guided
from app.integrations.telegram.menu import COMMANDS, menu_content
from app.integrations.telegram.state import SQLiteTelegramState


@pytest.fixture
def state(tmp_path):
    return SQLiteTelegramState(tmp_path / "guided.sqlite3")


@pytest.mark.parametrize(
    "command,reply,expanded,kind",
    [
        ("/price", "fpt", "/price fpt", "query"),
        ("/chart", "FPT 3m", "/chart FPT 3m", "chart"),
        ("/news", "FPT", "/news FPT", "query"),
        ("/history", "f p t 1y", "/history f p t 1y", "query"),
        ("/compare", "FPT VCB", "/compare FPT VCB", "query"),
    ],
)
def test_missing_arguments_wait_for_a_separate_ticker_reply(state, command, reply, expanded, kind):
    prompt = begin_guided(state, 42, command, now=100)
    assert prompt.kind == "prompt"
    assert prompt.query is None
    assert prompt.reply
    resolved = resolve_guided(state, 42, reply, now=101)
    assert resolved == expanded
    assert parse_command(resolved).kind == kind
    assert resolve_guided(state, 42, reply, now=102) is None


def test_pending_input_survives_restart_but_is_isolated_and_expires(state):
    begin_guided(state, 42, "/price", now=100)
    restored = SQLiteTelegramState(state.path)
    assert resolve_guided(restored, 99, "FPT", now=101) is None
    assert resolve_guided(restored, 42, "FPT", now=699) == "/price FPT"
    begin_guided(restored, 42, "/chart", now=1000)
    assert resolve_guided(restored, 42, "FPT", now=1600) is None


@pytest.mark.parametrize("text", [
    "Tiền mặt của công ty mẹ FPT cuối tháng 6/2026 là bao nhiêu?",
    "Theo báo cáo PMS năm 2026, công ty thành lập khi nào?",
    "/menu", "/cancel", "/new", "/price VCB",
])
def test_unrelated_questions_or_another_command_leave_guided_mode(state, text):
    begin_guided(state, 42, "/chart", now=100)
    assert resolve_guided(state, 42, text, now=101) is None
    assert resolve_guided(state, 42, "FPT", now=102) is None
    if not text.startswith("/"):
        assert parse_command(text).query == text


def test_bad_short_reply_shows_command_usage_instead_of_querying_ai(state):
    begin_guided(state, 42, "/chart", now=100)
    resolved = resolve_guided(state, 42, "FPT 5d", now=101)
    assert parse_command(resolved).kind == "error"


def test_cancel_and_prune_clear_only_the_temporary_action(state):
    state.add_watchlist_ticker(42, "FPT")
    begin_guided(state, 42, "/price", now=100)
    assert cancel_guided(state, 42)
    assert resolve_guided(state, 42, "VCB", now=101) is None
    begin_guided(state, 42, "/chart", now=200)
    state.prune(now=800)
    assert resolve_guided(state, 42, "VCB", now=800) is None
    assert state.list_watchlist(42) == ("FPT",)


def test_menu_keeps_four_primary_choices_and_advanced_commands_remain_callable():
    assert [command for command, _ in COMMANDS] == ["start", "new"]
    _, markup = menu_content("https://example.com")
    rows = markup["inline_keyboard"]
    assert [len(row) for row in rows] == [2, 2, 1]
    assert [button["callback_data"] for row in rows[:2] for button in row] == [
        "astro:price", "astro:chart", "astro:financial", "astro:news",
    ]
    assert rows[2][0]["callback_data"] == "astro:more"
    _, more = menu_content("https://example.com", "more")
    for row in more["inline_keyboard"]:
        for button in row:
            if action := button.get("callback_data"):
                assert parse_callback_data(action) is not None
    assert parse_command("/watch FPT").kind == "watch"
    assert parse_command("/price FPT").kind == "query"
    assert parse_command("/chart FPT").kind == "chart"
    assert parse_command("/news FPT").kind == "query"
    assert parse_command("/history FPT 1y").kind == "query"
    assert parse_command("/technical FPT").kind == "query"
