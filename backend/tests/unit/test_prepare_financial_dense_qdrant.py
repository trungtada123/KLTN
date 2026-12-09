"""Reject an incorrect Qdrant collection even when its total count looks plausible."""

import json

import httpx
import pytest

np = pytest.importorskip("numpy")

from scripts.financial_dense_shadow import point_id  # noqa: E402
from scripts.prepare_financial_dense_qdrant import (  # noqa: E402
    DIMENSION,
    SCOPE_FIELDS,
    DocumentVectors,
    seed_and_verify,
)


@pytest.mark.parametrize("fault", (None, "missing_id", "altered_vector", "altered_scope"))
def test_verify_only_attests_exact_point_ids_and_fp32(fault):
    release = "a" * 64
    matrix = np.zeros((2, DIMENSION), dtype=np.float32)
    matrix[:, 0] = 1
    doc = DocumentVectors("sample", "b" * 64, "c" * 64, "d" * 64, ("first", "second"), matrix)
    scope = doc.scope(release)
    points = [
        {
            "id": point_id(release, doc.document_id, doc.pdf_sha256, doc.chunks_sha256, position),
            "payload": {**scope, "position": position, "chunk_id": chunk},
            "vector": matrix[position].tolist(),
        }
        for position, chunk in enumerate(doc.chunk_ids)
    ]

    if fault == "missing_id":
        points.pop()
    elif fault == "altered_vector":
        points[0]["vector"][0] = -1
    elif fault == "altered_scope":
        points[0]["payload"]["pdf_sha256"] = "e" * 64

    def server(request: httpx.Request):
        if request.url.path.endswith("/count"):
            payload = json.loads(request.content)
            assert request.method == "POST" and payload["exact"] is True
            if "filter" in payload:
                assert payload["filter"]["must"] == [
                    {"key": key, "match": {"value": value}} for key, value in scope.items()
                ]
            result = {"count": len(doc.chunk_ids)}
        elif request.url.path.endswith("/points"):
            assert request.method == "POST" and json.loads(request.content)["with_vector"] is True
            result = points
        else:
            assert request.method == "GET"
            result = {
                "config": {
                    "params": {
                        "vectors": {"size": DIMENSION, "distance": "Dot", "datatype": "float32"}
                    }
                },
                "payload_schema": {key: {"data_type": "keyword"} for key in SCOPE_FIELDS},
            }
        return httpx.Response(200, json={"status": "ok", "result": result})

    with httpx.Client(base_url="http://test", transport=httpx.MockTransport(server)) as client:
        if fault:
            with pytest.raises(
                ValueError, match="FP32 vector or payload differs|Incomplete Qdrant point"
            ):
                seed_and_verify(client, "test", release, [doc], verify_only=True)
        else:
            proof = seed_and_verify(client, "test", release, [doc], verify_only=True)
            assert proof["point_count"] == proof["verified_vectors"] == 2
            assert proof["documents"]["sample"]["identical_vector_rows"] == 1
