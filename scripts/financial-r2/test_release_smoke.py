import base64
import hashlib
import json
from uuid import uuid4

import httpx
import pytest
import release_smoke as smoke


@pytest.fixture
def qa(tmp_path, monkeypatch):
    png = b"\x89PNG\r\n\x1a\n"
    pdf = b"%PDF-1.4\n"
    pdf_sha = hashlib.sha256(pdf).hexdigest()
    correlation = uuid4().hex
    box = {"x": 0.2, "y": 0.3, "w": 0.2, "h": 0.1}
    release = {
        "source_manifest_sha256": "b" * 64,
        "serving": {
            "serving_sha256": "c" * 64,
            "vector_backend": "faiss",
            "shadow_backend": "qdrant",
            "vector_collection": "test",
            "vector_manifest_sha256": "d" * 64,
        },
    }
    case = {
        "document_id": "doc",
        "question": "Exact question",
        "source_id": "source",
        "page": 17,
        "source_box": box,
        "answer_contains": "11.111",
        "source_contains": "11.111",
    }
    trace = tmp_path / "trace.jsonl"
    profile = tmp_path / "case.json"
    options = {
        "schema_version": 1,
        "trace_path": str(trace),
        "exact": {**case, "exact": {"value": "11111", "unit": "vnd"}},
        "narrative": {**case, "question": "Narrative question"},
    }
    index = tmp_path / "exact.json"
    index.write_text(
        json.dumps(
            {
                "documents": {
                    "doc": {
                        "sha256": pdf_sha,
                        "rows": [
                            {
                                "source_id": "source",
                                "page": 17,
                                "unit": "vnd",
                                "quote": "11.111",
                                "box": {
                                    "xmin": 0.2,
                                    "ymin": 0.3,
                                    "xmax": 0.4,
                                    "ymax": 0.4,
                                },
                            },
                        ],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    release.update(
        exact_index=str(index),
        exact_index_sha256=hashlib.sha256(index.read_bytes()).hexdigest(),
    )
    row = {
        "trace_id": correlation,
        "schema_version": 1,
        "stage": "R2_before_flow_statement_overlay",
        "release_sha256": "b" * 64,
        "inventory_sha256": "d" * 64,
        "document_id": "doc",
        "pdf_sha256": pdf_sha,
        "requested_backend": "qdrant_shadow",
        "rrf_backend": "faiss",
        "collection": "test",
        "qdrant_called": True,
        "qdrant_search_called": True,
        "qdrant_top21": [{"position": 4}],
        "fallback_reason": None,
        "raw_unfiltered": "not for the smoke receipt",
    }
    public = {
        "turn_id": uuid4().hex,
        "document_id": "doc",
        "status": "draft",
        "revision": 1,
        "citations": [{"source_id": "source", "quote": "11.111", "page": 17}],
        "request_context": {"r2_trace_id": correlation},
    }
    state = {"append": True, "pdf_wrong": False, "preview_page": 17}
    monkeypatch.setattr(smoke, "document_pins", lambda release: {"doc": pdf_sha})

    def response(request):
        path = request.url.path
        if path.endswith("/conversations"):
            return httpx.Response(200, json={"id": str(uuid4())})
        if (
            path.endswith(("/query/stream", "/financial-reports/questions"))
            and request.method == "POST"
        ):
            observed = json.loads(request.content)
            assert observed["conversation_id"]
            narrative = observed["question"] == "Narrative question"
            if narrative and state["append"]:
                with trace.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(row) + "\n")
            if path.endswith("/questions"):
                return httpx.Response(200, json={**public, "answer": "11.111 VND"})
            numeric = {
                "document_sha256": pdf_sha,
                "document_id": "doc",
                "source_id": "source",
                "page": 17,
                "kind": "pinned_exact_cell",
                "value": "11111",
                "unit": "vnd",
            }
            section = {
                "service": "financial",
                "status": "complete",
                "financial": public,
            }
            if not narrative:
                section["verified_numeric"] = numeric
            data = json.dumps({"answer": "11.111 VND", "sections": [section]})
            return httpx.Response(200, content=f"event: result\ndata: {data}\n\n")
        if path.endswith("/sources/source"):
            assert (
                request.url.params.get("conversation_id")
                and request.url.params["revision"] == "1"
            )
            return httpx.Response(
                200,
                json={
                    "page": state["preview_page"],
                    "boxes": [box],
                    "png_base64": base64.b64encode(png).decode(),
                },
            )
        if path.endswith("/pdf"):
            assert (
                request.url.params.get("conversation_id")
                and request.url.params["revision"] == "1"
            )
            return httpx.Response(
                200,
                headers={"content-type": "application/pdf"},
                content=pdf + b"wrong" if state["pdf_wrong"] else pdf,
            )
        raise AssertionError(f"Unexpected smoke endpoint: {path}")

    client_class = httpx.Client
    monkeypatch.setattr(
        smoke.httpx,
        "Client",
        lambda **kw: client_class(
            transport=httpx.MockTransport(response),
            **kw,
        ),
    )

    def run(**kwargs):
        profile.write_text(json.dumps(options), encoding="utf-8")
        return smoke.run_release_smoke(
            release, case_path=profile, base_url="http://localhost/api/v1", **kwargs
        )

    return run, options, trace, row, public, state


@pytest.mark.parametrize("channel", ["chat", "financial_api"])
def test_both_http_channels_require_pinned_numeric_and_narrative_evidence(qa, channel):
    run, options, *_ = qa
    options["channel"] = channel
    proof = run()
    assert proof["status"] == "passed"
    assert proof["serving_sha256"] == "c" * 64
    assert proof["exact"]["exact"] == {"value": "11111", "unit": "vnd"}
    assert proof["narrative"]["page"] == 17
    assert proof["vector_trace"]["qdrant_called"] is True
    assert "raw_unfiltered" not in proof["vector_trace"]


def test_outage_can_be_verified_separately_but_never_passes_activation_gate(qa):
    run, options, _, row, *_ = qa
    options["trace_expectation"] = "outage"
    row.update(
        fallback_reason="qdrant_unreachable",
        qdrant_search_called=False,
        qdrant_top21=[],
    )
    with pytest.raises(ValueError, match="trace expectation"):
        run()
    assert (
        run(allow_shadow_outage=True)["vector_trace"]["fallback_reason"]
        == "qdrant_unreachable"
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("rrf_backend", "qdrant"),
        ("inventory_sha256", "f" * 64),
        ("release_sha256", "f" * 64),
        ("collection", "wrong"),
    ],
)
def test_fails_closed_on_wrong_vector_or_release_identity(qa, field, value):
    run, _, _, row, *_ = qa
    row[field] = value
    with pytest.raises(ValueError, match="trace does not match"):
        run()


def test_rejects_stale_correlated_row(qa):
    run, _, trace, row, _, state = qa
    trace.write_text(json.dumps(row) + "\n", encoding="utf-8")
    state["append"] = False
    with pytest.raises(ValueError, match="fresh R2 trace"):
        run()


def test_shadow_must_really_search(qa):
    run, _, _, row, *_ = qa
    row.update(
        qdrant_search_called=False, fallback_reason="qdrant_scope_count_mismatch"
    )
    with pytest.raises(ValueError, match="shadow comparison"):
        run()


@pytest.mark.parametrize(
    ("change", "expected"), [("preview_page", "page"), ("pdf_wrong", "bytes")]
)
def test_blocked_when_source_open_is_not_same_page_or_bytes(qa, change, expected):
    run, *_, state = qa
    state[change] = 18 if change == "preview_page" else True
    with pytest.raises(ValueError, match=expected):
        run()


def test_incomplete_financial_turn_is_rejected(qa):
    run, _, _, _, public, _ = qa
    public["status"] = "partial"
    with pytest.raises(ValueError, match="incomplete financial turn"):
        run()
