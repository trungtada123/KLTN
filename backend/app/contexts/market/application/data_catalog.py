"""Public Market data dictionary and point-in-time availability inspection.

The structural part comes from SQLAlchemy metadata (and can be checked against
the deployed database). Business semantics are versioned here. Neither table
existence nor a nonempty table is a claim that a requested metric is available.
This module performs reads only and never calls a data or LLM provider.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from app.contexts.market.application.snapshots import (
    snapshot_as_of,
    snapshot_feature_build_ids,
    snapshot_revision_ids,
)
from app.db.models import (
    InstrumentRecord,
    MarketDataRevisionRecord,
    MarketFeatureBuildRecord,
    MarketFeatureRecord,
    MarketFullSnapshotRecord,
    MarketFundamentalRecord,
    PriceBarRecord,
    QuoteEventRecord,
    UniverseMembershipRecord,
    UniverseVersionRecord,
)
from sqlalchemy import UniqueConstraint, inspect, or_, select
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session

CATALOG_VERSION = "market-catalog-v1"
DAILY_TIMEFRAME = "1D"
SSI_UNIVERSE_SLUG = "ssi-supported-50"
PUBLIC_MODELS = {
    model.__tablename__: model
    for model in (
        InstrumentRecord,
        PriceBarRecord,
        QuoteEventRecord,
        MarketFundamentalRecord,
        MarketFeatureRecord,
        MarketDataRevisionRecord,
    )
}


def canonical_timeframe(value: str) -> str:
    """Normalize the supported persisted daily timeframe, without guessing others."""
    if value.strip().casefold() in {"1d", "day", "daily"}:
        return DAILY_TIMEFRAME
    raise ValueError(f"Unsupported persisted Market timeframe: {value!r}")


@dataclass(frozen=True, slots=True)
class MetricSpec:
    table: str
    column: str
    aliases: tuple[str, ...]
    unit: str
    meaning: str
    aggregations: tuple[str, ...]
    parameters: tuple[tuple[str, int], ...] = ()
    nullable_means: str = "unavailable; never replace with zero"


_METRICS: dict[str, MetricSpec] = {}
for _column, _vi in (
    ("open", "giá mở cửa"),
    ("high", "giá cao nhất"),
    ("low", "giá thấp nhất"),
    ("close", "giá đóng cửa"),
):
    _METRICS[f"price_bars.{_column}"] = MetricSpec(
        "price_bars",
        _column,
        (_column, _vi),
        "instrument.currency per share",
        f"{_vi} of one bar; retain timeframe and adjustment_type",
        ("latest", "min", "max", "avg", "compare", "return"),
    )
_METRICS.update(
    {
        "price_bars.volume": MetricSpec(
            "price_bars",
            "volume",
            ("volume", "khối lượng", "khối lượng giao dịch"),
            "shares per bar",
            "volume of one bar, after revision deduplication",
            ("latest", "sum", "avg", "min", "max", "compare"),
        ),
        "price_bars.value": MetricSpec(
            "price_bars",
            "value",
            ("value", "giá trị giao dịch"),
            "instrument.currency",
            "traded value of one bar; may be unavailable",
            ("latest", "sum", "avg", "compare"),
        ),
        "quote_events.price": MetricSpec(
            "quote_events",
            "price",
            ("quote", "giá mới nhất"),
            "instrument.currency per share",
            "price observation; channel distinguishes trade, snapshot and fallback",
            ("latest", "compare"),
        ),
        "quote_events.volume": MetricSpec(
            "quote_events",
            "volume",
            ("cumulative volume", "khối lượng lũy kế trong ngày"),
            "shares, cumulative within trading day",
            "SSI worker stores trading-day cumulative volume, not size of each trade; "
            "do not SUM successive observations",
            ("latest", "max_within_same_trading_day"),
        ),
        "market_features.return_1d": MetricSpec(
            "market_features",
            "return_1d",
            ("return_1d", "biến động một phiên"),
            "percent",
            "(close / previous_close - 1) * 100; already scaled to percent; do not multiply "
            "by 100 again; requires comparable adjustment basis",
            ("latest", "compare"),
            (("required_bars", 2),),
        ),
        "market_features.volatility20": MetricSpec(
            "market_features",
            "volatility20",
            ("volatility20", "biến động năm hóa 20 phiên"),
            "annualized percent",
            "population stddev of 20 daily returns * sqrt(252) * 100; 21 closes required; "
            "not the unannualized 20-session return",
            ("latest", "compare"),
            (("return_window", 20), ("annualization_sessions", 252), ("required_bars", 21)),
        ),
    }
)
for _period in (20, 50, 200):
    _METRICS[f"market_features.sma{_period}"] = MetricSpec(
        "market_features",
        f"sma{_period}",
        (f"sma{_period}", f"SMA {_period}"),
        "instrument.currency per share",
        f"mean of {_period} comparable closing bars",
        ("latest", "compare"),
        (("period", _period), ("required_bars", _period)),
    )
_METRICS["market_features.rsi14"] = MetricSpec(
    "market_features",
    "rsi14",
    ("rsi14", "RSI 14"),
    "index 0..100",
    "technical-v2 uses Wilder smoothing over gains and losses, seeded by the first 14 changes; "
    "15 closing bars required. Pinned technical-v1 uses a simple trailing mean",
    ("latest", "compare"),
    (("period", 14), ("required_bars", 15)),
)
for _column, _meaning in (
    ("macd", "EMA12(close) - EMA26(close)"),
    ("signal", "EMA9 of the MACD series"),
):
    _METRICS[f"market_features.{_column}"] = MetricSpec(
        "market_features",
        _column,
        (_column,),
        "instrument.currency per share",
        _meaning + "; initialization follows the persisted feature build",
        ("latest", "compare"),
    )
for _column, _unit in (
    ("market_cap", "instrument.currency"),
    ("pe", "ratio"),
    ("pb", "ratio"),
    ("eps", "instrument.currency per share"),
    ("roe", "provider-defined scale"),
    ("dividend_yield", "provider-defined scale"),
):
    _METRICS[f"market_fundamentals.{_column}"] = MetricSpec(
        "market_fundamentals",
        _column,
        (_column,),
        _unit,
        "provider-reported point-in-time fundamental; a schema column does not prove "
        "data coverage; for provider-defined scale validate normalization before presentation",
        ("latest", "compare", "rank"),
    )

TABLE_SEMANTICS = {
    "instruments": {
        "grain": ["exchange", "ticker"],
        "meaning": "one instrument per exchange and ticker; ticker alone is not the unique key",
    },
    "price_bars": {
        "grain": ["revision_id", "instrument_id", "timeframe", "ts"],
        "effective_grain": ["instrument_id", "timeframe", "ts", "adjustment_type"],
        "requires_server_scope": True,
        "meaning": "deduplicate published revisions before aggregation; do not mix adjustments",
    },
    "quote_events": {
        "grain": ["provider", "event_id"],
        "requires_server_scope": True,
        "meaning": "a channel-tagged observation; daily summary is not a realtime trade",
    },
    "market_fundamentals": {
        "grain": ["provider", "instrument_id", "as_of", "revision_hash"],
        "requires_server_scope": True,
        "meaning": (
            "versioned provider facts; latest non-null from another period is not a substitute"
        ),
    },
    "market_features": {
        "grain": ["feature_build_id", "instrument_id", "timeframe", "ts"],
        "requires_server_scope": True,
        "meaning": "published feature build scoped by its input revision and as-of",
    },
    "market_data_revisions": {
        "grain": ["id"],
        "meaning": "source provenance and publication state; retrieved_at is not the trading date",
    },
}


def metric_spec(metric: str, *, table: str | None = None) -> MetricSpec:
    """Resolve a canonical column/alias; ambiguous aliases require a source table."""
    if metric in _METRICS and (table is None or _METRICS[metric].table == table):
        return _METRICS[metric]
    normalized = metric.strip().casefold()
    matches = [
        spec
        for spec in _METRICS.values()
        if (table is None or spec.table == table)
        and normalized in {item.casefold() for item in (spec.column, *spec.aliases)}
    ]
    if len(matches) != 1:
        raise ValueError("Metric is unknown or ambiguous; supply its public source table")
    return matches[0]


def validate_aggregation(metric: str, aggregation: str, *, table: str | None = None) -> None:
    spec = metric_spec(metric, table=table)
    if aggregation not in spec.aggregations:
        raise ValueError(f"{aggregation} is not valid for {spec.table}.{spec.column}")


def _type_details(sql_type: Any) -> dict[str, Any]:
    details: dict[str, Any] = {"sql": str(sql_type), "family": sql_type._type_affinity.__name__}
    for field in ("precision", "scale", "length", "timezone"):
        value = getattr(sql_type, field, None)
        if value is not None:
            details[field] = value
    return details


def build_data_catalog(
    bind: Engine | Connection | None = None,
    *,
    metrics: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Build a public-only, versioned dictionary; select just relevant tables if requested."""
    selected = {key: value for key, value in _METRICS.items() if metrics is None or key in metrics}
    if metrics is not None and set(metrics) - selected.keys():
        raise ValueError("Catalog metrics must use known table.column identifiers")
    tables = (
        set(PUBLIC_MODELS)
        if metrics is None
        else {
            "instruments",
            "market_data_revisions",
            *(spec.table for spec in selected.values()),
        }
    )
    physical = {}
    for name in sorted(tables):
        table = PUBLIC_MODELS[name].__table__
        physical[name] = {
            **TABLE_SEMANTICS[name],
            "columns": {
                column.name: {
                    "type": _type_details(column.type),
                    "nullable": column.nullable,
                    "primary_key": column.primary_key,
                    "foreign_keys": sorted(fk.target_fullname for fk in column.foreign_keys),
                }
                for column in table.columns
            },
            "unique_keys": sorted(
                [
                    sorted(column.name for column in constraint.columns)
                    for constraint in table.constraints
                    if isinstance(constraint, UniqueConstraint)
                ]
            ),
        }
    result = {
        "version": CATALOG_VERSION,
        "dialect": bind.dialect.name if bind is not None else "orm_metadata",
        "canonical_timeframe": DAILY_TIMEFRAME,
        "default_ssi_universe": "ssi-market-all",
        "legacy_ssi_universe": SSI_UNIVERSE_SLUG,
        "tables": physical,
        "metrics": {key: asdict(value) for key, value in sorted(selected.items())},
        "rules": [
            "NULL means missing, not zero",
            "preserve Decimal precision until display rounding",
            "scope provider/published revision/build/as-of/snapshot in server-owned projection",
            "ts/event_time/as_of denote data time; available_at denotes receipt time",
            "same calendar date and same trading session are different constraints",
            "only canonical daily timeframe 1D is currently catalogued",
            "an empty result is not proof that a source never published the information",
        ],
    }
    encoded = json.dumps(result, sort_keys=True, ensure_ascii=False, default=str).encode()
    result["sha256"] = hashlib.sha256(encoded).hexdigest()
    return result


def render_query_dictionary(tables: Sequence[str] | None = None) -> str:
    """Render the checked semantic catalog for a bounded Market SQL prompt.

    ``tables`` is a server-selected subset, not SQL or names supplied directly
    by a model. Cross-revision/build filtering belongs to the server projection;
    descriptions are explanatory rather than a substitute for that boundary.
    """
    selected = set(PUBLIC_MODELS if tables is None else tables)
    if not selected or not selected.issubset(PUBLIC_MODELS):
        raise ValueError("Only nonempty public Market table subsets may be rendered")
    catalog = build_data_catalog()
    lines = [
        f"FinAgent Market data dictionary {CATALOG_VERSION}; SQL dialect: PostgreSQL.",
        "A server-scoped read model limits provider, published revision/build, snapshot and as-of.",
        "Use only the tables listed below. Canonical daily timeframe is '1D' (case-sensitive).",
        "NULL means unavailable, never zero. Preserve Numeric/Decimal and instrument currency.",
        "ts/event_time/as_of are data timestamps; available_at is receipt time, not trading date.",
        "Select correct instruments.id through exchange+ticker; ticker alone is not a unique key.",
        "TABLES:",
    ]
    for name in sorted(selected):
        table = catalog["tables"][name]
        columns = []
        for column_name, column in table["columns"].items():
            flags = ["NULL" if column["nullable"] else "NOT NULL"]
            if column["primary_key"]:
                flags.append("PK")
            if column["foreign_keys"]:
                flags.append("FK->" + ",".join(column["foreign_keys"]))
            columns.append(f"{column_name} {column['type']['sql']} {' '.join(flags)}")
        lines.extend(
            (
                f"{name}: " + "; ".join(columns),
                f"  Grain: {','.join(table['grain'])}. {table['meaning']}",
            )
        )
        for key, spec in _METRICS.items():
            if spec.table == name:
                lines.append(
                    f"  {key}: unit={spec.unit}; {spec.meaning}; "
                    f"allowed operations={','.join(spec.aggregations)}."
                )
    lines.extend(
        (
            "QUERY RULES: one bounded read-only SELECT; use actual columns and required "
            "entity/time/metric/window. Backend enforces table/column/function/timeout limits.",
            "Server scopes snapshots and feature builds. Do not join hidden manifest tables "
            "or combine raw revisions to reconstruct that scope.",
            "PRIVATE SCOPE: users, credentials, provider_credentials, portfolio_snapshots, "
            "holding_snapshots, portfolio_transactions và dữ liệu tài khoản cá nhân "
            "không được truy vấn qua chat công khai.",
            "Column existence does not prove data availability. Missing values or a query error "
            "are not proof that a source never published the information.",
        )
    )
    return "\n".join(lines)


def validate_database_schema(bind: Engine | Connection) -> dict[str, Any]:
    """Compare allowed ORM columns/types/keys with the actual DB; expose no private schema."""
    inspector = inspect(bind)
    existing = set(inspector.get_table_names())
    errors: list[str] = []
    for name, model in PUBLIC_MODELS.items():
        if name not in existing:
            errors.append(f"{name}: missing table")
            continue
        reflected = {column["name"]: column for column in inspector.get_columns(name)}
        for column in model.__table__.columns:
            actual = reflected.get(column.name)
            if actual is None:
                errors.append(f"{name}.{column.name}: missing column")
                continue
            expected_type, actual_type = _type_details(column.type), _type_details(actual["type"])
            for property_name in ("family", "precision", "scale", "length"):
                if expected_type.get(property_name) != actual_type.get(property_name):
                    errors.append(f"{name}.{column.name}: {property_name} mismatch")
            if bind.dialect.name == "postgresql" and (
                expected_type.get("timezone") != actual_type.get("timezone")
            ):
                errors.append(f"{name}.{column.name}: timezone mismatch")
            if bool(column.nullable) != bool(actual["nullable"]):
                errors.append(f"{name}.{column.name}: nullability mismatch")
        actual_pk = set(inspector.get_pk_constraint(name).get("constrained_columns") or ())
        if actual_pk != {column.name for column in model.__table__.primary_key.columns}:
            errors.append(f"{name}: primary key mismatch")
        actual_unique = {
            tuple(sorted(item["column_names"])) for item in inspector.get_unique_constraints(name)
        }
        for constraint in model.__table__.constraints:
            if (
                isinstance(constraint, UniqueConstraint)
                and tuple(sorted(column.name for column in constraint.columns)) not in actual_unique
            ):
                errors.append(f"{name}: unique key mismatch")
        actual_fk = {
            (tuple(fk["constrained_columns"]), fk["referred_table"], tuple(fk["referred_columns"]))
            for fk in inspector.get_foreign_keys(name)
        }
        for constraint in model.__table__.foreign_key_constraints:
            key = (
                tuple(column.name for column in constraint.columns),
                next(iter(constraint.elements)).column.table.name,
                tuple(item.column.name for item in constraint.elements),
            )
            if key not in actual_fk:
                errors.append(f"{name}: foreign key mismatch")
    return {
        "status": "PASS" if not errors else "FAIL",
        "dialect": bind.dialect.name,
        "checked_tables": sorted(PUBLIC_MODELS),
        "errors": errors,
        "catalog_sha256": build_data_catalog(bind)["sha256"],
    }


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class MarketDataScope:
    as_of: datetime
    providers: tuple[str, ...]
    revision_ids: tuple[str, ...]
    feature_build_ids: tuple[str, ...]
    universe_id: str
    snapshot_id: str | None = None
    adjustment_type: str = "unadjusted"

    def __post_init__(self) -> None:
        if self.as_of.tzinfo is None or not self.providers or not self.universe_id:
            raise ValueError("An aware as_of, explicit providers and universe are required")

    @property
    def include_unrevisioned_observations(self) -> bool:
        # Live SSI quote rows have event IDs but no history revision. Immutable
        # snapshots cannot include observations not named in their manifest.
        return self.snapshot_id is None

    def manifest(self) -> dict[str, Any]:
        result = asdict(self)
        result["as_of"] = self.as_of.isoformat()
        result["include_unrevisioned_observations"] = self.include_unrevisioned_observations
        return result


def resolve_market_scope(
    session: Session,
    *,
    providers: Sequence[str],
    as_of: datetime | None = None,
    snapshot_id: str | None = None,
    universe_slug: str | None = None,
    universe_version: int | None = None,
    adjustment_type: str = "unadjusted",
) -> MarketDataScope:
    """Resolve once per request, before SQL, to immutable IDs and a fixed cutoff."""
    if as_of is not None and as_of.tzinfo is None:
        raise ValueError("as_of must be timezone-aware")
    selected_providers = tuple(
        sorted({provider.strip() for provider in providers if provider.strip()})
    )
    if not selected_providers:
        raise ValueError("At least one explicit provider is required")
    cutoff = _utc(as_of or datetime.now(UTC))
    snapshot_revisions: set[str] | None = None
    snapshot_builds: set[str] | None = None
    if snapshot_id is not None:
        pinned_cutoff = snapshot_as_of(session, snapshot_id)
        if as_of is not None and cutoff < pinned_cutoff:
            raise ValueError("Requested as_of is earlier than the selected snapshot")
        cutoff = pinned_cutoff
        snapshot_revisions = snapshot_revision_ids(session, snapshot_id)
        snapshot_builds = snapshot_feature_build_ids(session, snapshot_id)
    pinned_universe = session.get(MarketFullSnapshotRecord, snapshot_id) if snapshot_id else None
    if universe_slug is None:
        full_available = session.scalar(
            select(UniverseVersionRecord.id)
            .where(
                UniverseVersionRecord.slug == "ssi-market-all",
                UniverseVersionRecord.status == "published",
                UniverseVersionRecord.effective_at <= cutoff,
            )
            .limit(1)
        )
        universe_slug = "ssi-market-all" if full_available else SSI_UNIVERSE_SLUG
    universe_query = select(UniverseVersionRecord).where(
        UniverseVersionRecord.status == "published",
        UniverseVersionRecord.effective_at <= cutoff,
    )
    if pinned_universe:
        universe_query = universe_query.where(
            UniverseVersionRecord.id == pinned_universe.universe_id
        )
    else:
        universe_query = universe_query.where(UniverseVersionRecord.slug == universe_slug)
    if universe_version is not None and not pinned_universe:
        universe_query = universe_query.where(UniverseVersionRecord.version == universe_version)
    universe = session.scalar(
        universe_query.order_by(UniverseVersionRecord.version.desc()).limit(1)
    )
    if universe is None:
        raise LookupError("Published Market universe is unavailable at the requested as_of")
    revision_query = select(MarketDataRevisionRecord).where(
        MarketDataRevisionRecord.provider.in_(selected_providers),
        MarketDataRevisionRecord.status == "published",
        MarketDataRevisionRecord.retrieved_at <= cutoff,
    )
    if snapshot_revisions is not None:
        revision_query = revision_query.where(MarketDataRevisionRecord.id.in_(snapshot_revisions))
    revisions = list(session.scalars(revision_query))
    # A feature row has no adjustment_type column. Only expose a build when its
    # input revision proves a single, compatible basis; mixed/unknown inputs
    # cannot safely be called an unadjusted (or adjusted) indicator.
    bases: dict[str, set[str]] = {}
    for revision_id, basis in session.execute(
        select(PriceBarRecord.revision_id, PriceBarRecord.adjustment_type)
        .where(
            PriceBarRecord.revision_id.in_([row.id for row in revisions]),
            PriceBarRecord.available_at <= cutoff,
            PriceBarRecord.ts <= cutoff,
        )
        .distinct()
    ):
        bases.setdefault(revision_id, set()).add(basis)
    compatible_hashes = [
        row.content_hash for row in revisions if bases.get(row.id) == {adjustment_type}
    ]
    build_query = select(MarketFeatureBuildRecord.id).where(
        MarketFeatureBuildRecord.status == "published",
        MarketFeatureBuildRecord.published_at <= cutoff,
        MarketFeatureBuildRecord.input_revision_set_hash.in_(compatible_hashes),
    )
    if snapshot_builds is not None:
        build_query = build_query.where(MarketFeatureBuildRecord.id.in_(snapshot_builds))
    return MarketDataScope(
        as_of=cutoff,
        providers=selected_providers,
        revision_ids=tuple(sorted(row.id for row in revisions)),
        feature_build_ids=tuple(sorted(session.scalars(build_query))),
        universe_id=universe.id,
        snapshot_id=snapshot_id,
        adjustment_type=adjustment_type,
    )


def market_coverage(
    session: Session,
    scope: MarketDataScope,
    *,
    tickers: Sequence[str] = (),
    start: datetime | None = None,
    end: datetime | None = None,
    timeframe: str = DAILY_TIMEFRAME,
    required_bars: int | None = None,
) -> dict[str, Any]:
    """Report actual per-instrument availability inside the server-resolved scope.

    Counts use effective bars/builds, not all revisions. The utility is bounded
    by the requested universe, tickers and dates; it does not invent a fallback
    period when a requested interval is empty.
    """
    canonical = canonical_timeframe(timeframe)
    if required_bars is not None and required_bars < 1:
        raise ValueError("required_bars must be positive")
    for boundary in (start, end):
        if boundary is not None and boundary.tzinfo is None:
            raise ValueError("Coverage time boundaries must be timezone-aware")
    if start is not None and end is not None and start > end:
        raise ValueError("Coverage start is after end")
    requested = tuple(sorted({ticker.strip().upper() for ticker in tickers if ticker.strip()}))
    instruments_query = (
        select(InstrumentRecord)
        .join(
            UniverseMembershipRecord,
            UniverseMembershipRecord.instrument_id == InstrumentRecord.id,
        )
        .where(UniverseMembershipRecord.universe_version_id == scope.universe_id)
    )
    if requested:
        instruments_query = instruments_query.where(InstrumentRecord.ticker.in_(requested))
    instruments = list(
        session.scalars(
            instruments_query.order_by(
                InstrumentRecord.exchange,
                InstrumentRecord.ticker,
            )
        )
    )
    revision_hashes = dict(
        session.execute(
            select(MarketDataRevisionRecord.id, MarketDataRevisionRecord.content_hash).where(
                MarketDataRevisionRecord.id.in_(scope.revision_ids)
            )
        ).all()
    )
    items = []
    for instrument in instruments:

        def interval(column: Any) -> list[Any]:
            conditions = [column <= scope.as_of]
            if start is not None:
                conditions.append(column >= start)
            if end is not None:
                conditions.append(column <= end)
            return conditions

        bar_rows = session.scalars(
            select(PriceBarRecord)
            .join(
                MarketDataRevisionRecord,
                MarketDataRevisionRecord.id == PriceBarRecord.revision_id,
            )
            .where(
                PriceBarRecord.instrument_id == instrument.id,
                PriceBarRecord.revision_id.in_(scope.revision_ids),
                PriceBarRecord.timeframe == canonical,
                PriceBarRecord.adjustment_type == scope.adjustment_type,
                PriceBarRecord.available_at <= scope.as_of,
                *interval(PriceBarRecord.ts),
            )
            .order_by(
                PriceBarRecord.ts,
                MarketDataRevisionRecord.retrieved_at.desc(),
                PriceBarRecord.revision_id.desc(),
            )
        ).all()
        bars: dict[datetime, PriceBarRecord] = {}
        for row in bar_rows:
            bars.setdefault(_utc(row.ts), row)
        quote_revision_condition = QuoteEventRecord.revision_id.in_(scope.revision_ids)
        fundamental_revision_condition = MarketFundamentalRecord.revision_id.in_(scope.revision_ids)
        if scope.include_unrevisioned_observations:
            quote_revision_condition = or_(
                quote_revision_condition, QuoteEventRecord.revision_id.is_(None)
            )
            fundamental_revision_condition = or_(
                fundamental_revision_condition,
                MarketFundamentalRecord.revision_id.is_(None),
            )
        quotes = session.scalars(
            select(QuoteEventRecord)
            .where(
                QuoteEventRecord.instrument_id == instrument.id,
                QuoteEventRecord.provider.in_(scope.providers),
                quote_revision_condition,
                QuoteEventRecord.available_at <= scope.as_of,
                *interval(QuoteEventRecord.event_time),
            )
            .order_by(
                QuoteEventRecord.event_time.desc(),
                QuoteEventRecord.available_at.desc(),
                QuoteEventRecord.id.desc(),
            )
        ).all()
        fundamentals = session.scalars(
            select(MarketFundamentalRecord)
            .where(
                MarketFundamentalRecord.instrument_id == instrument.id,
                MarketFundamentalRecord.provider.in_(scope.providers),
                fundamental_revision_condition,
                MarketFundamentalRecord.available_at <= scope.as_of,
                *interval(MarketFundamentalRecord.as_of),
            )
            .order_by(
                MarketFundamentalRecord.as_of.desc(),
                MarketFundamentalRecord.available_at.desc(),
                MarketFundamentalRecord.revision_hash.desc(),
            )
        ).all()
        feature_rows = session.execute(
            select(MarketFeatureRecord, MarketFeatureBuildRecord.input_revision_set_hash)
            .join(
                MarketFeatureBuildRecord,
                MarketFeatureBuildRecord.id == MarketFeatureRecord.feature_build_id,
            )
            .where(
                MarketFeatureRecord.instrument_id == instrument.id,
                MarketFeatureRecord.feature_build_id.in_(scope.feature_build_ids),
                MarketFeatureRecord.timeframe == canonical,
                MarketFeatureRecord.available_at <= scope.as_of,
                *interval(MarketFeatureRecord.ts),
            )
            .order_by(
                MarketFeatureRecord.ts.desc(),
                MarketFeatureBuildRecord.published_at.desc(),
                MarketFeatureRecord.feature_build_id.desc(),
            )
        ).all()
        # A published old build may still exist after corrected bars arrive.
        # Its value is not an indicator of the revised effective bar series.
        # Keep only builds whose input revision matches the effective bar at
        # that timestamp; the scope has already checked adjustment basis.
        features = [
            feature
            for feature, input_hash in feature_rows
            if (bar := bars.get(_utc(feature.ts))) is not None
            and revision_hashes.get(bar.revision_id) == input_hash
        ]

        def latest_state(rows: Sequence[Any], table: str) -> dict[str, bool]:
            return {
                key: bool(rows and getattr(rows[0], spec.column) is not None)
                for key, spec in _METRICS.items()
                if spec.table == table
            }

        latest_bar = next(reversed(bars.values())) if bars else None
        latest_feature = features[0] if features else None
        feature_matches_latest_bar = bool(
            latest_bar is not None
            and latest_feature is not None
            and _utc(latest_feature.ts) == _utc(latest_bar.ts)
        )
        latest_quote = quotes[0] if quotes else None
        items.append(
            {
                "instrument_id": instrument.id,
                "ticker": instrument.ticker,
                "exchange": instrument.exchange,
                "currency": instrument.currency,
                "timeframe": canonical,
                "adjustment_type": scope.adjustment_type,
                "bar_count": len(bars),
                "raw_revision_bar_count": len(bar_rows),
                "bar_start": min(bars).isoformat() if bars else None,
                "bar_end": max(bars).isoformat() if bars else None,
                "latest_bar_received_at": _utc(latest_bar.available_at).isoformat()
                if latest_bar
                else None,
                "required_bars": required_bars,
                "enough_bars": len(bars) >= required_bars
                if required_bars is not None
                else bool(bars),
                "quote_count": len(quotes),
                "latest_quote_at": _utc(latest_quote.event_time).isoformat()
                if latest_quote
                else None,
                "latest_quote_channel": latest_quote.channel if latest_quote else None,
                "fundamental_rows": len(fundamentals),
                "fundamental_metrics": latest_state(fundamentals, "market_fundamentals"),
                "feature_metrics": latest_state(
                    features if feature_matches_latest_bar else (), "market_features"
                ),
                "feature_build_id": latest_feature.feature_build_id if latest_feature else None,
                "latest_feature_at": _utc(latest_feature.ts).isoformat()
                if latest_feature
                else None,
                "latest_feature_received_at": _utc(latest_feature.available_at).isoformat()
                if latest_feature
                else None,
                "feature_matches_latest_bar": feature_matches_latest_bar,
                "raw_feature_row_count": len(feature_rows),
                "compatible_feature_row_count": len(features),
            }
        )
    return {
        "scope": scope.manifest(),
        "requested_tickers": list(requested),
        "missing_tickers": sorted(set(requested) - {row.ticker for row in instruments}),
        "items": items,
        "notes": [
            "coverage does not certify upstream freshness",
            "a summary quote is not proof of a realtime matched trade",
            "latest metric NULL remains unavailable even if an earlier row has a value",
            "feature_metrics describe the latest effective bar, not an older feature timestamp",
            "published features from superseded input revisions are unavailable for revised bars",
        ],
    }
