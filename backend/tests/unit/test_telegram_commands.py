import pytest

from app.integrations.telegram.commands import parse_callback_data, parse_command


def test_price_accepts_lowercase_and_spaced_tickers() -> None:
    lower = parse_command("/price fpt")
    spaced = parse_command("/price F P T")

    assert lower.kind == spaced.kind == "query"
    assert lower.query == spaced.query == "Cập nhật giá đóng cửa phiên gần nhất của FPT"
    assert lower.force_refresh
    cached = parse_command("/quote fpt")
    assert cached.query == "Giá gần nhất của FPT"
    assert not cached.force_refresh


def test_ordinary_prose_stays_a_natural_language_query() -> None:
    result = parse_command("Phân tích FPT hôm nay")

    assert result.kind == "query"
    assert result.query == "Phân tích FPT hôm nay"
    assert result.ticker is None


def test_query_command_arguments_are_strict() -> None:
    assert parse_command("/price Giá của FPT").kind == "error"
    assert parse_command("/history FPT tomorrow").kind == "error"
    assert parse_command("/compare FPT FPT").kind == "error"
    assert parse_command("/compare FPT VCB").query == "So sánh FPT, VCB"
    assert parse_command("/compare F P T, v c b").query == "So sánh FPT, VCB"
    assert parse_command("/compare FPT,,VCB").kind == "error"


def test_history_and_technical_map_to_shared_query_prompts() -> None:
    history = parse_command("/history hpg 1y")
    spaced_history = parse_command("/history F P T 1y")
    technical = parse_command("/technical F P T")

    assert history.query == "Lịch sử giá đóng cửa của HPG trong 1y"
    assert spaced_history.query == "Lịch sử giá đóng cửa của FPT trong 1y"
    assert technical.query == "Phân tích kỹ thuật của FPT"
    assert history.force_refresh is technical.force_refresh is False


def test_refresh_and_price_request_an_update_while_news_uses_pipeline() -> None:
    refresh = parse_command("/refresh vcb")
    news = parse_command("/news FPT")
    filings = parse_command("/filings FPT")

    assert refresh.query == "Cập nhật giá đóng cửa phiên gần nhất của VCB"
    assert refresh.force_refresh is True
    assert news.kind == filings.kind == "query"
    assert news.query == "Tin tức mới nhất về FPT"
    assert filings.query == "Tìm công bố chính thức gần đây về FPT"


def test_news_without_a_ticker_waits_for_the_users_subject() -> None:
    result = parse_command("/news")

    assert result.kind == "prompt"
    assert result.pending_command == "/news"
    assert result.query is None
    assert "SSI" not in result.reply


@pytest.mark.parametrize("argument,subject", [
    ("live FPT", "FPT"),
    ("live f p t", "FPT"),
    ("live FPT VCB", "FPT VCB"),
    ("LIVE\tFPT, VCB", "FPT, VCB"),
    ("live Tin ngân hàng hôm nay", "Tin ngân hàng hôm nay"),
    ("live FPT livestream tuần này", "FPT livestream tuần này"),
])
@pytest.mark.parametrize("command", ["/news", "/news@AstroFiBot"])
def test_news_live_keeps_explicit_mode_for_every_subject(command, argument, subject):
    result = parse_command(f"{command} {argument}")

    assert result.kind == "query"
    assert result.news_mode == "live"
    assert result.query == f"Tìm trên web giúp tôi các tin tức mới nhất về {subject}."


@pytest.mark.parametrize("mode", ["live", "LIVE", "saved"])
def test_news_mode_alone_preserves_guided_input(mode):
    result = parse_command(f"/news@AstroFiBot {mode}")

    assert result.kind == "prompt"
    assert result.pending_command == f"/news {mode.lower()}"
    assert result.query is None


def test_news_live_still_enforces_query_length_limit():
    assert parse_command("/news live " + "x" * 4001).kind == "error"


def test_news_modes_do_not_change_ordinary_news_or_saved_validation():
    ordinary = parse_command("/news@AstroFiBot FPT VCB")
    assert ordinary.query == "Tin tức mới nhất về FPT VCB"
    assert ordinary.news_mode is None
    prose = parse_command("/news Tin về live stream FPT")
    assert prose.query == "Tin về live stream FPT"
    assert prose.news_mode is None
    saved = parse_command("/news@AstroFiBot saved f p t")
    assert (saved.kind, saved.ticker) == ("saved_news", "FPT")
    assert parse_command("/news saved FPT VCB").kind == "error"


def test_market_and_top_queries_describe_available_data_without_promising_an_index() -> None:
    market = parse_command("/market")
    top = parse_command("/top tăng")

    assert market.query == "Tóm tắt thị trường theo dữ liệu hiện có"
    assert top.query == "Tìm các mã tăng nổi bật trong dữ liệu thị trường hiện có"
    assert "index" not in (market.query or "").lower()


def test_watch_commands_are_typed_and_session_scope_is_adapter_owned() -> None:
    add = parse_command("/watch f p t")
    remove = parse_command("/watch remove VCB")
    clear = parse_command("/watch clear")
    listing = parse_command("/watch")

    assert (add.watch_action, add.ticker) == ("add", "FPT")
    assert (remove.watch_action, remove.ticker) == ("remove", "VCB")
    assert clear.watch_action == "clear"
    assert listing.watch_action == "list"


def test_cancel_new_reset_and_portfolio_do_not_become_query_text() -> None:
    cancel = parse_command("/cancel")
    new = parse_command("/new")
    reset = parse_command("/reset")
    portfolio = parse_command("/portfolio")

    assert cancel.kind == "cancel"
    assert new.kind == "new"
    assert reset.kind == "reset"
    assert parse_command("/new FPT").kind == "error"
    assert portfolio.kind == "menu"
    assert portfolio.menu_section == "portfolio"


def test_unknown_commands_and_bad_arguments_return_clear_replies() -> None:
    unknown = parse_command("/execute secret")
    bad_status = parse_command("/status FPT")

    assert unknown.kind == "error"
    assert "chưa được hỗ trợ" in (unknown.reply or "")
    assert bad_status.kind == "error"


def test_callback_parser_has_a_fixed_allowlist() -> None:
    assert parse_callback_data("astro:menu") == "menu"
    assert parse_callback_data("astro:new_question") == "new_question"
    assert parse_callback_data("astro:open:https://evil.example") is None
    assert parse_callback_data("/reset") is None
