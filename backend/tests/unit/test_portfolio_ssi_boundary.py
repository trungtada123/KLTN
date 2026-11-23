import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from app.api.v1 import credentials
from app.api.v1 import portfolio as api
from app.contexts.market.infrastructure.ssi_v3_stream import SsiV3MarketEvent
from app.contexts.portfolio.infrastructure.ssi_capture import capture_ssi_snapshot
from app.contexts.portfolio.infrastructure.ssi_quotes import (
    SsiPortfolioQuote,
    quote_from_summary,
    quote_from_trade,
)
from fastapi import HTTPException, Response

OBSERVED = datetime(2026, 10, 4, 1, 0, tzinfo=UTC)


def summary(rows):
    return quote_from_summary(
        {"data": rows}, "FPT", observed_at=OBSERVED, start_date=datetime(2026, 9, 24).date()
    )


def test_daily_price_preserves_date_and_does_not_invent_trade_time():
    quote = summary(
        [
            {"symbol": "FPT", "tradingDate": "02/10/2026", "close": "62100"},
            {"symbol": "FPT", "tradingDate": "2026/09/30", "close": "61000"},
        ]
    )
    assert quote.price == Decimal("62100")
    assert quote.trading_date.isoformat() == "2026-10-02"
    assert quote.as_of is None
    assert quote.observed_at == OBSERVED
    assert quote.metadata()["price_source"] == "ssi-securities-summary"


def test_financial_json_preserves_more_precision_than_a_binary_float():
    original = Decimal("12345678901234567890.123456789")
    encoded = api._decimal_wire({"money": original, "zero": Decimal("0"), "unknown": None})
    assert encoded == {"money": "12345678901234567890.123456789", "zero": "0", "unknown": None}
    assert Decimal(encoded["money"]) == original


def test_daily_price_rejects_lookahead_wrong_symbol_missing_identity_and_nonfinite():
    rows = [
        {"symbol": "FPT", "tradingDate": "2026/10/05", "close": "10"},
        {"symbol": "HPG", "tradingDate": "2026/10/02", "close": "10"},
        {"tradingDate": "2026/10/02", "close": "10"},
        {"symbol": "FPT", "tradingDate": "2026/10/02", "close": "NaN"},
    ]
    assert summary(rows) is None


def test_conflicting_latest_close_is_unknown_instead_of_arbitrary_selection():
    with pytest.raises(ValueError, match="conflicting"):
        summary(
            [
                {"symbol": "FPT", "tradingDate": "2026/10/02", "close": "10"},
                {"symbol": "FPT", "tradingDate": "2026/10/02", "close": "11"},
            ]
        )


def test_trade_quote_checks_topic_time_and_keeps_vietnam_timezone():
    event = SsiV3MarketEvent(
        "DATA", "trade.FPT", {"s": "FPT", "p": "62100", "t": "2026/10/04 07:59:59"}, OBSERVED
    )
    quote = quote_from_trade(event, {"FPT"})
    assert quote.as_of == datetime(2026, 10, 4, 0, 59, 59, tzinfo=UTC)
    assert quote.price == Decimal("62100")
    for topic, channel, stamp in [
        ("quote.FPT", "DATA", "2026/10/04 07:59:59"),
        ("trade.HPG", "DATA", "2026/10/04 07:59:59"),
        ("trade.FPT", "TRADING", "2026/10/04 07:59:59"),
        ("trade.FPT", "DATA", "2026/10/04 08:10:00"),
        ("trade.FPT", "DATA", None),
    ]:
        with pytest.raises(ValueError):
            quote_from_trade(
                SsiV3MarketEvent(channel, topic, {"s": "FPT", "p": "62100", "t": stamp}, OBSERVED),
                {"FPT"},
            )


class Vault:
    def access_token(self, *args):
        return "test-only-token"

    def get(self, *args):
        return (None, SimpleNamespace(consumer_id="test-client"))


class Client:
    calls = []
    position_rows = []
    wrong_ppmmr = False

    def __init__(self, token):
        pass

    async def account_info(self):
        return {
            "data": [
                {"accountNo": "MARGIN", "accountType": "Margin"},
                {"accountNo": "CASH", "accountType": "Cash"},
            ]
        }

    async def balance(self, account, **kwargs):
        self.calls.append(("balance", account))
        return {
            "equity": {"accountNo": account, "accountBalance": "0", "totalDebt": "0"},
            "receivedTime": 1791075600000,
        }

    async def positions(self, account, **kwargs):
        self.calls.append(("position", account))
        return {"equity": self.position_rows}

    async def ppmmr_account(self, account):
        self.calls.append(("ppmmr", account))
        return {
            "equity": {
                "accountNo": "CASH" if self.wrong_ppmmr else account,
                "totalEquity": "0",
                "accountBalance": "500",
                "lmv": "600",
                "totalDebt": "0",
                "liability": "100",
            }
        }


@pytest.fixture
def boundary(monkeypatch):
    Client.calls = []
    Client.position_rows = []
    Client.wrong_ppmmr = False
    monkeypatch.setattr(api, "SsiTradingClient", Client)
    settings = SimpleNamespace(
        ssi_live_enabled=True,
        ssi_stream_url="wss://test.invalid",
        account_auth_enabled=False,
    )
    monkeypatch.setattr(api, "get_settings", lambda: settings)
    monkeypatch.setattr(credentials, "get_settings", lambda: settings)
    monkeypatch.setenv("SSI_CAPTURE_ENABLED", "false")

    async def quotes(token, tickers, **kwargs):
        return {
            ticker: SsiPortfolioQuote(
                ticker, Decimal("100"), "ssi-securities-summary", OBSERVED.date(), OBSERVED
            )
            for ticker in tickers
        }

    monkeypatch.setattr(api, "collect_ssi_quotes", quotes)


@pytest.mark.asyncio
async def test_empty_margin_keeps_requested_account_and_provider_zeros(boundary):
    result = await api.ssi_live_overview(
        api.SsiLiveOverviewRequest(session_id="test-session", account_no="MARGIN"),
        Response(),
        Vault(),
    )
    assert (
        result["requested_account"] == result["resolved_account"] == result["account"] == "MARGIN"
    )
    assert result["data_state"] == "empty_account"
    assert all(account == "MARGIN" for _, account in Client.calls)
    snapshot = result["snapshot"]
    assert snapshot["cash"] == "0"
    assert snapshot["total_debt"] == "0"
    assert snapshot["total_value"] == "0"
    assert snapshot["market_value"] == "0"
    assert snapshot["reported_market_value"] == "600"
    assert snapshot["realized_pnl"] is None


@pytest.mark.asyncio
async def test_mismatched_account_cannot_reach_valuation(boundary):
    Client.wrong_ppmmr = True
    with pytest.raises(HTTPException) as error:
        await api.ssi_live_overview(
            api.SsiLiveOverviewRequest(session_id="test-session", account_no="MARGIN"),
            Response(),
            Vault(),
        )
    assert error.value.status_code == 422
    assert "CASH" not in error.value.detail


@pytest.mark.asyncio
async def test_upstream_failure_is_unavailable_instead_of_invalid_user_input(boundary, monkeypatch):
    async def unavailable(*args, **kwargs):
        raise RuntimeError("provider failed")

    monkeypatch.setattr(Client, "balance", unavailable)
    with pytest.raises(HTTPException) as error:
        await api.ssi_live_overview(
            api.SsiLiveOverviewRequest(session_id="test-session", account_no="MARGIN"),
            Response(),
            Vault(),
        )
    assert error.value.status_code == 503


@pytest.mark.asyncio
async def test_cancelled_endpoint_is_not_returned_as_a_partial_portfolio(boundary, monkeypatch):
    async def cancelled(*args, **kwargs):
        raise asyncio.CancelledError()

    monkeypatch.setattr(Client, "ppmmr_account", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await api.ssi_live_overview(
            api.SsiLiveOverviewRequest(session_id="test-session", account_no="MARGIN"),
            Response(),
            Vault(),
        )


@pytest.mark.asyncio
async def test_unknown_cost_keeps_pnl_unknown_even_with_a_verified_quote(boundary):
    Client.position_rows = [{"accountNo": "CASH", "symbol": "FPT", "quantity": "2"}]
    result = await api.ssi_live_overview(
        api.SsiLiveOverviewRequest(session_id="test-session", account_no="CASH"),
        Response(),
        Vault(),
    )
    snapshot = result["snapshot"]
    row = snapshot["holdings"][0]
    assert (
        Decimal(row["market_value"])
        == Decimal(row["quantity"]) * Decimal(row["market_price"])
        == Decimal("200")
    )
    assert row["average_cost"] is None
    assert row["unrealized_pnl"] is None
    assert snapshot["unrealized_pnl"] is None
    assert snapshot["pnl_complete"] is False
    assert row["price_as_of"] is None
    assert row["price_trading_date"] == "2026-10-04"


@pytest.mark.asyncio
async def test_quote_failure_keeps_provider_equity_but_does_not_invent_a_valuation(
    boundary, monkeypatch
):
    Client.position_rows = [
        {"accountNo": "CASH", "symbol": "FPT", "quantity": "2", "costPrice": "90"}
    ]

    async def unavailable(*args, **kwargs):
        return {}

    monkeypatch.setattr(api, "collect_ssi_quotes", unavailable)
    result = await api.ssi_live_overview(
        api.SsiLiveOverviewRequest(session_id="test-session", account_no="CASH"),
        Response(),
        Vault(),
    )
    snapshot = result["snapshot"]
    assert snapshot["total_value"] == "0"
    assert snapshot["market_value"] is snapshot["unrealized_pnl"] is None
    assert snapshot["holdings"][0]["market_price"] is None
    assert snapshot["valuation_complete"] is False
    assert snapshot["reconciliation"]["calculated_minus_reported_market_value"] is None


def test_capture_compares_lmv_with_complete_valuation_and_never_substitutes_nonmarginable(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("SSI_CAPTURE_DIR", str(tmp_path))
    result = capture_ssi_snapshot(
        account="CASH",
        requested_account="CASH",
        raw={},
        normalized={
            "market_value": None,
            "priced_market_value": Decimal("100"),
            "reported_market_value": Decimal("500"),
            "lmv_non_marginable": Decimal("400"),
            "cash": Decimal("0"),
            "total_debt": None,
            "holdings": [{"market_value": Decimal("100")}, {"market_value": None}],
        },
    )
    comparison = result["comparison"]
    assert comparison["calculated_market_value"] is None
    assert comparison["provider_reported_market_value"] == Decimal("500")
    assert comparison["calculated_minus_reported_market_value"] is None
    assert comparison["calculated_net_value"] is None
