"""Simulated gateway contract controls; these are not AI/SQL accuracy measurements."""

import json
from copy import deepcopy

import pytest
from app.contexts.query.application.query_plan import QueryTask
from app.contexts.query.infrastructure.market_sql_generation import (
    SQL_OUTPUT_TOKENS,
    SQL_RESPONSE_SCHEMA,
    MarketSqlGenerationError,
    generate_market_sql,
    market_sql_result_mode,
)


def catalog():
    columns = {
        name: {"type": {"sql": "NUMERIC", "family": "Numeric"}, "nullable": False}
        for name in (
            "instrument_id",
            "ts",
            "timeframe",
            "adjustment_type",
            "close",
            "open",
            "low",
            "high",
            "volume",
        )
    }
    return {
        "version": "test-public-v1",
        "dialect": "postgresql",
        "canonical_timeframe": "1D",
        "tables": {
            "instruments": {"columns": {"id": {}, "ticker": {}, "exchange": {}}},
            "price_bars": {"columns": columns, "meaning": "effective scoped daily bars"},
            "private_accounts": {"sample_rows": [{"secret": "PRIVATE_ACCOUNT_SENTINEL"}]},
        },
        "metrics": {
            f"price_bars.{name}": {"table": "price_bars", "column": name, "unit": "source unit"}
            for name in ("close", "open", "low", "high", "volume")
        },
        "sample_rows": [{"value": "CATALOG_PRICE_SENTINEL"}],
    }


def task(**updates):
    return QueryTask.model_validate(
        {
            "task_id": "market-a",
            "service": "market",
            "operation": "quote",
            "interpreted_question": "Retrieve the requested measure for AAA.",
            "entities": [{"mention": "AAA", "entity_id": "AAA", "ticker": "AAA"}],
            "metrics": ["price_bars.close"],
            "time_scope": {"kind": "latest_available"},
            **updates,
        }
    )


class Gateway:
    def __init__(self, output=None, error=None):
        self.output = json.dumps(
            {
                "sql": "SELECT i.ticker, p.ts::date AS date, p.close AS value "
                "FROM price_bars p JOIN instruments i ON i.id=p.instrument_id"
            }
        )
        if output is not None:
            self.output = output
        self.error = error
        self.allow_calls = []
        self.generate_calls = []

    def _allow(self, user_id, calls=1):
        self.allow_calls.append((user_id, calls))

    async def _generate(self, prompt, **kwargs):
        self.generate_calls.append((prompt, kwargs))
        if self.error:
            raise self.error
        return self.output


def data(gateway):
    return json.loads(gateway.generate_calls[0][0].split("\nINPUT_DATA_JSON:\n", 1)[1])


@pytest.mark.asyncio
async def test_absolute_subtraction_sql_receives_the_same_metric_and_two_ordered_dates():
    requested = task(
        operation="calculate", metrics=["price_bars.open"],
        parameters={"formula": "subtract"},
        time_scope={"kind": "comparison", "intervals": [
            {"date": "2024-07-03"}, {"date": "2024-07-01"},
        ]},
    )
    gateway = Gateway()
    await generate_market_sql(requested, catalog(), {}, "owner", gateway)
    contract = data(gateway)["output_contract"]
    assert contract["input_metric"] == "price_bars.open"
    assert contract["required_input_bars"] == 2
    assert contract["subtraction_operand_dates"] == ["2024-07-03", "2024-07-01"]
    assert contract["sql_is_input_retrieval_only"]


@pytest.mark.asyncio
async def test_one_structured_call_preserves_public_intent_without_repeating_free_prose():
    requested = task(time_scope={"kind": "date", "date": "2024-07-03"})
    before = requested.model_dump(mode="json")
    gateway = Gateway()
    sql = await generate_market_sql(requested, catalog(), {}, "owner-private", gateway)
    assert sql.startswith("SELECT i.ticker")
    assert gateway.allow_calls == [("owner-private", 1)]
    assert len(gateway.generate_calls) == 1
    assert gateway.generate_calls[0][1] == {
        "response_schema": SQL_RESPONSE_SCHEMA,
        "max_output_tokens": SQL_OUTPUT_TOKENS,
    }
    assert data(gateway)["task"]["interpreted_question"].startswith(
        "Validated public Market request:"
    )
    assert data(gateway)["task"]["time_scope"]["date"] == before["time_scope"]["date"]
    assert "field_provenance" not in data(gateway)["task"]
    assert data(gateway)["output_contract"]["columns"] == ["ticker", "date", "value"]
    assert "owner-private" not in gateway.generate_calls[0][0]
    assert requested.model_dump(mode="json") == before


@pytest.mark.asyncio
async def test_prompt_excludes_numeric_rows_answers_private_tables_and_other_issuers():
    availability = {
        "calendar_anchor": "2024-07-05T12:00:00+07:00",
        "scope": {
            "as_of": "2024-07-05T05:00:00Z",
            "providers": ["test-provider"],
            "answer": "SCOPE_ANSWER_SENTINEL",
        },
        "requested_tickers": ["AAA", "ZZZ"],
        "items": [
            {
                "ticker": "AAA",
                "bar_count": 12,
                "bar_start": "2024-06-01",
                "bar_end": "2024-07-05",
                "close": "LIVE_PRICE_SENTINEL",
                "fundamental_metrics": {"pe": True, "eps": "NUMERIC_EARNINGS_SENTINEL"},
                "rows": [{"value": "ROW_PRICE_SENTINEL"}],
            },
            {"ticker": "ZZZ", "bar_count": 99},
        ],
        "answers": "ANSWER_SENTINEL",
        "rows": [{"value": "TOP_ROW_SENTINEL"}],
    }
    original = deepcopy(availability)
    gateway = Gateway()
    await generate_market_sql(task(), catalog(), availability, "owner", gateway)
    prompt = gateway.generate_calls[0][0]
    assert "SENTINEL" not in prompt
    projected = data(gateway)
    assert set(projected["catalog"]["tables"]) == {"instruments", "price_bars"}
    assert projected["availability"]["requested_tickers"] == ["AAA"]
    assert projected["availability"]["items"] == [
        {
            "ticker": "AAA",
            "bar_count": 12,
            "bar_start": "2024-06-01",
            "bar_end": "2024-07-05",
            "fundamental_metrics": {"pe": True},
        }
    ]
    assert availability == original


@pytest.mark.asyncio
@pytest.mark.parametrize("family,period", [("sma", 5), ("sma", 50), ("rsi", 7)])
async def test_indicator_sql_contract_requires_inputs_and_omits_server_scope_predicates(
    family, period
):
    gateway = Gateway()
    await generate_market_sql(
        task(operation="indicator", metrics=[family], parameters={"period": period}),
        catalog(),
        {
            "scope": {
                "revision_ids": ["INTERNAL_REVISION_SENTINEL"],
                "as_of": "2030-01-01T00:00:00Z",
            }
        },
        "owner",
        gateway,
    )
    projected = data(gateway)
    assert projected["output_contract"]["sql_is_input_retrieval_only"] is True
    assert (
        projected["output_contract"]["calculation_location"]
        == "application_from_source_exact_sql_rows"
    )
    assert "INTERNAL_REVISION_SENTINEL" not in gateway.generate_calls[0][0]
    assert "as_of" not in projected["availability"]["scope"]


@pytest.mark.asyncio
@pytest.mark.parametrize("family,period,required", [("sma", 7, 7), ("rsi", 8, 9)])
async def test_parameterized_indicators_request_close_inputs_not_invented_columns(
    family, period, required
):
    gateway = Gateway()
    await generate_market_sql(
        task(
            operation="indicator",
            metrics=[family],
            parameters={"period": period},
            time_scope={"kind": "date", "date": "2024-07-03"},
        ),
        catalog(),
        {},
        "owner",
        gateway,
    )
    contract = data(gateway)["output_contract"]
    assert contract["result_mode"] == "observations"
    assert contract["input_metric"] == "price_bars.close"
    assert contract["required_input_bars"] == required
    assert data(gateway)["task"]["parameters"]["period"] == period


@pytest.mark.asyncio
async def test_multi_issuer_last_n_aggregate_retains_high_metric_and_exact_typed_window():
    requested = task(
        operation="compare",
        metrics=["price_bars.high"],
        aggregation="max",
        entities=[{"mention": name, "entity_id": name, "ticker": name} for name in ("AAA", "BBB")],
        quote_kind="daily_close",
        time_scope={"kind": "rolling", "count": 7, "unit": "trading_sessions"},
    )
    gateway = Gateway()
    await generate_market_sql(requested, catalog(), {}, "owner", gateway)
    payload = data(gateway)
    assert market_sql_result_mode(requested) == "aggregate"
    assert payload["output_contract"]["input_metric"] == "price_bars.high"
    assert payload["output_contract"]["columns"] == [
        "ticker",
        "value",
        "sample_count",
        "start_date",
        "end_date",
    ]
    assert [item["ticker"] for item in payload["task"]["entities"]] == ["AAA", "BBB"]
    assert payload["task"]["time_scope"]["count"] == 7
    prompt = gateway.generate_calls[0][0]
    assert "BEFORE aggregation" in prompt and "one global LIMIT" in prompt
    assert "high/low/volume NEVER becomes close" in prompt


@pytest.mark.asyncio
async def test_return_retains_previous_session_baseline_and_returns_input_observations():
    requested = task(
        operation="return",
        parameters={"formula": "percent_change", "baseline": "previous_trading_session"},
        time_scope={"kind": "date", "date": "2024-07-03"},
    )
    gateway = Gateway()
    await generate_market_sql(requested, catalog(), {}, "owner", gateway)
    payload = data(gateway)
    assert payload["output_contract"]["result_mode"] == "observations"
    assert payload["task"]["parameters"]["baseline"] == "previous_trading_session"
    assert payload["task"]["time_scope"]["date"] == "2024-07-03"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw",
    ["bad-json", "[]", "{}", '{"sql": ""}', '{"sql": 7}', '{"sql":"SELECT 1","answer":"invented"}'],
)
async def test_malformed_structured_response_is_not_repaired_or_retried(raw):
    gateway = Gateway(raw)
    with pytest.raises(MarketSqlGenerationError):
        await generate_market_sql(task(), catalog(), {}, "owner", gateway)
    assert len(gateway.generate_calls) == 1


@pytest.mark.asyncio
async def test_gateway_failure_propagates_without_a_second_generation():
    gateway = Gateway(error=RuntimeError("provider unavailable"))
    with pytest.raises(RuntimeError, match="provider unavailable"):
        await generate_market_sql(task(), catalog(), {}, "owner", gateway)
    assert len(gateway.generate_calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"service": "financial", "operation": "lookup"},
        {"missing_fields": ["period"]},
        {"entities": []},
        {"metrics": ["price_bars.close", "price_bars.volume"]},
        {"operation": "indicator", "metrics": ["sma"]},
        {"operation": "aggregate", "aggregation": "none"},
    ],
)
async def test_unresolved_or_unsupported_contract_does_not_spend_a_model_call(changes):
    gateway = Gateway()
    with pytest.raises(MarketSqlGenerationError):
        # Deliberately bypass plan validation to test the downstream boundary.
        await generate_market_sql(
            task().model_copy(update=changes), catalog(), {}, "owner", gateway
        )
    assert gateway.allow_calls == []
    assert gateway.generate_calls == []


async def test_sql_prompt_gets_all_public_market_schema_without_private_task_metadata():
    from app.contexts.market.application.data_catalog import build_data_catalog

    requested = task(constraints={"document_id": "PRIVATE_DOCUMENT_SENTINEL"},
                     unverified_hints=["PRIVATE_HINT_SENTINEL"],
                     field_provenance=[{"field": "metrics", "source": "explicit_user",
                                        "evidence": "PRIVATE_EVIDENCE_SENTINEL"}])
    gateway = Gateway()
    await generate_market_sql(requested, build_data_catalog(), {"items": [{
        "ticker": "AAA", "instrument_id": "INTERNAL_INSTRUMENT_SENTINEL",
        "feature_build_id": "INTERNAL_BUILD_SENTINEL",
    }]}, "owner", gateway)
    payload = data(gateway)
    assert set(payload["catalog"]["tables"]) == {
        "instruments", "price_bars", "quote_events", "market_features", "market_fundamentals"
    }
    for table in payload["catalog"]["tables"].values():
        assert set(table["grain"]) <= set(table["columns"])
        assert all(set(key) <= set(table["columns"]) for key in table["unique_keys"])
    assert "market_features.rsi14" in payload["catalog"]["metrics"]
    assert "price_bars.volume" in payload["catalog"]["metrics"]
    assert "SENTINEL" not in gateway.generate_calls[0][0]
    assert payload["task"]["interpreted_question"].startswith("Validated public Market request:")


async def test_free_text_from_the_user_or_prior_plan_is_not_forwarded_to_sql_model():
    requested = task(
        interpreted_question="Giá AAA; PRIVATE_USER_BALANCE_SENTINEL nằm trong lời kể cá nhân.",
        time_scope={"kind": "latest_available", "expression": "PRIVATE_HISTORY_SENTINEL"},
        constraints={"event": "PRIVATE_EVENT_SENTINEL"},
    )
    gateway = Gateway()
    await generate_market_sql(requested, catalog(), {}, "owner", gateway)
    payload = data(gateway)
    assert "SENTINEL" not in gateway.generate_calls[0][0]
    assert payload["task"]["entities"] == [{"ticker": "AAA"}]
    assert payload["task"]["metrics"] == ["price_bars.close"]
    assert payload["task"]["time_scope"]["kind"] == "latest_available"
