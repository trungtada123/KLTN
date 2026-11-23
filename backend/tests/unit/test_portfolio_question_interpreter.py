import json

import pytest
from app.contexts.portfolio.application.question_interpreter import (
    PortfolioIntent,
    interpret_portfolio_question,
    question_is_private,
)


class Gateway:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []
        self.prompts = []

    def _allow(self, user_id, calls):
        self.calls.append((user_id, calls))

    async def _generate(self, prompt, *, response_schema, max_output_tokens):
        self.prompts.append(prompt)
        assert response_schema["type"] == "OBJECT"
        assert max_output_tokens == 500
        if isinstance(self.payload, Exception):
            raise self.payload
        return json.dumps(self.payload)


def payload(**changes):
    return {
        "status": "ready",
        "intents": ["allocation"],
        "ticker": None,
        "change_percent": None,
        "clarification": None,
        **changes,
    }


@pytest.mark.parametrize(
    "question",
    [
        "Tiền cổ phiếu của tui dồn nhiều nhất ở mã nào?",
        "Mã nào đang kéo lỗ xuống?",
        "Nếu HPG rớt 10% thì phần cổ phiếu tui ra sao?",
        "FPT tăng 2,5% thì sao?",
        "HPG giảm 10 phần trăm thì danh mục thế nào?",
        "Tóm tắt danh mục tui với, có tin gì về các mã đang giữ không?",
    ],
)
def test_plain_question_and_scenario_are_safe_to_interpret(question):
    assert not question_is_private(question)


@pytest.mark.parametrize(
    "question",
    [
        "Số tài khoản SSI của tôi 003C123456 là bao nhiêu?",
        "Tui có 1000 cổ HPG, danh mục tui sao?",
        "Tui nắm ba trăm cổ phiếu FPT",
        "Vốn tui 60 triệu HPG và 40 triệu FPT",
        "Địa chỉ mail tui abc@example.com, xem danh mục nhé",
        "api key của tôi là synthetic-only",
    ],
)
async def test_account_details_and_positions_never_reach_model(question):
    gateway = Gateway(payload())
    result = await interpret_portfolio_question(question, "synthetic-user", gateway)
    assert result.status == "privacy_protected"
    assert gateway.prompts == []
    assert gateway.calls == []


async def test_model_only_receives_question_and_safe_previous_intent():
    gateway = Gateway(
        payload(
            intents=["price_scenario"],
            ticker="HPG",
            change_percent=-10,
        )
    )
    previous = PortfolioIntent(
        status="ready",
        intents=["price_scenario"],
        ticker="HPG",
        change_percent=-5,
    )
    result = await interpret_portfolio_question(
        "Nếu nó giảm 10% thì sao?",
        "private-server-actor",
        gateway,
        previous,
    )
    assert result.status == "ready"
    assert result.change_percent == -10
    input_data = json.loads(gateway.prompts[0].split("INPUT_JSON\n", 1)[1])
    assert set(input_data) == {"question", "previous_intent"}
    assert set(input_data["previous_intent"]) == {"intents", "ticker", "change_percent"}
    assert "private-server-actor" not in gateway.prompts[0]
    assert gateway.calls == [("private-server-actor", 1)]


async def test_multi_intent_acceptance_and_missing_parameter_clarification():
    gateway = Gateway(payload(intents=["allocation", "unrealized_pnl", "news"]))
    result = await interpret_portfolio_question(
        "Tui dồn tiền đâu, lời lỗ sao, có tin gì?", "a", gateway
    )
    assert result.intents == ["allocation", "unrealized_pnl", "news"]
    gateway.payload = payload(
        status="needs_clarification",
        intents=["price_scenario"],
        clarification="Bạn muốn giả định mã nào thay đổi bao nhiêu phần trăm?",
    )
    result = await interpret_portfolio_question("Nếu giảm thì sao?", "a", gateway)
    assert result.status == "needs_clarification"


@pytest.mark.parametrize(
    "response",
    [
        RuntimeError("temporary upstream error containing synthetic token"),
        payload(intents=["execute_trade"]),
        payload(intents=[]),
        payload(intents=["price_scenario"], ticker="HPG", change_percent=None),
        payload(ticker="FPT"),
        payload(source="form"),
        payload(extra_private_amount=100),
    ],
)
async def test_invalid_or_failed_model_keeps_direct_tools_available(response):
    gateway = Gateway(response)
    result = await interpret_portfolio_question("Danh mục của tui tập trung ở đâu?", "a", gateway)
    assert result.status == "model_unavailable"
    assert "lựa chọn" in result.clarification
    assert "synthetic token" not in result.clarification


async def test_unsupported_advice_stays_explicit():
    gateway = Gateway(
        payload(
            status="unsupported",
            intents=[],
            clarification="Bạn có thể xem tỷ trọng của từng mã.",
        )
    )
    result = await interpret_portfolio_question("Tui nên bán mã nào?", "a", gateway)
    assert result.status == "unsupported"


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        (
            "Tính theo giá vốn thì tui đang lời hay lỗ? "
            "Mã nào kéo xuống nhiều nhất, có mã nào đang lời không?",
            "ready",
        ),
        ("So với giá vốn, danh mục đang lỗ bao nhiêu?", "ready"),
        ("Tính theo giá vốn, tui đang lời bao nhiêu nếu bán?", "unsupported"),
        ("So với giá vốn tôi đang lời không, riêng phiên này thay đổi bao nhiêu?", "unsupported"),
        ("Tui đang lời bao nhiêu phần trăm so với giá vốn?", "unsupported"),
        ("Tính lời lỗ đã chốt của các mã tui đã bán theo giá vốn.", "unsupported"),
    ],
)
async def test_cost_based_pnl_refusal_can_only_be_recovered_for_current_total(question, expected):
    gateway = Gateway(payload(status="unsupported", intents=[], clarification="Chưa hỗ trợ."))
    result = await interpret_portfolio_question(question, "synthetic-user", gateway)
    assert result.status == expected
    if expected == "ready":
        assert result.intents == ["unrealized_pnl"]
        assert result.source == "local"
        assert result.clarification is None


@pytest.mark.parametrize(
    "question",
    [
        "Tháng này tính cả tiền nạp rút thì tui đầu tư lời hay lỗ bao nhiêu phần trăm?",
        "Tính hiệu suất năm nay sau khi trừ các khoản nạp tiền và rút tiền.",
    ],
)
async def test_cash_flow_adjusted_return_explains_missing_history_without_model(question):
    gateway = Gateway(RuntimeError("model unavailable"))
    result = await interpret_portfolio_question(question, "synthetic-user", gateway)
    assert result.status == "unsupported"
    assert result.intents == []
    assert "đầu và cuối kỳ" in result.clarification
    assert "từng lần nạp/rút" in result.clarification
    assert gateway.calls == []


@pytest.mark.parametrize("model_percent", [-20, 10, 0])
async def test_scenario_rejects_model_hallucinated_magnitude_or_direction(model_percent):
    gateway = Gateway(
        payload(
            intents=["price_scenario"],
            ticker="HPG",
            change_percent=model_percent,
        )
    )
    result = await interpret_portfolio_question("Giả sử HPG giảm 10% thì sao?", "a", gateway)
    assert result.status == "needs_clarification"


async def test_numeric_percent_written_in_words_suffix_is_grounded():
    gateway = Gateway(
        payload(
            intents=["price_scenario"],
            ticker="FPT",
            change_percent=2.5,
        )
    )
    result = await interpret_portfolio_question("Nếu FPT tăng 2,5 phần trăm thì sao?", "a", gateway)
    assert result.status == "ready"
    assert str(result.change_percent) == "2.5"


async def test_previous_ticker_and_direction_require_clear_followup():
    gateway = Gateway(
        payload(
            intents=["price_scenario"],
            ticker="HPG",
            change_percent=-20,
        )
    )
    previous = PortfolioIntent(
        status="ready",
        intents=["price_scenario"],
        ticker="HPG",
        change_percent=-10,
    )
    result = await interpret_portfolio_question("Còn 20% thì sao?", "a", gateway, previous)
    assert result.status == "ready"
    result = await interpret_portfolio_question("FPT giảm 20% thì sao?", "a", gateway, previous)
    assert result.status == "model_unavailable"
    prompt_input = json.loads(gateway.prompts[-1].split("INPUT_JSON\n", 1)[1])
    assert prompt_input["previous_intent"] is None


async def test_ambiguous_or_multi_stock_scenario_needs_clarification():
    gateway = Gateway(
        payload(
            intents=["price_scenario"],
            ticker="HPG",
            change_percent=-10,
        )
    )
    result = await interpret_portfolio_question(
        "HPG giảm 10%, FPT tăng 5% thì sao?",
        "a",
        gateway,
    )
    assert result.status == "needs_clarification"
