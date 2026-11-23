import json
from datetime import date

import pytest
from app.contexts.query.infrastructure.gemini_text_to_sql import GeminiUnavailable
from app.core.config import Settings
from app.integrations import financial_ai_dialogue
from app.integrations.financial_ai_dialogue import (
    AnswerValidationError,
    ReportIntent,
    render_answer,
    verified_lookup,
)


def test_financial_generation_uses_second_model_after_provider_failure(monkeypatch):
    settings = Settings(
        _env_file=None, financial_reports_gemini_model="preferred", gemini_model="backup",
    )
    calls = []

    async def generate(_prompt, **kwargs):
        model = kwargs["financial_settings"].financial_reports_gemini_model
        calls.append(model)
        if model == "preferred":
            raise GeminiUnavailable("transient")
        return '{"action":"lookup","ticker":"TCB","metric":"Tổng tài sản"}'

    monkeypatch.setattr(financial_ai_dialogue.gemini_text_to_sql, "_generate", generate)
    intent = financial_ai_dialogue.interpret(settings, [], [], None, timeout=10)
    assert intent.ticker == "TCB"
    assert calls == ["preferred", "backup"]


def test_model_prose_uses_verified_slots_and_rejects_extra_numbers():
    fact = {
        "company": "TCB", "metric": "tổng tài sản", "date": "31/12/2025",
        "amount": "1.192.344.137", "unit": "triệu đồng", "scope": "hợp nhất",
    }
    draft = '{"answer":"Tại {date}, {metric} {scope} của {company} đạt {amount} {unit}."}'
    assert render_answer(draft, fact) == (
        "Tại 31/12/2025, tổng tài sản hợp nhất của TCB đạt 1.192.344.137 triệu đồng."
    )
    with pytest.raises(ValueError):
        render_answer(draft.replace("{amount}", "70.067.730"), fact)
    with pytest.raises(ValueError):
        render_answer(draft.replace("đạt", "tăng 20% lên"), fact)
    with pytest.raises(AnswerValidationError, match="unsupported_claim"):
        render_answer(draft.replace("đạt", "không phải là"), fact)


def test_model_can_include_verified_statement_once():
    fact = {
        "company": "TCB", "metric": "Chứng khoán đầu tư sẵn sàng để bán",
        "date": "31/12/2025", "amount": "145.942.288", "unit": "triệu đồng",
        "scope": "hợp nhất", "statement": "Báo cáo tình hình tài chính hợp nhất",
    }
    draft = json.dumps({
        "answer": "Theo {statement}, {metric} {scope} của {company} tại {date} là {amount} {unit}."
    })
    assert render_answer(draft, fact) == (
        "Theo Báo cáo tình hình tài chính hợp nhất, Chứng khoán đầu tư sẵn sàng để bán "
        "hợp nhất của TCB tại 31/12/2025 là 145.942.288 triệu đồng."
    )
    assert render_answer(draft.replace("{metric} {scope}", "{metric}"), fact) == (
        "Theo Báo cáo tình hình tài chính hợp nhất, "
        "Chứng khoán đầu tư sẵn sàng để bán của TCB tại 31/12/2025 là 145.942.288 triệu đồng."
    )
    with pytest.raises(AnswerValidationError, match="duplicate_slots"):
        render_answer(draft.replace("{statement}", "{statement} {statement}"), fact)
    with pytest.raises(AnswerValidationError, match="unsupported_slots"):
        render_answer(draft, {**fact, "statement": None})
    with pytest.raises(AnswerValidationError, match="unsupported_claim"):
        render_answer(draft.replace("Theo {statement}", "Theo {statement} của công ty mẹ"), fact)


def test_model_gets_one_retry_with_specific_validation_feedback(monkeypatch):
    fact = {
        "company": "TCB", "metric": "Chứng khoán đầu tư sẵn sàng để bán",
        "date": "31/12/2025", "amount": "145.942.288", "unit": "triệu đồng",
        "scope": "hợp nhất", "statement": "Báo cáo tình hình tài chính hợp nhất",
    }
    response = {"answer": "{metric} {scope} của {company} tại {date} là {amount} {unit}."}
    calls = []
    timestamps = iter((0.0, 0.25))
    monkeypatch.setattr(financial_ai_dialogue, "monotonic", lambda: next(timestamps))

    def generate(_settings, prompt, data, _schema, *, timeout):
        calls.append((prompt, data.copy(), timeout))
        if len(calls) == 1:
            return json.dumps({"answer": response["answer"].replace("{date}", "31/12/2025")})
        return json.dumps(response)

    monkeypatch.setattr(financial_ai_dialogue, "_generate", generate)
    assert financial_ai_dialogue.write_answer(None, [], fact, [], timeout=10).endswith(
        "tại 31/12/2025 là 145.942.288 triệu đồng."
    )
    assert [call[1].get("validation_feedback") for call in calls] == [
        None, {"code": "missing_required_slots", "slots": ("date",)},
    ]
    assert calls[0][1]["optional_slots"] == ["{statement}"]
    assert calls[0][2] > calls[1][2] > 0


def test_disclosure_validates_quotes_and_allows_the_registered_report_year(monkeypatch):
    source = "Sử dụng tỷ giá mua của ngân hàng\nnơi mở tài khoản ngoại tệ."
    title = "Báo cáo riêng quý III/2025"
    draft = {
        "answer": "Theo báo cáo năm 2025, áp dụng tỷ giá mua của ngân hàng nơi mở tài khoản.",
        "quotes": ["tỷ giá mua của ngân hàng nơi mở tài khoản"],
    }
    monkeypatch.setattr(financial_ai_dialogue, "_generate", lambda *a, **k: json.dumps(draft))
    assert financial_ai_dialogue.write_disclosure(
        None, [], source, [], report_title=title, timeout=1,
    ) == draft["answer"]
    draft["quotes"] = ["tỷ giá bán của ngân hàng ngoài hệ thống"]
    with pytest.raises(ValueError):
        financial_ai_dialogue.write_disclosure(
            None, [], source, [], report_title=title, timeout=1,
        )


def test_disclosure_model_returns_line_addresses_and_keeps_well_formed_siblings(monkeypatch):
    selected = {
        "parts": [
            {"aspect": "phương pháp", "source_id": "report-heading", "start_line": 2, "end_line": 2},
            {"aspect": "thời gian", "source_id": "report-heading", "start_line": "3", "end_line": 3},
        ],
        "related_source_ids": ["another-report", "report-heading"],
    }
    passages = [{
        "source_id": "report-heading", "page": 9,
        "quote": "Báo cáo lưu chuyển tiền tệ\nTheo phương pháp gián tiếp\nTừ ngày 01/01/2026",
    }]

    def generate(_settings, _prompt, data, _schema, *, timeout):
        assert timeout == 5
        assert data["passages"][0]["lines"][1] == {"line": 2, "text": "Theo phương pháp gián tiếp"}
        return json.dumps(selected)

    monkeypatch.setattr(financial_ai_dialogue, "_generate", generate)
    result = financial_ai_dialogue.select_disclosure_passage(None, "Cách lập và khoảng thời gian?", passages, timeout=5)

    assert result.parts == (
        financial_ai_dialogue.DisclosurePart("phương pháp", "report-heading", 2, 2),
        financial_ai_dialogue.DisclosurePart("thời gian", "", None, None),
    )
    assert result.related_source_ids == ("report-heading",)


def test_lookup_binds_model_intent_to_correct_table_scope_and_close():
    docs = [
        {"document_id": "year", "ticker": "TCB", "period_end": "2025-12-31"},
        {"document_id": "q2", "ticker": "TCB", "period_end": "2025-06-30"},
        {"document_id": "separate", "ticker": "TCB", "period_end": "2026-03-31"},
    ]
    row = {
        "label": "Tổng tài sản", "unit": "million_vnd", "scope": "consolidated",
        "day": "2025-12-31", "heading": "Báo cáo tình hình tài chính hợp nhất",
        "source_id": "table-3-cell", "quote": "1.192.344.137",
    }
    index = {
        "year": [row, {**row, "heading": "Rủi ro tiền tệ", "quote": "70.067.730"}],
        "q2": [{**row, "day": "2025-06-30", "quote": "1.037.645.395"}],
        "separate": [{**row, "day": "2026-03-31", "scope": "separate"}],
    }

    class Exact:
        def lookup_rows(self, document):
            return index[document["document_id"]]

    intent = ReportIntent(
        action="lookup", ticker="TCB", metric="Tổng tài sản", scope="consolidated",
    )
    assert verified_lookup(Exact(), docs, intent) == (docs[0], row)
    missing = intent.model_copy(update={"day": date(2030, 12, 31)})
    assert verified_lookup(Exact(), docs, missing) is None
    unspecified = intent.model_copy(update={"scope": "unspecified"})
    assert verified_lookup(Exact(), docs, unspecified) is None


@pytest.mark.parametrize("table", [
    None, "balance sheet", "Báo cáo tình hình tài chính hợp nhất", "Báo cáo tài chính hợp nhất",
])
def test_quarter_balance_query_uses_requested_edition_and_its_as_of_date(table):
    quarter = {"document_id": "q2", "ticker": "TCB", "period_end": "2025-06-30"}
    interim = {**quarter, "document_id": "interim"}
    row = {
        "label": "TỔNG TÀI SẢN", "unit": "million_vnd", "scope": "consolidated",
        "day": "2025-06-30", "heading": "BÁO CÁO TÌNH HÌNH TÀI CHÍNH HỢP NHẤT",
        "source_id": "table_cell-216", "quote": "1.037.645.395",
    }
    index = {
        "q2": [row, {**row, "heading": "Rủi ro tiền tệ", "quote": "70.067.730"}],
        "interim": [{**row, "quote": "1.037.645.396"}],
    }

    class Exact:
        def lookup_rows(self, document):
            return index[document["document_id"]]

    intent = ReportIntent(
        action="lookup", document_id="q2", ticker="tcb", metric="Quy mô tài sản",
        statement=table, scope="consolidated", start=date(2025, 4, 1), day=date(2025, 6, 30),
    )
    assert verified_lookup(Exact(), [interim, quarter], intent) == (quarter, row)
