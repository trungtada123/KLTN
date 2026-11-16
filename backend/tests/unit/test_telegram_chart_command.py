import pytest

from app.integrations.telegram.commands import parse_command


@pytest.mark.parametrize(
    ("text", "route"),
    [
        ("/chart fpt", "/asset/FPT"),
        ("/chart@AstroFiBot f p t 1M", "/asset/FPT?range=1m"),
        ("/CHART FPT 3m", "/asset/FPT?range=3m"),
        ("/chart FPT 1y", "/asset/FPT?range=1y"),
        ("/chart FPT all", "/asset/FPT?range=all"),
    ],
)
def test_chart_opens_the_asset_page_with_an_optional_range(text: str, route: str) -> None:
    result = parse_command(text)

    assert result.kind == "chart"
    assert result.ticker == "FPT"
    assert result.route == route
    assert result.query is None
    assert not result.force_refresh


@pytest.mark.parametrize(
    "text",
    [
        "/chart",
        "/chart FPT X",
        "/chart FPT 5d",
        "/chart FPT 1m 3m",
        "/chart //example.com",
        "/chart FPT?range=all",
    ],
)
def test_chart_returns_usage_for_arguments_that_do_not_match_its_route(text: str) -> None:
    result = parse_command(text)

    assert result.kind == "error"
    assert result.route is None
    assert "/chart FPT" in (result.reply or "")
