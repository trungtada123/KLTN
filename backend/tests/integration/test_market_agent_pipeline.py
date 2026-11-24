"""Real PostgreSQL boundary for Market SQL generation and private-table isolation."""

import json
import os
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from app.contexts.market.infrastructure import full_market_store as store
from app.contexts.market.infrastructure.ssi_normalizers import normalize_ohlc
from app.contexts.query.application.query_plan import QueryTask
from app.contexts.query.infrastructure.market_task_service import MarketTaskService
from app.core.config import Settings
from app.db.models import Base, MarketFundamentalRecord
from app.workers.full_market import closed_cutoff
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url


@pytest.fixture
def database():
    url = os.getenv("FINAGENT_ETL_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Requires isolated PostgreSQL acceptance runner")
    schema = "qa_chat_" + uuid4().hex
    admin = create_engine(url)
    with admin.begin() as db:
        db.execute(text(f"CREATE SCHEMA {schema}"))
    scoped = make_url(url).update_query_dict({"options": "-csearch_path=" + schema})
    engine = create_engine(scoped)
    Base.metadata.create_all(engine)
    now = datetime.now(UTC)
    master = {
        ticker: dict(
            exchange="HOSE", source_board="HOSE", name=ticker, sector="test", asset_type="Stock"
        )
        for ticker in ("AAA", "BBB")
    }
    uid, mapping = store.save_discovery(engine, master, now - timedelta(seconds=1))
    end = closed_cutoff(now)
    for ticker, identity in mapping.items():
        bars = normalize_ohlc(
            {
                "data": [
                    {
                        "symbol": ticker,
                        "timestamp": end.replace(hour=0, minute=0, second=0).isoformat(),
                        "open": 99,
                        "high": 101,
                        "low": 98,
                        "close": 100,
                        "volume": 12345,
                    }
                ]
            },
            ticker=ticker,
            available_at=now,
        )
        store.store_symbol(
            engine,
            ticker,
            identity,
            bars,
            end,
            now,
            full=True,
            quality={"asset_type": "Stock"},
            history_days=400,
        )
    sid = store.publish_full(engine, uid, mapping, end)
    store.runtime(engine, {"phase": "ready", "snapshot_id": sid})
    with engine.begin() as db:
        db.execute(text("CREATE TABLE private_canary (secret text)"))
        db.execute(text("INSERT INTO private_canary VALUES ('PRIVATE_DATABASE_SENTINEL')"))
    try:
        yield engine, scoped, sid
    finally:
        engine.dispose()
        with admin.begin() as db:
            db.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin.dispose()


class Gateway:
    def __init__(self, sql):
        self.sql, self.prompts = sql, []

    def _allow(self, *_args, **_kwargs):
        pass

    async def _generate(self, prompt, **_kwargs):
        self.prompts.append(prompt)
        return json.dumps({"sql": self.sql})


@pytest.mark.parametrize("scenario", ["ordinary", "already_verified", "repaired", "provider_error", "bad_repair"])
async def test_observed_endpoint_columns_are_repaired_without_discarding_market_rows(database, scenario):
    from app.contexts.market.application.data_catalog import build_data_catalog
    from app.contexts.query.application.query_plan import MarketReturnWinnerDependency
    from app.contexts.query.infrastructure.gemini_text_to_sql import GeminiUnavailable
    from app.contexts.query.infrastructure.market_query_execution import execute_market_query
    from sqlalchemy.ext.asyncio import create_async_engine

    _, dsn, _ = database
    engine = create_async_engine(dsn)
    catalog = build_data_catalog()
    catalog["tables"] = {name: catalog["tables"][name] for name in ("instruments", "price_bars")}
    for name, columns in (("instruments", ("id", "ticker", "currency")),
                          ("price_bars", ("instrument_id", "ts", "close", "adjustment_type", "timeframe"))):
        table = catalog["tables"][name]
        table["columns"] = {column: table["columns"][column] for column in columns}
    projections = {
        "instruments": "SELECT * FROM (VALUES (1, 'AAA', 'VND'), (2, 'BBB', 'VND')) AS src(id,ticker,currency)",
        "price_bars": "SELECT * FROM (VALUES "
                      "(1, TIMESTAMPTZ '2026-11-19 17:00Z', 10, 'unadjusted', '1D'), "
                      "(1, TIMESTAMPTZ '2026-11-22 17:00Z', 11, 'unadjusted', '1D'), "
                      "(2, TIMESTAMPTZ '2026-11-19 17:00Z', 20, 'unadjusted', '1D'), "
                      "(2, TIMESTAMPTZ '2026-11-22 17:00Z', 21, 'unadjusted', '1D')"
                      ") AS src(instrument_id,ts,close,adjustment_type,timeframe)",
    }
    base_projection = "i.ticker, p.ts::date AS day, p.close, i.currency, p.adjustment_type"
    core_query = (" FROM instruments i JOIN price_bars p ON p.instrument_id = i.id "
                  "WHERE p.timeframe = '1D' ORDER BY i.ticker, day")
    columns = [("ticker", "text", ""), ("day", "date", ""), ("close", "number", "đồng/cổ phiếu"),
               ("currency", "text", ""), ("adjustment_type", "text", "")]

    def draft(verified):
        projection = base_projection
        output = columns
        if verified:
            projection += ", p.timeframe, 100 * (p.close / NULLIF(MIN(p.close) OVER (PARTITION BY i.ticker), 0) - 1) AS pct"
            output = [*columns, ("timeframe", "text", ""), ("pct", "number", "%")]
        return {
            "sql": "SELECT " + projection + core_query, "interpretation": "Giá đóng cửa theo phiên.",
            "assumptions": [], "columns": [
                {"name": name, "description": name, "kind": kind, "unit": unit}
                for name, kind, unit in output
            ],
        }

    class EndpointGateway(Gateway):
        async def _generate(self, prompt, **_kwargs):
            self.prompts.append(prompt)
            inputs = json.loads(prompt.split("INPUT_DATA_JSON:\n", 1)[1])
            phase = len(self.prompts)
            if scenario == "ordinary":
                assert "observed_endpoints" not in inputs
            else:
                assert inputs["observed_endpoints"] == {
                    "tickers": ["AAA", "BBB"], "start_session": "2026-11-20", "end_session": "2026-11-23",
                }
            if phase == 1:
                return json.dumps(draft(scenario == "already_verified"))
            if phase == 2:
                if scenario in {"ordinary", "already_verified"}:
                    assert "execution_feedback" not in inputs
                    return json.dumps({"action": "accept"})
                assert "timeframe" in inputs["execution_feedback"]["message"]
                return json.dumps({"action": "replace", "draft": draft(False)})
            assert phase == 3 and "timeframe" in inputs["execution_feedback"]["message"]
            if scenario == "provider_error":
                raise GeminiUnavailable("Gemini provider unavailable")
            if scenario == "bad_repair":
                invalid = draft(True)
                invalid["sql"] = invalid["sql"].replace("p.close,", "p.unknown,")
                return json.dumps(invalid)
            assert scenario == "repaired"
            return json.dumps(draft(True))

    gateway = EndpointGateway("")
    endpoint = None if scenario == "ordinary" else MarketReturnWinnerDependency(
        source_task_id="market", candidates=["AAA", "BBB"],
        start_date=date(2026, 11, 20), end_date=date(2026, 11, 23),
    )
    audit = {}
    try:
        result = await execute_market_query(
            question="Lấy giá đóng cửa AAA và BBB ở hai phiên 20/11 và 23/11/2026.",
            engine=engine, projections=projections, catalog=catalog,
            calendar_anchor=datetime(2026, 11, 24, tzinfo=UTC), gateway=gateway, user_id="owner",
            trace=audit, endpoint_contract=endpoint,
        )
    finally:
        await engine.dispose()
    assert audit["status"] == "COMPLETED" and audit["sql_origin"] == "model"
    assert [row["close"] for row in result["rows"]] == [10, 11, 20, 21]
    if scenario in {"already_verified", "repaired"}:
        assert audit["endpoint_columns_verified"] is True
        assert audit["same_session_columns"]["timeframe"] == "timeframe"
        assert "pct" in result["rows"][0]
    elif scenario == "ordinary":
        assert "endpoint_columns_verified" not in audit
    else:
        assert audit["endpoint_columns_verified"] is False
        assert audit["endpoint_repair_preserved_market"] is True
        assert "timeframe" not in result["rows"][0] and "unknown" not in audit["raw_sql"]
    assert len(gateway.prompts) == (2 if scenario in {"ordinary", "already_verified"} else 3)


@pytest.mark.parametrize("aggregate", [False, True], ids=["timeline", "aggregate"])
async def test_rolling_month_scopes_model_sql_even_when_dates_are_not_projected(database, aggregate):
    from app.contexts.market.application.data_catalog import build_data_catalog
    from app.contexts.query.infrastructure.market_query_execution import execute_market_query
    from sqlalchemy.ext.asyncio import create_async_engine

    _, dsn, _ = database
    engine = create_async_engine(dsn)
    catalog = build_data_catalog()
    catalog["tables"] = {name: catalog["tables"][name] for name in ("instruments", "price_bars")}
    for relation, columns in (("instruments", ("ticker",)), ("price_bars", ("ts", "close"))):
        table = catalog["tables"][relation]
        table["columns"] = {name: table["columns"][name] for name in columns}
    projections = {
        "instruments": "SELECT 'AAA' AS ticker",
        "price_bars": "SELECT * FROM (VALUES "
                      "    (TIMESTAMPTZ '2026-10-23 16:59:59+00', 1000), "
                      "    (TIMESTAMPTZ '2026-10-23 17:00:00+00', 50), "
                      "    (TIMESTAMPTZ '2026-11-24 16:59:59+00', 70), "
                      "    (TIMESTAMPTZ '2026-11-24 17:00:00+00', 2000)"
                      ") AS source(ts, close)",
    }
    sql = ("SELECT AVG(close) AS value FROM price_bars" if aggregate
           else "SELECT CAST(ts AS DATE) AS day, close AS value FROM price_bars ORDER BY ts")
    columns = [{"name": "value", "description": "Giá", "unit": "đồng/cổ phiếu", "kind": "number"}]
    if not aggregate:
        columns.insert(0, {"name": "day", "description": "Phiên", "unit": "", "kind": "date"})

    class DraftGateway(Gateway):
        async def _generate(self, prompt, **kwargs):
            self.prompts.append(prompt)
            if len(self.prompts) == 2:
                input_data = json.loads(prompt.split("INPUT_DATA_JSON:\n", 1)[1])
                assert input_data["execution_feedback"]["stage"] == "sql_validation"
                assert "requested_calendar_window" in input_data["execution_feedback"]["message"]
                return json.dumps({"action": "replace", "draft": {
                    "sql": sql, "interpretation": "Theo phiên.", "assumptions": [], "columns": columns,
                }})
            mistaken = sql.replace("FROM price_bars", "FROM price_bars WHERE ts >= '2026-10-01'")
            return json.dumps({"sql": mistaken, "interpretation": "Từ đầu tháng 10.",
                               "assumptions": [], "columns": columns})

    gateway = DraftGateway(sql)
    try:
        answer = await execute_market_query(
            question="Cho giá đóng cửa của AAA trong tháng qua.", engine=engine, projections=projections,
            catalog=catalog, calendar_anchor=datetime(2026, 11, 23, 18, tzinfo=UTC),
            gateway=gateway, user_id="owner",
        )
    finally:
        await engine.dispose()
    assert [row["value"] for row in answer["rows"]] == ([60] if aggregate else [50, 70])
    assert answer["requested_calendar_window"] == {
        "start_inclusive": "2026-10-24", "end_inclusive": "2026-11-24",
    }
    assert len(gateway.prompts) == 2


def test_live_auto_readiness_checks_published_history_without_trade_events(database, monkeypatch):
    from app.api.v1 import admin_services, credentials, health
    from app.main import app
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session, sessionmaker

    engine, _, snapshot_id = database
    monkeypatch.setenv("MARKET_DATA_MODE", "live")
    monkeypatch.setattr(
        health,
        "get_settings",
        lambda: Settings(_env_file=None, ssi_live_enabled=True, market_auto_enabled=True),
    )
    monkeypatch.setattr(health, "_session_factory", lambda _: sessionmaker(bind=engine))
    monkeypatch.setattr(credentials, "_global_fcdata_credentials", object)
    store.runtime(engine, {"phase": "backfilling", "snapshot_id": None})
    with engine.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM quote_events")) == 0

    client = TestClient(app)
    result = client.get("/api/v1/ready")
    assert result.status_code == 200
    assert result.json() == {
        "status": "ready",
        "mode": "live",
        "provider": "ssi-fcdata",
        "dataset_snapshot_id": snapshot_id,
        "market_data": "published_history",
    }
    with Session(engine) as db:
        observation = admin_services.ssi_observation(db, datetime.now(UTC))
    assert observation["history"]["status"] == "published"
    assert observation["history"]["snapshot_id"] == snapshot_id
    assert observation["realtime"]["status"] == "unknown"

    with engine.begin() as db:
        db.execute(
            text("DELETE FROM snapshot_market_revisions WHERE snapshot_id = :sid"),
            {"sid": snapshot_id},
        )
    result = client.get("/api/v1/ready")
    assert result.status_code == 503
    assert "no queryable SSI history" in result.json()["detail"]
    with Session(engine) as db:
        observation = admin_services.ssi_observation(db, datetime.now(UTC))
    assert observation["history"]["status"] == "unknown"
    assert observation["history"]["snapshot_id"] == snapshot_id


@pytest.mark.parametrize("attack", [False, True])
@pytest.mark.parametrize("scalar_cross", [False, True])
async def test_question_led_sql_computes_multiple_columns_without_typed_operands(database, attack, scalar_cross):
    from app.contexts.market.application.data_catalog import build_data_catalog, resolve_market_scope
    from app.contexts.market.infrastructure.sql_projections import build_market_projection_sql
    from app.contexts.query.infrastructure.market_query_execution import execute_market_query
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.orm import Session

    engine, dsn, sid = database
    with Session(engine) as db:
        scope = resolve_market_scope(db, providers=["ssi-fcdata-v3"], as_of=datetime.now(UTC), snapshot_id=sid)
    with engine.connect() as db:
        projections = build_market_projection_sql(scope, schema=db.scalar(text("SELECT current_schema()")))
    async_engine = create_async_engine(dsn)
    sql = ("SELECT i.ticker AS ticker, MAX(p.high)-MIN(p.low) AS amplitude, "
           "AVG(p.close) AS average_close, COUNT(*) AS sessions FROM instruments i "
           "JOIN price_bars p ON p.instrument_id=i.id GROUP BY i.ticker ORDER BY i.ticker")
    if scalar_cross:
        sql = ("WITH anchor AS (SELECT AVG(close) AS average_close FROM price_bars) "
               "SELECT i.ticker AS ticker, MAX(p.high)-MIN(p.low) AS amplitude, "
               "MAX(a.average_close) AS average_close, COUNT(*) AS sessions FROM instruments i "
               "JOIN price_bars p ON p.instrument_id=i.id CROSS JOIN anchor a "
               "GROUP BY i.ticker ORDER BY i.ticker")
    if attack:
        sql = "SELECT secret AS ticker FROM private_canary"

    class DraftGateway(Gateway):
        async def _generate(self, prompt, **kwargs):
            self.prompts.append(prompt)
            candidate = sql
            if len(self.prompts) == 1 and not attack and not scalar_cross:
                candidate = sql.replace("MAX(p.high)-MIN(p.low)", "MAX(p.high)+MIN(p.low)")
            return json.dumps(dict(sql=candidate, interpretation="Biên độ, bình quân và số phiên theo mã",
                assumptions=[], columns=[dict(name=name, description=name, unit="", kind=kind)
                    for name, kind in [("ticker", "text"), ("amplitude", "number"),
                                       ("average_close", "number"), ("sessions", "number")]]))

    gateway = DraftGateway(sql)
    audit = {}
    try:
        if attack:
            with pytest.raises(ValueError):
                await execute_market_query(question="Liệt kê biên độ, giá bình quân và số phiên của mọi mã",
                    engine=async_engine, projections=projections, catalog=build_data_catalog(),
                    calendar_anchor=datetime.now(UTC), gateway=gateway, user_id="PRIVATE_OWNER_SENTINEL",
                    trace=audit)
            assert audit["status"] == "FAILED"
        else:
            result = await execute_market_query(question="Liệt kê biên độ, giá bình quân và số phiên của mọi mã",
                engine=async_engine, projections=projections, catalog=build_data_catalog(),
                calendar_anchor=datetime.now(UTC), gateway=gateway, user_id="PRIVATE_OWNER_SENTINEL", trace=audit)
            assert result["row_count"] == 2
            assert result["rows"][0] == dict(ticker="AAA", amplitude=3, average_close=100, sessions=1)
            assert audit["raw_sql"] == sql
            assert audit["model_review"]["performed"] is True
            if not scalar_cross:
                assert audit["initial_sql"] != audit["raw_sql"]
                assert audit["model_review"]["sql_changed"] is True
            assert audit["sql_origin"] == "model"
            assert audit["database_boundary"]["read_only"] == "on"
        assert len(gateway.prompts) == (3 if attack else 2)
        assert "PRIVATE_OWNER_SENTINEL" not in gateway.prompts[0]
        assert "PRIVATE_DATABASE_SENTINEL" not in gateway.prompts[0]
        assert "observation_dates_by_ticker" not in gateway.prompts[0]
    finally:
        await async_engine.dispose()


async def test_question_led_service_accepts_market_wide_multiple_measures(database):
    engine, dsn, sid = database
    question = "Cho biết biên độ và khối lượng từng mã trên toàn thị trường"

    class QueryGateway(Gateway):
        async def _generate(self, prompt, **kwargs):
            self.prompts.append(prompt)
            return json.dumps(dict(sql="SELECT i.ticker AS ticker, p.high-p.low AS spread, p.volume AS volume FROM instruments i JOIN price_bars p ON i.id=p.instrument_id ORDER BY i.ticker",
                interpretation="Biên độ và khối lượng", assumptions=[], columns=[
                    dict(name=name, description=name, unit="", kind=kind)
                    for name, kind in [("ticker", "text"), ("spread", "number"), ("volume", "number")]]))

    gateway = QueryGateway("")
    service = MarketTaskService(settings=Settings(database_url=dsn.render_as_string(hide_password=False),
                                market_auto_enabled=True), sync_engine=engine, gateway=gateway, client_provider=None)
    try:
        result = await service.execute(QueryTask.model_validate(dict(task_id="screen", service="market",
            operation="query", interpreted_question=question, metrics=["price_bars.high", "price_bars.volume"])), user_id="PRIVATE_OWNER_SENTINEL")
    finally:
        await service.close()
    assert result["status"] == "complete"
    assert result["market_query"]["row_count"] == 2
    assert result["market_query"]["rows"][0]["spread"] == 3
    assert result["dataset_snapshot_id"] == sid
    assert question in gateway.prompts[0]
    assert "PRIVATE_OWNER_SENTINEL" not in gateway.prompts[0]


async def test_question_led_provider_failure_never_returns_typed_sql_fallback(database):
    from app.contexts.query.infrastructure.gemini_text_to_sql import GeminiUnavailable

    engine, dsn, _sid = database

    class UnavailableGateway(Gateway):
        async def _generate(self, prompt, **kwargs):
            self.prompts.append(prompt)
            raise GeminiUnavailable("provider unavailable")

    gateway = UnavailableGateway("")
    service = MarketTaskService(settings=Settings(database_url=dsn.render_as_string(hide_password=False)),
                                sync_engine=engine, gateway=gateway, client_provider=None)
    try:
        result = await service.execute(QueryTask.model_validate(dict(task_id="query", service="market",
            operation="query", interpreted_question="Giá cổ phiếu mới nhất")), user_id="qa-owner")
    finally:
        await service.close()
    assert result["status"] == "unavailable"
    assert result["error_type"] == "GeminiUnavailable"
    assert result["reason"] == "market_ai_unavailable"
    assert "Dịch vụ AI" in result["answer"]
    assert "market_query" not in result and not result.get("claims")
    assert "raw_sql" not in result["sql_trace"]


async def test_closing_peak_requests_repair_instead_of_using_the_intraday_high(database):
    engine, dsn, snapshot_id = database

    class PeakGateway(Gateway):
        async def _generate(self, prompt, **kwargs):
            self.prompts.append(prompt)
            if kwargs["response_schema"]["properties"].get("action"):
                return '{"action":"accept"}'
            measure = "close" if len(self.prompts) == 3 else "high"
            return json.dumps({
                "sql": f"SELECT MAX({measure}) AS peak FROM price_bars",
                "interpretation": "Giá đóng cửa cao nhất",
                "assumptions": [],
                "columns": [{"name": "peak", "description": "Giá đóng cửa cao nhất",
                             "unit": "VND", "kind": "number"}],
            })

    gateway = PeakGateway("")
    service = MarketTaskService(settings=Settings(database_url=dsn.render_as_string(hide_password=False)),
                                sync_engine=engine, gateway=gateway, client_provider=None)
    task = QueryTask(task_id="peak", service="market", operation="query",
                     interpreted_question="Trong khoảng này, giá đóng cửa cao nhất là bao nhiêu?")
    try:
        result = await service.execute(task, user_id="qa-owner", snapshot_id=snapshot_id)
    finally:
        await service.close()
    assert result["status"] == "complete"
    assert result["market_query"]["rows"] == [{"peak": 100}]
    trace = result["sql_trace"]
    assert trace["sql_origin"] == "model"
    assert trace["repairs"][0]["failed_sql"] == "SELECT MAX(high) AS peak FROM price_bars"
    assert "price_bars.close" in trace["repairs"][0]["feedback"]["message"]


@pytest.mark.parametrize("alternate_available", [True, False])
async def test_market_review_failover_keeps_ai_sql_and_supplies_comparable_rows(
    database, monkeypatch, alternate_available, tmp_path,
):
    from time import monotonic

    from app.contexts.query.application.answer_synthesis import synthesize_answer
    from app.contexts.query.infrastructure import gemini_text_to_sql as transport
    from app.core import operations_status

    engine, dsn, snapshot_id = database
    with engine.connect() as db:
        day = db.scalar(text("SELECT MIN(ts AT TIME ZONE 'Asia/Ho_Chi_Minh')::date FROM price_bars"))
    settings = Settings(
        database_url=dsn.render_as_string(hide_password=False),
        gemini_model="gemini-primary-test", gemini_market_fallback_model="gemini-alternate-test",
        gemini_pool_enabled=False,
        operations_status_dir=tmp_path,
    )
    monkeypatch.setattr(transport, "get_settings", lambda: settings)
    monkeypatch.setattr(operations_status, "get_settings", lambda: settings)
    observations = {}
    monkeypatch.setattr(operations_status, "_pending", observations)
    gateway = transport.GeminiTextToSql()
    source_sql = (
        "SELECT i.ticker AS ticker, CAST(p.ts AS date) AS session, p.close AS close "
        "FROM price_bars p JOIN instruments i ON p.instrument_id = i.id "
        f"WHERE CAST(p.ts AS date) = DATE '{day.isoformat()}' AND i.ticker IN ('AAA', 'BBB') "
        "ORDER BY i.ticker"
    )
    draft = {
        "sql": source_sql, "interpretation": "Giá đóng cửa cùng phiên", "assumptions": [],
        "columns": [
            {"name": "ticker", "description": "Mã", "kind": "text", "unit": ""},
            {"name": "session", "description": "Phiên", "kind": "date", "unit": ""},
            {"name": "close", "description": "Giá đóng cửa", "kind": "number", "unit": "VND"},
        ],
    }
    review_inputs = []

    async def provider(prompt, *, model_override, **kwargs):
        if "INPUT_DATA_JSON:" not in prompt:
            return json.dumps({"paragraphs": [{"kind": "market_session_compare", "refs": ["E1", "E2"]}]})
        candidate = json.loads(prompt.split("INPUT_DATA_JSON:\n", 1)[1]).get("candidate_to_review")
        if candidate:
            review_inputs.append((model_override, candidate["sql"]))
            if model_override == "gemini-primary-test" or not alternate_available:
                raise transport.GeminiUnavailable("Unavailable", reason="provider_unavailable", status_code=503)
            return '{"action":"accept"}'
        return json.dumps(draft)

    monkeypatch.setattr(gateway, "_generate", provider)
    service = MarketTaskService(settings=settings, sync_engine=engine, gateway=gateway, client_provider=None)
    question = f"So sánh giá đóng cửa AAA và BBB trong phiên {day:%d/%m/%Y}"
    task = QueryTask(task_id="price", service="market", operation="query", interpreted_question=question)
    try:
        result = await service.execute(task, user_id="qa-owner", snapshot_id=snapshot_id)
    finally:
        await service.close()

    assert review_inputs == [("gemini-primary-test", source_sql), ("gemini-alternate-test", source_sql)]
    assert observations["sql_generation"]["model"] == "gemini-primary-test"
    assert observations["sql_review"]["model"] == "gemini-alternate-test"
    if not alternate_available:
        assert observations["sql_review"]["status"] == "failed"
        assert observations["sql_review"]["http_status"] == 503
        assert result["status"] == "unavailable" and result["reason"] == "market_ai_unavailable"
        trace = result["sql_trace"]
        assert trace["phase"] == "reviewing_sql"
        assert "executed_sql" not in trace and "market_query" not in result
        assert "truy vấn chưa chạy" in result["answer"]
        return
    assert result["status"] == "complete"
    trace = result["sql_trace"]
    assert trace["sql_origin"] == "model" and trace["raw_sql"] == source_sql
    assert trace["database_boundary"]["read_only"] == "on"
    assert observations["sql_review"]["status"] == "ok"
    assert [attempt["model"] for attempt in trace["model_attempts"]["review"]] == [
        "gemini-primary-test", "gemini-alternate-test",
    ]
    assert [(row["ticker"], row["close"]) for row in result["market_query"]["rows"]] == [("AAA", 100), ("BBB", 100)]
    instruments = {ticker: {"asset_type": "Stock", "currency": "VND"} for ticker in ("AAA", "BBB")}
    section = {**result, "task_id": "price", "service": "market", "_market_session_instruments": instruments}
    synthesis, warning = await synthesize_answer(
        question, [section], gateway, user_id="qa-owner", deadline=monotonic() + 2,
    )
    assert warning is None and synthesis["market_session_comparison"]
    assert "cùng mức giá" in synthesis["answer"]


@pytest.mark.parametrize("has_session", [True, False])
async def test_explicit_dated_close_falls_back_to_read_only_pinned_history(database, has_session):
    from app.contexts.query.infrastructure.gemini_text_to_sql import GeminiUnavailable

    engine, dsn, snapshot_id = database
    with engine.connect() as db:
        session = db.scalar(text("SELECT MIN(ts AT TIME ZONE 'Asia/Ho_Chi_Minh')::date FROM price_bars"))
    day = session if has_session else session - timedelta(days=1)

    class UnavailableGateway(Gateway):
        async def _generate(self, prompt, **kwargs):
            self.prompts.append(prompt)
            raise GeminiUnavailable("Gemini provider unavailable", provider_status_codes=(503, 503))

    ask = QueryTask(task_id="close", service="market", operation="query",
                    interpreted_question=f"Giá đóng cửa AAA ngày {day:%d/%m/%Y}")
    exact = QueryTask(task_id="close", service="market", operation="quote",
                      interpreted_question=ask.interpreted_question,
                      entities=[{"mention": "AAA", "ticker": "AAA"}], metrics=["price_bars.close"],
                      quote_kind="daily_close", time_scope={"kind": "date", "date": day})
    gateway = UnavailableGateway("")
    service = MarketTaskService(settings=Settings(database_url=dsn.render_as_string(hide_password=False)),
                                sync_engine=engine, gateway=gateway, client_provider=None)
    try:
        result = await service.execute(ask, user_id="qa-owner", snapshot_id=snapshot_id,
                                       fallback_close=exact)
    finally:
        await service.close()

    assert result["status"] == ("complete" if has_session else "source_limited"), result.get("sql_trace")
    assert result["dataset_snapshot_id"] == snapshot_id
    output = result["market"]["entities"]["AAA"]
    assert output["value"] == (100 if has_session else None)
    if has_session:
        assert output["inputs"][0]["date"] == day
    trace = result["sql_trace"]
    assert trace["sql_origin"] == "scoped"
    assert trace["database_boundary"]["read_only"] == "on"
    assert trace["model_attempt"]["provider_status_codes"] == [503, 503]
    assert len(gateway.prompts) == 1


@pytest.mark.parametrize("missing_endpoint", [None, "baseline", "target"])
async def test_exact_close_comparison_recovery_keeps_both_pinned_prices(database, missing_endpoint):
    from datetime import time
    from decimal import Decimal
    from zoneinfo import ZoneInfo

    from app.contexts.query.infrastructure.gemini_text_to_sql import GeminiUnavailable
    from app.db.models import InstrumentRecord, UniverseVersionRecord
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    engine, dsn, _initial_snapshot = database
    with Session(engine) as db:
        instruments = db.scalars(select(InstrumentRecord)).all()
        mapping = {row.ticker: row.id for row in instruments}
        universe = db.scalar(select(UniverseVersionRecord.id))
        target = db.scalar(text("SELECT MIN(ts)::timestamptz FROM price_bars"))
    target_day = target.astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).date()
    baseline_day = target_day - timedelta(days=3)
    now = datetime.now(UTC)
    cutoff = closed_cutoff(now)
    source = [
        {"symbol": "AAA", "timestamp": datetime.combine(
            day, time.min, ZoneInfo("Asia/Ho_Chi_Minh"),
        ).isoformat(),
         "open": close, "high": close + 1, "low": close - 1,
         "close": close, "volume": 12345}
        for endpoint, day, close in (("baseline", baseline_day, 80), ("target", target_day, 100))
        if endpoint != missing_endpoint
    ]
    bars = normalize_ohlc({"data": source}, ticker="AAA", available_at=now)
    store.store_symbol(engine, "AAA", mapping["AAA"], bars, cutoff, now,
                       full=True, quality={"asset_type": "Stock"}, history_days=400)
    snapshot_id = store.publish_full(engine, universe, mapping, cutoff)
    assert snapshot_id
    with engine.connect() as db:
        snapshot_revisions = set(db.scalars(text(
            "SELECT revision_id FROM snapshot_market_revisions WHERE snapshot_id=:snapshot"
        ), {"snapshot": snapshot_id}))

    # A subsequently published history uses different prices. Recovery must keep
    # the caller's prior snapshot and must not resolve the latest revision again.
    later = datetime.now(UTC)
    later_source = [{**row, "open": 500, "high": 501, "low": 499, "close": 500}
                    for row in source]
    later_bars = normalize_ohlc({"data": later_source}, ticker="AAA", available_at=later)
    store.store_symbol(engine, "AAA", mapping["AAA"], later_bars, cutoff, later,
                       full=True, quality={"asset_type": "Stock"}, history_days=400)
    latest_snapshot = store.publish_full(engine, universe, mapping, cutoff)
    assert latest_snapshot and latest_snapshot != snapshot_id

    class UnavailableGateway(Gateway):
        async def _generate(self, prompt, **kwargs):
            self.prompts.append(prompt)
            raise GeminiUnavailable("Gemini provider unavailable", provider_status_codes=(503,))

    question = (f"Giá đóng cửa AAA từ {baseline_day:%d/%m/%Y} sang {target_day:%d/%m/%Y} "
                "chênh bao nhiêu đồng và phần trăm?")
    request = QueryTask(task_id="comparison", service="market", operation="query",
                        interpreted_question=question)
    exact = QueryTask(task_id="comparison", service="market", operation="return",
                      interpreted_question=question,
                      entities=[{"mention": "AAA", "ticker": "AAA"}],
                      metrics=["price_bars.close"], quote_kind="daily_close",
                      time_scope={"kind": "comparison", "intervals": [
                          {"date": baseline_day}, {"date": target_day},
                      ]})
    gateway = UnavailableGateway("")
    service = MarketTaskService(
        settings=Settings(_env_file=None, database_url=dsn.render_as_string(hide_password=False)),
        sync_engine=engine, gateway=gateway, client_provider=None,
    )
    try:
        result = await service.execute(request, user_id="qa-owner", snapshot_id=snapshot_id,
                                       fallback_close=exact)
    finally:
        await service.close()

    assert result["dataset_snapshot_id"] == snapshot_id
    assert result["source_update"] == {"mode": "fixed_source_replay", "attempted": False}
    trace = result["sql_trace"]
    assert trace["scope"]["snapshot_id"] == snapshot_id
    assert set(trace["scope"]["revision_ids"]) == snapshot_revisions
    assert trace["sql_origin"] == "scoped"
    assert trace["sql_generation"] == "NOT_REQUIRED_TYPED_CLOSE_COMPARISON"
    assert trace["database_boundary"]["read_only"] == "on"
    assert trace["model_attempt"]["provider_status_codes"] == [503]
    assert len(gateway.prompts) == 1
    output = result["market"]["entities"]["AAA"]
    if missing_endpoint is None:
        assert result["status"] == "complete"
        assert output["status"] == "ANSWERABLE" and output["value"] == Decimal("25")
        assert [(row["date"], row["value"]) for row in output["inputs"]] == [
            (baseline_day, Decimal("80")), (target_day, Decimal("100")),
        ]
        assert output["sample_count"] == 2
        assert output["inputs"][1]["value"] - output["inputs"][0]["value"] == Decimal("20")
    else:
        assert result["status"] == "source_limited"
        assert output["status"] != "ANSWERABLE" and output["value"] is None


@pytest.mark.parametrize("explicit_end", [False, True])
@pytest.mark.parametrize("source_case", ["all_zero", "mixed", "invalid_denominators"])
async def test_known_session_range_keeps_zero_sessions_and_does_not_backfill(
    database, source_case, explicit_end
):
    from datetime import time
    from decimal import Decimal
    from zoneinfo import ZoneInfo

    from app.contexts.market.application.data_catalog import build_data_catalog, resolve_market_scope
    from app.contexts.market.infrastructure.sql_projections import build_market_projection_sql
    from app.contexts.query.infrastructure.market_query_execution import execute_market_query
    from app.db.models import InstrumentRecord, MarketFullSnapshotRecord, PriceBarRecord
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.orm import Session

    engine, dsn, original_snapshot = database
    vn = ZoneInfo("Asia/Ho_Chi_Minh")
    with Session(engine) as db:
        mapping = {row.ticker: row.id for row in db.scalars(select(InstrumentRecord))}
        universe_id = db.scalar(
            select(MarketFullSnapshotRecord.universe_id).where(
                MarketFullSnapshotRecord.snapshot_id == original_snapshot
            )
        )
        target = db.scalar(text("SELECT MIN(ts)::timestamptz FROM price_bars"))
    target_day = target.astimezone(vn).date()
    days = []
    day = target_day
    while len(days) < 4:
        if day.weekday() < 5:
            days.append(day)
        day -= timedelta(days=1)
    days.reverse()
    now = datetime.now(UTC)
    cutoff = closed_cutoff(now)
    bars = normalize_ohlc(
        {"data": [
            {
                "symbol": "AAA",
                "timestamp": datetime.combine(day, time.min, vn).isoformat(),
                "open": 100,
                # The oldest 100% session must never replace an invalid input
                # inside the requested last-three-session window.
                "high": 200 if index == 0 else (
                    120 if index == 3 and source_case != "all_zero" else 100
                ),
                "low": 100,
                "close": 100,
                "volume": 0,
            }
            for index, day in enumerate(days)
        ]},
        ticker="AAA", available_at=now,
    )
    store.store_symbol(
        engine, "AAA", mapping["AAA"], bars, cutoff, now, full=True,
        quality={"asset_type": "Stock"}, history_days=400,
    )
    snapshot_id = store.publish_full(engine, universe_id, mapping, cutoff)
    assert snapshot_id and snapshot_id != original_snapshot
    with Session(engine) as db:
        scope = resolve_market_scope(
            db, providers=["ssi-fcdata-v3"], as_of=datetime.now(UTC), snapshot_id=snapshot_id
        )
        schema = db.scalar(text("SELECT current_schema()"))
    projections = build_market_projection_sql(scope, schema=schema, tickers=["AAA"])
    if source_case == "invalid_denominators":
        # Canonical OHLC constraints forbid missing/zero opens. Override only
        # the public read-only projection to exercise that defensive boundary.
        open_sql = (
            f"CASE WHEN p.ts::date = DATE '{days[1].isoformat()}' THEN NULL "
            f"WHEN p.ts::date = DATE '{days[2].isoformat()}' THEN 0 ELSE p.open END"
        )
        columns = ", ".join(
            f'{open_sql} AS "open"' if column.name == "open" else f'p."{column.name}"'
            for column in PriceBarRecord.__table__.columns
        )
        projections["price_bars"] = (
            f"SELECT {columns} FROM ({projections['price_bars']}) AS p"
        )
    requested_time = {"kind": "rolling", "unit": "trading_sessions", "count": 3}
    if explicit_end:
        requested_time["end"] = target_day.isoformat()
    task = QueryTask(
        task_id="session_range", service="market", operation="aggregate", aggregation="mean",
        interpreted_question="Biên độ (cao nhất - thấp nhất) / mở cửa bình quân ba phiên của AAA",
        entities=[{"mention": "AAA", "ticker": "AAA"}],
        metrics=["session_range_percent"], time_scope=requested_time,
    )

    class NoModelGateway(Gateway):
        async def _generate(self, prompt, **kwargs):
            self.prompts.append(prompt)
            raise AssertionError("A confirmed session-range statistic must not call Gemini")

    gateway = NoModelGateway("")
    audit = {}
    async_engine = create_async_engine(dsn)
    try:
        result = await execute_market_query(
            question=task.interpreted_question, engine=async_engine, projections=projections,
            catalog=build_data_catalog(), calendar_anchor=cutoff, gateway=gateway,
            user_id="qa-owner", trace=audit, session_range=task,
        )
    finally:
        await async_engine.dispose()

    assert not gateway.prompts
    assert audit["sql_origin"] == "scoped"
    assert audit["database_boundary"]["read_only"] == "on"
    assert result["row_count"] == 1
    row = result["rows"][0]
    assert row["ticker"] == "AAA"
    assert str(row["start_date"]) == days[1].isoformat()
    assert str(row["end_date"]) == target_day.isoformat()
    assert row["requested_sessions"] == 3
    assert row["used_sessions"] == (1 if source_case == "invalid_denominators" else 3)
    # Independent gold from the four explicit source rows: latest three are
    # 0/0/0%, 0/0/20%, or undefined/undefined/20%, respectively.
    expected = {
        "all_zero": Decimal(0),
        "mixed": Decimal(20) / Decimal(3),
        "invalid_denominators": Decimal(20),
    }[source_case]
    assert abs(Decimal(str(row["average_percent"])) - expected) < Decimal("1e-10")


async def test_question_led_supports_statistical_sql_and_keeps_undefined_values_null(database):
    engine, dsn, _sid = database

    class StatsGateway(Gateway):
        async def _generate(self, prompt, **kwargs):
            self.prompts.append(prompt)
            return json.dumps(dict(
                sql="SELECT PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY close) AS median_close, COVAR_SAMP(close, volume) AS covariance, CORR(close, volume) AS correlation FROM price_bars",
                interpretation="Thống kê giá và khối lượng", assumptions=[], columns=[
                    dict(name=name, description=name, kind="number", unit="")
                    for name in ("median_close", "covariance", "correlation")]))

    gateway = StatsGateway("")
    service = MarketTaskService(settings=Settings(database_url=dsn.render_as_string(hide_password=False)),
                                sync_engine=engine, gateway=gateway, client_provider=None)
    try:
        result = await service.execute(QueryTask.model_validate(dict(task_id="statistics", service="market",
            operation="query", interpreted_question="Tính trung vị giá, hiệp phương sai và tương quan giá-khối lượng")), user_id="qa-owner")
    finally:
        await service.close()
    assert result["status"] == "complete"
    row = result["market_query"]["rows"][0]
    assert row["median_close"] == 100
    assert row["covariance"] == 0
    assert row["correlation"] is None


async def test_question_led_groups_dates_and_summarizes_public_identifiers(database):
    engine, dsn, _sid = database

    class SummaryGateway(Gateway):
        async def _generate(self, prompt, **kwargs):
            self.prompts.append(prompt)
            return json.dumps(dict(
                sql="""SELECT TO_CHAR(p.ts, 'YYYY-MM') AS month,
                    STRING_AGG(CONCAT(i.ticker, ':', SUBSTRING(i.ticker, 1, 1)), ',' ORDER BY i.ticker) AS labels,
                    MAX(LENGTH(i.ticker)) AS max_length,
                    BOOL_AND(p.close > 0) AS all_positive,
                    BOOL_OR(p.volume = 0) AS any_zero
                    FROM price_bars p JOIN instruments i ON p.instrument_id=i.id
                    GROUP BY TO_CHAR(p.ts, 'YYYY-MM')""",
                interpretation="Tóm tắt theo tháng", assumptions=[], columns=[
                    dict(name=name, description=name, kind=kind, unit="")
                    for name, kind in (("month", "text"), ("labels", "text"),
                                       ("max_length", "number"), ("all_positive", "boolean"),
                                       ("any_zero", "boolean"))]))

    service = MarketTaskService(settings=Settings(database_url=dsn.render_as_string(hide_password=False)),
                                sync_engine=engine, gateway=SummaryGateway(""), client_provider=None)
    try:
        result = await service.execute(QueryTask.model_validate(dict(task_id="summary", service="market",
            operation="query", interpreted_question="Theo tháng, nối tên mã và kiểm giá dương/khối lượng bằng không")), user_id="qa-owner")
    finally:
        await service.close()
    assert result["status"] == "complete"
    rows = result["market_query"]["rows"]
    assert len(rows) == 1
    assert len(rows[0]["month"]) == 7
    assert rows[0]["labels"] == "AAA:A,BBB:B"
    assert rows[0]["max_length"] == 3
    assert rows[0]["all_positive"] is True
    assert rows[0]["any_zero"] is False


@pytest.mark.parametrize("failure", ["ast", "database", "permanent", "constant", "cte_column", "implicit_join"])
async def test_question_led_repairs_model_sql_once_inside_same_read_only_snapshot(database, failure):
    engine, dsn, _sid = database
    valid = "SELECT AVG(close) AS value FROM price_bars"
    invalid = ("SELECT close/(volume-volume) AS value FROM price_bars LIMIT 1" if failure == "database"
               else "SELECT missing_market_column AS value FROM price_bars")
    if failure == "constant":
        invalid = "SELECT 'HPG có giá 999999' AS value FROM price_bars LIMIT 1"
    if failure == "cte_column":
        invalid = "WITH prices AS (SELECT volume FROM price_bars) SELECT AVG(close) AS value FROM prices"
    if failure == "implicit_join":
        invalid = "SELECT AVG(p.close) AS value FROM price_bars p, instruments i WHERE p.instrument_id = i.id"
        valid = "SELECT AVG(p.close) AS value FROM price_bars p JOIN instruments i ON p.instrument_id = i.id"

    class RepairGateway(Gateway):
        async def _generate(self, prompt, **kwargs):
            self.prompts.append(prompt)
            correct_at = 2 if failure == "implicit_join" else 3
            sql = valid if len(self.prompts) == correct_at and failure != "permanent" else invalid
            return json.dumps(dict(sql=sql, interpretation="Giá đóng cửa bình quân", assumptions=[],
                columns=[dict(name="value", description="Giá bình quân", unit="VND", kind="number")]))

    gateway = RepairGateway("")
    service = MarketTaskService(settings=Settings(database_url=dsn.render_as_string(hide_password=False)),
                                sync_engine=engine, gateway=gateway, client_provider=None)
    try:
        result = await service.execute(QueryTask.model_validate(dict(task_id="repair", service="market",
            operation="query", interpreted_question="Giá đóng cửa bình quân trên dữ liệu hiện có")), user_id="PRIVATE_OWNER_SENTINEL")
    finally:
        await service.close()
    trace = result["sql_trace"]
    if failure == "implicit_join":
        assert ["explicit join condition" in prompt for prompt in gateway.prompts] == [False, True]
        assert trace["model_review"] == {"performed": True, "sql_changed": True}
        assert trace["repairs"] == []
        assert result["market_query"]["rows"] == [{"value": 100}]
        return
    assert len(gateway.prompts) == 3 and len(trace["repairs"]) == 1
    assert "execution_feedback" in gateway.prompts[-1]
    assert "PRIVATE_OWNER_SENTINEL" not in gateway.prompts[-1]
    assert "qa_chat_" not in gateway.prompts[-1]
    if failure == "permanent":
        assert result["status"] == "review_required" and "market_query" not in result
    else:
        assert result["status"] == "complete"
        assert result["market_query"]["rows"][0]["value"] == 100
        assert trace["raw_sql"] == valid
        assert trace["database_boundary"]["read_only"] == "on"
    if failure == "database":
        assert trace["repairs"][0]["feedback"]["sqlstate"] == "22012"
    if failure == "cte_column":
        assert "Unknown column: close" in trace["repairs"][0]["feedback"]["message"]
        assert "Unknown column: close" in gateway.prompts[-1]


async def test_result_limit_does_not_ask_model_to_silently_shrink_the_answer(database):
    from app.contexts.market.application.data_catalog import build_data_catalog, resolve_market_scope
    from app.contexts.market.infrastructure.sql_projections import build_market_projection_sql
    from app.contexts.query.infrastructure.market_query_execution import MarketQueryResultLimit, execute_market_query
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.orm import Session

    engine, dsn, sid = database
    with Session(engine) as db:
        scope = resolve_market_scope(db, providers=["ssi-fcdata-v3"], as_of=datetime.now(UTC), snapshot_id=sid)
        schema = db.scalar(text("SELECT current_schema()"))
    async_engine = create_async_engine(dsn)

    class RowsGateway(Gateway):
        async def _generate(self, prompt, **kwargs):
            self.prompts.append(prompt)
            return json.dumps(dict(sql="SELECT ticker FROM instruments ORDER BY ticker",
                interpretation="Tất cả mã", assumptions=[], columns=[
                    dict(name="ticker", description="Mã", unit="", kind="text")]))

    gateway = RowsGateway("")
    trace = {}
    try:
        with pytest.raises(MarketQueryResultLimit):
            await execute_market_query(question="Liệt kê đầy đủ các mã", engine=async_engine,
                projections=build_market_projection_sql(scope, schema=schema), catalog=build_data_catalog(),
                calendar_anchor=datetime.now(UTC), gateway=gateway, user_id="qa-owner", max_rows=1, trace=trace)
    finally:
        await async_engine.dispose()
    assert len(gateway.prompts) == 2
    assert trace["repairs"] == [] and trace["status"] == "FAILED"


@pytest.mark.parametrize("revisioned", [False, True])
async def test_question_led_lateral_join_reads_live_fundamental_and_keeps_missing_pe_null(database, revisioned):
    from app.db.models import InstrumentRecord, MarketDataRevisionRecord
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    engine, dsn, _sid = database
    now = datetime.now(UTC)
    with Session(engine) as db:
        identity = db.scalar(select(InstrumentRecord.id).where(InstrumentRecord.ticker == "AAA"))
        revision_id = None
        if revisioned:
            revision_id = str(uuid4())
            db.add(MarketDataRevisionRecord(id=revision_id, provider="ssi-fcdata-v3", channel="fundamental",
                source_hash=uuid4().hex*2, content_hash=uuid4().hex*2, retrieved_at=now,
                availability_policy="observed_at_retrieval", status="published"))
            db.flush()
        db.add(MarketFundamentalRecord(provider="ssi-fcdata-v3", instrument_id=identity,
            as_of=now, available_at=now, revision_hash="z"*64, pe=12.5, revision_id=revision_id))
        db.commit()

    class JoinGateway(Gateway):
        async def _generate(self, prompt, **kwargs):
            self.prompts.append(prompt)
            return json.dumps(dict(
                sql="SELECT i.ticker AS ticker, p.close AS close, f.pe AS pe FROM instruments i JOIN price_bars p ON p.instrument_id=i.id LEFT JOIN LATERAL (SELECT mf.pe FROM market_fundamentals mf LEFT JOIN market_data_revisions r ON r.id=mf.revision_id WHERE mf.instrument_id=i.id AND (mf.revision_id IS NULL OR r.id IS NOT NULL) ORDER BY mf.as_of DESC LIMIT 1) f ON TRUE ORDER BY i.ticker",
                interpretation="Giá và P/E", assumptions=[], columns=[
                    dict(name="ticker", description="Mã", kind="text", unit=""),
                    dict(name="close", description="Giá", kind="number", unit="VND"),
                    dict(name="pe", description="P/E", kind="number", unit="lần")]))

    service = MarketTaskService(settings=Settings(database_url=dsn.render_as_string(hide_password=False)),
                                sync_engine=engine, gateway=JoinGateway(""), client_provider=None)
    try:
        result = await service.execute(QueryTask.model_validate(dict(task_id="join", service="market",
            operation="query", interpreted_question="Giá và P/E từng mã, giữ mã chưa có P/E")), user_id="qa-owner")
        replay = await service.execute(QueryTask.model_validate(dict(task_id="replay", service="market",
            operation="query", interpreted_question="Giá và P/E từng mã trong snapshot đã chọn")),
            user_id="qa-owner", snapshot_id=_sid)
    finally:
        await service.close()
    assert result["status"] == "complete"
    assert result["market_query"]["rows"] == [dict(ticker="AAA", close=100, pe=12.5),
                                              dict(ticker="BBB", close=100, pe=None)]
    assert replay["status"] == "complete"
    assert all(row["pe"] is None for row in replay["market_query"]["rows"])
    assert replay["market_query"]["source_context"]["observations_immutable"] is True


@pytest.mark.parametrize("attack", [False, True])
@pytest.mark.parametrize("phase", ["ready", "backfilling"])
async def test_real_market_pipeline_uses_model_sql_and_keeps_private_data_out(database, attack, phase):
    engine, dsn, sid = database
    if phase == "backfilling":
        store.runtime(engine, {"phase": phase, "snapshot_id": None})
    sql = (
        "SELECT i.ticker, p.ts::date AS date, p.close AS value "
        "FROM price_bars p JOIN instruments i ON i.id=p.instrument_id "
        "WHERE i.ticker='AAA'"
    )
    if attack:
        sql = "SELECT secret FROM private_canary"
    gateway = Gateway(sql)
    service = MarketTaskService(
        settings=Settings(
            database_url=dsn.render_as_string(hide_password=False),
            ssi_live_enabled=True,
            ssi_fcdata_protocol="v3",
            market_auto_enabled=True,
        ),
        sync_engine=engine,
        gateway=gateway,
        client_provider=None,
    )
    requested = QueryTask.model_validate(
        dict(
            task_id="price",
            service="market",
            operation="quote",
            quote_kind="daily_close",
            interpreted_question="Giá đóng cửa AAA gần nhất? PRIVATE_PORTFOLIO_SENTINEL",
            entities=[dict(mention="AAA", ticker="AAA")],
            metrics=["price_bars.close"],
            time_scope=dict(kind="latest_available"),
        )
    )
    try:
        result = await service.execute(requested, user_id="PRIVATE_OWNER_SENTINEL")
    finally:
        await service.close()
    assert len(gateway.prompts) == 1
    assert "SENTINEL" not in gateway.prompts[0]
    assert "private_canary" not in gateway.prompts[0]
    assert result["sql_trace"]["raw_sql"] == sql
    if attack:
        assert result["status"] == "review_required"
        assert "PRIVATE_DATABASE_SENTINEL" not in str(result)
    else:
        assert result["status"] == "complete"
        assert result["dataset_snapshot_id"] == sid
        assert result["market"]["entities"]["AAA"]["value"] == 100
        assert result["sql_trace"]["database_boundary"]["read_only"] == "on"


async def test_history_before_first_publication_does_not_use_future_snapshot(database):
    engine, dsn, _sid = database
    gateway = Gateway("SELECT secret FROM private_canary")
    service = MarketTaskService(
        settings=Settings(database_url=dsn.render_as_string(hide_password=False),
                          ssi_live_enabled=True, ssi_fcdata_protocol="v3",
                          market_auto_enabled=True),
        sync_engine=engine, gateway=gateway, client_provider=None,
    )
    requested = QueryTask.model_validate(dict(
        task_id="price", service="market", operation="quote", quote_kind="daily_close",
        interpreted_question="Giá đóng cửa AAA", entities=[dict(mention="AAA", ticker="AAA")],
        metrics=["price_bars.close"], time_scope=dict(kind="latest_available"),
    ))
    try:
        result = await service.execute(requested, user_id="qa-owner",
                                       as_of=datetime(2000, 1, 1, tzinfo=UTC))
    finally:
        await service.close()
    assert result["status"] == "source_limited"
    assert result["reason"] == "collector_snapshot_not_published"
    assert gateway.prompts == []


async def test_fundamental_rows_are_queried_as_observations_without_price_snapshot_copy(database):
    from app.db.models import InstrumentRecord
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    engine, dsn, _sid = database
    with Session(engine) as db:
        identity = db.scalar(select(InstrumentRecord.id).where(InstrumentRecord.ticker == "AAA"))
        db.add(
            MarketFundamentalRecord(
                provider="ssi-fcdata-v3",
                instrument_id=identity,
                as_of=datetime.now(UTC),
                revision_hash="q" * 64,
                pe=12.5,
                available_at=datetime.now(UTC),
            )
        )
        db.commit()
    gateway = Gateway(
        "SELECT i.ticker, p.as_of::date AS date, p.pe AS value "
        "FROM market_fundamentals p JOIN instruments i ON i.id=p.instrument_id "
        "WHERE i.ticker='AAA'"
    )
    service = MarketTaskService(
        settings=Settings(
            database_url=dsn.render_as_string(hide_password=False),
            ssi_live_enabled=True,
            ssi_fcdata_protocol="v3",
            market_auto_enabled=True,
        ),
        sync_engine=engine,
        gateway=gateway,
        client_provider=None,
    )
    requested = QueryTask.model_validate(
        dict(
            task_id="pe",
            service="market",
            operation="fundamental",
            interpreted_question="P/E AAA gần nhất?",
            entities=[dict(mention="AAA", ticker="AAA")],
            metrics=["market_fundamentals.pe"],
            time_scope=dict(kind="latest_available"),
        )
    )
    try:
        result = await service.execute(requested, user_id="owner")
    finally:
        await service.close()
    assert result["status"] == "complete"
    assert result["dataset_snapshot_id"] == "ssi-live-observation"
    assert result["market"]["entities"]["AAA"]["value"] == 12.5
    assert len(gateway.prompts) == 1
    assert "12.500000" not in gateway.prompts[0]
