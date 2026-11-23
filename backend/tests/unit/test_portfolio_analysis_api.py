from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from app.api.v1 import credentials, identity, portfolio
from app.contexts.news.domain.models import NewsDocument
from app.contexts.news.infrastructure.repository import SqlAlchemyNewsRepository
from app.contexts.portfolio.application.analysis import analyze_portfolio, price_scenario
from app.contexts.portfolio.application.holding_news import holding_news_window, read_holding_news
from app.contexts.portfolio.application.question_interpreter import (
    PortfolioIntent,
    question_is_private,
)
from app.contexts.portfolio.infrastructure.sample_provider import sample_overview
from app.core import session_identity
from app.core.config import Settings
from app.db.models import Base
from app.db.session import get_db
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool


@pytest.fixture
def api(monkeypatch, tmp_path):
    settings = Settings(
        _env_file=None,
        app_env="test",
        account_auth_enabled=False,
        portfolio_private_auth_enabled=True,
        identity_session_store=tmp_path / "identity.sqlite3",
        identity_session_secret="portfolio-api-test-signing-key-at-least-32-characters",
    )
    monkeypatch.setattr(session_identity, "get_settings", lambda: settings)
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    app = FastAPI()
    app.include_router(identity.router, prefix="/api/v1")
    app.include_router(portfolio.router, prefix="/api/v1")

    def database():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[get_db] = database
    app.dependency_overrides[credentials.request_vault] = lambda: None
    client = TestClient(app)
    client.post("/api/v1/identity/session")
    yield SimpleNamespace(client=client, app=app, engine=engine)
    engine.dispose()


def test_analysis_requires_a_server_session_even_with_claimed_user(api):
    unauthenticated = TestClient(api.app)
    response = unauthenticated.post(
        "/api/v1/portfolio/analysis",
        json={"source": "sample"},
        headers={"X-User-ID": "demo-user"},
    )
    assert response.status_code == 401


def test_sample_uses_the_shared_valuation_for_table_and_answer(api):
    response = api.client.post("/api/v1/portfolio/analysis", json={"source": "sample"})
    assert response.status_code == 200
    result = response.json()
    snapshot = result["overview"]["snapshot"]
    assert result["overview"]["provider"] == "sample"
    assert snapshot["market_value"] == result["analysis"]["market_value"] == "100000000"
    assert result["analysis"]["top_holding"]["ticker"] == "HPG"
    assert result["analysis"]["top_holding"]["weight"] == "0.6"
    assert Decimal(result["analysis"]["hhi_points"]) == 5200
    assert result["analysis"]["unrealized_pnl"] == "6000000"
    assert "60%" in result["answer"] and "6.000.000" in result["answer"]
    assert "no-store" in response.headers["cache-control"]


@pytest.mark.parametrize(
    ("case", "value", "pnl", "missing_prices", "missing_costs"),
    [
        ("missing_price", None, None, ["FPT"], []),
        ("missing_cost", "100000000", None, [], ["FPT"]),
        ("empty", "0", "0", [], []),
        ("negative_cash", "100000000", "6000000", [], []),
    ],
)
def test_missing_data_empty_and_negative_cash_are_explicit(
    api,
    case,
    value,
    pnl,
    missing_prices,
    missing_costs,
):
    result = api.client.post(
        "/api/v1/portfolio/analysis",
        json={"source": "sample", "sample_case": case},
    ).json()
    assert result["analysis"]["market_value"] == value
    assert result["analysis"]["unrealized_pnl"] == pnl
    assert result["analysis"]["missing_prices"] == missing_prices
    assert result["analysis"]["missing_costs"] == missing_costs
    if case == "negative_cash":
        assert result["overview"]["snapshot"]["cash"] == "-2000000"
    if case == "empty":
        assert result["analysis"]["hhi"] is None


def test_price_scenario_works_without_a_model_and_preserves_source_numbers(api):
    result = api.client.post(
        "/api/v1/portfolio/analysis",
        json={
            "source": "sample",
            "scenario": {"ticker": "HPG", "change_percent": -10},
        },
    ).json()
    assert Decimal(result["scenario"]["change_value"]) == -6000000
    assert Decimal(result["scenario"]["portfolio_change_percent"]) == -6
    assert Decimal(result["scenario"]["new_market_value"]) == 94000000
    assert result["overview"]["snapshot"]["market_value"] == "100000000"
    assert result["interpretation"] is None


def test_validated_question_executes_with_only_selected_account_facts(api, monkeypatch):
    calls = []

    async def interpret(question, user_id, **kwargs):
        calls.append((question, user_id))
        return PortfolioIntent(
            status="ready",
            intents=["price_scenario"],
            ticker="HPG",
            change_percent=-10,
        )

    monkeypatch.setattr(portfolio, "interpret_portfolio_question", interpret)
    result = api.client.post(
        "/api/v1/portfolio/analysis",
        json={
            "source": "sample",
            "question": "Nếu HPG rớt 10% thì sao?",
        },
    ).json()
    assert len(calls) == 1
    assert calls[0][0] == "Nếu HPG rớt 10% thì sao?"
    assert calls[0][1] != "demo-user"
    assert Decimal(result["scenario"]["change_value"]) == -6000000


def test_model_outage_does_not_discard_the_portfolio(api, monkeypatch):
    async def unavailable(*args, **kwargs):
        return PortfolioIntent(
            status="model_unavailable",
            clarification="Bạn vẫn có thể nhập giả định.",
        )

    monkeypatch.setattr(portfolio, "interpret_portfolio_question", unavailable)
    result = api.client.post(
        "/api/v1/portfolio/analysis",
        json={
            "source": "sample",
            "question": "Tóm tắt danh mục của tui?",
        },
    ).json()
    assert result["interpretation"]["status"] == "model_unavailable"
    assert result["analysis"]["market_value"] == "100000000"
    assert result["answer"] == "Bạn vẫn có thể nhập giả định."


def test_saved_snapshot_owner_comes_from_cookie_and_spoofed_header_is_ignored(api, monkeypatch):
    owners = []

    def read(owner, **kwargs):
        owners.append(owner)
        raise LookupError("private detail must not escape")

    monkeypatch.setattr(portfolio.database_reader, "overview", read)
    a_owner = api.client.get("/api/v1/identity/session").json()["actor_id"]
    b = TestClient(api.app)
    b_owner = b.post("/api/v1/identity/session").json()["actor_id"]
    response = b.post(
        "/api/v1/portfolio/analysis",
        json={
            "source": "saved",
            "account_no": "A-PRIVATE",
        },
        headers={"X-User-ID": a_owner},
    )
    assert response.status_code == 404
    assert owners == [b_owner]
    assert "private detail" not in response.text


def _article(identity, ticker, now, *, url=None, known_at=None):
    return NewsDocument(
        id=identity,
        source_id="hoaphat",
        source_name="Hoa Phat Group",
        source_type="primary",
        canonical_url=url or f"https://www.hoaphat.com.vn/tin-tuc/{identity}.html",
        title=f"Thông tin {ticker}",
        text=f"{ticker} công bố thông tin ngày hôm nay.",
        published_at=now,
        first_seen_at=known_at or now,
        ingested_at=known_at or now,
        available_at=known_at or now,
        tickers=[ticker],
    )


def test_holding_news_filters_exact_issuer_and_excludes_stale_unknown_future(api):
    now = datetime.now(UTC)
    with Session(api.engine) as db:
        SqlAlchemyNewsRepository(db).save_documents(
            [
                _article("hpg-news", "HPG", now - timedelta(days=1)),
                _article("unrelated", "VCB", now - timedelta(days=1)),
                _article("old", "HPG", now - timedelta(days=40)),
                _article("future", "HPG", now + timedelta(days=1)),
            ]
        )
        db.commit()
        result = read_holding_news(db, sample_overview()["snapshot"], now=now)
    assert len(result["items"]) == 1
    assert result["items"][0]["ticker"] == "HPG"
    assert result["missing_tickers"] == ["FPT"]


def test_news_store_error_keeps_analysis(api, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError

    def fail(*args, **kwargs):
        raise SQLAlchemyError("do not print raw infrastructure errors")

    monkeypatch.setattr(portfolio, "read_holding_news", fail)
    result = api.client.post(
        "/api/v1/portfolio/analysis",
        json={
            "source": "sample",
            "include_news": True,
        },
    ).json()
    assert result["news"]["status"] == "unavailable"
    assert result["analysis"]["market_value"] == "100000000"
    assert "infrastructure" not in result["answer"]


@pytest.mark.parametrize(
    "question",
    [
        "Các mã tui đang giữ có tin gì trong 48 giờ qua?",
        "Xem tin của các mã trong ngày 13/11/2026",
    ],
)
def test_public_time_expression_is_not_mistaken_for_a_private_balance(question):
    assert not question_is_private(question)
    assert question_is_private(question + ", tui có 1000 cổ phiếu và 20 triệu")


def test_holding_news_honors_hours_and_vietnam_local_today(api):
    now = datetime(2026, 11, 17, 10, tzinfo=UTC)
    start, end = holding_news_window("Xem tin 48 giờ qua", days=30, now=now)
    assert end == now and end - start == timedelta(hours=48)
    today, today_end = holding_news_window("Xem tin hôm nay", days=30, now=now)
    assert today == datetime(2026, 11, 16, 17, tzinfo=UTC)
    assert today_end == now
    with Session(api.engine) as db:
        SqlAlchemyNewsRepository(db).save_documents(
            [
                _article("within-hours", "HPG", now - timedelta(hours=47)),
                _article("outside-hours", "HPG", now - timedelta(hours=49)),
            ]
        )
        db.commit()
        result = read_holding_news(
            db,
            sample_overview()["snapshot"],
            now=now,
            window_start=start,
            window_end=end,
        )
    assert len(result["items"]) == 1
    assert result["items"][0]["url"].endswith("within-hours.html")


def test_holding_news_removes_superseded_issuer_links(api):
    now = datetime(2026, 11, 17, 10, tzinfo=UTC)
    url = "https://www.hoaphat.com.vn/tin-tuc/corrected-item.html"
    with Session(api.engine) as db:
        SqlAlchemyNewsRepository(db).save_documents(
            [
                _article("old-issuer", "HPG", now - timedelta(days=2), url=url),
                _article(
                    "corrected-issuer",
                    "VCB",
                    now - timedelta(days=2),
                    url=url,
                    known_at=now - timedelta(days=1),
                ),
            ]
        )
        db.commit()
        result = read_holding_news(db, sample_overview()["snapshot"], now=now)
    assert result["items"] == []


def test_explicit_news_day_excludes_midnight_of_the_following_day(api):
    now = datetime(2026, 11, 17, 10, tzinfo=UTC)
    start, end = holding_news_window("Xem tin ngày 13/11/2026", days=30, now=now)
    with Session(api.engine) as db:
        SqlAlchemyNewsRepository(db).save_documents(
            [
                _article("last-instant", "HPG", end - timedelta(seconds=1)),
                _article("next-midnight", "HPG", end),
            ]
        )
        db.commit()
        result = read_holding_news(
            db,
            sample_overview()["snapshot"],
            now=now,
            window_start=start,
            window_end=end,
        )
    assert len(result["items"]) == 1
    assert result["items"][0]["url"].endswith("last-instant.html")


def test_negative_stock_quantity_requires_source_reconciliation():
    source = sample_overview()
    source["snapshot"]["holdings"][0]["quantity"] = Decimal("-100")
    result = analyze_portfolio(source)
    assert result["status"] == "unsupported"
    scenario = price_scenario(source, "HPG", Decimal("-10"))
    assert scenario["status"] == "unsupported"
    assert scenario.get("change_value") is None
