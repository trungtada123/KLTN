import json

import httpx
import pytest
from scripts.financial_dense_shadow import (
    DIMENSION,
    DenseShadowIndex,
    ShadowConfig,
    point_id,
)

SCOPE = {
    "release_sha256": "1" * 64,
    "document_id": "acb_demo",
    "pdf_sha256": "2" * 64,
    "chunks_sha256": "3" * 64,
}


class Row(list):
    def tolist(self):
        return list(self)


class Query(list):
    shape = (1, DIMENSION)
    dtype = "float32"


QUERY = Query([Row([1.0] + [0.0] * (DIMENSION - 1))])


class Index:
    ntotal = 23

    def __init__(self):
        self.calls = []
        self.scores = [1.0 - index / 32 for index in range(self.ntotal)]
        self.original = self.result(20)

    def result(self, top_k):
        return [self.scores[:top_k]], [list(range(top_k))]

    def search(self, query, top_k):
        assert query is QUERY
        self.calls.append(top_k)
        return self.original if top_k == 20 else self.result(top_k)


@pytest.fixture
def bench():
    index = Index()
    config = ShadowConfig("http://qa.local", "verified_r2", SCOPE["release_sha256"], epsilon=1e-6)
    traces = []
    chunk_ids = tuple(f"chunk-{index}" for index in range(index.ntotal))

    def deliver(*, on_count=None, on_query=None, top_k=20, with_requests=False):
        requests = []

        def handler(request):
            request_json = json.loads(request.content)
            requests.append((request.url.path, request_json))
            expected = {"must": [
                {"key": key, "match": {"value": value}} for key, value in SCOPE.items()
            ]}
            assert request_json["filter"] == expected
            if request.url.path.endswith("/count"):
                assert request_json["exact"] is True
                count = index.ntotal if on_count is None else on_count(request)
                result = {"count": count}
            else:
                assert request.url.path == "/collections/verified_r2/points/query"
                assert request_json["params"] == {"exact": True}
                assert request_json["limit"] == 21
                assert request_json["query"] == QUERY[0]
                assert request_json["with_vector"] is False
                points = [
                    {
                        "id": point_id(**SCOPE, position=index_id),
                        "score": index.scores[index_id],
                        "payload": {**SCOPE, "position": index_id, "chunk_id": chunk_ids[index_id]},
                    }
                    for index_id in range(21)
                ]
                if on_query is not None:
                    on_query(points)
                result = {"points": points}
            return httpx.Response(200, json={"status": "ok", "result": result})

        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            index.original = index.result(20)
            adapter = DenseShadowIndex(
                index,
                config,
                **{key: SCOPE[key] for key in ("document_id", "pdf_sha256", "chunks_sha256")},
                chunk_ids=chunk_ids,
                sink=traces.append,
                client=client,
            )
            result = adapter.search(QUERY, top_k)
            if top_k == 20:
                assert result is index.original
        return (traces[-1], requests) if with_requests else traces[-1]

    return index, deliver


def test_ordered_exact_comparison_keeps_faiss_as_the_rrf_supplier(bench):
    index, deliver = bench
    trace = deliver()
    assert index.calls == [20, 21]
    assert trace["requested_backend"] == "qdrant_shadow"
    assert trace["rrf_backend"] == "faiss"
    assert trace["qdrant_called"] is trace["qdrant_search_called"] is True
    assert trace["candidate_eligible"] is True
    assert trace["rank_comparison_eligible"] is trace["ordered_parity"] is True
    assert trace["fallback_reason"] is None
    assert trace["faiss_top20"] == trace["qdrant_top21"][:20]
    assert all(trace[field] >= 0 for field in (
        "faiss_search_seconds",
        "faiss_probe_seconds",
        "qdrant_count_seconds",
        "qdrant_search_seconds",
    ))
    assert len(trace["qdrant_top21"]) == 21


@pytest.mark.parametrize(
    ("position", "gap", "reason"),
    [
        (4, 0.0, "tie_internal"),
        (20, 0.0, "tie_boundary"),
        (4, 1e-7, "near_tie_internal"),
        (20, 1e-7, "near_tie_boundary"),
    ],
)
def test_ambiguity_retains_the_whole_original_faiss_ranking(bench, position, gap, reason):
    index, deliver = bench
    index.scores[position] = index.scores[position - 1] - gap
    trace = deliver()
    assert trace["fallback_reason"] == reason
    assert trace["rrf_backend"] == "faiss"
    assert trace["rank_comparison_eligible"] is trace["candidate_eligible"] is False
    assert any(row["ranks"] == [position, position + 1] for row in trace["ambiguity"])


def test_point_missing_prevents_the_qdrant_dense_call(bench):
    _, deliver = bench
    trace, requests = deliver(on_count=lambda request: Index.ntotal - 1, with_requests=True)
    assert trace["fallback_reason"] == "qdrant_scope_count_mismatch"
    assert trace["qdrant_called"] is True and trace["qdrant_search_called"] is False
    assert trace["qdrant_scoped_count"] == Index.ntotal - 1
    assert len(requests) == 1


@pytest.mark.parametrize(
    ("field", "replacement", "reason"),
    [
        ("document_id", "fpt_derived", "qdrant_scope_mismatch"),
        ("pdf_sha256", "4" * 64, "qdrant_scope_mismatch"),
        ("chunks_sha256", "5" * 64, "qdrant_scope_mismatch"),
        ("chunk_id", "acb_unrelated_chunk", "qdrant_chunk_identity_mismatch"),
        ("position", -1, "invalid_qdrant_position"),
    ],
)
def test_result_scope_and_identity_are_rechecked_after_query(bench, field, replacement, reason):
    _, deliver = bench

    def corrupt(points):
        points[0]["payload"][field] = replacement

    trace = deliver(on_query=corrupt)
    assert trace["fallback_reason"] == reason
    assert trace["qdrant_search_called"] is True
    assert trace["candidate_eligible"] is False


def test_malformed_payload_is_an_ineligible_comparison(bench):
    _, deliver = bench

    def corrupt(points):
        points[0]["payload"] = "unexpected"

    assert deliver(on_query=corrupt)["fallback_reason"] == "invalid_qdrant_response"


def test_connection_error_keeps_the_faiss_result_available(bench):
    _, deliver = bench

    def unavailable(request):
        raise httpx.ConnectError("connection refused", request=request)

    trace = deliver(on_count=unavailable)
    assert trace["fallback_reason"] == "qdrant_unreachable"
    assert trace["qdrant_count_seconds"] >= 0
    assert trace["rrf_backend"] == "faiss"


def test_wrong_chunk_order_is_a_measured_mismatch(bench):
    _, deliver = bench

    def reorder(points):
        points[0]["score"], points[1]["score"] = points[1]["score"], points[0]["score"]
        points[0], points[1] = points[1], points[0]

    trace = deliver(on_query=reorder)
    assert trace["fallback_reason"] == "ordered_chunk_mismatch"
    assert trace["rank_comparison_eligible"] is True
    assert trace["candidate_eligible"] is trace["ordered_parity"] is False


def test_wrong_cross_backend_score_is_an_ineligible_candidate(bench):
    _, deliver = bench

    def shift(points):
        points[0]["score"] += 2e-6

    trace = deliver(on_query=shift)
    assert trace["fallback_reason"] == "cross_backend_score_delta"
    assert trace["rank_comparison_eligible"] is trace["ordered_parity"] is True
    assert trace["candidate_eligible"] is False


def test_other_k_avoids_any_probe_or_http_call(bench):
    index, deliver = bench
    trace = deliver(top_k=5)
    assert trace["fallback_reason"] == "unsupported_top_k"
    assert trace["qdrant_called"] is False
    assert index.calls == [5]
