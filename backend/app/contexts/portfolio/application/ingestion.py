from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from dataclasses import fields as dataclass_fields
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

from app.contexts.market.application.ports import MarketDataProvider
from app.contexts.portfolio.application.live_service import enrich_provider_portfolio
from app.contexts.portfolio.domain.provider_models import ProviderPortfolio, ProviderPosition
from app.db.models import (
    HoldingSnapshotRecord,
    InstrumentRecord,
    PortfolioRecord,
    PortfolioSnapshotRecord,
    UserRecord,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

_VIETNAM_TIMEZONE = timezone(timedelta(hours=7))


@dataclass(frozen=True, slots=True)
class PortfolioIngestionResult:
    portfolio_id: str
    snapshot_id: str
    inserted: bool
    holdings_seen: int


def _hash_payload(payload: object) -> str:
    canonical = json.dumps(payload, default=str, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _json_safe(value: object) -> object:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _require_decimal(value: object, field_name: str) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError(f"provider snapshot is incomplete: {field_name} is unavailable")
    return value


def _aware_datetime(value: object, field_name: str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"SSI quote metadata is invalid: {field_name}") from exc
    else:
        raise ValueError(f"SSI quote metadata is missing: {field_name}")
    if parsed.tzinfo is None:
        raise ValueError(f"SSI quote metadata has no timezone: {field_name}")
    return parsed.astimezone(UTC)


def _validated_valuation(
    *,
    portfolio: ProviderPortfolio,
    market: MarketDataProvider | None,
    valuation: dict[str, object] | None,
    price_overrides: dict[str, Decimal] | None,
    quote_metadata: dict[str, dict[str, object]] | None,
    as_of: datetime,
) -> dict[str, object]:
    if valuation is None:
        if portfolio.source.lower().startswith("ssi"):
            raise ValueError("SSI import requires a validated live valuation")
        valuation = enrich_provider_portfolio(
            portfolio,
            market,
            price_overrides=price_overrides,
            allow_market_fallback=market is not None,
            quote_metadata=quote_metadata,
        )
    if valuation.get("valuation_schema_version") != "ssi-portfolio-v2":
        raise ValueError("provider valuation version is unsupported")
    if (
        valuation.get("provider") != portfolio.source
        or valuation.get("account") != portfolio.account
    ):
        raise ValueError("provider valuation identity does not match the portfolio")
    is_ssi = portfolio.source.lower().startswith("ssi")
    if is_ssi:
        if valuation.get("valuation_units_status") != "unverified":
            raise ValueError("SSI unit mapping has not been verified for this snapshot")
        if as_of.tzinfo is None:
            raise ValueError("SSI snapshot timestamp must include a timezone")
        if valuation.get("as_of") is None or _aware_datetime(
            valuation.get("as_of"), "as_of"
        ) != as_of.astimezone(UTC):
            raise ValueError("SSI valuation timestamp does not match the snapshot timestamp")
    for name in ("cash", "total_debt", "total_equity", "reported_market_value"):
        if valuation.get(name) != getattr(
            portfolio, name if name != "reported_market_value" else "reported_market_value"
        ):
            raise ValueError(f"provider valuation {name} does not match the source snapshot")

    required = ("cash", "market_value", "total_value", "unrealized_pnl")
    values = {name: _require_decimal(valuation.get(name), name) for name in required}
    if valuation.get("valuation_complete") is not True:
        raise ValueError(
            "provider snapshot is incomplete: all holdings need a verified quote and quantity"
        )
    if valuation.get("pnl_complete") is not True:
        raise ValueError(
            "provider snapshot is incomplete: all holdings need quantity, cost basis, and quote"
        )
    if values["market_value"] < 0:
        raise ValueError(
            "provider snapshot contains a negative value unsupported by the snapshot schema"
        )
    holdings = valuation.get("holdings")
    if not isinstance(holdings, list):
        raise ValueError("provider valuation has no holdings list")
    nonzero_quantity_present = any(
        isinstance(row, dict) and isinstance(row.get("quantity"), Decimal) and row["quantity"] != 0
        for row in holdings
    )
    if nonzero_quantity_present and valuation.get("hhi") is None:
        raise ValueError("provider snapshot has holdings without a complete equity allocation")
    if valuation.get("hhi") is not None:
        _require_decimal(valuation.get("hhi"), "hhi")

    expected_positions: dict[str, ProviderPosition] = {}
    source_fact_fields = tuple(
        field.name
        for field in dataclass_fields(ProviderPosition)
        if field.name not in {"warnings", "field_provenance"}
    )
    for source_position in portfolio.positions:
        ticker = source_position.ticker.strip().upper()
        previous = expected_positions.get(ticker)
        if previous is not None:
            previous_facts = tuple(getattr(previous, name) for name in source_fact_fields)
            current_facts = tuple(getattr(source_position, name) for name in source_fact_fields)
            if previous_facts != current_facts:
                raise ValueError("SSI source contains conflicting duplicate ticker rows")
        else:
            expected_positions[ticker] = source_position

    rows_by_ticker: dict[str, dict[str, object]] = {}
    row_values: list[Decimal] = []
    row_pnls: list[Decimal] = []
    for row in holdings:
        if not isinstance(row, dict):
            raise ValueError("provider valuation contains an invalid holding")
        ticker = str(row.get("ticker") or "").strip().upper()
        if not ticker or ticker in rows_by_ticker:
            raise ValueError("provider valuation contains a missing or duplicate ticker")
        rows_by_ticker[ticker] = row
        source_position = expected_positions.get(ticker)
        if source_position is None:
            raise ValueError(
                "provider valuation contains a holding absent from the source snapshot"
            )
        quantity = _require_decimal(row.get("quantity"), f"{ticker}.quantity")
        if quantity != source_position.quantity:
            raise ValueError("provider valuation quantity does not match the source snapshot")
        average_cost = row.get("average_cost")
        if average_cost != source_position.average_cost:
            raise ValueError("provider valuation cost basis does not match the source snapshot")
        if quantity == 0:
            row_value = _require_decimal(row.get("market_value"), f"{ticker}.market_value")
            row_pnl = _require_decimal(row.get("unrealized_pnl"), f"{ticker}.unrealized_pnl")
            if row_value != 0 or row_pnl != 0:
                raise ValueError("zero-quantity holding has a nonzero derived exposure")
        else:
            price = _require_decimal(row.get("market_price"), f"{ticker}.market_price")
            row_value = _require_decimal(row.get("market_value"), f"{ticker}.market_value")
            if row_value != quantity * price:
                raise ValueError(
                    "provider holding market value does not equal quantity times quote"
                )
            cost = _require_decimal(average_cost, f"{ticker}.average_cost")
            row_pnl = _require_decimal(row.get("unrealized_pnl"), f"{ticker}.unrealized_pnl")
            if row_pnl != (price - cost) * quantity:
                raise ValueError("provider holding PnL does not match quantity, cost, and quote")
            if is_ssi:
                source = row.get("price_source")
                if source not in {"ssi-v3-trade", "ssi-securities-summary"}:
                    raise ValueError("SSI holding has no verified SSI quote source")
                try:
                    trading_day = date.fromisoformat(str(row.get("price_trading_date")))
                except ValueError as exc:
                    raise ValueError("SSI holding quote has no valid trading date") from exc
                observed_at = _aware_datetime(
                    row.get("price_observed_at"), f"{ticker}.price_observed_at"
                )
                snapshot_time = as_of.astimezone(UTC)
                if observed_at > snapshot_time or observed_at < snapshot_time - timedelta(days=10):
                    raise ValueError("SSI holding quote observation is outside the snapshot window")
                observed_local_day = observed_at.astimezone(_VIETNAM_TIMEZONE).date()
                if not observed_local_day - timedelta(days=10) <= trading_day <= observed_local_day:
                    raise ValueError(
                        "SSI holding quote trading date is outside the observed window"
                    )
                if source == "ssi-securities-summary" and row.get("price_as_of") is not None:
                    raise ValueError("SSI daily quote cannot claim an intraday trade timestamp")
                if source == "ssi-v3-trade":
                    trade_at = _aware_datetime(row.get("price_as_of"), f"{ticker}.price_as_of")
                    if trade_at > observed_at + timedelta(
                        seconds=5
                    ) or trade_at < snapshot_time - timedelta(days=10):
                        raise ValueError("SSI trade quote timestamp is outside the snapshot window")
                    if trading_day != trade_at.astimezone(_VIETNAM_TIMEZONE).date():
                        raise ValueError(
                            "SSI trade quote trading date does not match its local trade date"
                        )
        row_values.append(row_value)
        row_pnls.append(row_pnl)
    if set(rows_by_ticker) != set(expected_positions):
        raise ValueError("provider valuation holdings do not match the source snapshot")

    derived_market_value = sum(row_values, Decimal("0"))
    if values["market_value"] != derived_market_value:
        raise ValueError("provider snapshot market value does not equal its holding rows")
    derived_unrealized_pnl = sum(row_pnls, Decimal("0"))
    if values["unrealized_pnl"] != derived_unrealized_pnl:
        raise ValueError("provider snapshot unrealized PnL does not equal its holding rows")
    expected_net_value = None
    if portfolio.cash is not None and portfolio.total_debt is not None:
        expected_net_value = portfolio.cash + derived_market_value - portfolio.total_debt
    if valuation.get("calculated_net_value") != expected_net_value:
        raise ValueError("provider calculated net value does not match its source inputs")
    expected_total_value = (
        portfolio.total_equity if portfolio.total_equity is not None else expected_net_value
    )
    if values["total_value"] != expected_total_value:
        raise ValueError(
            "provider total value does not match reported equity or complete net value"
        )

    nonnegative_rows = all(value >= 0 for value in row_values)
    allocation_denominator = sum(row_values, Decimal("0"))
    if row_values and nonnegative_rows and allocation_denominator > 0:
        expected_weights = {
            ticker: row_values[index] / allocation_denominator
            for index, ticker in enumerate(rows_by_ticker)
        }
        for ticker, expected_weight in expected_weights.items():
            if rows_by_ticker[ticker].get("weight") != expected_weight:
                raise ValueError("provider holding weight does not use equity market value")
        expected_hhi = sum((weight * weight for weight in expected_weights.values()), Decimal("0"))
        if valuation.get("hhi") != expected_hhi:
            raise ValueError("provider HHI does not match equity position weights")
    else:
        if valuation.get("hhi") is not None or any(
            row.get("weight") is not None for row in holdings
        ):
            raise ValueError(
                "provider allocation must be unknown when no valid equity denominator exists"
            )
    if valuation.get("weight_basis") != "priced_equity_positions":
        raise ValueError("provider allocation basis is unsupported")
    return valuation


def persist_provider_snapshot(
    session: Session,
    *,
    user_id: str,
    portfolio: ProviderPortfolio,
    market: MarketDataProvider | None,
    as_of: datetime,
    portfolio_name: str = "SSI Trading",
    valuation: dict[str, object] | None = None,
    price_overrides: dict[str, Decimal] | None = None,
    quote_metadata: dict[str, dict[str, object]] | None = None,
) -> PortfolioIngestionResult:
    """Persist a complete immutable valuation without re-quoting SSI holdings."""
    valuation = _validated_valuation(
        portfolio=portfolio,
        market=market,
        valuation=valuation,
        price_overrides=price_overrides,
        quote_metadata=quote_metadata,
        as_of=as_of,
    )
    cash = _require_decimal(valuation.get("cash"), "cash")
    market_value = _require_decimal(valuation.get("market_value"), "market_value")
    total_value = _require_decimal(valuation.get("total_value"), "total_value")
    realized_pnl = None
    unrealized_pnl = _require_decimal(valuation.get("unrealized_pnl"), "unrealized_pnl")
    hhi_raw = valuation.get("hhi")
    hhi = _require_decimal(hhi_raw, "hhi") if hhi_raw is not None else None

    source_metadata = dict(valuation)
    source_metadata.pop("account", None)
    ppmmr = source_metadata.get("ppmmr")
    if isinstance(ppmmr, dict):
        source_metadata["ppmmr"] = {
            key: value for key, value in ppmmr.items() if key != "accountNo"
        }
    source_metadata["as_of"] = as_of.isoformat()
    safe_metadata = _json_safe(source_metadata)
    if not isinstance(safe_metadata, dict):
        raise ValueError("provider source metadata is invalid")

    rows: list[dict[str, object]] = []
    seen_tickers: set[str] = set()
    for position in valuation["holdings"]:
        if not isinstance(position, dict):
            raise ValueError("provider valuation contains an invalid holding")
        ticker = str(position.get("ticker") or "").strip().upper()
        if not ticker:
            raise ValueError("provider valuation contains a holding without a ticker")
        if ticker in seen_tickers:
            raise ValueError(f"provider valuation contains duplicate holdings for {ticker}")
        seen_tickers.add(ticker)
        quantity = _require_decimal(position.get("quantity"), f"{ticker}.quantity")
        if quantity == 0:
            market_value = _require_decimal(position.get("market_value"), f"{ticker}.market_value")
            pnl = _require_decimal(position.get("unrealized_pnl"), f"{ticker}.unrealized_pnl")
            if market_value != 0 or pnl != 0:
                raise ValueError("zero-quantity holding has a nonzero derived exposure")
            if any(
                position.get(name) is None for name in ("average_cost", "market_price", "weight")
            ):
                # The immutable JSON metadata keeps this zero-exposure row and
                # its settlement facts; the relational projection cannot
                # represent its missing price/cost without inventing values.
                continue
        fields = {
            "quantity": quantity,
            "average_cost": _require_decimal(
                position.get("average_cost"), f"{ticker}.average_cost"
            ),
            "market_price": _require_decimal(
                position.get("market_price"), f"{ticker}.market_price"
            ),
            "market_value": _require_decimal(
                position.get("market_value"), f"{ticker}.market_value"
            ),
            "unrealized_pnl": _require_decimal(
                position.get("unrealized_pnl"), f"{ticker}.unrealized_pnl"
            ),
            "weight": _require_decimal(position.get("weight"), f"{ticker}.weight"),
        }
        if fields["market_value"] < 0 or fields["weight"] < 0:
            raise ValueError(
                "provider snapshot contains a negative holding unsupported by the snapshot schema"
            )
        instrument = session.scalar(
            select(InstrumentRecord).where(InstrumentRecord.ticker == ticker)
        )
        if instrument is None:
            raise LookupError(f"instrument is not seeded: {ticker}")
        rows.append({"instrument_id": instrument.id, "ticker": ticker, **fields})

    metadata_for_hash = {
        "source": portfolio.source,
        "cash": portfolio.cash,
        "total_debt": portfolio.total_debt,
        "total_assets": portfolio.total_assets,
        "total_equity": portfolio.total_equity,
        "reported_market_value": portfolio.reported_market_value,
        "investment_asset": portfolio.investment_asset,
        "ppmmr": {
            key: value for key, value in (portfolio.ppmmr or {}).items() if key != "accountNo"
        },
        "portfolio_field_provenance": portfolio.field_provenance or {},
        "provider_warnings": portfolio.warnings,
        "valuation": safe_metadata,
        "rows": rows,
    }
    payload_hash = _hash_payload(metadata_for_hash)
    calculation_version = f"provider-v2:{payload_hash[:16]}"

    user = session.get(UserRecord, user_id)
    if user is None:
        session.add(UserRecord(id=user_id, display_name=user_id, created_at=datetime.now(UTC)))
        session.flush()
    portfolio_record = session.scalar(
        select(PortfolioRecord).where(
            PortfolioRecord.user_id == user_id,
            PortfolioRecord.name == portfolio_name,
        )
    )
    if portfolio_record is None:
        portfolio_record = PortfolioRecord(
            user_id=user_id,
            name=portfolio_name,
            provider_account_no=portfolio.account,
            created_at=datetime.now(UTC),
        )
        session.add(portfolio_record)
        session.flush()
    elif (
        portfolio.account
        and portfolio_record.provider_account_no
        and portfolio.account != portfolio_record.provider_account_no
    ):
        raise ValueError("provider account does not match the existing portfolio")
    elif portfolio.account and portfolio_record.provider_account_no is None:
        portfolio_record.provider_account_no = portfolio.account

    existing = session.scalar(
        select(PortfolioSnapshotRecord).where(
            PortfolioSnapshotRecord.portfolio_id == portfolio_record.id,
            PortfolioSnapshotRecord.as_of == as_of,
            PortfolioSnapshotRecord.calculation_version == calculation_version,
        )
    )
    if existing is not None:
        return PortfolioIngestionResult(
            portfolio_id=portfolio_record.id,
            snapshot_id=existing.id,
            inserted=False,
            holdings_seen=len(rows),
        )
    other_at_same_time = session.scalar(
        select(PortfolioSnapshotRecord).where(
            PortfolioSnapshotRecord.portfolio_id == portfolio_record.id,
            PortfolioSnapshotRecord.as_of == as_of,
        )
    )
    if other_at_same_time is not None:
        raise ValueError("a different provider snapshot already exists at this as_of")

    snapshot = PortfolioSnapshotRecord(
        portfolio_id=portfolio_record.id,
        as_of=as_of,
        cash=cash,
        market_value=market_value,
        total_value=total_value,
        realized_pnl=realized_pnl,
        unrealized_pnl=unrealized_pnl,
        hhi=hhi,
        calculation_version=calculation_version,
        source_metadata=safe_metadata,
        ledger_through_sequence=0,
        ledger_hash=payload_hash,
    )
    session.add(snapshot)
    session.flush()
    for row in rows:
        session.add(
            HoldingSnapshotRecord(
                snapshot_id=snapshot.id,
                instrument_id=row["instrument_id"],
                quantity=row["quantity"],
                average_cost=row["average_cost"],
                market_price=row["market_price"],
                market_value=row["market_value"],
                unrealized_pnl=row["unrealized_pnl"],
                weight=row["weight"],
            )
        )
    session.commit()
    return PortfolioIngestionResult(
        portfolio_id=portfolio_record.id,
        snapshot_id=snapshot.id,
        inserted=True,
        holdings_seen=len(rows),
    )
