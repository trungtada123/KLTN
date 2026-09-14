import importlib.util
from pathlib import Path

from app.contexts.market.domain.popular_symbols import (
    POPULAR_COMPANY_NAMES,
    POPULAR_SECTORS,
    POPULAR_SYMBOLS,
)
from app.db.models import Base, InstrumentRecord, UniverseMembershipRecord
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session


def _seed_module():
    path = Path(__file__).parents[2] / "scripts" / "seed_market_universe.py"
    spec = importlib.util.spec_from_file_location("seed_market_universe", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_popular_50_seed_is_stable_and_has_no_duplicate_listing() -> None:
    seed = _seed_module().seed_payload()
    rows = seed["items"]
    assert len(rows) == 50
    assert len({(row["exchange"], row["ticker"]) for row in rows}) == 50
    assert seed["slug"] == "popular-50"
    assert seed["version"] == 1
    assert len(seed["content_hash"]) == 64


def test_popular_universe_is_exactly_equities_not_derivative_like_symbols() -> None:
    assert len(POPULAR_SYMBOLS) == 50
    assert len(set(POPULAR_SYMBOLS)) == 50
    assert all(symbol.isalpha() and symbol == symbol.upper() for symbol in POPULAR_SYMBOLS)
    assert not any(symbol.endswith("C") and len(symbol) > 3 for symbol in POPULAR_SYMBOLS)


def test_popular_display_metadata_covers_every_allowlisted_symbol() -> None:
    assert set(POPULAR_COMPANY_NAMES) == set(POPULAR_SYMBOLS)
    assert set(POPULAR_SECTORS) == set(POPULAR_SYMBOLS)
    assert all(name.strip() and name != ticker for ticker, name in POPULAR_COMPANY_NAMES.items())
    assert all(sector.strip() and sector != "Unknown" for sector in POPULAR_SECTORS.values())


def test_seed_database_is_idempotent_and_does_not_duplicate_rows() -> None:
    module = _seed_module()
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        first = module.seed_database(session)
        session.commit()
        second = module.seed_database(session)
        session.commit()
        assert first == (50, 50)
        assert second == (0, 0)
        assert session.scalar(select(func.count()).select_from(InstrumentRecord)) == 50
        assert session.scalar(select(func.count()).select_from(UniverseMembershipRecord)) == 50
