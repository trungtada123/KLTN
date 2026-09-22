from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any


@dataclass(frozen=True, slots=True)
class ProviderPosition:
    ticker: str
    quantity: Decimal
    average_cost: Decimal
    market_price: Decimal | None = None
    market_value: Decimal | None = None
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


@dataclass(frozen=True, slots=True)
class ProviderPortfolio:
    account: str | None
    cash: Decimal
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


def _value(payload: dict[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in payload and payload[key] is not None:
            return payload[key]
    return default


def _find_position_rows(value: Any, *, depth: int = 0) -> list[dict[str, Any]]:
    """Find SSI position rows across account-type response wrappers.

    SSI's position schema is account-specific. Keep this tolerant at the wire
    boundary, while only accepting dictionaries that look like holdings.
    """
    if depth > 5:
        return []
    if isinstance(value, list):
        rows = [item for item in value if isinstance(item, dict)]
        if any(_looks_like_position(row) for row in rows):
            return rows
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
        "data", "Data", "equity", "Equity", "positions", "Positions", "position",
        "positionList", "PositionList", "holdings", "Holdings", "items", "Items",
        "result", "Result", "rows", "Rows", "list", "List", "accountPosition",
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
        "equity", "positions", "position", "positionlist", "holdings",
        "accountposition", "items", "rows", "list",
    }
    wrapper_keys = {"data", "result"}
    for key, nested in value.items():
        normalized = key.lower().replace("_", "")
        if normalized in collection_keys:
            if isinstance(nested, list):
                return True
            if isinstance(nested, dict) and (
                _looks_like_position(nested)
                or _has_position_collection(nested, depth=depth + 1)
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
        if any(token in key.lower().replace("_", "") for token in ("symbol", "ticker", "securitycode", "stockcode"))
    }
    quantity_keys = {
        key.lower().replace("_", "")
        for key in row
        if any(token in key.lower().replace("_", "") for token in ("quantity", "qty", "volume", "holding"))
    }
    return bool(code_keys and quantity_keys)


def _fuzzy_value(row: dict[str, Any], tokens: tuple[str, ...], default: Any = None) -> Any:
    for key, value in row.items():
        normalized = key.lower().replace("_", "")
        if value is not None and any(token in normalized for token in tokens):
            return value
    return default


def _decimal_field(row: dict[str, Any], *names: str) -> Decimal | None:
    raw = _value(row, *names)
    if raw is None or raw == "":
        return None
    try:
        return Decimal(str(raw).replace(",", ""))
    except (ArithmeticError, ValueError):
        return None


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
            "accountBalance", "AccountBalance", "withdrawable", "Withdrawable",
            "AvailableCash", "availableCash", "Account", "account",
            "totalAssets", "TotalAssets", "totalEquity", "TotalEquity",
            "purchasingPower", "PurchasingPower", "collateralAsset", "CollateralAsset",
        )
    ):
        return value
    for key in ("data", "Data", "equity", "Equity", "accountBalance", "AccountBalance", "result", "Result", "items", "Items", "rows", "Rows"):
        if key in value:
            found = _find_balance_row(value[key], depth=depth + 1)
            if found:
                return found
    for nested in value.values():
        found = _find_balance_row(nested, depth=depth + 1)
        if found:
            return found
    return {}


def normalize_trading_portfolio(
    balance_payload: dict[str, Any], positions_payload: dict[str, Any], *, source: str,
    ppmmr_payload: dict[str, Any] | None = None,
) -> ProviderPortfolio:
    """Normalize SSI payload variants behind the adapter boundary.

    Exact SSI field names must be confirmed by the official contract fixture;
    this function intentionally accepts only a small, explicit alias set.
    """
    balance = _find_balance_row(balance_payload)
    if not balance:
        raise ValueError(
            "SSI accountBalance response has no recognized account balance fields"
        )
    if not _has_position_collection(positions_payload):
        raise ValueError(
            "SSI position response has no recognized position collection"
        )
    # SSI v3 accountBalance wraps cash facts under ``equity``.  Use total
    # accountBalance as the canonical cash/equity input; withdrawable is a
    # separate provider fact and must not be substituted for total equity.
    balance_equity = _value(balance, "equity", "Equity", default=balance)
    # SSI commonly wraps equity facts in a one-item array.  Treat the first
    # object as the account row; do not silently fall back to the outer
    # envelope (which would turn every amount into zero).
    if isinstance(balance_equity, list):
        balance_equity = next((item for item in balance_equity if isinstance(item, dict)), balance)
    if not isinstance(balance_equity, dict):
        balance_equity = balance
    def decimal_or_zero(raw: Any) -> Decimal:
        try:
            return Decimal(str(raw).replace(",", "")) if raw not in (None, "") else Decimal("0")
        except (ArithmeticError, ValueError):
            return Decimal("0")

    cash = decimal_or_zero(_value(
        balance_equity, "accountBalance", "AccountBalance", "cash", "Cash",
        "available_cash", "AvailableCash", "availableCash", default="0",
    ))
    account = _value(
        balance_equity,
        "accountNo",
        "AccountNo",
        "account",
        "Account",
        "account_no",
    )


    def money_field(*names: str) -> Decimal | None:
        raw = _value(balance_equity, *names)
        if raw is None or raw == "":
            return None
        try:
            return Decimal(str(raw).replace(",", ""))
        except (ArithmeticError, ValueError):
            return None

    withdrawable = money_field("withdrawable", "Withdrawable")
    total_debt = money_field("totalDebt", "TotalDebt")
    on_hold_cash = money_field("onHoldCash", "OnHoldCash")
    buy_t0 = money_field("buyT0", "BuyT0")
    buy_t1 = money_field("buyT1", "BuyT1")
    buy_t2 = money_field("buyT2", "BuyT2")
    sell_t0 = money_field("sellT0", "SellT0")
    sell_t1 = money_field("sellT1", "SellT1")
    sell_t2 = money_field("sellT2", "SellT2")
    interest_loan = money_field("interestLoan", "InterestLoan")
    overdue_fee_loan = money_field("overdueFeeLoan", "OverdueFeeLoan")
    sell_unmatched = money_field("sellUnmatched", "SellUnmatched")
    buy_unmatched = money_field("buyUnmatched", "BuyUnmatched")
    advanced_cash_t0 = money_field("advancedCashT0", "AdvancedCashT0")
    advanced_cash_t1 = money_field("advancedCashT1", "AdvancedCashT1")
    hold_subscription = money_field("holdSubscription", "HoldSubscription")
    dividend = money_field("dividend", "Dividend")
    ppmmr = normalize_ppmmr(ppmmr_payload) if ppmmr_payload else None
    investment_asset = None
    total_assets = None
    total_equity = None
    bank_balance = collateral_asset = equity_value = purchasing_power = margin_ratio = None
    fees = interest_ssi = interest_spv = loan_value = liability_ssi = ee = ee_cash = lmv_non_marginable = None
    if ppmmr:
        total_assets = ppmmr.get("totalAssets")
        total_equity = ppmmr.get("totalEquity")
        bank_balance = ppmmr.get("bankBalance")
        collateral_asset = ppmmr.get("collateralAsset")
        equity_value = ppmmr.get("equity")
        purchasing_power = ppmmr.get("purchasingPower")
        margin_ratio = ppmmr.get("marginRatio") or ppmmr.get("marginRatioSSI")
        fees = ppmmr.get("fees")
        interest_ssi = ppmmr.get("interestSSI")
        interest_spv = ppmmr.get("interestSPV")
        loan_value = ppmmr.get("loanValue")
        liability_ssi = ppmmr.get("liabilitySSI")
        ee = ppmmr.get("ee")
        ee_cash = ppmmr.get("eeCash")
        lmv_non_marginable = ppmmr.get("lmvNonMarginable")
        # The application contract treats SSI's totalAssets as the separate
        # investment/overnight bucket supplied by the account snapshot. Keep
        # an explicit investmentAsset alias for SDK variants, then fall back
        # to totalAssets as documented by the product integration.
        investment_asset = ppmmr.get("investmentAsset") or total_assets or ppmmr.get("collateralAsset")
        # ppmmrAccount is the consolidated equity snapshot. Prefer its
        # accountBalance/debt values when accountBalance is settlement-only.
        # SSI can report accrued charges in ``liability`` while totalDebt and
        # debt remain zero (cash accounts). Liability is still part of the
        # NAV deduction and must not be discarded by truthiness shortcuts.
        ppmmr_debt = next(
            (ppmmr.get(name) for name in ("totalDebt", "debt", "liability")
             if ppmmr.get(name) is not None and ppmmr.get(name) != 0),
            ppmmr.get("totalDebt"),
        )
        if ppmmr_debt is not None:
            total_debt = ppmmr_debt  # type: ignore[assignment]
        ppmmr_cash = ppmmr.get("accountBalance")
        if ppmmr_cash is not None and (cash == 0 or ppmmr_cash != 0):
            cash = ppmmr_cash  # type: ignore[assignment]
        # ppmmrAccount repeats the same account facts and is the consolidated
        # source used by SSI's portfolio screen. Fill/override settlement
        # fields from it so a sparse accountBalance response does not render
        # zeros for valid values.
        def prefer(current: Decimal | None, key: str) -> Decimal | None:
            value = ppmmr.get(key)
            # accountBalance implementations often include settlement keys
            # as numeric zero even though ppmmrAccount carries the live
            # consolidated amount. Treat zero as missing only when ppmmr has
            # a non-zero value; preserve a genuine zero from both endpoints.
            if value is not None and (current is None or (current == 0 and value != 0)):
                return value  # type: ignore[return-value]
            return current
        withdrawable = prefer(withdrawable, "withdrawable")
        on_hold_cash = prefer(on_hold_cash, "onHoldCash")
        buy_t0 = prefer(buy_t0, "buyT0")
        buy_t1 = prefer(buy_t1, "buyT1")
        buy_t2 = prefer(buy_t2, "buyT2")
        sell_t0 = prefer(sell_t0, "sellT0")
        sell_t1 = prefer(sell_t1, "sellT1")
        sell_t2 = prefer(sell_t2, "sellT2")
        sell_unmatched = prefer(sell_unmatched, "sellUnmatched")
        buy_unmatched = prefer(buy_unmatched, "buyUnmatched")
        interest_loan = prefer(interest_loan, "interestLoan")
        overdue_fee_loan = prefer(overdue_fee_loan, "overdueFeeLoan")
        hold_subscription = prefer(hold_subscription, "holdSubscription")
        dividend = prefer(dividend, "dividend")
    # SSI deployments differ on whether these consolidated fields are returned
    # by ppmmrAccount or repeated in accountBalance. Preserve either source.
    def fallback(current: Decimal | None, *names: str) -> Decimal | None:
        return current if current is not None else money_field(*names)
    bank_balance = fallback(bank_balance, "bankBalance", "BankBalance")
    collateral_asset = fallback(collateral_asset, "collateralAsset", "CollateralAsset", "collateralAssetSSI", "CollateralAssetSSI")
    equity_value = fallback(equity_value, "equity", "Equity")
    purchasing_power = fallback(purchasing_power, "purchasingPower", "PurchasingPower")
    margin_ratio = fallback(margin_ratio, "marginRatio", "MarginRatio", "marginRatioSSI", "MarginRatioSSI")
    fees = fallback(fees, "fees", "Fees")
    interest_ssi = fallback(interest_ssi, "interestSSI", "InterestSSI")
    interest_spv = fallback(interest_spv, "interestSPV", "InterestSPV")
    loan_value = fallback(loan_value, "loanValue", "LoanValue")
    liability_ssi = fallback(liability_ssi, "liabilitySSI", "LiabilitySSI")
    ee = fallback(ee, "ee", "EE")
    ee_cash = fallback(ee_cash, "eeCash", "EECash")
    lmv_non_marginable = fallback(lmv_non_marginable, "lmvNonMarginable", "LMVNonMarginable")
    rows = _find_position_rows(positions_payload)
    positions: list[ProviderPosition] = []
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict):
                continue
            ticker = str(
                _value(
                    row,
                    "ticker", "Ticker", "symbol", "Symbol", "securityCode", "SecurityCode",
                    "stockCode", "StockCode", "code", "Code",
                    default=_fuzzy_value(row, ("symbol", "ticker", "securitycode", "stockcode"), ""),
                )
            ).upper()
            quantity = decimal_or_zero(
                    _value(
                        row,
                        "quantity",
                        "Quantity",
                        "totalQuantity",
                        "TotalQuantity",
                        "availableQuantity",
                        "AvailableQuantity",
                        "quantityOnHand",
                        "QuantityOnHand",
                        "totalQty",
                        "TotalQty",
                        "totalVolume",
                        "TotalVolume",
                        "qty",
                        "Qty",
                        "holdingQty",
                        "HoldingQty",
                        "volume",
                        "Volume",
                        "holdingQuantity", "HoldingQuantity", default="0",
                    )
            )
            if quantity == 0:
                try:
                    quantity = Decimal(str(_fuzzy_value(row, ("quantity", "qty", "volume", "holding"), "0")))
                except (ArithmeticError, ValueError):
                    quantity = Decimal("0")
            average_cost = decimal_or_zero(
                    _value(
                        row,
                        # SSI FastConnect v3 documents ``costPrice`` as the
                        # position cost basis.  Keep legacy SDK aliases only
                        # as fallbacks so an adapter-added averagePrice cannot
                        # override the provider's authoritative value.
                        "costPrice",
                        "CostPrice",
                        "average_cost",
                        "AverageCost",
                        "avg_price",
                        "AvgPrice",
                        "averagePrice",
                        "AveragePrice",
                        "buyPrice",
                        "BuyPrice",
                        default="0",
                    )
            )
            if account is None:
                account = _value(row, "accountNo", "AccountNo")
            if not ticker or quantity <= 0:
                continue
            market_price_raw = _value(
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
            )
            market_value_raw = _value(
                row,
                "market_value", "MarketValue", "value", "Value", "marketValue",
                "marketValuation", "MarketValuation", "totalValue", "TotalValue",
            )
            positions.append(
                ProviderPosition(
                    ticker=ticker,
                    quantity=quantity,
                    average_cost=average_cost,
                    market_price=(
                        Decimal(str(market_price_raw)) if market_price_raw is not None else None
                    ),
                    market_value=(
                        Decimal(str(market_value_raw)) if market_value_raw is not None else None
                    ),
                    block_quantity=_decimal_field(row, "blockQuantity", "BlockQuantity"),
                    dividend_quantity=_decimal_field(row, "dividendQuantity", "DividendQuantity"),
                    buying_quantity=_decimal_field(row, "buyingQuantity", "BuyingQuantity"),
                    bought_quantity=_decimal_field(row, "boughtQuantity", "BoughtQuantity"),
                    selling_quantity=_decimal_field(row, "sellingQuantity", "SellingQuantity"),
                    sold_quantity=_decimal_field(row, "soldQuantity", "SoldQuantity"),
                    t1_sell_quantity=_decimal_field(row, "t1SellQuantity", "T1SellQuantity"),
                    t2_sell_quantity=_decimal_field(row, "t2SellQuantity", "T2SellQuantity"),
                    sellable_quantity=_decimal_field(row, "sellableQuantity", "SellableQuantity"),
                    restricted_quantity=_decimal_field(row, "restrictedQuantity", "RestrictedQuantity"),
                    mortgage_quantity=_decimal_field(row, "mortgageQuantity", "MortgageQuantity"),
                )
            )
    return ProviderPortfolio(
        account=str(account) if account is not None else None,
        cash=cash,
        positions=tuple(positions),
        source=source,
        withdrawable=withdrawable,
        total_debt=total_debt,
        on_hold_cash=on_hold_cash,
        buy_t0=buy_t0,
        buy_t1=buy_t1,
        buy_t2=buy_t2,
        sell_t0=sell_t0,
        sell_t1=sell_t1,
        sell_t2=sell_t2,
        interest_loan=interest_loan,
        overdue_fee_loan=overdue_fee_loan,
        sell_unmatched=sell_unmatched,
        buy_unmatched=buy_unmatched,
        advanced_cash_t0=advanced_cash_t0,
        advanced_cash_t1=advanced_cash_t1,
        hold_subscription=hold_subscription,
        dividend=dividend,
        investment_asset=investment_asset,
        total_assets=total_assets,
        total_equity=total_equity,
        bank_balance=bank_balance, collateral_asset=collateral_asset,
        equity=equity_value, purchasing_power=purchasing_power,
        margin_ratio=margin_ratio, fees=fees, interest_ssi=interest_ssi,
        interest_spv=interest_spv, loan_value=loan_value,
        liability_ssi=liability_ssi, ee=ee, ee_cash=ee_cash,
        lmv_non_marginable=lmv_non_marginable,
        ppmmr=ppmmr,
        account_balance_available=True,
        positions_available=True,
        ppmmr_available=bool(ppmmr),
    )


def normalize_ppmmr(payload: dict[str, Any]) -> dict[str, Decimal | str | None]:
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
        "accountNo", "dividend", "loanValue", "totalDebt", "debt", "liability",
        "liabilitySSI", "netLiability", "fees", "interestSSI", "interestSPV",
        "withdrawable", "ee", "ee50", "ee60", "ee70", "ee80", "ee90",
        "action", "actionSSI", "equity", "equitySSI", "eeCash",
        "holdSubscription", "bankBalance", "onHoldCash", "doverdue",
        "doverdue_ssi", "accountBalance", "d", "dspv", "dssi", "cia",
        "collateralAsset", "collateralAssetSSI", "totalAssets", "totalEquity",
        "totalEquitySSI", "callLMV", "forceLMV", "callLMVSSI", "forceLMVSSI",
        "lmv", "lmvMargin", "lmvMarginSSI", "lmvNonMarginable",
        "lmvNonMarginableSSI", "preLoan", "marginRatio", "marginRatioSSI",
        "purchasingPower", "eeOrigin", "buyUnmatched", "sellUnmatched", "buyT0",
        "sellT0", "sellT1", "sellT2", "buyT1", "buyT2", "creditLimit",
        "marginCallLMVSold", "marginCallLMVSoldSSI", "marginCall", "marginCallSSI",
        "collateralA", "collateralNon", "collateralASSI", "collateralNonSSI",
        "callMargin", "callForcesell", "callMarginSSI", "callForcesellSSI", "ar",
        # SDK/proxy variants observed in accountBalance and retained for
        # backwards-compatible display when the provider returns them.
        "investmentAsset", "interestLoan", "overdueFeeLoan", "advancedCashT0",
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
        else:
            try:
                result[name] = Decimal(str(raw).replace(",", ""))
            except (ArithmeticError, ValueError):
                result[name] = None
    return result
