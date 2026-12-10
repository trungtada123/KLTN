import asyncio
import json
from time import monotonic
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from app.contexts.query.application.financial_accounting_intent import bind_explicit_accounting_question
from app.contexts.query.application.financial_disclosure_aspects import (
    apply_verified_inventory_policy,
    requested_disclosure_aspects,
)
from app.contexts.query.application.financial_disclosure_summary import (
    compose_financial_disclosures,
)
from app.contexts.query.application import financial_disclosure_summary as summary

PASSAGE = "Tài sản và nợ phải trả được quy đổi theo tỷ giá giao dịch thực tế cuối kỳ."
INVENTORY_SCENARIO = (
    "Theo thuyết minh hợp nhất nửa đầu 2026, nếu AAA nhập xăng cùng loại hai lần với giá khác nhau rồi bán một phần "
    "thì lấy giá lô nào trước? Nếu cuối kỳ có bằng chứng giá trị thuần có thể thực hiện được thấp hơn giá gốc thì "
    "công ty xử lý ra sao? Nếu món bán là xe bồn thì cách tính giá có đổi không?"
)


def report():
    public = {
        "answer": f"Báo cáo ghi nguyên văn.\n\n{PASSAGE}",
        "turn_id": "source-turn", "document_id": "report-1", "revision": 1, "status": "draft",
        "report_title": "Báo cáo hợp nhất 2026",
        "citations": [{"source_id": "original-source-id", "page": 15, "quote": PASSAGE}],
    }
    return public, {"task_id": "read", "service": "financial", "status": "complete",
                    "answer": public["answer"], "financial": public}


def gateway(text, ref="P1", quote="theo tỷ giá giao dịch thực tế cuối kỳ"):
    draft = {"answers": [{"id": "read", "points": [{
        "text": text, "evidence": [{"ref": ref, "quote": quote}],
    }]}]}
    return SimpleNamespace(_allow=Mock(), _generate=AsyncMock(return_value=json.dumps(draft)))


def test_inventory_hypothetical_pins_the_named_consolidated_half_year():
    context = {"documents": [
        {"id": identity, "ticker": "AAA", "scope": scope, "title": title, "edition_end": end}
        for identity, scope, title, end in (
            ("group-h1", "consolidated", "Báo cáo hợp nhất 6 tháng 2026", "2026-06-30"),
            ("group-q3", "consolidated", "Báo cáo hợp nhất quý 3 2026", "2026-09-30"),
            ("own-h1", "separate", "Báo cáo riêng 6 tháng 2026", "2026-06-30"),
        )
    ]}
    [task] = bind_explicit_accounting_question(INVENTORY_SCENARIO, context).tasks
    assert task.operation == "narrative" and task.constraints.document_id == "group-h1"
    assert [task.time_scope.start.isoformat(), task.time_scope.end.isoformat()] == ["2026-01-01", "2026-06-30"]
    assert bind_explicit_accounting_question(INVENTORY_SCENARIO + " Nợ ngắn hạn là bao nhiêu?", context) is None


@pytest.mark.parametrize(("question", "labels"), [
    (
        "Theo bảng cân đối kế toán riêng của AAA, tại 30/06/2025 cộng các khoản tương đương tiền (mã 112)"
        " với đầu tư nắm giữ đến ngày đáo hạn ngắn hạn (mã 123) được bao nhiêu đồng?"
        " Cho tôi xem hai số dùng để tính.",
        ["các khoản tương đương tiền", "đầu tư nắm giữ đến ngày đáo hạn ngắn hạn"],
    ),
    (
        "Dùng bảng cân đối kế toán riêng AAA tại 30/06/2025, tính tổng dòng 112 (Các khoản tương đương tiền)"
        " và dòng 123 (Đầu tư tài chính ngắn hạn). Ghi hai toán hạng và kết quả bằng đồng.",
        ["Các khoản tương đương tiền", "Đầu tư tài chính ngắn hạn"],
    ),
])
def test_explicit_balance_sheet_addition_binds_two_distinct_row_codes(question, labels):
    context = {"documents": [
        {"id": identity, "ticker": "AAA", "scope": scope, "title": title, "edition_end": end}
        for identity, scope, title, end in (
            ("own-h1", "separate", "Báo cáo riêng 6 tháng 2025", "2025-06-30"),
            ("own-q3", "separate", "Báo cáo riêng quý 3 2025", "2025-09-30"),
            ("group-h1", "consolidated", "Báo cáo hợp nhất 6 tháng 2025", "2025-06-30"),
        )
    ]}
    [task] = bind_explicit_accounting_question(question, context).tasks
    assert task.constraints.document_id == "own-h1"
    assert task.constraints.table == "statement_of_financial_position"
    assert task.operation == "calculate" and task.expression.result_unit == "vnd"
    assert [(item.row_code, item.metric) for item in task.expression.inputs] == list(zip(["112", "123"], labels))
    assert all(item.time_scope.date.isoformat() == "2025-06-30" for item in task.expression.inputs)
    [step] = task.expression.steps
    assert step.op == "add" and step.args == ["left", "right"]

    assert bind_explicit_accounting_question(question, {
        **context, "selected_report": {"document_id": "group-h1"},
    }) is None
    for changed in (
        question.replace("123", "112"),
        question.replace("30/06/2025", "31/02/2025"),
        question.replace("30/06/2025", "31/12/2025"),
        question.replace("đồng", "USD"),
        question.replace("AAA", "AAA và BBB"),
        question.replace("cộng", "trừ").replace("tính tổng", "tính chênh lệch"),
        question + " Rồi so với kỳ trước.",
        question.replace("(mã 123)", "(mã 123) và thuế").replace("ngắn hạn).", "ngắn hạn) và thuế."),
    ):
        assert bind_explicit_accounting_question(changed, context) is None


def test_inventory_policy_requires_evidence_that_net_realisable_value_is_lower():
    quote = (
        "Giá trị hàng tồn kho đối với xe bồn theo phương pháp thực tế đích danh.\n"
        "Giá trị hàng tồn kho đối với xăng dầu được tính theo phương pháp nhập trước xuất trước.\n"
        "Dự phòng giảm giá hàng tồn kho được trích lập khi có bằng chứng tin cậy rằng "
        "giá trị thuần có thể thực hiện được không thấp hơn giá gốc."
    )
    assert apply_verified_inventory_policy(INVENTORY_SCENARIO, [quote]) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("turn_seconds", "expected"), [(60, 24), (12, 12)])
async def test_disclosure_timeout_uses_provider_budget_without_exceeding_turn(monkeypatch, turn_seconds, expected):
    public, section = report()
    transport = gateway("Doanh nghiệp dùng tỷ giá thực tế cuối kỳ để đổi các khoản tài sản và nợ.")
    reports = SimpleNamespace(settings=object(), verified_disclosure_excerpts=Mock(return_value=public["citations"]))
    timeout = Mock(wraps=asyncio.timeout)
    monkeypatch.setattr(summary.asyncio, "timeout", timeout)
    monkeypatch.setattr(summary, "monotonic", lambda: 100.0)

    assert await compose_financial_disclosures(
        "Đổi các khoản tài sản thế nào?", [section], reports, "owner", transport,
        user_id="guest", deadline=100 + turn_seconds, request_timeout_seconds=24,
    )
    timeout.assert_called_once_with(expected)
    assert section["financial"]["ai_processing"]["answer"] == "gemini"


@pytest.mark.asyncio
@pytest.mark.parametrize("with_vehicle_policy", [True, False])
async def test_inventory_application_checks_each_aspect_on_ai_failure(with_vehicle_policy):
    pricing = "Giá trị hàng tồn kho đối với xăng dầu được tính theo phương pháp nhập trước xuất trước."
    if with_vehicle_policy:
        pricing = "Giá trị hàng tồn kho đối với xe bồn theo phương pháp thực tế đích danh.\n" + pricing
    quote = pricing + ("\nDự phòng giảm giá hàng tồn kho được trích lập khi có bằng chứng tin cậy về sự suy giảm "
                      "của giá trị thuần có thể thực hiện được so với giá gốc của hàng tồn kho.")
    public, section = report()
    public["citations"] = [{"source_id": "inventory", "page": 14, "quote": quote}]
    reports = SimpleNamespace(settings=object(), verified_disclosure_excerpts=Mock(return_value=public["citations"]))
    transport = SimpleNamespace(_allow=Mock(), _generate=AsyncMock(side_effect=TimeoutError))
    assert await compose_financial_disclosures(
        INVENTORY_SCENARIO, [section], reports, "owner", transport, user_id="guest", deadline=monotonic() + 5,
    )
    transport._generate.assert_awaited_once()
    assert section["financial"]["citations"] == public["citations"]
    if with_vehicle_policy:
        assert section["status"] == "complete"
        assert all(term in section["answer"] for term in ("lô nhập trước", "giá thực tế đích danh", "thấp hơn giá gốc"))
    else:
        assert section["status"] == "partial" and "giá thực tế đích danh" not in section["answer"]


@pytest.mark.asyncio
async def test_inventory_cost_policy_does_not_imply_physical_dispatch_order():
    quote = (
        "Giá trị hàng tồn kho đối với xe bồn theo phương pháp thực tế đích danh.\n"
        "Giá trị hàng tồn kho đối với xăng dầu được tính theo phương pháp nhập trước xuất trước.\n"
        "Dự phòng giảm giá hàng tồn kho được trích lập khi có bằng chứng tin cậy rằng "
        "giá trị thuần có thể thực hiện được thấp hơn giá gốc."
    )
    public, section = report()
    public["citations"] = [{"source_id": "inventory", "page": 14, "quote": quote}]
    public["request_context"] = {"disclosure_required_sources": {
        aspect.label: ["inventory"] for aspect in requested_disclosure_aspects(INVENTORY_SCENARIO)
    }}
    reports = SimpleNamespace(settings=object(), verified_disclosure_excerpts=Mock(return_value=public["citations"]))
    transport = gateway(
        "Với xăng dầu, dùng phương pháp nhập trước xuất trước, nghĩa là lô hàng nhập vào trước sẽ được xuất bán trước.",
        quote="xăng dầu được tính theo phương pháp nhập trước xuất trước",
    )

    await compose_financial_disclosures(
        INVENTORY_SCENARIO, [section], reports, "owner", transport, user_id="guest", deadline=monotonic() + 5,
    )

    assert section["status"] == "complete"
    assert "tính giá xuất kho xăng dầu" in section["answer"]
    assert "sẽ được xuất bán trước" not in section["answer"]
    assert "thứ tự bán hàng thực tế" in section["financial"]["request_context"]["summary_failure"]
    assert section["financial"]["citations"] == public["citations"]


@pytest.mark.asyncio
async def test_verified_disclosure_is_synthesized_without_replacing_the_owner_bound_source():
    public, section = report()
    answer = "Doanh nghiệp dùng tỷ giá thực tế cuối kỳ để đổi các khoản tài sản và nợ."
    transport = gateway(answer)
    reports = SimpleNamespace(settings=object(), verified_disclosure_excerpts=Mock(
        return_value=public["citations"],
    ))
    assert await compose_financial_disclosures(
        "Đổi các khoản tài sản thế nào?", [section], reports, "owner", transport,
        user_id="guest", deadline=monotonic() + 10,
    )
    assert section["answer"] == answer
    assert section["financial"]["answer"] == answer
    assert section["financial"]["citations"] == public["citations"]
    assert section["financial"]["turn_id"] == public["turn_id"]
    assert public["answer"].startswith("Báo cáo ghi nguyên văn.")
    assert section["financial"]["request_context"]["summary_source_ids"] == [
        "original-source-id",
    ]
    assert section["financial"]["request_context"]["summary_point_sources"] == [["original-source-id"]]
    reports.verified_disclosure_excerpts.assert_called_once_with("owner", public)
    prompt = transport._generate.await_args.args[0]
    assert PASSAGE in prompt
    assert "original-source-id" not in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("text,ref,quote", [
    ("Doanh nghiệp dùng tỷ giá thực tế cuối kỳ.", "P2", "theo tỷ giá giao dịch thực tế cuối kỳ"),
    ("Doanh nghiệp dùng tỷ giá thực tế cuối kỳ.", "P1", "theo tỷ giá giao dịch tại ngày mua"),
    ("Tỷ giá cuối kỳ tăng 15% so với tỷ giá trước.", "P1", "theo tỷ giá giao dịch thực tế cuối kỳ"),
])
async def test_summary_keeps_source_when_citation_or_number_is_unverified(text, ref, quote):
    public, section = report()
    reports = SimpleNamespace(settings=object(), verified_disclosure_excerpts=Mock(
        return_value=public["citations"],
    ))
    assert await compose_financial_disclosures(
        "Đổi tài sản thế nào?", [section], reports, "owner", gateway(text, ref, quote),
        user_id="guest", deadline=monotonic() + 10,
    )
    assert section["status"] == "partial"
    assert section["financial_stop"] == "draft_unverified"
    assert section["financial"]["citations"] == public["citations"]
    assert "Báo cáo ghi nguyên văn" not in section["answer"]


@pytest.mark.asyncio
async def test_partial_narrative_keeps_the_missing_aspect_next_to_the_supported_answer():
    public, section = report()
    section["status"] = public["status"] = "partial"
    public["coverage"] = {"verified_parts": 1, "unverified_requested_parts": ["tỷ giá doanh thu"]}
    transport = gateway("Doanh nghiệp dùng tỷ giá thực tế cuối kỳ cho tài sản và nợ.")
    reports = SimpleNamespace(settings=object(), verified_disclosure_excerpts=Mock(
        return_value=public["citations"],
    ))
    assert await compose_financial_disclosures(
        "Cả tài sản và doanh thu dùng tỷ giá nào?", [section], reports, "owner", transport,
        user_id="guest", deadline=monotonic() + 10,
    )
    assert section["status"] == "partial"
    assert section["answer"].endswith("Nguồn hiện có chưa xác nhận được phần tỷ giá doanh thu.")


@pytest.mark.asyncio
async def test_summary_cannot_replace_depreciation_timing_with_end_of_capitalization():
    public, section = report()
    public["citations"] = [
        {"source_id": "borrowing", "page": 20,
         "quote": "Vốn hóa lãi vay kết thúc khi tài sản được đưa vào sử dụng."},
        {"source_id": "asset", "page": 18,
         "quote": "Khấu hao bắt đầu khi tài sản ở trạng thái sẵn sàng sử dụng."},
    ]
    public["request_context"] = {"disclosure_required_sources": {
        "thời điểm bắt đầu khấu hao": ["asset"],
    }}
    reports = SimpleNamespace(settings=object(), verified_disclosure_excerpts=Mock(
        return_value=public["citations"],
    ))
    query = "Vốn hóa lãi vay thế nào, và khi nào bắt đầu khấu hao?"
    incorrect = gateway("Vốn hóa kết thúc khi tài sản được đưa vào sử dụng.",
                        "P1", "tài sản được đưa vào sử dụng")
    rejected = section.copy()
    await compose_financial_disclosures(
        query, [rejected], reports, "owner", incorrect, user_id="guest", deadline=monotonic() + 10,
    )
    assert rejected["financial_stop"] == "draft_unverified"
    correct = gateway("Bắt đầu khấu hao khi tài sản đã sẵn sàng sử dụng.",
                      "P2", "ở trạng thái sẵn sàng sử dụng")
    assert await compose_financial_disclosures(
        query, [section], reports, "owner", correct, user_id="guest", deadline=monotonic() + 10,
    )
    assert section["financial"]["request_context"]["summary_source_ids"] == ["asset"]


@pytest.mark.asyncio
async def test_summary_cannot_omit_which_exchange_rate_applies_to_revenue():
    public, section = report()
    public["citations"].append({"source_id": "revenue", "page": 16, "quote": (
        "Doanh thu được quy đổi theo tỷ giá tại thời điểm phát sinh giao dịch."
    )})
    public["request_context"] = {
        "disclosure_required_sources": {"tỷ giá áp dụng cho doanh thu": ["revenue"]},
    }
    reports = SimpleNamespace(settings=object(), verified_disclosure_excerpts=Mock(
        return_value=public["citations"],
    ))
    query = "Có dùng cùng tỷ giá chuyển đổi cho tài sản và doanh thu không?"
    incorrect = gateway("Tài sản và doanh thu được trình bày theo những quy tắc khác nhau.",
                        "P2", "theo tỷ giá tại thời điểm phát sinh giao dịch")
    rejected = section.copy()
    await compose_financial_disclosures(
        query, [rejected], reports, "owner", incorrect, user_id="guest", deadline=monotonic() + 10,
    )
    assert rejected["financial_stop"] == "draft_unverified"
    correct = gateway("Doanh thu được quy đổi theo tỷ giá tại ngày giao dịch.",
                      "P2", "theo tỷ giá tại thời điểm phát sinh giao dịch")
    assert await compose_financial_disclosures(
        query, [section], reports, "owner", correct, user_id="guest", deadline=monotonic() + 10,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("answer", "synthesized"), [
    ("Khoản gửi giả định thuộc đầu tư tài chính ngắn hạn vì kỳ hạn gốc 5 tháng vượt 3 tháng, "
     "còn kỳ hạn còn lại 2 tháng nằm trong giới hạn 12 tháng.", True),
    ("Khoản gửi được xếp vào đầu tư tài chính ngắn hạn với lãi suất 5%/năm.", False),
    ("Khoản gửi được xếp vào đầu tư tài chính ngắn hạn với số tiền 2 tỷ đồng.", False),
    ("Khoản gửi có kỳ hạn gốc 7 tháng thuộc đầu tư tài chính ngắn hạn.", False),
    ("Kỳ hạn gốc trên 3 tháng và kỳ hạn còn lại không quá 12 tháng.", False),
])
async def test_hypothetical_terms_are_preserved_without_accepting_uncited_facts(answer, synthesized):
    public, section = report()
    rule = "Tiền gửi có kỳ hạn gốc trên 3 tháng và kỳ hạn còn lại không quá 12 tháng, lãi suất 5,7%/năm."
    public["citations"] = [
        {"source_id": "heading", "page": 21, "quote": "5. Các khoản đầu tư tài chính\na. Đầu tư tài chính ngắn hạn"},
        {"source_id": "term", "page": 21, "quote": rule},
    ]
    reports = SimpleNamespace(settings=object(), verified_disclosure_excerpts=Mock(
        return_value=public["citations"],
    ))
    response = {"answers": [{"id": "read", "points": [{"text": answer, "evidence": [
        {"ref": "P1", "quote": "Đầu tư tài chính ngắn hạn"},
        {"ref": "P2", "quote": "kỳ hạn gốc trên 3 tháng"},
    ]}]}]}
    transport = SimpleNamespace(_allow=Mock(), _generate=AsyncMock(return_value=json.dumps(response)))
    await compose_financial_disclosures(
        "Nếu khoản tiền gửi kỳ hạn gốc 5 tháng mà cuối kỳ còn 2 tháng thì xếp vào khoản nào?",
        [section], reports, "owner", transport, user_id="guest", deadline=monotonic() + 10,
    )
    assert (section["answer"] == answer) is synthesized
    assert section["status"] == ("complete" if synthesized else "partial")
    assert section["financial"]["citations"] == public["citations"]


@pytest.mark.asyncio
async def test_deposit_summary_cannot_ignore_the_remaining_term_requirement():
    public, section = report()
    public["citations"] = [
        {"source_id": "cash", "page": 21, "quote": "Tiền gửi có kỳ hạn gốc không quá 3 tháng là khoản tương đương tiền."},
        {"source_id": "investment", "page": 21,
         "quote": "Đầu tư tài chính ngắn hạn có kỳ hạn gốc trên 3 tháng và kỳ hạn còn lại không quá 12 tháng."},
    ]
    public["request_context"] = {"disclosure_required_sources": {
        "điều kiện xếp tiền gửi vào tương đương tiền": ["cash"],
        "điều kiện về kỳ hạn còn lại của đầu tư ngắn hạn": ["investment"],
    }}
    reports = SimpleNamespace(settings=object(), verified_disclosure_excerpts=Mock(
        return_value=public["citations"],
    ))
    await compose_financial_disclosures(
        "Nếu tiền gửi kỳ hạn gốc 5 tháng mà chỉ còn 2 tháng thì xếp vào tương đương tiền hay đầu tư ngắn hạn?",
        [section], reports, "owner", gateway(
            "Khoản gửi thuộc đầu tư ngắn hạn bất kể thời gian còn lại, vì kỳ hạn gốc vượt 3 tháng của tương đương tiền.",
            quote="kỳ hạn gốc không quá 3 tháng",
        ), user_id="guest", deadline=monotonic() + 10,
    )
    assert section["status"] == "partial"
    assert "bất kể" not in section["answer"]

    answer = "Khoản gửi giả định thuộc tương đương tiền vì kỳ hạn gốc đúng 3 tháng, trong giới hạn của báo cáo."
    boundary = {**section, "answer": public["answer"], "status": "complete", "financial": public}
    await compose_financial_disclosures(
        "Giả sử tiền gửi kỳ hạn gốc 3 tháng, còn 1 tháng thì xếp vào đâu?",
        [boundary], reports, "owner", gateway(answer, quote="kỳ hạn gốc không quá 3 tháng"),
        user_id="guest", deadline=monotonic() + 10,
    )
    assert boundary["status"] == "complete"
    assert boundary["answer"] == answer


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["deadline", "provider", "source"])
async def test_raw_disclosure_never_becomes_the_answer_when_ai_cannot_finish(failure):
    public, section = report()
    reports = SimpleNamespace(settings=object(), verified_disclosure_excerpts=Mock(
        return_value=[] if failure == "source" else public["citations"],
    ))
    transport = SimpleNamespace(_allow=Mock(), _generate=AsyncMock(side_effect=TimeoutError))
    assert await compose_financial_disclosures(
        "Đổi các khoản tài sản thế nào?", [section], reports, "owner", transport,
        user_id="guest", deadline=monotonic() + (0 if failure == "deadline" else 10),
    )
    assert section["status"] == "partial"
    assert section["financial"]["request_context"]["answer_path"] == "verified_passage_only"
    assert section["financial"]["citations"] == public["citations"]
    assert PASSAGE not in section["answer"]
    assert PASSAGE in public["answer"]


@pytest.mark.asyncio
async def test_disclosure_gets_one_correction_for_a_rejected_ai_answer():
    public, section = report()
    reports = SimpleNamespace(settings=object(), verified_disclosure_excerpts=Mock(
        return_value=public["citations"],
    ))
    answer = "Khi đổi tài sản và nợ, doanh nghiệp áp dụng tỷ giá thực tế tại thời điểm cuối kỳ."
    transport = gateway(answer)
    transport._generate.side_effect = ["{}", transport._generate.return_value]
    await compose_financial_disclosures(
        "Tài sản được quy đổi theo tỷ giá nào?", [section], reports, "owner", transport,
        user_id="guest", deadline=monotonic() + 10,
    )
    assert section["answer"] == answer
    assert section["status"] == "complete"
    assert transport._generate.await_count == 2
