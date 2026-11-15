import base64
import json

import httpx
import pytest
from scripts import verify_financial_etl_web
from scripts.verify_financial_etl_web import (
    MANIFEST,
    digest,
    read_chat_result,
    validate_pair,
    verify_question,
)


def test_wrong_manifest_pair_is_rejected_even_with_the_index_file_hash(tmp_path):
    manifest = tmp_path / MANIFEST
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"documents": {"report_a": {"pdf_sha256": "pdf-a"}}}))
    manifest_sha = digest(manifest.read_bytes())
    index = tmp_path / "index.json"
    lookup = {
        "source_manifest_sha256": manifest_sha,
        "documents": {"report_a": {"sha256": "pdf-a"}},
    }
    index.write_text(json.dumps(lookup))
    release = {
        "bundle": str(tmp_path), "exact_index": str(index), "source_manifest_sha256": manifest_sha,
        "exact_index_sha256": digest(index.read_bytes()), "document_id": "report_a",
        "pdf_sha256": "pdf-a",
    }
    assert validate_pair(release)[2] == {"report_a": "pdf-a"}
    index.write_text(json.dumps({**lookup, "source_manifest_sha256": "other-manifest"}))
    release["exact_index_sha256"] = digest(index.read_bytes())
    with pytest.raises(ValueError, match="RELEASE_INDEX_MISMATCH"):
        validate_pair(release)


@pytest.mark.parametrize("wrong_period", [False, True])
def test_web_verdict_checks_exact_period_and_downloaded_pdf(tmp_path, wrong_period):
    pdf = b"%PDF-1.4 proof fixture"
    png = b"\x89PNG\r\n\x1a\n fixture"
    pdf_sha = digest(pdf)
    answer = "Tổng tài sản tại 30/06/2025 là 1.234 đồng."
    expected = {
        "value": "1234", "day": "2025-06-30", "unit": "vnd", "source_id": "cell-1",
        "table_id": "table-1", "row": 8, "col": 2,
    }
    proof = {
        **expected, "kind": "pinned_exact_cell", "document_id": "report_a",
        "document_sha256": pdf_sha, "page": 6,
        "day": "2024-06-30" if wrong_period else expected["day"],
    }
    turn = {
        "document_id": "report_a", "turn_id": "turn-a", "revision": 2,
        "citations": [{"source_id": "cell-1", "quote": "1.234", "page": 6}],
    }
    result = {"query_plan": {}, "answer": answer, "sections": [{
        "service": "financial", "status": "complete", "financial": turn,
        "verified_numeric": proof,
    }]}
    opened = []

    def respond(request):
        path = request.url.path
        if path.endswith("/conversations"):
            return httpx.Response(201, json={"id": "conversation-a"})
        if path.endswith("/query/stream"):
            return httpx.Response(200, text=f"event: result\ndata: {json.dumps(result)}\n\n")
        assert request.url.params["conversation_id"] == "conversation-a"
        assert request.url.params["revision"] == "2"
        if path.endswith("/sources/cell-1"):
            opened.append("source")
            return httpx.Response(200, json={
                "page": 6, "boxes": [{"x": 0.2, "y": 0.3, "w": 0.2, "h": 0.1}],
                "png_base64": base64.b64encode(png).decode(),
            })
        assert path.endswith("/turn-a/pdf")
        opened.append("pdf")
        return httpx.Response(200, content=pdf)

    case = {
        "id": "exact", "document_id": "release", "page": 6,
        "question": "Tổng tài sản tại ngày 30/06/2025 là bao nhiêu?",
        "answer_contains": "1.234", "exact": expected,
    }
    with httpx.Client(transport=httpx.MockTransport(respond), base_url="http://test") as client:
        evidence = {}
        parameters = (
            client, {"document_id": "report_a"}, {"report_a": pdf_sha}, case, tmp_path, evidence,
        )
        if wrong_period:
            with pytest.raises(ValueError, match="period"):
                verify_question(*parameters)
            assert not opened
        else:
            verify_question(*parameters)
            assert opened == ["source", "pdf"]
            assert evidence["pdf_sha256"] == pdf_sha
            assert (tmp_path / "web-exact-source.png").read_bytes() == png


def test_stream_preserves_planner_failure_as_a_result():
    partial = {"status": "partial", "warnings": ["ai_query_plan_invalid"]}

    def respond(request):
        if request.url.path.endswith("/conversations"):
            return httpx.Response(201, json={"id": "conversation-a"})
        return httpx.Response(
            200,
            text="event: progress\ndata: {}\n\n"
                 f"event: result\ndata: {json.dumps(partial)}\n\n",
        )

    with httpx.Client(transport=httpx.MockTransport(respond), base_url="http://test") as client:
        assert read_chat_result(client, "Câu hỏi") == ("conversation-a", partial)


def test_web_check_retries_only_planner_failures_before_source_validation(tmp_path, monkeypatch):
    attempts = iter([
        {"trace_id": "retry-me", "warnings": ["ai_query_planner_unavailable"]},
        {"trace_id": "wrong-report", "sections": [{"service": "financial", "status": "complete"}]},
    ])
    monkeypatch.setattr(
        verify_financial_etl_web, "read_chat_result",
        lambda *_args: ("conversation", next(attempts)),
    )
    delays = []
    monkeypatch.setattr(verify_financial_etl_web.time, "sleep", delays.append)
    evidence = {}
    with pytest.raises(ValueError, match="pinned PDF"):
        verify_question(
            None, {}, {"report-a": "digest"},
            {"document_id": "report-a", "question": "Câu hỏi", "answer_contains": "1.234"},
            tmp_path, evidence,
        )
    assert delays == [2]
    assert evidence["planner_failures"] == [{
        "trace_id": "retry-me", "warnings": ["ai_query_planner_unavailable"],
    }]
    assert evidence["response"]["trace_id"] == "wrong-report"
