import json
from threading import Event
from uuid import uuid4

import pytest
from app.integrations import financial_ai_dialogue
from app.integrations.financial_intent import classify_financial_intent
from app.integrations.financial_reports import ReportError
from test_conversation_history import _fake_query, _new_conversation, _request
from test_conversation_history import history_client as history_client
from test_financial_exact_lookup import exact as exact
from test_financial_reports import CELL, DOC, OTHER, OWNER, ok
from test_financial_reports import demo as demo

CHAT = "/api/v1/query"
REPORTS = "/api/v1/financial-reports"


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("Giá HPG hôm nay?", "ordinary"),
        ("Tin HPG hôm nay?", "ordinary"),
        ("Tin về báo cáo tài chính HPG?", "ordinary"),
        ("Khi nào công bố báo cáo tài chính HPG?", "ordinary"),
        ("Tổng tài sản HPG cuối kỳ?", "financial"),
        ("Tổng cộng tài sản SHS ở cột ngày 30/06/2025?", "financial"),
        ("Theo báo cáo tình hình tài chính giữa niên độ của SHS, mã 270?", "financial"),
        ("Tổng tài sản là bao nhiêu?", "financial"),
        (
            "Cuối tháng 6/2025, khách hàng gửi tại ACB tổng cộng bao nhiêu tiền "
            "theo báo cáo riêng?",
            "financial",
        ),
        (
            "Lưu chuyển tiền thuần trong kỳ SAWACO lũy kế chín tháng 2025 thay đổi bao nhiêu?",
            "financial",
        ),
        ("Theo báo cáo riêng HPG, ngày ký hợp đồng mã ZZX-9281 là ngày nào?", "financial"),
        ("Tin về báo cáo riêng HPG hôm nay", "ordinary"),
        ("Giá trị hợp lý theo thuyết minh BCTC HPG?", "financial"),
        ("BCTC HPG có công bố giá trị hợp lý không?", "financial"),
        ("Thông tin về tiền gửi khách hàng trên bảng rủi ro tiền tệ?", "financial"),
        ("Chính sách kế toán HPG nêu gì về hàng tồn kho?", "financial"),
        ("Cho tôi giá HPG và tổng tài sản HPG.", "mixed"),
        ("Giá của HPG và tổng tài sản HPG?", "mixed"),
        ("Tổng tài sản HPG; tin HPG hôm nay?", "mixed"),
    ],
)
def test_question_intent(question, expected):
    assert classify_financial_intent(question) == expected


@pytest.fixture
def unified(history_client, demo, monkeypatch):
    client, _ = history_client
    demo_client, worker, settings, _ = demo
    settings.financial_reports_unified_chat_enabled = True
    reports = demo_client.app.state.financial_reports
    monkeypatch.setattr(client.app.state, "financial_reports", reports)
    ordinary = _fake_query(monkeypatch)
    conversation = _new_conversation(client, OWNER["X-Conversation-Key"])["id"]
    return client, conversation, reports, worker, ordinary


def ask(client, conversation, question, **kwargs):
    return client.post(
        CHAT, headers=OWNER, json=_request(question, conversation, str(uuid4()), **kwargs)
    )


def test_selected_catalog_document_is_used_for_short_chat_question(unified):
    client, conversation, _, worker, ordinary = unified
    response = ask(client, conversation, "clear", context={"document_id": DOC})
    assert response.status_code == 200
    assert response.json()["financial"]["document_id"] == DOC
    assert worker.calls[0][:2] == ("interpret", DOC)
    assert not ordinary


def test_explicit_disclosure_uses_one_answer_without_interpreter_and_keeps_source_acl(
    unified, monkeypatch,
):
    client, conversation, reports, worker, ordinary = unified
    reports.settings.financial_reports_explicit_fast_path = True
    catalog = reports.catalog()
    catalog["documents"][0]["period"] = "Báo cáo công ty mẹ 6 tháng 2025"
    monkeypatch.setattr(reports, "catalog", lambda: catalog)

    class Lookup:
        def find(self, *_):
            return None

        def pair(self, *_):
            return None

        def dates(self, *_):
            return []

        def supports_report_end(self, document, day, scope):
            return document["document_id"] == DOC and (day, scope) == ("2025-06-30", "separate")

    def explicit(document, question):
        worker.calls.append(("interpret_explicit", document, question))
        return ok(action="SEARCH", document_id=document, session_id="explicit-session", revision=1)

    monkeypatch.setattr(reports, "_exact", Lookup())
    monkeypatch.setattr(worker, "ready", {"methods": ["interpret_explicit"]}, raising=False)
    monkeypatch.setattr(worker, "interpret_explicit", explicit, raising=False)
    question = (
        "Tại 30/06/2025, theo báo cáo tài chính riêng của HPG, "
        "vì sao báo cáo chưa trình bày giá trị hợp lý của công cụ tài chính? Dẫn đoạn thuyết minh."
    )
    financial = ask(client, conversation, question).json()["financial"]
    assert financial["status"] == "draft"
    assert worker.calls == [
        ("interpret_explicit", DOC, question), ("answer", DOC, "explicit-session", 1),
    ]
    assert not ordinary
    url = f"{REPORTS}/questions/{financial['turn_id']}/sources/{CELL}"
    params = {"conversation_id": conversation, "revision": 1}
    assert client.get(url, headers=OWNER, params=params).json()["page"] == 7
    assert client.get(url, headers=OTHER, params=params).status_code == 404

    worker.calls.clear()
    ask(client, conversation, "Lợi nhuận HPG kỳ này bao nhiêu?")
    assert worker.calls[0][0] == "interpret"


def test_abstention_keeps_ranked_candidates_separate_from_claim_citations(
    unified, monkeypatch,
):
    client, conversation, _, worker, _ = unified
    hits = [
        {"chunk_id": "c1_table-5", "page": 8, "content": "Một bảng liên quan."},
        {"chunk_id": "wrong_document", "page": 9, "content": "Other", "document_id": "elsewhere"},
    ]
    monkeypatch.setattr(worker, "answer", lambda *_: ok(
        document_id=DOC, result={"status": "ABSTAIN", "source_document_id": "owned", "top5": hits},
    ))
    response = ask(client, conversation, "Giá trị hợp lý trong thuyết minh HPG?").json()
    financial = response["financial"]
    assert financial["status"] == "insufficient_evidence"
    assert financial["citations"] == []
    assert financial["candidate_sources"] == [
        {"source_id": "c1_table-5", "page": 8, "quote": "Một bảng liên quan."},
    ]
    assert "candidate_pdf_available" not in financial
    assert "đoạn đã kiểm" in financial["answer"]
    history = client.get(f"/api/v1/conversations/{conversation}", headers=OWNER).json()
    saved = history["turns"][-1]["response"]["financial"]
    assert saved["candidate_sources"] == financial["candidate_sources"]


@pytest.mark.parametrize("failed_stage", ["interpret", "answer"])
def test_provider_failure_preserves_search_preview_and_retry_status(
    unified, monkeypatch, failed_stage,
):
    client, conversation, reports, worker, _ = unified

    class Lookup:
        def find(self, *_):
            return None

        def dates(self, *_):
            return []

        def pair(self, *_):
            return None

        def registered_pdf(self, doc):
            assert doc["document_id"] == DOC
            return {"path": "test.pdf"}

        def source(self, row):
            assert row["path"] == "test.pdf"
            return {"page": row["page"], "boxes": [], "context_boxes": [], "png_base64": None}

    def interpret(*_):
        worker.calls.append("interpret")
        if failed_stage == "answer":
            return ok(action="SEARCH", document_id=DOC, session_id="session", revision=1)
        return {"http_status": 503, "payload": {}}

    def answer(*_):
        worker.calls.append("answer")
        return {"http_status": 503, "payload": {}}

    def search(document, question, max_results):
        worker.calls.append(("search", document, question, max_results))
        return ok(document_id=document, result={"source_document_id": "owned", "top5": [
            {"chunk_id": "c1_table-5", "document_id": document, "source_document_id": "owned",
             "page": 8, "content": "Đoạn liên quan."},
        ]})

    monkeypatch.setattr(reports, "_exact", Lookup())
    monkeypatch.setattr(worker, "interpret", interpret)
    monkeypatch.setattr(worker, "answer", answer)
    monkeypatch.setattr(worker, "search", search, raising=False)
    question = "Giá trị hợp lý trong thuyết minh HPG?"
    response = ask(client, conversation, question).json()
    financial = response["financial"]
    assert response["status"] == "partial" and financial["status"] == "temporarily_unavailable"
    assert financial["citations"] == [] and financial["candidate_pdf_available"] is True
    expected = ["interpret", "answer"] if failed_stage == "answer" else ["interpret"]
    assert worker.calls == [*expected, ("search", DOC, question, 5)]
    url = f"{REPORTS}/questions/{financial['turn_id']}/sources/c1_table-5"
    params = {"conversation_id": conversation, "revision": financial["revision"]}
    assert client.get(url, headers=OWNER, params=params).json()["page"] == 8
    assert client.get(url, headers=OTHER, params=params).status_code == 404


@pytest.mark.parametrize("channel", ["web", "telegram"])
def test_owned_history_citation_and_replay_stay_out_of_public_traces(unified, channel):
    client, conversation, _, worker, ordinary = unified
    assert client.get(REPORTS, headers=OWNER).json()["unified_chat_enabled"] is True
    pending = ask(
        client, conversation, "Tổng tài sản là bao nhiêu?", channel=channel,
    ).json()["financial"]
    assert pending["status"] == "clarify" and pending["document_id"] is None
    assert not worker.calls
    pending = ask(client, conversation, "HPG", channel=channel).json()["financial"]
    assert pending["status"] == "clarify" and pending["revision"] == 2
    choice = _request(
        "Cuối kỳ", conversation, str(uuid4()), channel=channel,
        options={"financial_followup": {
            "turn_id": pending["turn_id"], "revision": 2, "option_id": "period",
        }},
    )
    stream = client.post(f"{CHAT}/stream", headers=OWNER, json=choice)
    assert stream.headers["cache-control"] == "private, no-store, no-transform"
    events = [json.loads(line.removeprefix("data: ")) for line in stream.text.splitlines()
              if line.startswith("data: ")]
    assert [event.get("state") for event in events[:-1]] == [
        "running", "running", "running", "completed",
    ]
    result = events[-1]
    draft = result["financial"]
    assert draft["status"] == "draft" and draft["revision"] == 3
    assert draft["citations"][0]["source_id"] == CELL
    calls = list(worker.calls)
    assert client.post(CHAT, headers=OWNER, json=choice).json() == result
    assert worker.calls == calls and not ordinary

    path = f"{REPORTS}/questions/{draft['turn_id']}"
    source = f"{path}/sources/{CELL}"
    params = {"conversation_id": conversation, "revision": 3}
    assert client.get(source, headers=OWNER, params=params).json()["page"] == 7
    assert client.get(f"{path}/pdf", headers=OWNER, params=params).content.startswith(b"%PDF-")
    assert client.get(source, headers=OWNER).status_code == 404
    assert client.get(source, headers=OWNER, params={**params, "revision": 2}).status_code == 404
    other_conversation = _new_conversation(client, OWNER["X-Conversation-Key"])["id"]
    for url in (source, f"{path}/pdf"):
        assert client.get(url, headers=OTHER, params=params).status_code == 404
        assert client.get(url, headers=OWNER, params={
            **params, "conversation_id": other_conversation,
        }).status_code == 404
    trace = result["trace_id"]
    for route in (f"{CHAT}/traces", f"{CHAT}/evidence", "/api/v1/traces", "/api/v1/evidence"):
        assert client.get(f"{route}/{trace}").status_code == 404
    history = f"/api/v1/conversations/{conversation}"
    assert client.get(history, headers=OTHER).status_code == 404
    assert draft["answer"] in client.get(history, headers=OWNER).text


def test_market_and_news_skip_worker_even_with_pending_clarification(unified, monkeypatch):
    client, conversation, reports, worker, ordinary = unified
    for question in ("Giá HPG hôm nay?", "Tin HPG hôm nay?"):
        pending = ask(client, conversation, "Tổng tài sản là bao nhiêu?").json()["financial"]
        assert pending["status"] == "clarify"
        assert "financial" not in ask(client, conversation, question).json()
    assert [item.question for item in ordinary] == ["Giá HPG hôm nay?", "Tin HPG hôm nay?"]
    assert not worker.calls

    def unavailable(*_args):
        raise ReportError(503, "worker failed")

    monkeypatch.setattr(reports, "ask", unavailable)
    unavailable_result = ask(client, conversation, "Tổng tài sản HPG cuối kỳ?")
    assert unavailable_result.status_code == 200
    assert unavailable_result.json()["financial"]["status"] == "temporarily_unavailable"
    assert ask(client, conversation, "Giá HPG hôm nay?").status_code == 200
    assert ask(client, conversation, "Tin HPG hôm nay?").status_code == 200
    assert ask(
        client, conversation, "Tổng tài sản HPG cuối kỳ?", channel="telegram",
    ).json()["financial"]["status"] == "temporarily_unavailable"
    for question in ("Giá HPG hôm nay?", "Tin HPG hôm nay?"):
        assert "financial" not in ask(client, conversation, question, channel="telegram").json()
    reports.settings.financial_reports_unified_chat_enabled = False
    for channel in ("web", "telegram"):
        assert "financial" not in ask(
            client, conversation, "Tổng tài sản HPG cuối kỳ?", channel=channel,
        ).json()


@pytest.mark.parametrize("first_status", ["draft", "insufficient_evidence"])
def test_same_period_last_year_keeps_the_confirmed_financial_session(
    unified, monkeypatch, first_status,
):
    client, conversation, _, worker, ordinary = unified
    if first_status == "insufficient_evidence":
        monkeypatch.setattr(worker, "answer", lambda *_: ok(
            document_id=DOC, result={"status": "ABSTAIN"},
        ))
    first = ask(client, conversation, "Lợi nhuận trước thuế HPG sáu tháng đầu năm 2025?")
    assert first.json()["financial"]["status"] == first_status
    followup = ask(client, conversation, "Còn cùng kỳ năm trước?")
    assert followup.json()["financial"]["status"] == first_status
    assert any(call == ("interpret", DOC, "Còn cùng kỳ năm trước?", "internal-session")
               for call in worker.calls)
    assert not ordinary


def test_inline_text_resolves_only_the_referenced_pending_turn(unified):
    client, conversation, _, worker, ordinary = unified
    pending = ask(client, conversation, "Tổng tài sản là bao nhiêu?").json()["financial"]
    options = {"financial_followup": {"turn_id": pending["turn_id"], "revision": 1}}
    other = _new_conversation(client, OWNER["X-Conversation-Key"])["id"]
    assert ask(client, other, "HPG", options=options).status_code == 409
    assert not worker.calls

    clarified = ask(client, conversation, "HPG", options=options).json()["financial"]
    assert clarified["turn_id"] == pending["turn_id"]
    assert clarified["revision"] == 2
    assert worker.calls[0][2] == "Tổng tài sản là bao nhiêu?\nHPG"
    assert ask(client, conversation, "ACB", options=options).status_code == 409
    assert not ordinary


def test_company_clarification_finds_verified_periods_even_when_worker_is_busy(
    unified, exact, monkeypatch,
):
    client, conversation, reports, worker, ordinary = unified
    lookup, doc, row, _ = exact
    lookup.documents["report"]["rows"].append({**row, "day": "2025-01-01", "source_id": "opening"})
    monkeypatch.setattr(reports, "catalog", lambda: {
        "documents": [{**doc, "status": "ready", "period": "6 tháng 2025"}],
    })
    monkeypatch.setattr(reports, "_exact", lookup)
    assert ask(client, conversation, "Giá HPG hôm nay?").status_code == 200
    company = ask(client, conversation, "tổng tài sản SH").json()["financial"]
    assert company["status"] == "clarify" and company["document_id"] is None

    def options(turn, option_id=None):
        followup = {"turn_id": turn["turn_id"], "revision": turn["revision"]}
        if option_id:
            followup["option_id"] = option_id
        return {"financial_followup": followup}

    with reports._work:
        period = ask(client, conversation, "shs", options=options(company)).json()["financial"]
        assert period["turn_id"] == company["turn_id"] and period["revision"] == 2
        assert [item["label"] for item in period["options"]] == ["Tại 30/06/2025", "Tại 01/01/2025"]
        assert not period["citations"]
        corrected = ask(client, conversation, "31/12/2024", options=options(period))
        corrected = corrected.json()["financial"]
        assert corrected["status"] == "clarify" and "chưa xác minh" in corrected["answer"]
        draft = ask(client, conversation, "Tại 30/06/2025", options=options(corrected, "date-0"))
        draft = draft.json()["financial"]
        assert draft["status"] == "draft" and draft["revision"] == 4
        assert draft["citations"][0]["source_id"] == row["source_id"]
    assert len(ordinary) == 1 and not worker.calls


def test_main_composer_starts_a_new_question_while_clarification_is_pending(unified):
    client, conversation, _, worker, ordinary = unified
    pending = ask(client, conversation, "Tổng tài sản là bao nhiêu?").json()["financial"]
    assert pending["status"] == "clarify"
    new_question = ask(client, conversation, "HPG", options={"financial_new_question": True})
    assert new_question.status_code == 200 and "financial" not in new_question.json()
    assert len(ordinary) == 1 and not worker.calls


def test_mixed_question_requests_separate_turns_without_calling_either_service(unified):
    client, conversation, _, worker, ordinary = unified
    response = ask(client, conversation, "Giá HPG và tổng tài sản HPG?").json()["financial"]
    assert response["status"] == "insufficient_evidence"
    assert "tách" in response["answer"]
    assert not ordinary and not worker.calls


def test_busy_message_survives_restoring_chat_history(unified, monkeypatch):
    client, conversation, reports, _, _ = unified

    def busy(*_args):
        raise ReportError(429, "FINANCIAL_REPORT_WORKER_BUSY")

    monkeypatch.setattr(reports, "ask", busy)
    request = _request("Tổng tài sản HPG cuối kỳ?", conversation, str(uuid4()))
    stream = client.post(f"{CHAT}/stream", headers=OWNER, json=request)
    terminal = json.loads(stream.text.strip().splitlines()[-1].removeprefix("data: "))
    assert "event: result" in stream.text and terminal["status"] == "partial"
    assert "đang hoàn tất một lượt" in terminal["answer"]
    assert terminal["financial"]["status"] == "temporarily_unavailable"
    assert not terminal["claims"] and not terminal["financial"]["citations"]
    history = client.get(f"/api/v1/conversations/{conversation}", headers=OWNER).json()
    assert history["turns"][-1]["status"] == "partial"
    assert history["turns"][-1]["response"] == terminal


def test_temporary_clarification_failure_can_retry_the_same_choice(unified, monkeypatch):
    client, conversation, reports, worker, _ = unified
    pending = ask(client, conversation, "Tổng tài sản là bao nhiêu?").json()["financial"]
    pending = ask(client, conversation, "HPG").json()["financial"]
    option = {"turn_id": pending["turn_id"], "revision": pending["revision"], "option_id": "period"}
    options = {"financial_followup": option}

    # Hold the worker beyond a short chat deadline, then retry after it is free.
    reports.settings.financial_reports_answer_wait_seconds = 0.25
    with reports._work:
        failure = ask(client, conversation, "Cuối kỳ", options=options).json()
    assert failure["status"] == "partial"
    assert failure["financial"]["retry_followup"] == option
    assert [call[0] for call in worker.calls] == ["interpret"]

    answer = ask(client, conversation, "Cuối kỳ", options=options).json()["financial"]
    assert answer["status"] == "draft" and answer["turn_id"] == pending["turn_id"]
    assert [call[0] for call in worker.calls] == ["interpret", "resolve", "answer"]
    stale = ask(client, conversation, "Cuối kỳ", options=options)
    assert stale.status_code == 409


def test_bound_provider_failure_points_to_original_question(unified, monkeypatch):
    client, conversation, reports, _, _ = unified
    original = ask(client, conversation, "Tổng tài sản là bao nhiêu?").json()["financial"]
    pending = ask(client, conversation, "HPG").json()["financial"]
    assert original["turn_id"] == pending["turn_id"] and pending["document_id"] == DOC

    def unavailable(*_args):
        raise ReportError(503, "internal diagnostic")

    monkeypatch.setattr(reports, "clarify", unavailable)
    response = ask(client, conversation, "Cuối kỳ", options={"financial_followup": {
        "turn_id": pending["turn_id"], "revision": pending["revision"], "option_id": "period",
    }})
    financial = response.json()["financial"]
    assert response.status_code == 200 and financial["status"] == "temporarily_unavailable"
    assert financial["restart_from_turn_id"] == original["turn_id"]
    assert "retry_followup" not in financial and "câu hỏi gốc" in financial["answer"]
    assert "internal diagnostic" not in response.text


def test_temporary_financial_result_is_skipped_for_ordinary_followup(unified, monkeypatch):
    client, conversation, reports, _, ordinary = unified
    assert ask(client, conversation, "Giá HPG hôm nay?").status_code == 200

    def unavailable(*_args):
        raise ReportError(503, "provider unavailable")

    monkeypatch.setattr(reports, "ask", unavailable)
    assert ask(client, conversation, "Tổng tài sản ACB cuối kỳ?").json()["status"] == "partial"
    assert ask(client, conversation, "Còn hôm qua?").status_code == 200
    assert len(ordinary) == 2 and ordinary[-1].context.ticker == "HPG"


def test_deadline_ends_wait_without_waiting_for_worker_or_affecting_market(unified, monkeypatch):
    client, conversation, reports, _, ordinary = unified
    entered, release = Event(), Event()
    reports.settings.financial_reports_answer_wait_seconds = 0.05

    def slow(*_args):
        entered.set()
        release.wait(5)
        raise ReportError(503, "FINANCIAL_REPORT_WORKER_UNAVAILABLE")

    monkeypatch.setattr(reports, "ask", slow)
    try:
        result = ask(client, conversation, "Tổng tài sản HPG cuối kỳ?")
        assert entered.is_set() and result.status_code == 200
        assert result.json()["financial"]["status"] == "temporarily_unavailable"
        history = client.get(f"/api/v1/conversations/{conversation}", headers=OWNER).json()
        assert history["turns"][-1]["response"] == result.json()
        assert ask(client, conversation, "Giá HPG hôm nay?").status_code == 200
        assert len(ordinary) == 1
    finally:
        release.set()


def test_timeout_during_interpretation_does_not_start_an_answer(unified, monkeypatch):
    client, conversation, reports, worker, _ = unified
    entered, release = Event(), Event()
    reports.settings.financial_reports_answer_wait_seconds = 0.1
    interpret = worker.interpret

    def slow(*args):
        entered.set()
        assert release.wait(5)
        return interpret(*args)

    monkeypatch.setattr(worker, "interpret", slow)
    try:
        result = ask(client, conversation, "Tổng tài sản HPG cuối kỳ?")
        assert entered.is_set() and result.status_code == 200
        assert "hết thời gian chờ" in result.json()["answer"]
        busy = ask(client, conversation, "Tổng tài sản HPG cuối kỳ?").json()
        assert busy["financial"]["status"] == "temporarily_unavailable"
        assert "đang hoàn tất" in busy["answer"]
    finally:
        release.set()
        reports.close()
    assert [call[0] for call in worker.calls] == ["interpret", "close"]


def test_selected_primary_date_uses_verified_cell_without_worker_resolve(unified, monkeypatch):
    client, conversation, reports, worker, _ = unified
    question = ("Theo bảng cân đối kế toán của HPG, dòng Tổng tài sản "
                "là bao nhiêu đồng?")

    class Lookup:
        def pair(self, _text, _document):
            return None

        def dates(self, _text, _document):
            return []

        def find(self, text, document, confirmed_date):
            assert text == question and document["document_id"] == DOC
            if not confirmed_date:
                return None
            assert confirmed_date == "30/06/2025"
            return {"answer": "Tổng tài sản", "citation": {"source_id": CELL}}

    def interpret(document, text, _context):
        return ok(
            action="CLARIFY", document_id=document, original_question=text,
            session_id="private-session", revision=1, clarification_target="primary_period",
            intent_confirmation={"fields": ["period"]},
            prompt="Bạn muốn xem kỳ nào?",
            options=[{"id": "verified-date", "label": "Tại 30/06/2025"}],
        )

    monkeypatch.setattr(worker, "interpret", interpret)
    monkeypatch.setattr(reports, "_exact", Lookup())
    pending = ask(client, conversation, question).json()["financial"]
    assert pending["status"] == "clarify"
    choice = {"turn_id": pending["turn_id"], "revision": 1, "option_id": "verified-date"}
    reply = ask(client, conversation, "Tại 30/06/2025", options={"financial_followup": choice})
    answer = reply.json()["financial"]
    assert answer["status"] == "draft" and answer["revision"] == 2
    assert answer["turn_id"] == pending["turn_id"] and not worker.calls


@pytest.mark.parametrize("reply", ["31/12/2025", "2025-12-31", "nào cũng được", "kỳ mới nhất"])
def test_bare_report_edition_reply_preserves_scope_in_main_composer(unified, monkeypatch, reply):
    client, conversation, reports, worker, _ = unified
    question = "Tổng tài sản hợp nhất TCB"
    catalog = reports.catalog()
    template = catalog["documents"][0]
    for doc_id, scope, period, day in (
        ("tcb-annual", "hợp nhất", "năm 2025", "2025-12-31"),
        ("tcb-q2", "hợp nhất", "quý 2 2025", "2025-06-30"),
        ("tcb-separate", "riêng", "quý 1 2026", "2026-03-31"),
    ):
        catalog["documents"].append(dict(
            template, document_id=doc_id, ticker="TCB",
            period=f"Báo cáo {scope} {period}", period_end=day,
        ))
    monkeypatch.setattr(reports, "catalog", lambda: catalog)

    class Lookup:
        def find(self, text, document, confirmed_date):
            assert (text, document["document_id"], confirmed_date) == (
                question, "tcb-annual", "31/12/2025",
            )
            return {"answer": "Tổng tài sản TCB tại 31/12/2025", "citation": {"source_id": CELL}}

    monkeypatch.setattr(reports, "_exact", Lookup())
    options = {"financial_new_question": True}
    pending = ask(client, conversation, question, options=options).json()["financial"]
    assert pending["status"] == "clarify" and "phạm vi" not in pending["answer"]
    answer = ask(client, conversation, reply, options=options).json()["financial"]
    assert answer["status"] == "draft" and answer["document_id"] == "tcb-annual"
    assert answer["turn_id"] == pending["turn_id"] and answer["revision"] == 2
    assert not worker.calls


def test_ai_reads_delegation_reply_and_writes_grounded_answer(unified, exact, monkeypatch):
    client, conversation, reports, worker, _ = unified
    lookup, source_doc, _, _ = exact
    reports.settings.financial_reports_ai_dialogue_enabled = True
    monkeypatch.setattr(reports, "_exact", lookup)
    doc = dict(source_doc, status="ready", period="Báo cáo 6 tháng 2025")
    monkeypatch.setattr(reports, "catalog", lambda: {"documents": [doc]})
    calls = []

    def interpret(_settings, dialogue, _documents, _selected, *, timeout):
        calls.append(dialogue)
        if len(dialogue) == 1:
            return financial_ai_dialogue.ReportIntent(
                action="clarify", message="Bạn hỏi báo cáo của công ty nào?",
            )
        assert dialogue[-1]["text"] == "SHS, cái nào cũng được"
        return financial_ai_dialogue.ReportIntent(
            action="lookup", ticker="SHS", metric="Tổng tài sản",
        )

    def write_answer(_settings, _dialogue, facts, _passages, *, timeout):
        assert facts["amount"] == "17.333.232.799.014"
        return "Theo báo cáo SHS tại 30/06/2025, tổng tài sản đạt 17.333.232.799.014 đồng."

    monkeypatch.setattr(financial_ai_dialogue, "interpret", interpret)
    monkeypatch.setattr(financial_ai_dialogue, "write_answer", write_answer)
    monkeypatch.setattr(reports, "_registered_passages", lambda *_args: [{"page": 9}])
    options = {"financial_new_question": True}
    pending = ask(client, conversation, "Tổng tài sản bao nhiêu?", options=options).json()
    assert pending["financial"]["clarification_kind"] == "ai_report_dialogue"
    result = ask(client, conversation, "SHS, cái nào cũng được", options=options).json()
    financial = result["financial"]
    assert financial["status"] == "draft" and financial["citations"][0]["page"] == 9
    assert financial["ai_processing"]["answer"] == "gemini"
    assert financial["turn_id"] == pending["financial"]["turn_id"]
    assert len(calls) == 2 and not worker.calls


def test_verified_period_options_do_not_need_worker_interpretation(unified, monkeypatch):
    client, conversation, reports, worker, _ = unified

    class Lookup:
        def pair(self, _text, _document):
            return None

        def dates(self, _text, _document):
            return ["30/06/2025", "31/12/2024"]

        def find(self, _text, _document, confirmed_date):
            if confirmed_date == "31/12/2024":
                return {"answer": "Tổng tài sản tại 31/12/2024", "citation": {"source_id": CELL}}
            return None

    monkeypatch.setattr(reports, "_exact", Lookup())
    pending = ask(client, conversation, "Tổng tài sản HPG?").json()["financial"]
    assert pending["status"] == "clarify"
    assert [option["label"] for option in pending["options"]] == [
        "Tại 30/06/2025", "Tại 31/12/2024",
    ]
    followup = {"turn_id": pending["turn_id"], "revision": 1, "option_id": "date-1"}
    with reports._work:
        options = {"financial_followup": followup}
        reply = ask(client, conversation, "Tại 31/12/2024", options=options)
    answer = reply.json()["financial"]
    assert answer["status"] == "draft" and answer["revision"] == 2
    assert answer["turn_id"] == pending["turn_id"] and not worker.calls


def test_chat_waits_for_busy_worker_within_financial_budget(unified):
    import time
    from app.integrations.financial_reports import report_wait

    _, _, reports, _, _ = unified
    token = report_wait.set((time.monotonic() + 1, Event()))
    reports._work.acquire()
    from threading import Timer
    release = Timer(0.04, reports._work.release)
    release.start()
    try:
        with reports._operation():
            assert reports._work.locked()
    finally:
        report_wait.reset(token)
        release.join()
    assert not reports._work.locked()
