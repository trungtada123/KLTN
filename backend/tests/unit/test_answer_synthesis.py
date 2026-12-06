import asyncio
import json
from time import monotonic

import pytest
from app.contexts.query.application import answer_synthesis as synthesis


def _number(ref, ticker="HPG", **changes):
    return {
        "ref": ref, "task_id": "market", "service": "market", "kind": "number",
        "ticker": ticker, "metric": "price_bars.volume", "operation": "compare",
        "aggregation": "mean", "value": "200", "unit": "cổ phiếu/phiên",
        "period_end": "2026-11-06", "session_dates": ["2026-11-06"], **changes,
    }


def _draft(*blocks):
    return json.dumps({"paragraphs": blocks})


def _independent_numeric_sections(count):
    market_count = 3 if count == 11 else 8
    sections = [{
        "service": "market", "task_id": "market", "status": "complete",
        "task": {"operation": "lookup"},
        "claims": [{
            "claim_type": "market_metric", "support_status": "supported", "ticker": "HPG",
            "metric": f"metric{index}", "value": {
                "value": str(index + 1), "unit": "vnd",
                "inputs": [{"date": "2026-11-06", "value": str(index + 1)}],
            },
        } for index in range(market_count)],
    }]
    for start in range(market_count, count, 8):
        sections.append({
            "service": "financial", "task_id": f"financial{start}", "status": "complete",
            "task": {"operation": "lookup", "entities": [{"ticker": "HPG"}]},
            "verified_numerics": [{
                "document_id": "report", "source_id": f"cell{index}", "value": str(index + 1),
                "unit": "vnd", "day": "2026-09-30", "page": 10,
                "label": f"Chỉ tiêu {index} " + "đã được xác minh " * 8,
                "report_title": "Báo cáo tài chính " * 8,
            } for index in range(start, min(start + 8, count))],
        })
    return sections


@pytest.mark.parametrize("count", [11, 32])
@pytest.mark.parametrize("omit", [False, True])
async def test_gateway_can_cover_bounded_independent_figures_without_omitting_one(count, omit):
    sections = _independent_numeric_sections(count)
    evidence = synthesis.synthesis_evidence(sections)
    assert len(evidence) == count
    # Real projected labels and locators previously exhausted the display cap as
    # well as the ten-block cap, even though the draft contains only references.
    assert sum(len(synthesis._number(row)) for row in evidence) > 2200

    class Gateway:
        def _allow(self, *args, **kwargs):
            pass

        async def _generate(self, prompt, **kwargs):
            payload = json.loads(prompt.rsplit("\n", 1)[1])
            assert payload["evidence"] == evidence
            schema = kwargs["response_schema"]["properties"]["paragraphs"]
            assert schema["minItems"] == 1 and schema["maxItems"] == 32
            assert 64 * count <= kwargs["max_output_tokens"] <= 2048
            selected = payload["evidence"][:-1] if omit else payload["evidence"]
            return _draft(*[{"kind": "number", "refs": [row["ref"]]} for row in selected])

    result, warning = await synthesis.synthesize_answer(
        "Các số thị trường và chỉ tiêu BCTC", sections, Gateway(),
        user_id="owner", deadline=monotonic() + 2,
    )
    if omit:
        assert result is None and warning == "query_synthesis_rejected"
    else:
        assert warning is None
        assert result["source_refs"] == [row["ref"] for row in evidence]
        assert result["answer"] == "\n\n".join(synthesis._number(row) for row in evidence)


def test_numeric_capacity_remains_bounded_by_the_projector():
    evidence = [_number(f"E{index}", metric=f"metric{index}") for index in range(33)]
    blocks = [{"kind": "number", "refs": [row["ref"]]} for row in evidence]
    with pytest.raises(ValueError, match="paragraph count"):
        synthesis._render_draft(_draft(*blocks), evidence[:32])
    with pytest.raises(ValueError, match="evidence count"):
        synthesis._render_draft(_draft(*blocks), evidence)


def test_numeric_display_allowance_does_not_expand_the_excerpt_budget():
    evidence = [_number("E1")]
    for index in range(6):
        evidence.append({"ref": f"E{index + 2}", "task_id": "market", "service": "news",
                         "kind": "passage", "text": str(index) + "x" * 399})
    blocks = [{"kind": "number", "refs": ["E1"]}] + [
        {"kind": "excerpt", "refs": [row["ref"]], "excerpt": row["text"]}
        for row in evidence[1:]
    ]
    with pytest.raises(ValueError, match="display budget"):
        synthesis._render_draft(_draft(*blocks), evidence)


def _news_correction_sections(count=2):
    claims = []
    for index in range(count):
        quote = ("Profit increased in the quarter." if index == 0
                 else f"Correction {index}: profit declined in the quarter.")
        claims.append({
            "claim_type": "fact",
            "support_status": "confirmed" if index == 0 else "disputed",
            "evidence": [
                {"source": f"Publisher {source}", "published_at": "2026-11-08T10:30:00+07:00",
                 "quote": quote}
                for source in range(8 if index == 0 else 1)
            ],
        })
    return [{"service": "news", "task_id": "news", "status": "complete", "claims": claims},
            {"service": "market", "task_id": "market", "status": "complete",
             "task": {"operation": "query"}, "market_query": {"columns": [], "rows": []}}]


@pytest.mark.parametrize("omit", [True, False])
async def test_news_correction_cannot_be_silently_omitted_from_mixed_summary(omit):
    sections = _news_correction_sections()

    class Gateway:
        def _allow(self, *args, **kwargs):
            pass

        async def _generate(self, prompt, **kwargs):
            payload = json.loads(prompt.rsplit("\n", 1)[1])
            assert payload["coverage_limited"] is True
            assert any("Correction" in row.get("text", "") for row in payload["evidence"])
            chosen = {}
            for row in payload["evidence"]:
                if omit and row.get("support_status") == "disputed":
                    continue
                chosen.setdefault((row["task_id"], row.get("news_claim")), row)
            return _draft(*[{"kind": "excerpt", "refs": [row["ref"]], "excerpt": row["text"]}
                            for row in chosen.values()])

    result, warning = await synthesis.synthesize_answer(
        "News and market", sections, Gateway(), user_id="owner", deadline=monotonic()+2,
    )
    if omit:
        assert result is None and warning == "query_synthesis_rejected"
    else:
        assert warning is None
        assert "Correction" in result["answer"]
        assert "Phần tổng hợp chỉ trình bày một phần dữ kiện" in result["answer"]


@pytest.mark.parametrize("status,event", [("disputed", None), ("reported", "cancelled")])
def test_news_correction_cannot_be_reduced_to_an_unrelated_excerpt(status, event):
    section = _news_correction_sections()[0]
    correction = section["claims"][1]
    preface = "The company published an update."
    correction.update(support_status=status, event_status=event)
    correction["evidence"][0]["quote"] = preface + " The announced plan was cancelled."
    section["claims"] = [correction]
    [evidence] = synthesis.synthesis_evidence([section])
    block = {"kind": "excerpt", "refs": [evidence["ref"]]}

    with pytest.raises(ValueError, match="truncated a disputed or corrected News quotation"):
        synthesis._render_draft(_draft({**block, "excerpt": preface}), [evidence])
    result = synthesis._render_draft(_draft({**block, "excerpt": evidence["text"]}), [evidence])
    assert "The announced plan was cancelled." in result["answer"]


def test_news_coverage_is_per_claim_and_task_and_allows_alternative_sources():
    evidence = synthesis.synthesis_evidence(_news_correction_sections(3))
    rows = [row for row in evidence if row.get("news_claim") != 2]
    with pytest.raises(ValueError, match="News claim"):
        synthesis._render_draft(_draft(*[
            {"kind": "excerpt", "refs": [row["ref"]], "excerpt": row["text"]}
            for row in rows
        ]), evidence)
    # One corroborating source per claim is sufficient, regardless of ref order.
    selected = {}
    for row in reversed(evidence):
        selected.setdefault((row["task_id"], row.get("news_claim")), row)
    synthesis._render_draft(_draft(*[
        {"kind": "excerpt", "refs": [row["ref"]], "excerpt": row["text"]}
        for row in selected.values()
    ]), evidence)


async def test_news_claims_exceeding_projection_budget_preserve_branch_fallback():
    class Gateway:
        def _allow(self, *args, **kwargs):
            raise AssertionError("must fall back before provider call")

    assert await synthesis.synthesize_answer(
        "News", _news_correction_sections(10), Gateway(), user_id="owner", deadline=monotonic()+2,
    ) == (None, "query_synthesis_rejected")


async def test_news_claim_excluded_by_global_budget_preserves_branch_fallback():
    sections = _news_correction_sections()
    positive = sections[0]["claims"][0]
    preceding = [{"service": "news", "task_id": f"news{i}", "status": "complete",
                  "claims": [positive]} for i in range(4)]
    evidence = synthesis.synthesis_evidence([*preceding, *sections])
    assert len(evidence) == 32
    assert not any(row["task_id"] == "news" for row in evidence)
    assert await synthesis.synthesize_answer(
        "News", [*preceding, *sections], object(), user_id="owner", deadline=monotonic()+2,
    ) == (None, "query_synthesis_rejected")


@pytest.mark.parametrize("prefix", ["ineligible", "duplicate"])
async def test_news_raw_claim_scan_cap_cannot_hide_a_later_correction(prefix):
    sections = _news_correction_sections()
    positive, correction = sections[0]["claims"]
    first = {**positive, "claim_type": "hypothesis"} if prefix == "ineligible" else positive
    sections[0]["claims"] = [first] * 16 + [correction]
    assert await synthesis.synthesize_answer(
        "News", sections, object(), user_id="owner", deadline=monotonic()+2,
    ) == (None, "query_synthesis_rejected")


@pytest.mark.parametrize("status", ["disputed", "confirmed", "reported"])
async def test_news_evidence_scan_cap_cannot_hide_a_correction_within_one_claim(status):
    sections = _news_correction_sections()
    positive, correction = sections[0]["claims"]
    sections[0]["claims"] = [{**positive, "support_status": status,
                               "evidence": positive["evidence"] + correction["evidence"]}]
    evidence = synthesis.synthesis_evidence(sections)
    assert len([row for row in evidence if row["service"] == "news"]) == 8
    assert not any("Correction" in row["text"] for row in evidence)
    assert await synthesis.synthesize_answer(
        "News", sections, object(), user_id="owner", deadline=monotonic()+2,
    ) == (None, "query_synthesis_rejected")


def test_news_claim_coverage_cannot_be_satisfied_by_same_ordinal_in_other_task():
    evidence = synthesis.synthesis_evidence(_news_correction_sections())
    correction = next(row for row in evidence if row.get("support_status") == "disputed")
    other = {**correction, "ref": "E10", "task_id": "other_news"}
    rows = [row for row in evidence if row != correction] + [other]
    with pytest.raises(ValueError, match="News claim"):
        synthesis._render_draft(_draft(*[
            {"kind": "excerpt", "refs": [row["ref"]], "excerpt": row["text"]}
            for row in rows
        ]), [*evidence, other])


@pytest.mark.parametrize("kind,unit,expected", [
    ("market_column_compare", "cổ phiếu", "BBB cao hơn AAA 15 cổ phiếu"),
    ("market_magnitude_compare", "%", "AAA có mức biến động lớn hơn BBB"),
])
def test_sql_comparison_uses_numbers_from_the_same_result_column(kind, unit, expected):
    fields = dict(operation="query", result_column="observed", metric="Chỉ tiêu", unit=unit, row_context="Phiên 2026-10-21")
    evidence = [_number("E1", "AAA", value="-12", **fields), _number("E2", "BBB", value="3", **fields)]
    draft = _draft({"kind": kind, "refs": ["E1", "E2"]})
    result = synthesis._render_draft(draft, evidence)
    assert expected in result["answer"]
    assert expected in result["market_conclusion"]
    evidence[1]["row_context"] = "Phiên 2026-10-20"
    with pytest.raises(ValueError, match="comparable"):
        synthesis._render_draft(draft, evidence)


@pytest.mark.parametrize("question,conclusion", [
    ("Mã nào tăng mạnh hơn so với bình quân?", "BBB cao hơn AAA 15,00 điểm phần trăm"),
    ("Which had the largest increase?", "BBB cao hơn AAA 15,00 điểm phần trăm"),
    ("Mã nào biến động mạnh hơn bất kể chiều?", "AAA có mức biến động lớn hơn BBB"),
    ("Mã nào tăng mạnh hơn nếu dùng trị tuyệt đối?", "AAA có mức biến động lớn hơn BBB"),
])
def test_model_magnitude_comparison_preserves_an_explicit_directional_ranking(question, conclusion):
    fields = dict(operation="query", result_column="change", metric="Mức thay đổi", unit="%")
    evidence = [_number("E1", "AAA", value="-12", **fields), _number("E2", "BBB", value="3", **fields)]
    draft = _draft({"kind": "market_magnitude_compare", "refs": ["E1", "E2"]})
    assert conclusion in synthesis._render_draft(draft, evidence, question=question)["answer"]


def test_intraday_direction_checks_both_source_fields_and_the_difference():
    fields = dict(operation="query", result_row=0, unit="đồng/cổ phiếu")
    evidence = [
        _number("E1", "ZZZ", value="1200", metric="Mở cửa", column_sources=["price_bars.open"], **fields),
        _number("E2", "ZZZ", value="1150", metric="Đóng cửa", column_sources=["price_bars.close"], **fields),
        _number("E3", "ZZZ", value="-50", metric="Chênh lệch", column_sources=["price_bars.open", "price_bars.close"], **fields),
    ]
    draft = _draft({"kind": "number", "refs": ["E2"]},
                   {"kind": "market_open_close_change", "refs": ["E1", "E2", "E3"]})
    answer = synthesis._render_draft(draft, evidence)["answer"]
    assert "ZZZ đóng cửa giảm 50 đồng/cổ phiếu" in answer
    assert answer.count("1.150 đồng/cổ phiếu") == 1
    assert synthesis.market_intraday_conclusion(evidence) == "ZZZ đóng cửa giảm 50 đồng/cổ phiếu so với lúc mở cửa."
    evidence[2]["value"] = "50"
    assert synthesis.market_intraday_conclusion(evidence) is None
    with pytest.raises(ValueError, match="disagrees"):
        synthesis._render_draft(draft, evidence)


def test_same_row_market_comparison_rejects_incommensurate_source_fields():
    fields = dict(operation="query", result_row=0, unit="cổ phiếu", column_sources=["price_bars.volume"])
    evidence = [
        _number("E1", None, value="1200", metric="Khối lượng AAA", result_column="aaa_volume", **fields),
        _number("E2", None, value="1550", metric="Khối lượng BBB", result_column="bbb_volume", **fields),
    ]
    draft = _draft({"kind": "market_row_compare", "refs": ["E1", "E2"]})
    assert "Khối lượng BBB cao hơn Khối lượng AAA" in synthesis._render_draft(draft, evidence)["answer"]
    gap = _number("E3", None, value="350", metric="Chênh lệch", result_column="volume_diff", **fields)
    assert synthesis.market_difference_conclusion([*evidence, gap]) == (
        "Khối lượng BBB cao hơn Khối lượng AAA 350 cổ phiếu."
    )
    assert synthesis.market_difference_conclusion([*evidence, {**gap, "value": "351"}]) is None
    rows = [{**fact, "ticker": ticker, "result_row": row, "metric": "Khối lượng", "result_column": "volume"}
            for row, (ticker, fact) in enumerate(zip(("AAA", "BBB"), evidence, strict=True))]
    gap = {**gap, "column_sources": ["instruments.ticker", "price_bars.volume"]}
    assert synthesis.market_difference_conclusion([*rows, gap, {**gap, "result_row": 1}]) == "BBB cao hơn AAA 350 cổ phiếu."
    pivot = [{**fact, "column_sources": gap["column_sources"]} for fact in evidence]
    assert "BBB cao hơn Khối lượng AAA" in synthesis.market_difference_conclusion([*pivot, gap])
    evidence[1]["column_sources"] = ["price_bars.value"]
    with pytest.raises(ValueError, match="same source field"):
        synthesis._render_draft(draft, evidence)


def test_dated_close_conclusion_requires_both_verified_prices_for_the_same_day_and_unit():
    fields = dict(operation="query", result_column="close", metric="Giá đóng cửa",
                  unit="đồng/cổ phiếu", column_sources=["price_bars.close"],
                  verification="read_only_sql_execution", row_context="Ngày: 06/11/2026",
                  row_dimensions=[{"label": "Ngày", "value": "06/11/2026"}])
    evidence = [_number("E1", "AAA", value="20000", **fields),
                _number("E2", "BBB", value="21000", **fields)]
    ask = "So sánh giá đóng cửa AAA và BBB ngày 06/11/2026. Giá mã nào cao hơn?"
    assert synthesis.market_dated_close_conclusion(ask, evidence) == "BBB cao hơn AAA 1.000 đồng/cổ phiếu."
    assert synthesis.market_dated_close_conclusion(ask.replace("06/11", "07/11"), evidence) is None
    assert synthesis.market_dated_close_conclusion(ask, [evidence[0], {**evidence[1], "unit": "USD"}]) is None


def test_empty_market_result_remembers_literal_exact_date_without_selecting_another_day():
    from app.contexts.query.application.answer_synthesis_evidence import market_empty_message

    task = {"entities": [{"ticker": "XYZ"}], "time_scope": {"kind": "unspecified"},
            "interpreted_question": "Có giá đóng cửa của XYZ vào đúng ngày 01/11/2026 không?"}
    assert "cho XYZ trong phiên 01/11/2026" in market_empty_message(task)
    task["interpreted_question"] = "Giá từ ngày 01/11/2026 của XYZ"
    assert "01/11/2026" not in market_empty_message(task)


def test_market_sql_summary_groups_verified_values_and_keeps_the_observed_date_once():
    section = {
        "service": "market", "task_id": "statistics", "status": "complete",
        "market_query": {
            "columns": [
                {"name": "ticker", "kind": "text"},
                {"name": "currency", "kind": "text", "description": "Đơn vị tiền tệ"},
                {"name": "sessions", "kind": "number", "description": "Số phiên của cổ phiếu ZZQ",
                 "unit": "phiên"},
                {"name": "volume", "kind": "number", "description": "Tổng khối lượng",
                 "unit": "cổ phiếu"},
                {"name": "peak_day", "kind": "date", "description": "Ngày giao dịch nhiều nhất"},
            ],
            "rows": [{"ticker": "ZZQ", "currency": "VND", "sessions": 4, "volume": 123456,
                      "peak_day": "2026-11-18T17:00:00+00:00"}],
        },
    }
    evidence = synthesis.synthesis_evidence([section])
    result = synthesis._render_draft(
        _draft({"kind": "number", "refs": ["E1"]}, {"kind": "number", "refs": ["E2"]}), evidence
    )
    assert result["answer"] == (
        "ZZQ\n"
        "• Số phiên · 4 phiên\n"
        "• Tổng khối lượng · 123.456 cổ phiếu\n"
        "• Ngày giao dịch nhiều nhất · 19/11/2026"
    )
    assert result["source_refs"] == ["E1", "E2"]


def test_comparison_uses_the_verified_sessions_and_computes_the_gap():
    evidence = [_number("E1"), _number("E2", "FPT", value="125")]
    draft = _draft({"kind": "compare", "refs": ["E2", "E1"]})
    result = synthesis._render_draft(draft, evidence)
    assert "HPG cao hơn FPT 75 cổ phiếu/phiên" in result["answer"]
    assert result["source_refs"] == ["E2", "E1"]
    evidence[1]["session_dates"] = ["2026-11-05"]
    with pytest.raises(ValueError, match="comparable"):
        synthesis._render_draft(draft, evidence)


def _same_session_section(rows):
    columns = {"ticker": "symbol", "day": "session", "metric": "observed", "currency": "currency",
               "measure": "price_bars.close"}
    kinds = {"symbol": "text", "session": "date", "observed": "number", "currency": "text"}
    return {
        "service": "market", "task_id": "prices", "status": "complete", "claims": [],
        "_market_session_instruments": {
            "AAA": {"currency": "VND", "asset_type": "Stock"},
            "BBB": {"currency": "VND", "asset_type": "Stock"},
        },
        "sql_trace": {
            "sql_origin": "model", "status": "COMPLETED", "model_review": {"performed": True},
            "same_session_columns": columns,
            "column_lineage": {
                "symbol": ["instruments.ticker"], "session": ["price_bars.ts"],
                "observed": ["price_bars.close"], "currency": ["instruments.currency"],
            },
        },
        "market_query": {
            "verification": "read_only_sql_execution",
            "columns": [
                {"name": name, "kind": kind, "unit": "VND/cổ phiếu" if kind == "number" else ""}
                for name, kind in kinds.items()
            ],
            "rows": rows,
        },
    }


@pytest.mark.parametrize("second_value,conclusion", [
    ("16750", "BBB có giá cao hơn AAA."), ("15300", "Các mã có cùng mức giá"),
])
@pytest.mark.parametrize("market_editor", [True, False])
async def test_model_can_group_checked_same_session_prices(second_value, conclusion, market_editor):
    section = _same_session_section([
        {"symbol": "AAA", "session": "2026-11-23T17:00:00+00:00",
         "observed": "15300", "currency": "VND"},
        {"symbol": "BBB", "session": "2026-11-24", "observed": second_value, "currency": "VND"},
    ])

    def compare(prompt):
        evidence = json.loads(prompt.rsplit("\n", 1)[1])["evidence"]
        assert [row["same_session_price"]["day"] for row in evidence] == ["2026-11-24"] * 2
        return _draft({"kind": "market_session_compare", "refs": ["E1", "E2"]})

    class Gateway:
        def _allow(self, user_id, *, calls):
            assert calls == 1

        async def _generate(self, prompt, **kwargs):
            assert not market_editor
            return compare(prompt)

    class MarketGateway(Gateway):
        async def generate_for_market(self, prompt, *, timeout_seconds, **kwargs):
            assert 0 < timeout_seconds <= 2 and kwargs["response_schema"] is synthesis._SCHEMA
            return compare(prompt)

    gateway = MarketGateway() if market_editor else Gateway()
    result, warning = await synthesis.synthesize_answer(
        "So sánh giá đóng cửa AAA và BBB", [section], gateway,
        user_id="owner", deadline=monotonic() + 2,
    )
    assert warning is None and result["market_session_comparison"] is True
    answer = result["answer"]
    assert answer.count("24/11/2026") == 1 and "+00:00" not in answer
    assert "AAA 15.300 đồng/cổ phiếu" in answer
    assert f"BBB {int(second_value):,}".replace(",", ".") in answer
    assert conclusion in answer and "SSI FCData" in answer and "1.450" not in answer
    assert result["source_refs"] == ["E1", "E2"]


@pytest.mark.parametrize(
    "problem", ["date", "currency", "lineage", "review", "ticker", "missing", "duplicate"],
)
def test_same_session_editor_rejects_noncomparable_or_incomplete_prices(problem):
    rows = [{"symbol": symbol, "session": "2026-11-23", "observed": "100", "currency": "VND"}
            for symbol in ("AAA", "BBB")]
    section = _same_session_section(rows)
    if problem == "date":
        rows[1]["session"] = "2026-11-24"
    elif problem == "currency":
        rows[1]["currency"] = "USD"
        section["_market_session_instruments"]["BBB"]["currency"] = "USD"
    elif problem == "lineage":
        section["sql_trace"]["column_lineage"]["session"] = ["quote_events.event_time"]
    elif problem == "review":
        section["sql_trace"]["model_review"]["performed"] = False
    elif problem == "ticker":
        rows[1]["symbol"] = "AAA"
    elif problem == "missing":
        rows.append({"symbol": "CCC", "session": "2026-11-23", "observed": None, "currency": "VND"})
    evidence = synthesis.synthesis_evidence([section])
    blocks = [{"kind": "market_session_compare", "refs": ["E1", "E2"]}]
    if problem == "duplicate":
        blocks.append({"kind": "number", "refs": ["E1"]})
    with pytest.raises(ValueError):
        synthesis._render_draft(_draft(*blocks), evidence)


def test_sign_change_uses_ordered_proofs_across_financial_tasks():
    fields = {
        "service": "financial", "metric": "Lưu chuyển tiền thuần", "unit": "vnd",
        "scope": "separate", "source": {"page": 10, "row_code": "50"},
    }
    rows = [
        _number("E1", "SAWACO", task_id="new", period_end="2025-09-30", value="40", **fields),
        _number("E2", "SAWACO", task_id="old", period_end="2024-09-30", value="-27", **fields),
        _number("E3", "SAWACO", task_id="calc", formula="subtract", value="67",
                operand_refs=["E1", "E2"], **fields),
    ]
    draft = _draft({"kind": "sign_change", "refs": ["E3"]})
    result = synthesis._render_draft(draft, rows)
    assert "chuyển từ âm sang dương" in result["answer"]
    assert "mã dòng 50, trang PDF 10" in result["answer"]
    assert "67 đồng" in result["answer"]
    assert result["source_refs"] == ["E3", "E1", "E2"]
    rows[0]["scope"] = "consolidated"
    with pytest.raises(ValueError, match="ordered periods"):
        synthesis._render_draft(draft, rows)


@pytest.mark.parametrize("blocks", [
    [{"kind": "number", "refs": ["E7"]}],
    [{"kind": "number", "refs": ["E1"], "value": "999"}],
    [{"kind": "number", "refs": ["E1"]}],
    [{"kind": "number", "refs": ["E1"]},
     {"kind": "excerpt", "refs": ["E2"], "excerpt": "Không có câu này trong nguồn."}],
])
def test_draft_rejects_invented_sources_amounts_and_omitted_tasks(blocks):
    evidence = [_number("E1"), {
        "ref": "E2", "task_id": "news", "service": "news", "kind": "passage",
        "text": "Bài báo xác nhận tên hạng mục giải thưởng.",
    }]
    with pytest.raises(ValueError):
        synthesis._render_draft(_draft(*blocks), evidence)


@pytest.mark.asyncio
async def test_synthesis_budget_and_cancellation_are_bounded(monkeypatch):
    monkeypatch.setattr(synthesis, "synthesis_evidence", lambda _: [_number("E1")])
    admitted, generated = [], asyncio.Event()

    class Gateway:
        def _allow(self, user_id, *, calls):
            admitted.append((user_id, calls))

        async def _generate(self, *_args, **_kwargs):
            generated.set()
            await asyncio.Future()

    gateway = Gateway()
    assert await synthesis.synthesize_answer(
        "Câu hỏi", [], gateway, user_id="test", deadline=monotonic(),
    ) == (None, "query_synthesis_budget")
    assert admitted == []
    task = asyncio.create_task(synthesis.synthesize_answer(
        "Câu hỏi", [], gateway, user_id="test", deadline=monotonic() + 2,
    ))
    await asyncio.wait_for(generated.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert admitted == [("test", 1)]


@pytest.mark.asyncio
@pytest.mark.parametrize("deadline,expected", [(190.0, 24.0), (105.0, 5.0)])
async def test_synthesis_uses_request_budget_without_exceeding_turn(monkeypatch, deadline, expected):
    from contextlib import asynccontextmanager

    observed = []
    monkeypatch.setattr(synthesis, "monotonic", lambda: 100.0)
    monkeypatch.setattr(synthesis, "synthesis_evidence", lambda _: [_number("E1")])

    @asynccontextmanager
    async def timeout(seconds):
        observed.append(seconds)
        raise TimeoutError
        yield  # pragma: no cover

    monkeypatch.setattr(synthesis.asyncio, "timeout", timeout)
    result = await synthesis.synthesize_answer(
        "Câu hỏi", [], object(), user_id="test", deadline=deadline,
        request_timeout_seconds=24.0,
    )
    assert observed == [expected]
    assert result == (None, "query_synthesis_timeout")


async def test_final_answer_discloses_when_long_history_was_summarized_from_a_subset():
    sections = [{"service": "market", "task_id": "history", "status": "complete",
                 "task": {"operation": "history"}, "claims": [{
                     "claim_type": "market_metric", "support_status": "supported",
                     "ticker": "HPG", "metric": "price_bars.close",
                     "value": {"value": "0", "unit": "VND/cổ phiếu", "inputs": [
                         {"date": f"2026-10-{day:02d}", "value": str(100+day)}
                         for day in range(1, 21)
                     ]},
                 }]}]

    class Gateway:
        def _allow(self, *args, **kwargs):
            pass

        async def _generate(self, prompt, **kwargs):
            payload = json.loads(prompt.rsplit("\n", 1)[1])
            assert payload["coverage_limited"] is True
            return _draft(*[{"kind": "number", "refs": [row["ref"]]}
                            for row in payload["evidence"]])

    result, warning = await synthesis.synthesize_answer(
        "Lịch sử 20 phiên", sections, Gateway(), user_id="owner", deadline=monotonic()+2,
    )
    assert warning is None
    assert "Phần tổng hợp chỉ trình bày một phần dữ kiện" in result["answer"]


def test_indicator_summary_keeps_period_and_rounds_display_without_altering_evidence():
    fact = _number("E1", metric="rsi", operation="indicator", aggregation="none",
                   indicator_period=14, value="50.57471264367816091954022988505746", unit="điểm")
    result = synthesis._render_draft(_draft({"kind": "number", "refs": ["E1"]}), [fact])
    assert "RSI 14" in result["answer"]
    assert "50,57 điểm" in result["answer"]
    assert fact["value"] == "50.57471264367816091954022988505746"


def test_final_answer_cannot_omit_a_missing_sql_measure():
    notice = "P/E trả về NULL, chưa có giá trị để kết luận."
    facts = [_number("E1", operation="query", metric="Giá đóng cửa", value="21000", unit="VND"),
             {"ref": "E2", "task_id": "market", "service": "market", "kind": "passage",
              "required": True, "text": notice, "source": {"name": "SSI FCData · SQL"}}]
    with pytest.raises(ValueError, match="required data limitation"):
        synthesis._render_draft(_draft({"kind": "number", "refs": ["E1"]}), facts)
    result = synthesis._render_draft(_draft({"kind": "number", "refs": ["E1"]},
        {"kind": "excerpt", "refs": ["E2"], "excerpt": notice}), facts)
    assert "P/E trả về NULL" in result["answer"]
