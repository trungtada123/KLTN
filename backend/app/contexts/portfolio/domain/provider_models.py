from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any


@dataclass(frozen=True, slots=True)
class ProviderPosition:
    ticker: str
    quantity: Decimal | None
    average_cost: Decimal | None
    market_price: Decimal | None = None
    provider_market_value: Decimal | None = None
    block_quantity: Decimal | None = None
    dividend_quantity: Decimal | None = None
    buying_quantity: Decimal | None = None
    bought_quantity: Decimal | None = None
    selling_quantity: Decimal | None = None
    sold_quantity: Decimal | None = None
    t1_sell_quantity: Decimal | None = None
    t2_sell_quantity: Decimal | None = None
    sellable_quantity: Decimal | None = None
    restricted_quantity: Decimal | None = None
    mortgage_quantity: Decimal | None = None
    warnings: tuple[str, ...] = ()
    field_provenance: dict[str, str] | None = None


@dataclass(frozen=True, slots=True)
class ProviderPortfolio:
    account: str | None
    cash: Decimal | None
    positions: tuple[ProviderPosition, ...]
    source: str
    withdrawable: Decimal | None = None
    total_debt: Decimal | None = None
    on_hold_cash: Decimal | None = None
    buy_t0: Decimal | None = None
    buy_t1: Decimal | None = None
    buy_t2: Decimal | None = None
    sell_t0: Decimal | None = None
    sell_t1: Decimal | None = None
    sell_t2: Decimal | None = None
    interest_loan: Decimal | None = None
    overdue_fee_loan: Decimal | None = None
    sell_unmatched: Decimal | None = None
    buy_unmatched: Decimal | None = None
    advanced_cash_t0: Decimal | None = None
    advanced_cash_t1: Decimal | None = None
    hold_subscription: Decimal | None = None
    dividend: Decimal | None = None
    investment_asset: Decimal | None = None
    total_assets: Decimal | None = None
    total_equity: Decimal | None = None
    reported_market_value: Decimal | None = None
    bank_balance: Decimal | None = None
    collateral_asset: Decimal | None = None
    equity: Decimal | None = None
    purchasing_power: Decimal | None = None
    margin_ratio: Decimal | None = None
    fees: Decimal | None = None
    interest_ssi: Decimal | None = None
    interest_spv: Decimal | None = None
    loan_value: Decimal | None = None
    liability_ssi: Decimal | None = None
    ee: Decimal | None = None
    ee_cash: Decimal | None = None
    lmv_non_marginable: Decimal | None = None
    ppmmr: dict[str, Decimal | str | None] | None = None
    account_balance_available: bool = True
    positions_available: bool = True
    ppmmr_available: bool = False
    warnings: tuple[str, ...] = ()
    field_provenance: dict[str, str] | None = None


def _value(payload: dict[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in payload and payload[key] is not None:
            return payload[key]
    return default


def _find_position_rows(value: Any, *, depth: int = 0) -> list[Any]:
    """Find SSI position rows across account-type response wrappers.

    SSI's position schema is account-specific. Keep this tolerant at the wire
    boundary, while only accepting dictionaries that look like holdings.
    """
    if depth > 5:
        return []
    if isinstance(value, list):
        if any(isinstance(item, dict) and _looks_like_position(item) for item in value):
            return list(value)
        for item in value:
            found = _find_position_rows(item, depth=depth + 1)
            if found:
                return found
        return []
    if not isinstance(value, dict):
        return []
    if _looks_like_position(value):
        return [value]
    preferred_keys = (
        "data",
        "Data",
        "equity",
        "Equity",
        "positions",
        "Positions",
        "position",
        "positionList",
        "PositionList",
        "holdings",
        "Holdings",
        "items",
        "Items",
        "result",
        "Result",
        "rows",
        "Rows",
        "list",
        "List",
        "accountPosition",
    )
    for key in preferred_keys:
        if key in value:
            found = _find_position_rows(value[key], depth=depth + 1)
            if found:
                return found
    for nested in value.values():
        found = _find_position_rows(nested, depth=depth + 1)
        if found:
            return found
    return []


def _has_position_collection(value: Any, *, depth: int = 0) -> bool:
    """Return whether an SSI response explicitly contains a position collection.

    An empty ``equity``/``positionList`` is a valid cash-only account.  A
    payload with no recognized collection is a contract/mapping failure and
    must not be rendered as an empty portfolio.
    """
    if depth > 5 or not isinstance(value, dict):
        return False
    collection_keys = {
        "equity",
        "positions",
        "position",
        "positionlist",
        "holdings",
        "accountposition",
        "items",
        "rows",
        "list",
    }
    wrapper_keys = {"data", "result"}
    for key, nested in value.items():
        normalized = key.lower().replace("_", "")
        if normalized in collection_keys:
            if isinstance(nested, list):
                return True
            if isinstance(nested, dict) and (
                _looks_like_position(nested) or _has_position_collection(nested, depth=depth + 1)
            ):
                return True
        if normalized in wrapper_keys:
            # Some SSI responses use an empty data array for a successful
            # query with no positions.
            if isinstance(nested, list):
                return True
            if _has_position_collection(nested, depth=depth + 1):
                return True
    return _looks_like_position(value)


def _looks_like_position(row: dict[str, Any]) -> bool:
    code_keys = {
        key.lower().replace("_", "")
        for key in row
        if any(
            token in key.lower().replace("_", "")
            for token in ("symbol", "ticker", "securitycode", "stockcode")
        )
    }
    position_fact_keys = {
        key.lower().replace("_", "")
        for key in row
        if any(
            token in key.lower().replace("_", "")
            for token in (
                "quantity",
                "qty",
                "volume",
                "holding",
                "costprice",
                "averagecost",
                "marketprice",
                "lastprice",
                "marketvalue",
            )
        )
    }
    return bool(code_keys and position_fact_keys)


def _parse_decimal(raw: Any) -> Decimal | None:
    """Parse one provider number without guessing at separators or sentinels."""
    if raw is None or raw == "" or isinstance(raw, bool):
        return None
    if isinstance(raw, str):
        text = raw.strip()
        if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", text):
            return None
    else:
        text = str(raw).strip()
    try:
        value = Decimal(text)
    except (ArithmeticError, InvalidOperation, TypeError, ValueError):
        return None
    return value if value.is_finite() else None


def _decimal_field(
    row: dict[str, Any],
    *names: str,
    warnings: list[str] | None = None,
    context: str | None = None,
) -> Decimal | None:
    raw = _value(row, *names)
    if raw is None or raw == "":
        return None
    result = _parse_decimal(raw)
    if result is None and warnings is not None:
        warnings.append(f"invalid_decimal:{context or names[0]}")
    return result


def _find_balance_row(value: Any, *, depth: int = 0) -> dict[str, Any]:
    """Locate an equity/accountBalance object in SSI's tolerant response wrappers."""
    if depth > 6:
        return {}
    if isinstance(value, list):
        for item in value:
            found = _find_balance_row(item, depth=depth + 1)
            if found:
                return found
        return {}
    if not isinstance(value, dict):
        return {}
    # A balance row is identified by one of the documented account fields.
    if any(
        key in value
        for key in (
            "accountBalance",
            "AccountBalance",
            "withdrawable",
            "Withdrawable",
            "AvailableCash",
            "availableCash",
            "Account",
            "account",
            "totalAssets",
            "TotalAssets",
            "totalEquity",
            "TotalEquity",
            "purchasingPower",
            "PurchasingPower",
            "collateralAsset",
            "CollateralAsset",
        )
    ):
        return value
    for key in (
        "data",
        "Data",
        "equity",
        "Equity",
        "accountBalance",
        "AccountBalance",
        "result",
        "Result",
        "items",
        "Items",
        "rows",
        "Rows",
    ):
        if key in value:
            found = _find_balance_row(value[key], depth=depth + 1)
            if found:
                return found
    for nested in value.values():
        found = _find_balance_row(nested, depth=depth + 1)
        if found:
            return found
    return {}


def _first_present(row: dict[str, Any], *names: str) -> tuple[Any, str | None]:
    for name in names:
        if name in row and row[name] is not None and row[name] != "":
            return row[name], name
    return None, None


def _prefer_reported_decimal(
    primary: dict[str, Any],
    primary_names: tuple[str, ...],
    secondary: dict[str, Decimal | str | None],
    secondary_name: str,
    *,
    field_name: str,
    warnings: list[str],
    provenance: dict[str, str],
) -> Decimal | None:
    raw, raw_name = _first_present(primary, *primary_names)
    primary_value = _parse_decimal(raw) if raw_name else None
    secondary_raw = secondary.get(secondary_name)
    secondary_value = secondary_raw if isinstance(secondary_raw, Decimal) else None

    if raw_name:
        provenance[field_name] = f"accountBalance.{raw_name}"
        if primary_value is None:
            warnings.append(f"invalid_decimal:{field_name}:accountBalance.{raw_name}")
    elif secondary_value is not None:
        provenance[field_name] = f"ppmmrAccount.{secondary_name}"

    if (
        primary_value is not None
        and secondary_value is not None
        and primary_value != secondary_value
    ):
        warnings.append(f"source_conflict:{field_name}:accountBalance_vs_ppmmrAccount")

    # The primary endpoint wins whenever it returned a value, including zero.
    # A secondary value is only a fallback when the primary field was absent.
    return primary_value if raw_name else secondary_value


def normalize_trading_portfolio(
    balance_payload: dict[str, Any],
    positions_payload: dict[str, Any],
    *,
    source: str,
    ppmmr_payload: dict[str, Any] | None = None,
) -> ProviderPortfolio:
    """Normalize SSI facts without conflating missing data, zero, and aliases."""
    balance = _find_balance_row(balance_payload)
    if not balance:
        raise ValueError("SSI accountBalance response has no recognized account balance fields")
    if not _has_position_collection(positions_payload):
        raise ValueError("SSI position response has no recognized position collection")

    balance_equity = _value(balance, "equity", "Equity", default=balance)
    if isinstance(balance_equity, list):
        balance_equity = next((item for item in balance_equity if isinstance(item, dict)), balance)
    if not isinstance(balance_equity, dict):
        balance_equity = balance

    warnings: list[str] = []
    provenance: dict[str, str] = {}
    ppmmr = _normalize_ppmmr(ppmmr_payload, warnings) if ppmmr_payload else {}
    field_names: dict[str, tuple[tuple[str, ...], str]] = {
        "cash": (("accountBalance", "AccountBalance"), "accountBalance"),
        "withdrawable": (("withdrawable", "Withdrawable"), "withdrawable"),
        "total_debt": (("totalDebt", "TotalDebt"), "totalDebt"),
        "on_hold_cash": (("onHoldCash", "OnHoldCash"), "onHoldCash"),
        "buy_t0": (("buyT0", "BuyT0"), "buyT0"),
        "buy_t1": (("buyT1", "BuyT1"), "buyT1"),
        "buy_t2": (("buyT2", "BuyT2"), "buyT2"),
        "sell_t0": (("sellT0", "SellT0"), "sellT0"),
        "sell_t1": (("sellT1", "SellT1"), "sellT1"),
        "sell_t2": (("sellT2", "SellT2"), "sellT2"),
        "interest_loan": (("interestLoan", "InterestLoan"), "interestLoan"),
        "overdue_fee_loan": (("overdueFeeLoan", "OverdueFeeLoan"), "overdueFeeLoan"),
        "sell_unmatched": (("sellUnmatched", "SellUnmatched"), "sellUnmatched"),
        "buy_unmatched": (("buyUnmatched", "BuyUnmatched"), "buyUnmatched"),
        "advanced_cash_t0": (("advancedCashT0", "AdvancedCashT0"), "advancedCashT0"),
        "advanced_cash_t1": (("advancedCashT1", "AdvancedCashT1"), "advancedCashT1"),
        "hold_subscription": (("holdSubscription", "HoldSubscription"), "holdSubscription"),
        "dividend": (("dividend", "Dividend"), "dividend"),
        "investment_asset": (("investmentAsset", "InvestmentAsset"), "investmentAsset"),
        "total_assets": (("totalAssets", "TotalAssets"), "totalAssets"),
        "total_equity": (("totalEquity", "TotalEquity"), "totalEquity"),
        "bank_balance": (("bankBalance", "BankBalance"), "bankBalance"),
        "collateral_asset": (("collateralAsset", "CollateralAsset"), "collateralAsset"),
        "equity": (("equity", "Equity"), "equity"),
        "purchasing_power": (("purchasingPower", "PurchasingPower"), "purchasingPower"),
        "margin_ratio": (("marginRatio", "MarginRatio"), "marginRatio"),
        "fees": (("fees", "Fees"), "fees"),
        "interest_ssi": (("interestSSI", "InterestSSI"), "interestSSI"),
        "interest_spv": (("interestSPV", "InterestSPV"), "interestSPV"),
        "loan_value": (("loanValue", "LoanValue"), "loanValue"),
        "liability_ssi": (("liabilitySSI", "LiabilitySSI"), "liabilitySSI"),
        "ee": (("ee", "EE"), "ee"),
        "ee_cash": (("eeCash", "EECash"), "eeCash"),
        "lmv_non_marginable": (("lmvNonMarginable", "LMVNonMarginable"), "lmvNonMarginable"),
    }
    reported: dict[str, Decimal | None] = {}
    for name, (primary_names, secondary_name) in field_names.items():
        reported[name] = _prefer_reported_decimal(
            balance_equity,
            primary_names,
            ppmmr,
            secondary_name,
            field_name=name,
            warnings=warnings,
            provenance=provenance,
        )

    reported_market_value_raw = ppmmr.get("lmv")
    reported_market_value = (
        reported_market_value_raw if isinstance(reported_market_value_raw, Decimal) else None
    )
    if reported_market_value is not None:
        provenance["reported_market_value"] = "ppmmrAccount.lmv"

    account_raw, account_source = _first_present(
        balance_equity, "accountNo", "AccountNo", "account", "Account", "account_no"
    )
    if account_raw is None:
        account_raw = ppmmr.get("accountNo")
        if account_raw is not None:
            account_source = "ppmmrAccount.accountNo"
    elif account_source:
        account_source = f"accountBalance.{account_source}"
    if account_source:
        provenance["account"] = account_source
    source_accounts = [str(account_raw)] if account_raw is not None else []
    ppmmr_account = ppmmr.get("accountNo")
    if ppmmr_account is not None:
        source_accounts.append(str(ppmmr_account))

    rows = _find_position_rows(positions_payload)
    positions: list[ProviderPosition] = []
    positions_complete = True
    for row in rows:
        if not isinstance(row, dict):
            warnings.append("position_row_unrecognized")
            positions_complete = False
            continue
        ticker_raw = _value(
            row,
            "ticker",
            "Ticker",
            "symbol",
            "Symbol",
            "securityCode",
            "SecurityCode",
            "stockCode",
            "StockCode",
            "code",
            "Code",
        )
        ticker = str(ticker_raw).strip().upper() if ticker_raw is not None else ""
        if not ticker:
            warnings.append("position_missing_ticker")
            positions_complete = False
            continue

        row_warnings: list[str] = []
        row_provenance: dict[str, str] = {}
        _quantity_raw, quantity_source = _first_present(row, "quantity", "Quantity")
        quantity = _decimal_field(
            row, "quantity", "Quantity", warnings=row_warnings, context=f"{ticker}.quantity"
        )
        if quantity_source:
            row_provenance["quantity"] = f"position.{quantity_source}"
        else:
            row_warnings.append(f"missing_field:{ticker}.quantity")

        _cost_raw, cost_source = _first_present(row, "costPrice", "CostPrice")
        average_cost = _decimal_field(
            row, "costPrice", "CostPrice", warnings=row_warnings, context=f"{ticker}.costPrice"
        )
        if average_cost is not None and average_cost < 0:
            average_cost = None
            row_warnings.append(f"invalid_negative_cost:{ticker}")
        if cost_source:
            row_provenance["average_cost"] = f"position.{cost_source}"
        else:
            row_warnings.append(f"missing_field:{ticker}.costPrice")

        market_price = _decimal_field(
            row,
            "market_price",
            "MarketPrice",
            "last_price",
            "LastPrice",
            "marketPrice",
            "currentPrice",
            "CurrentPrice",
            "lastTradedPrice",
            "LastTradedPrice",
            warnings=row_warnings,
            context=f"{ticker}.provider_market_price",
        )
        provider_market_value = _decimal_field(
            row,
            "market_value",
            "MarketValue",
            "value",
            "Value",
            "marketValue",
            "marketValuation",
            "MarketValuation",
            "totalValue",
            "TotalValue",
            warnings=row_warnings,
            context=f"{ticker}.provider_market_value",
        )
        if market_price is not None:
            row_provenance["market_price"] = "position.reported_price"
        if provider_market_value is not None:
            row_provenance["provider_market_value"] = "position.reported_market_value"

        positions.append(
            ProviderPosition(
                ticker=ticker,
                quantity=quantity,
                average_cost=average_cost,
                market_price=market_price,
                provider_market_value=provider_market_value,
                block_quantity=_decimal_field(
                    row,
                    "blockQuantity",
                    "BlockQuantity",
                    warnings=row_warnings,
                    context=f"{ticker}.block_quantity",
                ),
                dividend_quantity=_decimal_field(
                    row,
                    "dividendQuantity",
                    "DividendQuantity",
                    warnings=row_warnings,
                    context=f"{ticker}.dividend_quantity",
                ),
                buying_quantity=_decimal_field(
                    row,
                    "buyingQuantity",
                    "BuyingQuantity",
                    warnings=row_warnings,
                    context=f"{ticker}.buying_quantity",
                ),
                bought_quantity=_decimal_field(
                    row,
                    "boughtQuantity",
                    "BoughtQuantity",
                    warnings=row_warnings,
                    context=f"{ticker}.bought_quantity",
                ),
                selling_quantity=_decimal_field(
                    row,
                    "sellingQuantity",
                    "SellingQuantity",
                    warnings=row_warnings,
                    context=f"{ticker}.selling_quantity",
                ),
                sold_quantity=_decimal_field(
                    row,
                    "soldQuantity",
                    "SoldQuantity",
                    warnings=row_warnings,
                    context=f"{ticker}.sold_quantity",
                ),
                t1_sell_quantity=_decimal_field(
                    row,
                    "t1SellQuantity",
                    "T1SellQuantity",
                    warnings=row_warnings,
                    context=f"{ticker}.t1_sell_quantity",
                ),
                t2_sell_quantity=_decimal_field(
                    row,
                    "t2SellQuantity",
                    "T2SellQuantity",
                    warnings=row_warnings,
                    context=f"{ticker}.t2_sell_quantity",
                ),
                sellable_quantity=_decimal_field(
                    row,
                    "sellableQuantity",
                    "SellableQuantity",
                    warnings=row_warnings,
                    context=f"{ticker}.sellable_quantity",
                ),
                restricted_quantity=_decimal_field(
                    row,
                    "restrictedQuantity",
                    "RestrictedQuantity",
                    warnings=row_warnings,
                    context=f"{ticker}.restricted_quantity",
                ),
                mortgage_quantity=_decimal_field(
                    row,
                    "mortgageQuantity",
                    "MortgageQuantity",
                    warnings=row_warnings,
                    context=f"{ticker}.mortgage_quantity",
                ),
                warnings=tuple(row_warnings),
                field_provenance=row_provenance,
            )
        )
        warnings.extend(row_warnings)
        row_account, row_account_source = _first_present(row, "accountNo", "AccountNo")
        if row_account is not None:
            source_accounts.append(str(row_account))
            if account_raw is None:
                account_raw = row_account
                provenance["account"] = f"position.{row_account_source}"

    if len(set(source_accounts)) > 1:
        raise ValueError("SSI portfolio source account identities do not match")

    if reported["cash"] is None:
        warnings.append("missing_or_invalid_field:cash")
    ppmmr_has_values = any(value is not None for key, value in ppmmr.items() if key != "accountNo")
    return ProviderPortfolio(
        account=str(account_raw) if account_raw is not None else None,
        cash=reported["cash"],
        positions=tuple(positions),
        source=source,
        withdrawable=reported["withdrawable"],
        total_debt=reported["total_debt"],
        on_hold_cash=reported["on_hold_cash"],
        buy_t0=reported["buy_t0"],
        buy_t1=reported["buy_t1"],
        buy_t2=reported["buy_t2"],
        sell_t0=reported["sell_t0"],
        sell_t1=reported["sell_t1"],
        sell_t2=reported["sell_t2"],
        interest_loan=reported["interest_loan"],
        overdue_fee_loan=reported["overdue_fee_loan"],
        sell_unmatched=reported["sell_unmatched"],
        buy_unmatched=reported["buy_unmatched"],
        advanced_cash_t0=reported["advanced_cash_t0"],
        advanced_cash_t1=reported["advanced_cash_t1"],
        hold_subscription=reported["hold_subscription"],
        dividend=reported["dividend"],
        investment_asset=reported["investment_asset"],
        total_assets=reported["total_assets"],
        total_equity=reported["total_equity"],
        reported_market_value=reported_market_value,
        bank_balance=reported["bank_balance"],
        collateral_asset=reported["collateral_asset"],
        equity=reported["equity"],
        purchasing_power=reported["purchasing_power"],
        margin_ratio=reported["margin_ratio"],
        fees=reported["fees"],
        interest_ssi=reported["interest_ssi"],
        interest_spv=reported["interest_spv"],
        loan_value=reported["loan_value"],
        liability_ssi=reported["liability_ssi"],
        ee=reported["ee"],
        ee_cash=reported["ee_cash"],
        lmv_non_marginable=reported["lmv_non_marginable"],
        ppmmr=ppmmr,
        account_balance_available=reported["cash"] is not None,
        positions_available=positions_complete,
        ppmmr_available=ppmmr_has_values,
        warnings=tuple(dict.fromkeys(warnings)),
        field_provenance=provenance,
    )


def normalize_ppmmr(payload: dict[str, Any]) -> dict[str, Decimal | str | None]:
    return _normalize_ppmmr(payload)


def _normalize_ppmmr(
    payload: dict[str, Any], warnings: list[str] | None = None
) -> dict[str, Decimal | str | None]:
    row = _find_balance_row(payload)
    if not row:
        return {}
    equity = _value(row, "equity", "Equity", default=row)
    if isinstance(equity, list):
        equity = next((item for item in equity if isinstance(item, dict)), row)
    if not isinstance(equity, dict):
        equity = row
    # Complete equity field set documented for FastConnect v3 ppmmrAccount.
    # Keep missing values as None so the API/UI can distinguish "SSI did not
    # provide this field" from a genuine numeric zero.
    fields = (
        "accountNo",
        "dividend",
        "loanValue",
        "totalDebt",
        "debt",
        "liability",
        "liabilitySSI",
        "netLiability",
        "fees",
        "interestSSI",
        "interestSPV",
        "withdrawable",
        "ee",
        "ee50",
        "ee60",
        "ee70",
        "ee80",
        "ee90",
        "action",
        "actionSSI",
        "equity",
        "equitySSI",
        "eeCash",
        "holdSubscription",
        "bankBalance",
        "onHoldCash",
        "doverdue",
        "doverdue_ssi",
        "accountBalance",
        "d",
        "dspv",
        "dssi",
        "cia",
        "collateralAsset",
        "collateralAssetSSI",
        "totalAssets",
        "totalEquity",
        "totalEquitySSI",
        "callLMV",
        "forceLMV",
        "callLMVSSI",
        "forceLMVSSI",
        "lmv",
        "lmvMargin",
        "lmvMarginSSI",
        "lmvNonMarginable",
        "lmvNonMarginableSSI",
        "preLoan",
        "marginRatio",
        "marginRatioSSI",
        "purchasingPower",
        "eeOrigin",
        "buyUnmatched",
        "sellUnmatched",
        "buyT0",
        "sellT0",
        "sellT1",
        "sellT2",
        "buyT1",
        "buyT2",
        "creditLimit",
        "marginCallLMVSold",
        "marginCallLMVSoldSSI",
        "marginCall",
        "marginCallSSI",
        "collateralA",
        "collateralNon",
        "collateralASSI",
        "collateralNonSSI",
        "callMargin",
        "callForcesell",
        "callMarginSSI",
        "callForcesellSSI",
        "ar",
        # SDK/proxy variants observed in accountBalance and retained for
        # backwards-compatible display when the provider returns them.
        "investmentAsset",
        "interestLoan",
        "overdueFeeLoan",
        "advancedCashT0",
        "advancedCashT1",
    )
    result: dict[str, Decimal | str | None] = {}
    for name in fields:
        raw = _value(equity, name, name[0].upper() + name[1:])
        if raw in (None, ""):
            result[name] = None
            continue
        if name == "accountNo":
            result[name] = str(raw)
        elif name in {"action", "actionSSI"}:
            # These PPMMR values are provider codes, not money quantities.
            result[name] = str(raw)
        else:
            value = _parse_decimal(raw)
            if value is None:
                if warnings is not None:
                    warnings.append(f"invalid_decimal:ppmmrAccount.{name}")
                result[name] = None
            else:
                result[name] = value
    return result
