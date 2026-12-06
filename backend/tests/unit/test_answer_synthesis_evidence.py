import json
from datetime import date
from decimal import Decimal

import pytest
from app.contexts.query.application.answer_synthesis_evidence import synthesis_evidence


def _section(service, task_id, *, ticker="SHS", operation="lookup", **facts):
    return {
        "service": service,
        "task_id": task_id,
        "status": "complete",
        "task": {"entities": [{"ticker": ticker}], "operation": operation},
        "answer": "Untrusted previous prose 123456",
        "owner": "private-owner",
        **facts,
    }


def _cell(source_id, value, day):
    return {
        "source_id": source_id, "document_id": "private-document", "value": value,
        "unit": "vnd", "label": "Lưu chuyển tiền thuần trong kỳ", "day": day,
        "page": 10, "row": 8, "col": 1, "table_id": "table-9", "row_code": "50",
    }


def test_question_led_market_table_projects_each_numeric_column_with_row_context():
    section = _section("market", "screen", operation="query", market_query={
        "verification": "read_only_sql_execution",
        "columns": [{"name": "ticker", "description": "Mã", "kind": "text", "unit": ""},
                    {"name": "amplitude", "description": "Biên độ", "kind": "number", "unit": "VND"},
                    {"name": "sessions", "description": "Số phiên", "kind": "number", "unit": "phiên"}],
        "rows": [{"ticker": "HPG", "amplitude": Decimal(300), "sessions": 5}],
    })
    evidence = synthesis_evidence([section])
    assert [(row["metric"], row["value"]) for row in evidence] == [("Biên độ", "300"), ("Số phiên", "5")]
    assert all(row["ticker"] == "HPG" and row["row_context"] is None for row in evidence)
    assert all(row["verification"] == "read_only_sql_execution" for row in evidence)
    assert "private-owner" not in json.dumps(evidence)


def test_empty_sql_result_still_provides_grounded_final_answer_evidence():
    evidence = synthesis_evidence([_section("market", "empty", operation="query",
        market_query={"columns": [], "rows": []})])
    assert len(evidence) == 1
    assert evidence[0]["kind"] == "passage" and evidence[0]["required"] is True
    assert "không tìm thấy" in evidence[0]["text"].casefold()


def test_missing_sql_column_is_not_dropped_when_another_column_has_a_value():
    evidence = synthesis_evidence([_section("market", "join", operation="query", market_query={
        "columns": [{"name": "ticker", "description": "Mã", "kind": "text", "unit": ""},
                    {"name": "close", "description": "Giá", "kind": "number", "unit": "VND"},
                    {"name": "pe", "description": "P/E", "kind": "number", "unit": "lần"}],
        "rows": [{"ticker": "HPG", "close": 21000, "pe": None}],
    })])
    assert any(row.get("required") and "P/E" in row["text"] and "NULL" in row["text"] for row in evidence)
    assert [row["value"] for row in evidence if row["kind"] == "number"] == ["21000"]


def test_model_written_constant_labels_are_not_used_as_market_source_evidence():
    section = _section("market", "source", operation="query", market_query={
        "columns": [{"name": "ticker", "description": "Mã", "kind": "text", "unit": ""},
                    {"name": "price", "description": "Giá", "kind": "number", "unit": "VND"},
                    {"name": "claim", "description": "Diễn giải", "kind": "text", "unit": ""},
                    {"name": "date_label", "description": "Ngày", "kind": "date", "unit": ""}],
        "rows": [{"ticker": "HPG", "price": 21000, "claim": "Giá tăng 9999%", "date_label": "2099-01-01"}],
    }, sql_trace={"column_lineage": {"ticker": ["instruments.ticker"], "price": ["price_bars.close"],
                                     "claim": [], "date_label": []}})
    evidence = synthesis_evidence([section])
    assert evidence[0]["value"] == "21000" and evidence[0]["ticker"] == "HPG"
    assert "9999" not in json.dumps(evidence) and "2099" not in json.dumps(evidence)


def _market_claim(ticker, inputs, value):
    return {
        "claim_type": "market_metric", "support_status": "supported", "ticker": ticker,
        "metric": "price_bars.volume", "value": {
            "value": value, "unit": "cổ phiếu/phiên", "sample_count": len(inputs), "inputs": inputs,
        },
    }


def test_market_uses_actual_verified_sessions_and_preserves_extreme_ties():
    claim = _market_claim("HPG", [
        {"date": date(2026, 11, 10), "value": Decimal("25.00")},
        {"date": "2026-11-09", "value": 18},
        {"date": "2026-11-06", "value": "25"},
    ], Decimal("25.00"))
    section = _section("market", "market_1", operation="compare", claims=[claim])
    section["task"]["aggregation"] = "max"
    section["task"]["time_scope"] = {"start": "2026-10-01", "end": "2026-12-01"}

    [row] = synthesis_evidence([section])

    assert row["value"] == "25"
    assert row["period_start"] == "2026-11-06"
    assert row["period_end"] == "2026-11-10"
    assert row["session_dates"] == ["2026-11-06", "2026-11-09", "2026-11-10"]
    assert row["extreme_dates"] == ["2026-11-06", "2026-11-10"]
    assert row["source"] == {"name": "SSI FCData"}


def test_market_history_uses_individual_observations_and_keeps_trade_kind_distinct():
    history = _section("market", "history", operation="history", claims=[
        _market_claim("HPG", [
            {"date": "2026-11-06", "value": "21200"},
            {"date": "2026-11-09", "value": "21150"},
        ], "0"),
    ])
    quote = _section("market", "quote", operation="quote", claims=[
        _market_claim("HPG", [{"date": "2026-11-09", "value": "21150", "source_row": {
            "channel": "daily_summary_snapshot", "event_time": "2026-11-09T06:00:00+00:00",
        }}], "21150"),
    ])
    quote["task"]["quote_kind"] = "latest_available"

    first, second, current = synthesis_evidence([history, quote])

    assert [(row["value"], row["period_end"]) for row in (first, second)] == [
        ("21200", "2026-11-06"), ("21150", "2026-11-09"),
    ]
    assert current["source"]["channel"] == "daily_summary_snapshot"
    assert current["event_time"] == "2026-11-09T06:00:00+00:00"


def test_financial_uses_validated_cells_and_reuses_ordered_operand_refs():
    recent = _cell("private-cell-a", "40099767635", "2025-09-30")
    prior = _cell("private-cell-b", "-27097973854", "2024-09-30")
    recent_section = _section("financial", "recent", ticker="SAWACO", verified_numeric=recent)
    recent_section["task"]["constraints"] = {"scope": "separate"}
    prior_section = _section("financial", "prior", ticker="SAWACO", verified_numeric=prior)
    calc = _section("financial", "calc", ticker="SAWACO", operation="calculate", calculation={
        "formula": "subtract", "value": "67197741489", "unit": "vnd",
        "operand_order": ["recent", "prior"], "operand_proofs": [recent, prior],
    })

    evidence = synthesis_evidence([prior_section, recent_section, calc])
    previous, current, result = evidence

    assert previous["value"] == "-27097973854"
    assert current["ticker"] == "SAWACO"
    assert current["scope"] == "separate"
    assert current["source"]["row_code"] == "50"
    assert result["value"] == "67197741489"
    assert result["operand_refs"] == [current["ref"], previous["ref"]]
    assert "private-" not in json.dumps(evidence)


@pytest.mark.parametrize(("formula", "count", "factor", "eligible"), [
    ("multiply", 1, "1.5", True), ("multiply", 1, None, False),
    ("multiply", 2, "1.5", False), ("multiply", 1, "1e5", False),
    ("mean", 3, None, True), ("add", 4, None, True),
    ("sum_minus", 3, None, True), ("sum_minus", 2, None, False),
    ("mean", 5, None, False), ("loss_margin", 2, None, True),
])
def test_synthesis_keeps_new_financial_formula_arity_and_operand_evidence(
    formula, count, factor, eligible,
):
    inputs = [_cell(f"source-{i}", "1200", "2025-09-30") for i in range(count)]
    calculation = {"formula": formula, "value": "1200", "unit": "vnd", "operand_proofs": inputs}
    if factor is not None:
        calculation["factor"] = factor
    section = _section("financial", "result", operation="calculate", calculation=calculation)

    rows = synthesis_evidence([section])

    if eligible:
        assert len(rows) == count + 1
        assert rows[-1]["operand_refs"] == [row["ref"] for row in rows[:-1]]
        assert rows[-1].get("factor") == factor
    else:
        assert not rows


def test_financial_excerpts_only_use_accepted_citations_and_deduplicate_sources():
    report = {
        "status": "partial", "document_id": "private-document", "turn_id": "private-turn",
        "citations": [
            {"source_id": "paragraph", "quote": "Bình quân gia quyền", "page": 16,
             "claim_text": "unverified prior claim"},
            {"source_id": "cell", "quote": "9000", "page": 16, "table_id": "table-1"},
        ],
        "candidate_sources": [{"source_id": "other", "quote": "not a verified source"}],
    }
    accepted = _section("financial", "a", ticker="HPG", financial=report, source_turns=[report])
    failed = _section("financial", "b", status="review_required", financial=report)
    invalid = _section("financial", "c", financial={
        **report, "publication_validation": {"valid": False},
    })

    [row] = synthesis_evidence([accepted, failed, invalid])

    assert row["kind"] == "passage"
    assert row["text"] == "Bình quân gia quyền"
    assert row["source"]["page"] == 16
    assert "private-" not in json.dumps(row)


def test_news_only_uses_timed_fact_evidence_and_removes_links_or_keys():
    supported = {
        "claim_type": "fact", "support_status": "reported", "ticker": "FPT",
        "statement": "This model-written claim is never used.",
        "evidence": [{
            "source": "Publisher", "published_at": "2026-11-08T10:30:00+07:00",
            "quote": "FPT reported an update https://example.test/hidden?token=secret",
            "url": "https://example.test/source", "source_document_id": "private-document",
        }],
    }
    ignored = [
        {**supported, "claim_type": "hypothesis"},
        {**supported, "evidence": [{**supported["evidence"][0], "published_at": None}]},
    ]

    [row] = synthesis_evidence([_section("news", "news_1", claims=[supported, *ignored])])

    assert row["kind"] == "passage"
    assert row["support_status"] == "reported"
    assert row["text"] == "FPT reported an update [đã ẩn]"
    assert row["published_at"] == "2026-11-08T10:30:00+07:00"
    assert row["source"] == {"name": "Publisher"}
    assert "private-" not in json.dumps(row)


def test_long_history_summary_is_explicitly_limited_instead_of_implying_full_coverage():
    from app.contexts.query.application.answer_synthesis_evidence import summary_is_limited

    inputs = [{"date": f"2026-10-{day:02d}", "value": str(100+day)} for day in range(1, 21)]
    history = _section("market", "history", operation="history",
                       claims=[_market_claim("HPG", inputs, "0")])
    evidence = synthesis_evidence([history])
    assert len(evidence) == 8
    assert summary_is_limited([history], evidence)
    short = _section("market", "short", operation="history",
                    claims=[_market_claim("HPG", inputs[:2], "0")])
    assert not summary_is_limited([short], synthesis_evidence([short]))


def test_news_correction_gets_a_reference_before_repeated_positive_sources():
    from app.contexts.query.application.answer_synthesis_evidence import summary_is_limited

    def claim(status, count):
        quote = "Profit increased." if status == "confirmed" else "Correction: profit declined."
        return {"claim_type": "fact", "support_status": status, "evidence": [
            {"source": f"Publisher {i}", "published_at": "2026-11-08T10:30:00+07:00", "quote": quote}
            for i in range(count)
        ]}

    section = _section("news", "news", claims=[claim("confirmed", 8), claim("disputed", 1)])
    rows = synthesis_evidence([section])
    assert len(rows) == 8
    assert rows[0]["support_status"] == "disputed"
    assert {row["news_claim"] for row in rows} == {0, 1}
    assert summary_is_limited([section], rows)
    short = _section("news", "news", claims=[claim("confirmed", 1), claim("disputed", 1)])
    assert not summary_is_limited([short], synthesis_evidence([short]))


def test_news_claim_identity_keeps_identical_sources_for_distinct_claims():
    claim = {"claim_type": "fact", "support_status": "disputed", "id": "private-claim",
             "evidence": [{"source": "Publisher", "published_at": "2026-11-08T10:30:00+07:00",
                           "quote": "A source reports conflicting information."}]}
    rows = synthesis_evidence([_section("news", "news", claims=[claim, claim])])
    assert [row["news_claim"] for row in rows] == [0, 1]
    assert "private-claim" not in json.dumps(rows)
