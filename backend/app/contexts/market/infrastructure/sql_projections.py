"""Server-owned point-in-time Market relations for guarded generated SQL.

These SELECTs are built from trusted scope values, never from generated SQL.
They preserve the public catalog columns while removing ineligible and duplicate
source rows before a caller can join, rank or aggregate them.  Execution, AST
validation and connection resource/permission limits belong to the caller.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from app.contexts.market.application.data_catalog import (
    DAILY_TIMEFRAME,
    MarketDataScope,
    canonical_timeframe,
)
from app.contexts.market.domain.models import SSI_TRADE_CHANNELS
from app.db.models import (
    InstrumentRecord,
    MarketDataRevisionRecord,
    MarketFeatureBuildRecord,
    MarketFeatureRecord,
    MarketFundamentalRecord,
    PriceBarRecord,
    QuoteEventRecord,
    UniverseMembershipRecord,
    UniverseVersionRecord,
)
from sqlalchemy import Select, exists, false, func, or_, select
from sqlalchemy.dialects import postgresql


def _aware_utc(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")
    return value.astimezone(UTC)


def _inputs(
    scope: MarketDataScope,
    tickers: Sequence[str],
    start: datetime | None,
    end: datetime | None,
    timeframe: str,
) -> tuple[datetime, tuple[str, ...], datetime | None, datetime | None, str]:
    cutoff = _aware_utc(scope.as_of, "scope.as_of")
    # Without a configured provider priority, mixing providers has no honest
    # deterministic interpretation for overlapping observations.
    if len(scope.providers) != 1 or not scope.providers[0].strip():
        raise ValueError("SQL projections require exactly one explicit provider")
    if not scope.universe_id or not scope.adjustment_type:
        raise ValueError("An explicit universe and adjustment basis are required")
    if isinstance(tickers, str):
        raise ValueError("tickers must be a sequence of ticker values")
    normalized = tuple(sorted({ticker.strip().upper() for ticker in tickers if ticker.strip()}))
    lower = _aware_utc(start, "start") if start is not None else None
    upper = _aware_utc(end, "end") if end is not None else None
    if lower is not None and upper is not None and lower > upper:
        raise ValueError("start is after end")
    return cutoff, normalized, lower, upper, canonical_timeframe(timeframe)


def _public_columns(source: Any, table: Any) -> list[Any]:
    return [source.c[column.name] for column in table.columns]


def _projection_selects(
    scope: MarketDataScope,
    *,
    tickers: Sequence[str] = (),
    start: datetime | None = None,
    end: datetime | None = None,
    timeframe: str = DAILY_TIMEFRAME,
    matched_trades_only: bool = False,
    latest_observations: bool = False,
) -> tuple[dict[str, Select], Select]:
    cutoff, requested, lower, upper, canonical = _inputs(scope, tickers, start, end, timeframe)
    if latest_observations and scope.snapshot_id is not None:
        raise ValueError("Latest observations cannot override an explicit immutable snapshot")
    instruments = InstrumentRecord.__table__
    memberships = UniverseMembershipRecord.__table__
    universes = UniverseVersionRecord.__table__
    revisions = MarketDataRevisionRecord.__table__
    bars = PriceBarRecord.__table__
    quotes = QuoteEventRecord.__table__
    fundamentals = MarketFundamentalRecord.__table__
    features = MarketFeatureRecord.__table__
    builds = MarketFeatureBuildRecord.__table__

    def interval(column: Any) -> list[Any]:
        clauses = [column <= cutoff]
        if lower is not None:
            clauses.append(column >= lower)
        if upper is not None:
            clauses.append(column <= upper)
        return clauses

    instrument_select = (
        select(instruments)
        .join(memberships, memberships.c.instrument_id == instruments.c.id)
        .join(universes, universes.c.id == memberships.c.universe_version_id)
        .where(
            universes.c.id == scope.universe_id,
            universes.c.status == "published",
            universes.c.effective_at <= cutoff,
        )
    )
    if requested:
        instrument_select = instrument_select.where(instruments.c.ticker.in_(requested))
    selected_instruments = instrument_select.subquery("scoped_instruments")
    revision_select = select(revisions).where(
        revisions.c.id.in_(scope.revision_ids),
        revisions.c.provider == scope.providers[0],
        revisions.c.status == "published",
        revisions.c.retrieved_at <= cutoff,
    )
    selected_revisions = revision_select.subquery("scoped_revisions")

    # Build the complete effective history before applying the requested output
    # interval: earlier corrected inputs still invalidate later feature values.
    ranked_bars = (
        select(
            *bars.c,
            selected_revisions.c.content_hash.label("_input_content_hash"),
            func.row_number()
            .over(
                partition_by=(
                    bars.c.instrument_id,
                    bars.c.timeframe,
                    bars.c.ts,
                    bars.c.adjustment_type,
                ),
                order_by=(
                    selected_revisions.c.retrieved_at.desc(),
                    selected_revisions.c.id.desc(),
                    bars.c.id.desc(),
                ),
            )
            .label("_effective_rank"),
        )
        .join(selected_instruments, selected_instruments.c.id == bars.c.instrument_id)
        .join(selected_revisions, selected_revisions.c.id == bars.c.revision_id)
        .where(
            bars.c.timeframe == canonical,
            bars.c.adjustment_type == scope.adjustment_type,
            bars.c.available_at <= cutoff,
            bars.c.ts <= cutoff,
        )
        .subquery("ranked_bars")
    )
    effective_bars = (
        select(*_public_columns(ranked_bars, bars), ranked_bars.c._input_content_hash)
        .where(ranked_bars.c._effective_rank == 1)
        .subquery("effective_bars")
    )
    price_select = select(*_public_columns(effective_bars, bars)).where(
        *interval(effective_bars.c.ts)
    )

    def observation_revision_condition(table: Any) -> Any:
        observation_revisions = select(selected_revisions.c.id)
        if latest_observations:
            observation_revisions = select(revisions.c.id).where(
                revisions.c.provider == scope.providers[0], revisions.c.status == "published",
                revisions.c.retrieved_at <= cutoff,
            )
        allowed = table.c.revision_id.in_(observation_revisions)
        if scope.include_unrevisioned_observations:
            return or_(allowed, table.c.revision_id.is_(None))
        return allowed

    public_revision_select = revision_select
    if latest_observations:
        public_revision_select = select(revisions).where(
            revisions.c.provider == scope.providers[0], revisions.c.status == "published",
            revisions.c.retrieved_at <= cutoff,
        )

    quote_channel = SSI_TRADE_CHANNELS.get(scope.providers[0])
    trade_conditions = (
        [quotes.c.channel == quote_channel if quote_channel else false()]
        if matched_trades_only else []
    )
    quote_identity = (quotes.c.instrument_id, quotes.c.event_time)
    if matched_trades_only:
        quote_identity += (quotes.c.event_id,)
    ranked_quotes = (
        select(
            *quotes.c,
            func.row_number()
            .over(
                partition_by=quote_identity,
                order_by=(quotes.c.available_at.desc(), quotes.c.id.desc()),
            )
            .label("_effective_rank"),
        )
        .join(selected_instruments, selected_instruments.c.id == quotes.c.instrument_id)
        .where(
            quotes.c.provider == scope.providers[0],
            observation_revision_condition(quotes),
            quotes.c.available_at <= cutoff,
            *trade_conditions,
            *interval(quotes.c.event_time),
        )
        .subquery("ranked_quotes")
    )
    quote_select = select(*_public_columns(ranked_quotes, quotes)).where(
        ranked_quotes.c._effective_rank == 1
    )
    ranked_fundamentals = (
        select(
            *fundamentals.c,
            func.row_number()
            .over(
                partition_by=(fundamentals.c.instrument_id, fundamentals.c.as_of),
                order_by=(
                    fundamentals.c.available_at.desc(),
                    fundamentals.c.revision_hash.desc(),
                    fundamentals.c.id.desc(),
                ),
            )
            .label("_effective_rank"),
        )
        .join(selected_instruments, selected_instruments.c.id == fundamentals.c.instrument_id)
        .where(
            fundamentals.c.provider == scope.providers[0],
            observation_revision_condition(fundamentals),
            fundamentals.c.available_at <= cutoff,
            *interval(fundamentals.c.as_of),
        )
        .subquery("ranked_fundamentals")
    )
    fundamental_select = select(*_public_columns(ranked_fundamentals, fundamentals)).where(
        ranked_fundamentals.c._effective_rank == 1
    )

    feature_bar = effective_bars.alias("feature_bar")
    feature_history = effective_bars.alias("feature_input_history")
    # A build only names a revision hash, not its full row-input manifest.
    # Conservatively require *all* effective prior bars of this instrument to
    # have that hash. This may withhold valid indicators on mixed revisions,
    # but cannot certify a stale full-window indicator after a partial repair.
    inconsistent_history = exists(
        select(1)
        .select_from(feature_history)
        .where(
            feature_history.c.instrument_id == features.c.instrument_id,
            feature_history.c.timeframe == features.c.timeframe,
            feature_history.c.ts <= features.c.ts,
            feature_history.c._input_content_hash != builds.c.input_revision_set_hash,
        )
        .correlate(features, builds)
    )
    basis_bar = bars.alias("build_basis_bar")
    basis_revision = selected_revisions.alias("build_basis_revision")
    mixed_basis = exists(
        select(1)
        .select_from(basis_bar.join(basis_revision, basis_bar.c.revision_id == basis_revision.c.id))
        .where(
            basis_revision.c.content_hash == builds.c.input_revision_set_hash,
            basis_bar.c.ts <= cutoff,
            basis_bar.c.available_at <= cutoff,
            basis_bar.c.adjustment_type != scope.adjustment_type,
        )
        .correlate(builds)
    )
    ranked_features = (
        select(
            *features.c,
            func.row_number()
            .over(
                partition_by=(features.c.instrument_id, features.c.timeframe, features.c.ts),
                order_by=(builds.c.published_at.desc(), builds.c.id.desc(), features.c.id.desc()),
            )
            .label("_effective_rank"),
        )
        .join(builds, builds.c.id == features.c.feature_build_id)
        .join(
            feature_bar,
            (feature_bar.c.instrument_id == features.c.instrument_id)
            & (feature_bar.c.timeframe == features.c.timeframe)
            & (feature_bar.c.ts == features.c.ts)
            & (feature_bar.c._input_content_hash == builds.c.input_revision_set_hash),
        )
        .where(
            features.c.feature_build_id.in_(scope.feature_build_ids),
            builds.c.status == "published",
            builds.c.published_at <= cutoff,
            features.c.available_at <= cutoff,
            features.c.timeframe == canonical,
            *interval(features.c.ts),
            ~inconsistent_history,
            ~mixed_basis,
        )
        .subquery("ranked_features")
    )
    feature_select = select(*_public_columns(ranked_features, features)).where(
        ranked_features.c._effective_rank == 1
    )
    exposed_features = feature_select.subquery("exposed_features")
    build_lineage = select(builds).where(
        builds.c.id.in_(select(exposed_features.c.feature_build_id))
    )
    return {
        "instruments": instrument_select,
        "price_bars": price_select,
        "quote_events": quote_select,
        "market_fundamentals": fundamental_select,
        "market_features": feature_select,
        "market_data_revisions": public_revision_select,
    }, build_lineage


def build_market_projection_selects(
    scope: MarketDataScope,
    *,
    tickers: Sequence[str] = (),
    start: datetime | None = None,
    end: datetime | None = None,
    timeframe: str = DAILY_TIMEFRAME,
    matched_trades_only: bool = False,
    latest_observations: bool = False,
) -> Mapping[str, Select]:
    """Return schema-neutral trusted SELECT objects; do not execute model SQL."""
    return _projection_selects(
        scope, tickers=tickers, start=start, end=end, timeframe=timeframe,
        matched_trades_only=matched_trades_only,
        latest_observations=latest_observations,
    )[0]


def _compile_postgresql(statement: Select, schema: str) -> str:
    if not isinstance(schema, str) or not schema or "\x00" in schema:
        raise ValueError("An explicit server-owned database schema is required")
    # Compiler identifier quoting handles schema names. Do not mutate global
    # ORM Table.schema or interpolate schema/value strings into SQL.
    return str(
        statement.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
            schema_translate_map={None: schema},
            render_schema_translate=True,
        )
    )


def build_market_projection_sql(
    scope: MarketDataScope,
    *,
    schema: str,
    tickers: Sequence[str] = (),
    start: datetime | None = None,
    end: datetime | None = None,
    timeframe: str = DAILY_TIMEFRAME,
    matched_trades_only: bool = False,
    latest_observations: bool = False,
) -> Mapping[str, str]:
    """Compile scoped PostgreSQL SQL with server-owned literals and schema.

    ``schema`` must come from the pinned connection/configuration, never from a
    model or request parameter. ``tickers`` must be server-resolved entities.
    """
    statements = build_market_projection_selects(
        scope, tickers=tickers, start=start, end=end, timeframe=timeframe,
        matched_trades_only=matched_trades_only,
        latest_observations=latest_observations,
    )
    return {name: _compile_postgresql(statement, schema) for name, statement in statements.items()}


def build_market_lineage_sql(
    scope: MarketDataScope,
    *,
    schema: str,
    tickers: Sequence[str] = (),
    start: datetime | None = None,
    end: datetime | None = None,
    timeframe: str = DAILY_TIMEFRAME,
) -> Mapping[str, str]:
    """Trusted internal metadata only; never add this relation to model access.

    Source/content hashes come from the scoped market_data_revisions relation.
    This extra query supplies build input/config/code/publication hashes only
    for builds whose feature rows survived the complete scoped projection.
    """
    _, builds = _projection_selects(
        scope, tickers=tickers, start=start, end=end, timeframe=timeframe
    )
    return {"market_feature_builds": _compile_postgresql(builds, schema)}
