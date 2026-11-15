import pytest
from app.integrations.financial_answer_parts import independent_lookup_parts
from test_financial_exact_lookup import exact as exact
from test_financial_reports import BASE, CELL, DOC, OTHER, OWNER, ok
from test_financial_reports import demo as demo

PARTIAL = "Tổng tài sản và số lượng nhân viên của SHS tại 30/06/2025 là bao nhiêu? Dẫn nguồn."


def test_independent_partial_publishes_only_the_pinned_asset(exact):
    lookup, doc, row, _ = exact
    parts = independent_lookup_parts(lookup, PARTIAL, doc)
    assert parts["missing"] == ["số lượng nhân viên"]
    assert [s["source_id"] for s in parts["sources"]] == [row["source_id"]]
    assert "17.333.232.799.014 đồng" in parts["answer"]
    assert "chưa thể kết luận báo cáo không công bố" in parts["answer"]


@pytest.mark.parametrize(
    "question",
    [
        PARTIAL.replace("30/06/2025", "31/12/2035"),
        PARTIAL.replace("30/06/2025", "31/06/2025"),
        PARTIAL.replace("tài sản", "hợp đồng ZZX"),
        PARTIAL.replace("là bao nhiêu?", "là bao nhiêu triệu đồng?"),
        PARTIAL + " Còn năm 2035?",
        "Tổng tài sản và nợ phải trả SHS tại 30/06/2025 chênh lệch bao nhiêu?",
        "Tổng tài sản SHS tại 30/06/2025 là bao nhiêu? Và số lượng nhân viên?",
    ],
)
def test_parts_never_drop_dates_units_second_questions_or_operations(exact, question):
    lookup, doc, _, _ = exact
    assert independent_lookup_parts(lookup, question, doc) is None


def test_whole_printed_metric_or_ambiguous_cell_is_not_salvaged_as_partial(exact):
    lookup, doc, row, _ = exact
    lookup.documents[doc["document_id"]]["rows"].append({**row, "source_id": "duplicate"})
    assert independent_lookup_parts(lookup, PARTIAL, doc) is None
    row.update(label="Tiền và các khoản tương đương tiền")
    lookup.documents[doc["document_id"]]["rows"] = [
        row,
        {**row, "label": "Tiền", "source_id": "cash"},
    ]
    query = "Tiền và các khoản tương đương tiền SHS tại 30/06/2025 là bao nhiêu triệu đồng?"
    assert independent_lookup_parts(lookup, query, doc) is None


def test_compound_metric_inside_list_is_not_replaced_with_its_smaller_component(exact):
    lookup, doc, row, _ = exact
    lookup.documents[doc["document_id"]]["rows"] = [
        row,
        {**row, "label": "Tiền", "source_id": "cash", "quote": "100"},
        {
            **row,
            "label": "Tiền và các khoản tương đương tiền",
            "source_id": "cash_equivalents",
            "quote": "300",
        },
    ]
    query = "Tiền và các khoản tương đương tiền và tổng tài sản SHS tại 30/06/2025 là bao nhiêu?"
    assert independent_lookup_parts(lookup, query, doc) is None


def test_partial_api_keeps_sources_private_and_does_not_call_model(demo, exact, monkeypatch):
    client, worker, _, _ = demo
    lookup, doc, _, pdf = exact
    service = client.app.state.financial_reports
    monkeypatch.setattr(service, "_exact", lookup)
    monkeypatch.setattr(
        service,
        "catalog",
        lambda: {"documents": [{**doc, "status": "ready", "period": "6 tháng 2025"}]},
    )
    result = client.post(
        BASE + "/questions",
        headers=OWNER,
        json={"document_id": doc["document_id"], "question": PARTIAL},
    ).json()
    assert result["status"] == "partial" and result["coverage"]["verified_parts"] == 1
    assert result["coverage"]["unverified_requested_parts"] == ["số lượng nhân viên"]
    path = BASE + "/questions/" + result["turn_id"]
    assert client.get(path + "/pdf", headers=OWNER).content == pdf.read_bytes()
    assert client.get(path + "/pdf", headers=OTHER).status_code == 404
    assert client.get(path, headers=OTHER).status_code == 404
    assert worker.calls == []


def test_typed_policy_partial_requires_supported_claims_and_hides_other_draft_text(
    demo, monkeypatch
):
    client, worker, _, _ = demo
    text = "Tiền gồm tiền mặt và tiền gửi ngân hàng."
    result = {
        "status": "ANSWER_DRAFT",
        "human_review_required": True,
        "answer_text": text + " Khoản chưa chứng minh là 987.654 đồng.",
        "citation_validation": {"valid": True},
        "citations": [
            {
                "source_id": CELL,
                "pdf_page": 7,
                "quote": "Tiền gồm tiền mặt và tiền gửi ngân hàng.",
                "claim_text": text,
            }
        ],
        "answer_coverage": {
            "complete": False,
            "supported_parts": [{"text": text, "source_ids": [CELL]}],
            "unanswered_parts": ["Số dư từng khoản"],
        },
    }
    monkeypatch.setattr(
        worker,
        "answer",
        lambda *_: ok(document_id=DOC, result=result, review={"draft_id": "internal-draft"}),
    )
    url = BASE + "/questions"
    response = client.post(
        url, headers=OWNER, json={"document_id": DOC, "question": "Định nghĩa và số dư từng khoản?"}
    ).json()
    assert response["status"] == "partial" and text in response["answer"]
    assert "987.654" not in response["answer"] and "Số dư từng khoản" in response["answer"]
    result["answer_coverage"]["supported_parts"][0]["source_ids"] = ["foreign"]
    rejected = client.post(
        url, headers=OWNER, json={"document_id": DOC, "question": "Định nghĩa và số dư từng khoản?"}
    ).json()
    assert rejected["status"] == "review_required" and not rejected["citations"]
    assert "987.654" not in rejected["answer"]
