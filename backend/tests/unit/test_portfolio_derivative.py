from copy import deepcopy

import pytest
from app.contexts.portfolio.domain.derivative_models import normalize_derivative_portfolio


def payload():
    return {
        "accountBalance": {
            "derivative": {"accountNo": "DER", "accountBalance": "0", "floatingPL": "20"}
        },
        "position": {
            "derivative": {
                "accountNo": "DER",
                "derOpenPositions": [
                    {
                        "symbol": "VN30F2610",
                        "long": "2",
                        "short": "1",
                        "net": "1",
                        "tradePrice": "1500",
                    }
                ],
                "derClosePositions": [{"symbol": "VN30F2610", "long": "1", "tradingPL": "15"}],
            }
        },
        "ppmmrAccount": {
            "derivative": {"accountNo": "DER", "accountBalance": "5", "totalEquity": "25"}
        },
    }


def test_derivative_preserves_separate_provider_facts_and_never_applies_stock_formula():
    raw = payload()
    original = deepcopy(raw)
    result = normalize_derivative_portfolio(raw, requested_account="DER")
    derivative = result["derivative"]
    assert raw == original
    assert derivative["balance"]["accountBalance"] == "0"
    assert derivative["ppmmr"]["accountBalance"] == "5"
    assert len(derivative["open_positions"]) == len(derivative["close_positions"]) == 1
    assert derivative["open_positions"][0]["net"] == "1"
    assert result["market_value"] is result["unrealized_pnl"] is result["cash"] is None
    assert result["holdings"] == []
    assert derivative["valuation_available"] is False
    assert "position.derivative.derOpenPositions[0].tradePrice" in derivative["field_provenance"]


@pytest.mark.parametrize("endpoint", ["accountBalance", "position", "ppmmrAccount"])
def test_derivative_account_identity_is_required_without_disclosing_account_ids(endpoint):
    raw = payload()
    raw[endpoint]["derivative"]["accountNo"] = "DIFFERENT"
    with pytest.raises(ValueError) as failure:
        normalize_derivative_portfolio(raw, requested_account="DER")
    assert "DIFFERENT" not in str(failure.value)


def test_empty_derivative_is_distinct_from_missing_position_collection():
    raw = payload()
    raw["position"]["derivative"]["derOpenPositions"] = []
    raw["position"]["derivative"]["derClosePositions"] = []
    assert normalize_derivative_portfolio(raw, requested_account="DER")["derivative"][
        "positions_available"
    ]
    del raw["position"]["derivative"]["derOpenPositions"]
    with pytest.raises(ValueError, match="collection"):
        normalize_derivative_portfolio(raw, requested_account="DER")


def test_derivative_only_exposes_known_fields_and_keeps_invalid_numbers_unknown():
    raw = payload()
    raw["accountBalance"]["derivative"].update({"fee": "NaN", "apiSecret": "must-not-appear"})
    result = normalize_derivative_portfolio(raw, requested_account="DER")
    assert result["derivative"]["balance"]["fee"] is None
    assert "apiSecret" not in result["derivative"]["balance"]
    assert "must-not-appear" not in str(result)
