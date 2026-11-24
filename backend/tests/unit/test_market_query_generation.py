"""Question-led SQL contract; no predefined metric or source-result template."""
import json
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from app.contexts.market.application.data_catalog import build_data_catalog
from app.contexts.query.infrastructure.market_query_generation import (
    build_market_query_prompt, generate_market_query,
)

NOW = datetime(2026, 11, 17, 12, tzinfo=UTC)
QUESTION = "Top 7 cổ phiếu có khối lượng tăng so với bình quân 13 phiên, kèm biên độ cao-thấp và RSI?"
SQL = "SELECT i.ticker AS ticker, MAX(p.high)-MIN(p.low) AS amplitude FROM instruments i JOIN price_bars p ON p.instrument_id=i.id GROUP BY i.ticker"


class Gateway:
    def __init__(self):
        self.prompts = []

    def _allow(self, *_args, **_kwargs):
        pass

    async def _generate(self, prompt, **kwargs):
        self.prompts.append((prompt, kwargs))
        return json.dumps({"sql": SQL, "interpretation": "Biên độ giá theo mã",
                           "assumptions": [], "columns": [
                               {"name": "ticker", "description": "Mã", "unit": "", "kind": "text"},
                               {"name": "amplitude", "description": "Biên độ", "unit": "VND", "kind": "number"},
                           ]})


def test_prompt_preserves_natural_question_and_all_public_schema_and_samples():
    catalog = build_data_catalog()
    catalog["tables"]["private_positions"] = {"columns": {"account_no": {}}}
    prompt = build_market_query_prompt(market_question=QUESTION, catalog=catalog, calendar_anchor=NOW,
        market_samples={"price_bars": [{"close": Decimal("20400"), "volume": 100,
                                        "available_at": NOW, "_private_auth": "PRIVATE_SENTINEL"}],
                        "private_positions": [{"account_no": "PRIVATE_SENTINEL"}]})
    body = json.loads(prompt.split("INPUT_DATA_JSON:\n")[1])
    assert body["market_question"] == QUESTION
    assert set(body["catalog"]["tables"]) == {
        "instruments", "price_bars", "quote_events", "market_features", "market_fundamentals", "market_data_revisions"}
    assert body["market_samples"]["price_bars"] == [{"close": "20400", "volume": 100, "available_at": str(NOW)}]
    assert "SENTINEL" not in prompt and "private_positions" not in prompt
    assert "observation_dates_by_ticker" not in prompt
    assert "application_from_source_exact_sql_rows" not in prompt
    for name, table in body["catalog"]["tables"].items():
        assert set(table["columns"]) == set(catalog["tables"][name]["columns"])
        assert all(column.get("meaning") for column in table["columns"].values())
    assert "not historical sector membership" in body["catalog"]["tables"]["instruments"]["columns"]["sector"]["meaning"]
    assert body["catalog"]["tables"]["price_bars"]["columns"]["close"]["unit"] == "instrument.currency per share"
    assert "not the trading/bar date" in body["catalog"]["tables"]["price_bars"]["columns"]["available_at"]["meaning"]


def test_today_anchor_uses_vietnam_date_across_utc_midnight_boundary():
    prompt = build_market_query_prompt(market_question="Giá hôm nay", catalog=build_data_catalog(),
                                       calendar_anchor=datetime(2026, 11, 17, 19, tzinfo=UTC))
    body = json.loads(prompt.split("INPUT_DATA_JSON:\n")[1])
    assert body["calendar_anchor"] == "2026-11-18T02:00:00+07:00"
    assert body["timezone"] == "Asia/Ho_Chi_Minh"


async def test_generator_retains_model_sql_and_multiple_arbitrary_result_columns():
    gateway = Gateway()
    draft = await generate_market_query(market_question=QUESTION, catalog=build_data_catalog(),
                                        calendar_anchor=NOW, gateway=gateway, user_id="OWNER_SENTINEL")
    assert draft.sql == SQL
    assert [c.name for c in draft.columns] == ["ticker", "amplitude"]
    assert len(gateway.prompts) == 1
    assert "OWNER_SENTINEL" not in gateway.prompts[0][0]
    assert gateway.prompts[0][1]["max_output_tokens"] == 4096
    schema = gateway.prompts[0][1]["response_schema"]
    assert schema["type"] == "OBJECT" and "$defs" not in schema


async def test_compact_review_keeps_the_same_draft_and_cannot_accept_invalid_sql(monkeypatch):
    gateway = Gateway()
    request = dict(market_question=QUESTION, catalog=build_data_catalog(), calendar_anchor=NOW,
                   gateway=gateway, user_id="owner")
    draft = await generate_market_query(**request)

    async def accept(prompt, *, response_schema, **_kwargs):
        payload = json.loads(prompt.split("INPUT_DATA_JSON:\n", 1)[1])
        assert payload["candidate_to_review"]["sql"] == draft.sql
        assert response_schema["properties"]["action"]["enum"] == ["accept", "replace"]
        return '{"action":"accept"}'

    monkeypatch.setattr(gateway, "_generate", accept)
    assert await generate_market_query(**request, previous_draft=draft, review=True) is draft
    with pytest.raises(ValueError, match="requiring correction"):
        await generate_market_query(**request, previous_draft=draft, review=True,
                                    repair_feedback={"stage": "sql_validation", "message": "Unknown column"})


@pytest.mark.parametrize("question,anchor", [("", NOW), ("x"*8001, NOW),
                                             (QUESTION, NOW.replace(tzinfo=None))])
def test_invalid_prompt_boundary_does_not_generate(question, anchor):
    with pytest.raises(ValueError):
        build_market_query_prompt(market_question=question, calendar_anchor=anchor,
                                  catalog=build_data_catalog())


def test_postgres_repair_feedback_does_not_include_raw_internal_error_or_parameters():
    from sqlalchemy.exc import DBAPIError
    from app.contexts.query.infrastructure.market_query_execution import _repair_feedback

    class DriverError(Exception):
        sqlstate = "42703"

    error = DBAPIError("SELECT secret FROM private_accounts", {"password": "PRIVATE_SENTINEL"},
                      DriverError("postgresql://PRIVATE_SENTINEL/internal_schema"), False)
    feedback = _repair_feedback(error)
    assert feedback["sqlstate"] == "42703"
    assert "PRIVATE_SENTINEL" not in json.dumps(feedback)
    assert "private_accounts" not in json.dumps(feedback)
    assert "internal_schema" not in json.dumps(feedback)


@pytest.mark.parametrize("question,sources,valid", [
    ("XYZ đóng cửa cao nhất vào ngày nào?", ("price_bars.close", "price_bars.ts"), True),
    ("Giá đóng cửa cao nhất trong kỳ của XYZ là bao nhiêu?", ("price_bars.high", "price_bars.close"), False),
    ("Phiên nào XYZ đóng cửa thấp nhất?", ("price_bars.low",), False),
    ("Tìm giá cao nhất trong phiên của XYZ", ("price_bars.high",), True),
    ("So đỉnh đóng cửa với giá cao nhất trong phiên", ("price_bars.close", "price_bars.high"), True),
])
def test_explicit_close_extremes_cannot_use_intraday_values_as_closes(question, sources, valid):
    from app.contexts.query.infrastructure.market_query_execution import _check_closing_extreme

    if valid:
        _check_closing_extreme(question, sources)
    else:
        with pytest.raises(ValueError, match="price_bars.close"):
            _check_closing_extreme(question, sources)
