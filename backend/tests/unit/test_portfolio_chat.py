from decimal import Decimal
from uuid import uuid4

import pytest
from app.api.v1 import query
from app.contexts.portfolio.application.analysis import rebalance_portfolio
from app.contexts.portfolio.application.chat import (
    PortfolioChatPlan,
    PrivatePortfolioQuestion,
    plan_portfolio_chat,
)
from app.contexts.portfolio.application.chat_synthesis import (
    portfolio_model_context,
    synthesize_portfolio_chat,
)
from app.contexts.portfolio.application.holding_news import rank_holding_events
from app.contexts.query.application.conversation_history import ConversationOwner
from app.integrations.telegram.commands import parse_command


def test_portfolio_chat_latest_close_preserves_public_lookup():
    request = PortfolioChatPlan(
        status="ready", scope="ticker", ticker="HPG", intents=["allocation"], market_metric="close",
    )
    assert request.uses_portfolio
    assert request.ticker == "HPG"
    assert request.intents == ["allocation"]
    assert request.public_queries == ("Cập nhật giá đóng cửa phiên gần nhất của {ticker}",)


def test_portfolio_chat_historical_pnl_has_no_market_tool():
    request = PortfolioChatPlan(status="historical_pnl")
    assert not request.public_queries


@pytest.mark.asyncio
async def test_gemini_only_receives_projected_symbols_and_requested_weights(monkeypatch):
    analysis = {"cash": "987654", "holdings": [{
        "ticker": "HPG", "weight": "0.4267", "quantity": "1234", "average_cost": "5656",
    }]}
    news = PortfolioChatPlan(status="ready", news_days=7)
    assert portfolio_model_context(analysis, news, None)["positions"] == [{"ticker": "HPG"}]
    context = portfolio_model_context(
        analysis, news.model_copy(update={"needs_weights": True}), None,
    )

    async def generate(_instructions, data, *_args, **_kwargs):
        assert data["portfolio"] == {
            "scope": "all",
            "positions": [{"ticker": "HPG", "weight_percent": "42.67"}],
            "truncated": False,
        }
        assert all(secret not in str(data) for secret in ("987654", "1234", "5656"))
        return '{"answer":"HPG chiếm 42,67% phần cổ phiếu."}'

    monkeypatch.setattr(
        "app.contexts.portfolio.application.chat_synthesis.generate_portfolio_plan", generate,
    )
    answer = await synthesize_portfolio_chat(
        "Mã nào cần quan tâm?", "owner", context, news={}, public_answer="",
    )
    assert answer and "42,67%" in answer


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scope", "ticker", "expected"),
    [("top", None, "MBB"), ("all", None, "MBB"), ("ticker", "VNM", "VNM")],
)
async def test_standalone_allocation_returns_computed_result_without_model_summary(
    monkeypatch, scope, ticker, expected,
):
    holdings = [
        {"ticker": "MBB", "weight": "0.72", "quantity": "300"},
        {"ticker": "VNM", "weight": "0.28", "quantity": "100"},
    ]
    analysis = {
        "status": "complete", "top_holding": holdings[0], "holdings": holdings,
        "market_value": "5000000", "valuation_units_status": "verified",
    }

    class Vault:
        def latest_authenticated_session_id(self, *_args):
            return "test-session"

    async def overview(*_args):
        return {"snapshot": {}}

    async def plan(*_args):
        return PortfolioChatPlan(status="ready", scope=scope, ticker=ticker, intents=["allocation"])

    async def synthesis(*_args, **_kwargs):
        pytest.fail("The model saw a projected list and could infer an incorrect holding count.")

    monkeypatch.setattr(query, "_analysis_overview", overview)
    monkeypatch.setattr(query, "analyze_portfolio", lambda _overview: analysis)
    monkeypatch.setattr(query, "plan_portfolio_chat", plan)
    monkeypatch.setattr(query, "portfolio_ai_allowed", lambda *_args: True)
    monkeypatch.setattr(query, "synthesize_portfolio_chat", synthesis)
    result = await query._execute_portfolio_chat(
        query.QueryRequest(
            question="Mã nào có tỷ trọng lớn nhất trong phần cổ phiếu?",
            conversation_id=uuid4(),
            options=query.QueryOptions(portfolio_account="test-cash"),
        ),
        Vault(), None, None, ConversationOwner.from_credentials(None, "owner-id"), "turn", None,
    )

    assert result.status == "success"
    assert expected in result.portfolio["answer"]
    assert "insight" not in result.portfolio


def test_rebalance_uses_holdings_and_user_target():
    facts = {
        "valuation_complete": True,
        "holdings": [
            {"ticker": "HPG", "weight": "0.90"},
            {"ticker": "MBB", "weight": "0.08"},
            {"ticker": "SSI", "weight": "0.02"},
        ],
    }
    status, answer = rebalance_portfolio(facts, ticker=None, target_percent=None)
    assert status == "clarify" and "HPG" in answer
    status, answer = rebalance_portfolio(facts, ticker="HPG", target_percent=Decimal(60))
    assert status == "complete"
    assert "30 điểm phần trăm" in answer
    assert "MBB: 8% → 32%" in answer
    assert "SSI: 2% → 8%" in answer


@pytest.mark.asyncio
async def test_news_rank_requires_verbatim_issuer_evidence(monkeypatch):
    article = {
        "title": "Tin doanh nghiệp", "excerpt": "Tập đoàn Hòa Phát công bố sản lượng thép mới.",
        "source": "Báo", "url": "https://example.org/1", "published_at": None,
        "tickers": ["HPG", "MBB"],
    }

    async def rank(_instructions, data, *args, **kwargs):
        assert set(data["articles"][0]) == {"id", "title", "excerpt"}
        return """{"events":[
          {"id":0,"ticker":"MBB","quote":"Tập đoàn Hòa Phát công bố sản lượng thép mới."},
          {"id":0,"ticker":"HPG","quote":"Tập đoàn Hòa Phát công bố lợi nhuận mới."},
          {"id":0,"ticker":"HPG","quote":"Tập đoàn Hòa Phát công bố sản lượng thép mới."}
        ]}"""

    monkeypatch.setattr("app.contexts.portfolio.application.chat.generate_portfolio_plan", rank)
    items = await rank_holding_events([article], "owner")
    assert [row["tickers"] for row in items] == [["HPG"]]
    assert items[0]["evidence"] == article["excerpt"]


@pytest.mark.asyncio
async def test_private_question_uses_model_scope_and_days(monkeypatch):
    question = "Phân tích danh mục hiện tại của tôi và đưa ra tin tức liên uan đi"

    async def generate(prompt, **_):
        assert question in prompt or "Trong hai tuần qua" in prompt
        return '{"status":"ready","scope":"all","intents":["overview"],"news_days":12}'

    monkeypatch.setattr(query.gemini_text_to_sql, "_allow", lambda *args, **kwargs: None)
    monkeypatch.setattr(query.gemini_text_to_sql, "_generate", generate)
    request = await plan_portfolio_chat(question, "owner")
    assert request.uses_portfolio and request.all_holdings_news
    assert request.news_days == 12
    assert not request.public_queries
    phrasing = "Trong hai tuần qua có chuyện gì đáng chú ý ở những mã mình đang nắm không?"
    assert (await plan_portfolio_chat(phrasing, "owner")).news_days == 12
    assert parse_command("/portfolio_news 14").news_days == 14
    with pytest.raises(PrivatePortfolioQuestion):
        await plan_portfolio_chat("Số dư của tôi là 123456789 đồng", "owner")


@pytest.mark.asyncio
async def test_mixed_question_keeps_private_facts_and_raw_text_outside_public_plan(monkeypatch):
    owner = ConversationOwner.from_credentials(None, "owner-id")
    selection = "test-cash-001"

    class Vault:
        def latest_authenticated_session_id(self, user_id, service):
            assert user_id == "owner-id"
            return "test-session"

    async def load_portfolio(request, _response, _vault, user_id):
        assert request.account_no == selection
        assert request.session_id == "test-session"
        assert user_id == "owner-id"
        return {"snapshot": {"cash": "987654321"}}

    def analyze(_snapshot):
        return {"holdings": [
            {"ticker": "HPG", "weight": "0.42", "quantity": "20"},
            {"ticker": "MBB", "weight": "0.58", "quantity": "10"},
        ]}

    async def public_plan(request, *args, isolated):
        assert isolated
        assert request.question == "Cập nhật giá đóng cửa phiên gần nhất của HPG."
        assert request.context.ticker == "HPG"
        assert request.context.portfolio_id is None
        assert request.context.period is None
        assert not request.options.portfolio_account
        assert "987654321" not in request.model_dump_json()
        assert "123456789" not in request.model_dump_json()
        return query.QueryResponse(
            trace_id="aq_test", status="success", answer="Giá đóng cửa HPG.",
            claims=[], warnings=[], dataset_snapshot_id="market-test",
        )

    async def plan(question, user_id):
        assert user_id == "owner-id"
        assert "987654321" not in question
        return PortfolioChatPlan(
            status="ready", scope="ticker", ticker="HPG",
            intents=["allocation"], market_metric="close",
        )

    async def synthesis(_question, _user_id, context, *, news, public_answer):
        assert context == {
            "scope": "ticker", "positions": [{"ticker": "HPG", "weight_percent": "42.00"}],
            "truncated": False,
        }
        assert not news
        assert public_answer == "Giá đóng cửa HPG."
        return "HPG chiếm 42% giá trị phần cổ phiếu."

    monkeypatch.setattr(query, "synthesize_portfolio_chat", synthesis)
    monkeypatch.setattr(query, "_analysis_overview", load_portfolio)
    monkeypatch.setattr(query, "analyze_portfolio", analyze)
    monkeypatch.setattr(query, "_execute_owned_plan", public_plan)
    monkeypatch.setattr(query, "plan_portfolio_chat", plan)
    monkeypatch.setattr(query, "portfolio_ai_allowed", lambda *_: True)
    request = query.QueryRequest(
        question=(
            "HPG chiếm bao nhiêu phần trăm danh mục của mình? "
            "Giá đóng cửa phiên gần nhất?"
        ),
        conversation_id=uuid4(),
        context=query.QueryContext(portfolio_id="private-portfolio", period="private period"),
        options=query.QueryOptions(portfolio_account=selection),
    )
    result = await query._execute_portfolio_chat(request, Vault(), None, None, owner, "turn", None)
    assert result.status == "success"
    assert result.portfolio["source"] == "live"
    assert "42,00%" in result.portfolio["answer"]
    assert result.portfolio["insight"] == "HPG chiếm 42% giá trị phần cổ phiếu."
    assert selection not in result.model_dump_json()
