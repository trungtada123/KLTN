"""Literal derivative facts, deliberately separate from equity valuation.

The API supplies no verified contract multiplier/mark-price valuation model.
Open and closed positions and SSI/VSDC balances cannot be added as if they
were independent equity holdings or cash buckets.
"""

from copy import deepcopy
from decimal import Decimal, InvalidOperation

_BALANCE = {
    "accountBalance",
    "fee",
    "commission",
    "interest",
    "extInterest",
    "loan",
    "deliveryAmount",
    "floatingPL",
    "tradingPL",
    "totalPL",
    "withdrawable",
    "cashSSI",
    "validNonCashSSI",
    "withdrawableSSI",
    "cashVSDC",
    "validNonCashVSDC",
    "withdrawableVSDC",
}
_PPMMR = _BALANCE | {
    "marginable",
    "depositable",
    "rcCall",
    "nonCashDrawableRCCall",
    "totalAssetSSI",
    "eeSSI",
    "totalAssetVSDC",
    "eeVSDC",
    "spreadMarginSSI",
    "deliveryMarginSSI",
    "marginReqSSI",
    "accountRatioSSI",
    "usedLimitWarningLevel1SSI",
    "usedLimitWarningLevel2SSI",
    "usedLimitWarningLevel3SSI",
    "marginCallSSI",
    "spreadMarginVSDC",
    "deliveryMarginVSDC",
    "marginReqVSDC",
    "accountRatioVSDC",
    "usedLimitWarningLevel1VSDC",
    "usedLimitWarningLevel2VSDC",
    "usedLimitWarningLevel3VSDC",
    "marginCallVSDC",
    "totalEquity",
}
_POSITION = {
    "symbol",
    "long",
    "short",
    "net",
    "bidAvgPrice",
    "askAvgPrice",
    "tradePrice",
    "tradingPL",
    "floatingPL",
}


def normalize_derivative_portfolio(
    raw: dict, *, requested_account: str, position_scope: str = "provider_summary"
) -> dict:
    if position_scope not in {"provider_summary", "provider_detail"}:
        raise ValueError("SSI derivative position scope is invalid")
    warnings = ["derivative_equity_valuation_not_applied"]
    provenance: dict[str, str] = {}

    def section(endpoint: str, *, required: bool = True) -> dict | None:
        payload = raw.get(endpoint)
        body = payload.get("data", payload) if isinstance(payload, dict) else None
        value = body.get("derivative") if isinstance(body, dict) else None
        if value is None and not required:
            return None
        if (
            not isinstance(value, dict)
            or str(value.get("accountNo", "")).strip() != requested_account
        ):
            raise ValueError("SSI derivative account identity or response shape was not verified")
        return value

    def fields(row: dict, allowed: set[str], path: str) -> dict:
        result = {}
        for name, value in row.items():
            if name not in allowed:
                continue
            # Keep numeric provider representations rather than infer units.
            if name != "symbol" and value not in (None, ""):
                try:
                    valid = not isinstance(value, bool) and Decimal(str(value)).is_finite()
                except (InvalidOperation, TypeError, ValueError):
                    valid = False
                if not valid:
                    warnings.append("derivative_invalid_provider_field:" + name)
                    value = None
            if name == "symbol" and not isinstance(value, str):
                value = None
            result[name] = deepcopy(value)
            provenance[path + "." + name] = path + "." + name
        return result

    balance = section("accountBalance")
    positions = section("position")
    ppmmr = section("ppmmrAccount", required=False)
    collections = {}
    for key, output in (
        ("derOpenPositions", "open_positions"),
        ("derClosePositions", "close_positions"),
    ):
        rows = positions.get(key)
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError("SSI derivative position collection was not verified")
        clean = []
        for index, row in enumerate(rows):
            if row.get("accountNo") not in (None, requested_account):
                raise ValueError("SSI derivative position account identity does not match")
            clean.append(fields(row, _POSITION, f"position.derivative.{key}[{index}]"))
        collections[output] = clean
    if ppmmr is None:
        warnings.append("ssi_ppmmr_unavailable")
    return {
        "provider": "ssi-trading",
        "account": requested_account,
        "valuation_schema_version": "ssi-derivative-facts-v1",
        "cash": None,
        "market_value": None,
        "priced_market_value": None,
        "reported_market_value": None,
        "total_value": None,
        "total_equity": None,
        "investment_asset": None,
        "total_debt": None,
        "unrealized_pnl": None,
        "calculated_net_value": None,
        "realized_pnl": None,
        "hhi": None,
        "valuation_complete": False,
        "pnl_complete": False,
        "holdings": [],
        "field_provenance": {},
        "reconciliation": {},
        "derivative": {
            "balance": fields(balance, _BALANCE, "accountBalance.derivative"),
            "ppmmr": fields(ppmmr, _PPMMR, "ppmmrAccount.derivative") if ppmmr else {},
            **collections,
            "balance_available": True,
            "positions_available": True,
            "ppmmr_available": ppmmr is not None,
            "valuation_available": False,
            "valuation_limitations": ["contract_multiplier_and_mark_price_not_verified"],
            "position_scope": position_scope,
            "field_provenance": provenance,
        },
        "warnings": list(dict.fromkeys(warnings)),
    }
