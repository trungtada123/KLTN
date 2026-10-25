from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from typing import Any

from app.contexts.identity.application.credential_vault import SsiCredentials
from app.contexts.market.application.ports import MarketDataProvider
from app.contexts.market.infrastructure.ssi_client import (
    SsiApiCredentialMapping,
    SsiAuthClient,
    SsiEndpointMap,
    SsiTradingClient,
    extract_token_response,
)
from app.contexts.portfolio.domain.provider_models import (
    ProviderPortfolio,
    ProviderPosition,
    normalize_trading_portfolio,
)


def merge_provider_portfolios(portfolios: list[ProviderPortfolio]) -> ProviderPortfolio:
    """Reject account aggregation until SSI documents sibling-account semantics."""
    if len(portfolios) == 1:
        return portfolios[0]
    raise ValueError("SSI sibling account snapshots must be valued separately")


async def fetch_ssi_portfolio(
    credentials: SsiCredentials,
    *,
    account_no: str,
    mapping: SsiApiCredentialMapping,
    auth_client: SsiAuthClient | None = None,
    endpoints: SsiEndpointMap | None = None,
    otp: str | None = None,
    transaction_id: str | None = None,
) -> ProviderPortfolio:
    """Fetch one read-only SSI portfolio using a server-side token.

    The access token is consumed only inside this function and is never part
    of the returned domain object. Callers should keep credentials and OTP in
    the request-scoped/server-side boundary.
    """
    auth = auth_client or SsiAuthClient(endpoints=endpoints)
    token_response = await auth.issue_token(
        credentials,
        mapping=mapping,
        otp=otp,
        transaction_id=transaction_id,
    )
    access_token, _refresh_token = extract_token_response(token_response)
    trading = SsiTradingClient(access_token, endpoints=endpoints)
    # SSI SDK uses the Client ID (the legacy ConsumerID) on account-scoped
    # portfolio queries; it is separate from apiKey/apiSecret used for auth.
    balance_payload, positions_payload = await _read_account(
        trading, account_no, client_id=credentials.consumer_id
    )
    portfolio = normalize_trading_portfolio(
        balance_payload,
        positions_payload,
        source="ssi-trading",
    )
    return portfolio


async def _read_account(
    trading: SsiTradingClient, account_no: str, *, client_id: str | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Read balance and positions concurrently for one SSI sub-account."""
    import asyncio

    async def call(method: Any) -> dict[str, Any]:
        # Keep lightweight provider fakes/older adapters compatible while the
        # production SSI client receives the required Client ID.
        import inspect

        if client_id is not None and "client_id" in inspect.signature(method).parameters:
            return await method(account_no, client_id=client_id)
        return await method(account_no)

    balance_payload, positions_payload = await asyncio.gather(
        call(trading.balance),
        call(trading.positions),
    )
    return balance_payload, positions_payload


def _combine_duplicate_positions(positions: tuple[ProviderPosition, ...]) -> list[ProviderPosition]:
    grouped: dict[str, list[ProviderPosition]] = {}
    for position in positions:
        grouped.setdefault(position.ticker.strip().upper(), []).append(position)

    combined: list[ProviderPosition] = []
    fact_fields = (
        "quantity",
        "average_cost",
        "market_price",
        "provider_market_value",
        "block_quantity",
        "dividend_quantity",
        "buying_quantity",
        "bought_quantity",
        "selling_quantity",
        "sold_quantity",
        "t1_sell_quantity",
        "t2_sell_quantity",
        "sellable_quantity",
        "restricted_quantity",
        "mortgage_quantity",
    )
    for rows in grouped.values():
        if len(rows) == 1:
            combined.append(rows[0])
            continue
        first_signature = tuple(getattr(rows[0], field) for field in fact_fields)
        if any(
            tuple(getattr(row, field) for field in fact_fields) != first_signature
            for row in rows[1:]
        ):
            raise ValueError("SSI position rows contain conflicting duplicate ticker entries")
        first = rows[0]
        warnings = [warning for row in rows for warning in row.warnings]
        warnings.append("duplicate_identical_position_row_deduplicated")
        combined.append(replace(first, warnings=tuple(dict.fromkeys(warnings))))
    return combined


def _as_finite_decimal(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except Exception:
        return None
    return result if result.is_finite() else None


def enrich_provider_portfolio(
    portfolio: ProviderPortfolio,
    market: MarketDataProvider | None,
    price_overrides: dict[str, Decimal] | None = None,
    *,
    allow_market_fallback: bool = True,
    pnl_overrides: dict[str, Decimal] | None = None,
    quote_metadata: dict[str, dict[str, object]] | None = None,
) -> dict[str, object]:
    """Return SSI-reported facts separately from complete derived valuation."""
    positions = _combine_duplicate_positions(portfolio.positions)
    rows: list[dict[str, object]] = []
    known_values: list[Decimal] = []
    valuation_complete = portfolio.positions_available
    pnl_complete = portfolio.positions_available
    unrealized_total = Decimal("0")
    warnings = list(portfolio.warnings)
    prices = {str(key).strip().upper(): value for key, value in (price_overrides or {}).items()}
    metadata_by_ticker = {
        str(key).strip().upper(): value for key, value in (quote_metadata or {}).items()
    }

    for position in positions:
        ticker = position.ticker
        raw_price = prices.get(ticker)
        metadata = metadata_by_ticker.get(ticker, {})
        if raw_price is None and allow_market_fallback and market is not None:
            try:
                raw_price = market.latest(ticker).price
                metadata = {
                    **metadata,
                    "price_source": metadata.get("price_source") or "market_provider",
                }
            except Exception:
                raw_price = None
        price = _as_finite_decimal(raw_price)
        if price is not None and price <= 0:
            price = None
            warnings.append(f"invalid_quote:{ticker}")

        quantity = position.quantity
        average_cost = position.average_cost
        zero_quantity = quantity == 0
        row_value = (
            Decimal("0")
            if zero_quantity
            else quantity * price
            if quantity is not None and price is not None
            else None
        )
        if row_value is None:
            valuation_complete = False
        else:
            known_values.append(row_value)

        row_pnl = (
            Decimal("0")
            if zero_quantity
            else (price - average_cost) * quantity
            if price is not None and average_cost is not None and quantity is not None
            else None
        )
        if row_pnl is None:
            pnl_complete = False
        else:
            unrealized_total += row_pnl
        provider_pnl = _as_finite_decimal((pnl_overrides or {}).get(ticker))

        row: dict[str, object] = {
            "ticker": ticker,
            "quantity": quantity,
            "average_cost": average_cost,
            "market_price": price,
            "market_value": row_value,
            "provider_market_value": position.provider_market_value,
            "unrealized_pnl": row_pnl,
            "provider_unrealized_pnl": provider_pnl,
            "block_quantity": position.block_quantity,
            "dividend_quantity": position.dividend_quantity,
            "buying_quantity": position.buying_quantity,
            "bought_quantity": position.bought_quantity,
            "selling_quantity": position.selling_quantity,
            "sold_quantity": position.sold_quantity,
            "t1_sell_quantity": position.t1_sell_quantity,
            "t2_sell_quantity": position.t2_sell_quantity,
            "sellable_quantity": position.sellable_quantity,
            "restricted_quantity": position.restricted_quantity,
            "mortgage_quantity": position.mortgage_quantity,
            "field_provenance": position.field_provenance or {},
        }
        for field in ("price_source", "price_as_of", "price_trading_date", "price_observed_at"):
            row[field] = metadata.get(field)
        rows.append(row)
        warnings.extend(position.warnings)
        if price is None and not zero_quantity:
            warnings.append(f"quote_missing:{ticker}")
        if average_cost is None and not zero_quantity:
            warnings.append(f"cost_basis_missing:{ticker}")
        if quantity is None:
            warnings.append(f"quantity_missing:{ticker}")
        if zero_quantity:
            warnings.append(f"zero_quantity_no_current_exposure:{ticker}")

    priced_market_value = sum(known_values, Decimal("0"))
    market_value = priced_market_value if valuation_complete else None
    calculated_net_value = None
    if portfolio.cash is not None and portfolio.total_debt is not None and market_value is not None:
        calculated_net_value = portfolio.cash + market_value - portfolio.total_debt
    total_value = (
        portfolio.total_equity if portfolio.total_equity is not None else calculated_net_value
    )
    field_provenance = dict(portfolio.field_provenance or {})
    if portfolio.total_equity is not None:
        reported_equity_source = field_provenance.get("total_equity")
        if reported_equity_source == "ppmmrAccount.totalEquity":
            total_value_source = "ssi-ppmmr-total-equity"
        elif reported_equity_source:
            total_value_source = "ssi-account-balance-total-equity"
        else:
            total_value_source = "provider-total-equity"
        field_provenance["total_value"] = reported_equity_source or "total_equity"
    elif calculated_net_value is not None:
        total_value_source = "calculated-net-value"
        field_provenance["total_value"] = "cash+market_value-total_debt"
    else:
        total_value_source = None
        field_provenance["total_value"] = "unavailable"

    hhi: Decimal | None = None
    allocation_denominator = market_value
    has_negative_position_value = any(
        isinstance(row["market_value"], Decimal) and row["market_value"] < 0 for row in rows
    )
    if valuation_complete and not rows:
        hhi = None
        warnings.append("allocation_undefined_no_equity_positions")
    elif (
        valuation_complete
        and allocation_denominator is not None
        and allocation_denominator > 0
        and not has_negative_position_value
    ):
        for row in rows:
            row_value = row["market_value"]
            row["weight"] = (
                row_value / allocation_denominator if isinstance(row_value, Decimal) else None
            )
        hhi = sum(
            (row["weight"] * row["weight"] for row in rows if isinstance(row["weight"], Decimal)),
            Decimal("0"),
        )
    else:
        for row in rows:
            row["weight"] = None
        if rows:
            warnings.append("allocation_denominator_unavailable")
        if has_negative_position_value:
            warnings.append("allocation_undefined_for_negative_position_value")

    reported_market_value = portfolio.reported_market_value
    calculated_minus_reported_market_value = (
        market_value - reported_market_value
        if market_value is not None and reported_market_value is not None
        else None
    )
    calculated_minus_reported_total_equity = (
        calculated_net_value - portfolio.total_equity
        if calculated_net_value is not None and portfolio.total_equity is not None
        else None
    )
    if calculated_minus_reported_market_value not in (None, Decimal("0")):
        warnings.append("derived_market_value_differs_from_reported_lmv")
    if calculated_minus_reported_total_equity not in (None, Decimal("0")):
        warnings.append("calculated_net_value_differs_from_reported_total_equity")
    if not valuation_complete:
        warnings.append("valuation_incomplete")
    if not pnl_complete:
        warnings.append("pnl_incomplete")

    return {
        "valuation_schema_version": "ssi-portfolio-v2",
        # Complete inputs prove arithmetic coverage, not SSI's unit mapping
        # or aggregate-accounting rules. Never promote estimates to a NAV.
        "valuation_kind": "application_estimate",
        "valuation_units_status": "unverified",
        "valuation_assumptions": [
            "quantity_is_stock_units",
            "market_price_and_cost_price_share_scale",
            "cash_debt_and_equity_share_scale",
        ],
        "provider": portfolio.source,
        "account": portfolio.account,
        "cash": portfolio.cash,
        "withdrawable": portfolio.withdrawable,
        "total_debt": portfolio.total_debt,
        "on_hold_cash": portfolio.on_hold_cash,
        "buy_t0": portfolio.buy_t0,
        "buy_t1": portfolio.buy_t1,
        "buy_t2": portfolio.buy_t2,
        "sell_t0": portfolio.sell_t0,
        "sell_t1": portfolio.sell_t1,
        "sell_t2": portfolio.sell_t2,
        "interest_loan": portfolio.interest_loan,
        "overdue_fee_loan": portfolio.overdue_fee_loan,
        "sell_unmatched": portfolio.sell_unmatched,
        "buy_unmatched": portfolio.buy_unmatched,
        "advanced_cash_t0": portfolio.advanced_cash_t0,
        "advanced_cash_t1": portfolio.advanced_cash_t1,
        "hold_subscription": portfolio.hold_subscription,
        "dividend": portfolio.dividend,
        "investment_asset": portfolio.investment_asset,
        "total_assets": portfolio.total_assets,
        "total_equity": portfolio.total_equity,
        "bank_balance": portfolio.bank_balance,
        "collateral_asset": portfolio.collateral_asset,
        "equity": portfolio.equity,
        "purchasing_power": portfolio.purchasing_power,
        "margin_ratio": portfolio.margin_ratio,
        "fees": portfolio.fees,
        "interest_ssi": portfolio.interest_ssi,
        "interest_spv": portfolio.interest_spv,
        "loan_value": portfolio.loan_value,
        "liability_ssi": portfolio.liability_ssi,
        "ee": portfolio.ee,
        "ee_cash": portfolio.ee_cash,
        "lmv_non_marginable": portfolio.lmv_non_marginable,
        "ppmmr": portfolio.ppmmr,
        "field_provenance": field_provenance,
        "market_value": market_value,
        "priced_market_value": priced_market_value,
        "reported_market_value": reported_market_value,
        "total_value": total_value,
        "total_value_source": total_value_source,
        "calculated_net_value": calculated_net_value,
        "unrealized_pnl": unrealized_total if pnl_complete else None,
        "pnl_complete": pnl_complete,
        "valuation_complete": valuation_complete,
        "weight_basis": "priced_equity_positions",
        "hhi": hhi,
        "reconciliation": {
            "calculated_minus_reported_market_value": calculated_minus_reported_market_value,
            "calculated_minus_reported_total_equity": calculated_minus_reported_total_equity,
        },
        "warnings": list(dict.fromkeys(warnings)),
        "holdings": rows,
    }
