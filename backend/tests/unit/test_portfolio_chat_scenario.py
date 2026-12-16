from copy import deepcopy
from types import SimpleNamespace

import pytest
from app.api.v1 import query
from app.contexts.portfolio.application.chat_scenario import parse_scenario, simulate
from app.contexts.portfolio.application.question_interpreter import question_is_private


def sample(verified=True):
    return {"snapshot": {
        "market_value": 3000000, "valuation_complete": True, "pnl_complete": True,
        "unrealized_pnl": -300000,
        "valuation_units_status": "verified" if verified else "unverified",
        "holdings": [
            {"ticker": "HPG", "quantity": 100, "market_price": 20000,
             "market_value": 2000000, "average_cost": 22000, "unrealized_pnl": -200000,
             "price_source": "ssi-v3-trade"},
            {"ticker": "XYZ", "quantity": 10, "market_price": 100000,
             "market_value": 1000000, "average_cost": 110000, "unrealized_pnl": -100000},
        ],
    }}


@pytest.mark.parametrize("q,delta,position,total", [
    ("với danh mục của tôi nếu hpg tăng lên 5% thì tài khoản của tôi sẽ lãi lỗ ra sao",
     "+100.000", "-100.000", "-200.000"),
    ("Nếu cổ phiếu HPG tăng lên 25% thì sao?", "+500.000", "+300.000", "+200.000"),
    ("với danh mục của tôi nếu hpg tăng lên 25.000 thì tài khoản của tôi sẽ lãi lỗ ra sao",
     "+500.000", "+300.000", "+200.000"),
    ("HPG tăng 5% thì danh mục tôi lãi lỗ thế nào?", "+100.000", "-100.000", "-200.000"),
    ("Nếu giá HPG đạt 25k?", "+500.000", "+300.000", "+200.000"),
    ("Giả sử HPG giảm xuống 18.000 đồng", "-200.000", "-400.000", "-500.000"),
    ("Nếu HPG giảm 2,5%", "-50.000", "-250.000", "-350.000"),
])
def test_what_if(q, delta, position, total):
    source = sample()
    before = deepcopy(source)
    status, answer = simulate(source, parse_scenario(q))
    assert status == "complete"
    assert f"Thay đổi giá trị phần cổ phiếu: {delta} đồng" in answer
    assert f"vốn sau mô phỏng: {position} đồng" in answer
    assert f"chưa thực hiện của phần cổ phiếu: {total} đồng" in answer
    assert source == before


@pytest.mark.parametrize("q", [
    "Nếu HPG và FPT tăng 5%", "Nếu HPG lên 25 triệu",
    "Nếu HPG giảm 101%", "Nếu HPG tăng 5% và FPT tăng 2%",
    "Nếu HPG tăng lên 25.00", "Nếu HPG tăng lên 25", "Nếu HPG tăng 500 đồng",
    "Nếu HPG tăng lên 25.000, tôi có 1200 cổ phiếu",
])
def test_ambiguous(q):
    with pytest.raises(ValueError):
        parse_scenario(q)


@pytest.mark.parametrize("q", [
    "Tôi đang lãi lỗ bao nhiêu?", "HPG tăng 5% hôm qua không?",
    "Nếu tái cân bằng HPG lên 25% thì sao?", "Tin tức HPG mới nhất",
])
def test_existing_path(q):
    assert parse_scenario(q) is None


def test_missing_and_unverified():
    source = sample(False)
    s = parse_scenario("Nếu HPG tăng 5%")
    assert question_is_private("tài khoản 12345678")
    status, text = simulate(source, s)
    assert status == "partial" and "theo đơn vị nguồn" in text and "3,33%" in text
    row = source["snapshot"]["holdings"][0]
    row["unrealized_pnl"] = None
    status, text = simulate(source, s)
    assert "Thiếu giá vốn" in text and "+100.000" in text and "-200.000" not in text
    row["market_price"] = None
    assert "Chưa xác minh" in simulate(source, s)[1]
    assert "không có vị thế HBG" in simulate(source, parse_scenario("Nếu HBG tăng 5%"))[1]


@pytest.mark.parametrize("live", [True, False])
@pytest.mark.parametrize("value", ["5%", "25%", "25.000"])
async def test_chat_scenario_stays_local(monkeypatch, live, value):
    async def forbidden(*args, **kwargs):
        pytest.fail("No external planning or synthesis for a private scenario")

    async def overview(body, response, vault, user_id):
        assert body.source == ("live" if live else "saved")
        assert body.account_no == "test-only" and user_id == "test-user"
        return sample(False)

    monkeypatch.setattr(query, "_analysis_overview", overview)
    monkeypatch.setattr(query, "plan_portfolio_chat", forbidden)
    monkeypatch.setattr(query, "synthesize_portfolio_chat", forbidden)
    result = await query._execute_portfolio_chat(
        query.QueryRequest(question=f"Với danh mục của tôi nếu hpg tăng lên {value} thì tài khoản của tôi sẽ lãi lỗ ra sao",
                           options=query.QueryOptions(portfolio_account="test-only")),
        SimpleNamespace(latest_authenticated_session_id=lambda *_: "test" if live else None),
        None, None, SimpleNamespace(user_id="test-user"), "turn", None,
    )
    assert result.owner_scoped and result.portfolio["plan"]["intents"] == ["price_scenario"]
    assert result.status == "partial" and "Ước tính" in result.answer
    assert ("+100.000" if value == "5%" else "+500.000") in result.answer


def test_target_not_applied_to_unknown_scale_or_missing_quote():
    source = sample(False)
    case = parse_scenario("Nếu HPG lên 25.000 đồng")
    row = source["snapshot"]["holdings"][0]
    row.pop("price_source")
    assert "Chưa xác minh được đơn vị" in simulate(source, case)[1]
    row.update(price_source="ssi-v3-trade", market_price=20, market_value=2000)
    assert "Chưa xác minh được đơn vị" in simulate(source, case)[1]


def test_partial_without_other_holdings():
    source = sample()
    source["snapshot"].update(valuation_complete=False, pnl_complete=False)
    status, text = simulate(source, parse_scenario("Nếu HPG tăng 5%"))
    assert status == "partial" and "+100.000" in text and "Chưa đủ dữ liệu" in text
    assert "3,33%" not in text
