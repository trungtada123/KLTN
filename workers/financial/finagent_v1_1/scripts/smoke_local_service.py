"""Real loopback smoke checks; credentials stay in the private local file."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

import httpx

from finagent_v11.storage import ROOT, read_json, write_json


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(ROOT):
        raise ValueError("smoke outputs must belong to v1.1")
    output.mkdir(parents=True, exist_ok=False)
    credential = read_json(ROOT / ".runtime_cache/demo_access.json")
    if credential["url"] != "http://127.0.0.1:8787":
        raise ValueError("only registered loopback demo is permitted")
    checks = {}
    with httpx.Client(base_url=credential["url"], timeout=25, trust_env=False) as client:
        response = client.get("/health")
        checks["health_shadow"] = response.status_code == 200 and response.json()["production_verified"] is False
        checks["unauthenticated_documents_denied"] = client.get("/v1/documents").status_code == 401
        client.headers["Authorization"] = "Bearer " + credential["api_key"]
        response = client.get("/v1/documents")
        checks["authorized_document_list"] = response.status_code == 200 and response.json()["documents"] == [
            {"document_id": "acb_dev2", "fact_count": 1609}]
        search = client.post("/v1/search", json={"document_id": "acb_dev2", "query": "tổng tài sản", "max_results": 5})
        checks["search_sourced_candidates_only"] = search.status_code == 200 and search.json()["result"]["status"] == "SEARCH_CANDIDATES_ONLY" and "answer_text" not in search.json()["result"]
        spec = read_json(ROOT / "examples/assets_difference.json")
        answer = client.post("/v1/answer", json={"document_id": "acb_dev2", "question": spec["question"], "query_spec": spec})
        if answer.status_code != 200:
            raise RuntimeError("manual operator smoke failed: HTTP " + str(answer.status_code))
        result = answer.json()
        checks["review_always_required"] = result["requires_human_review"] is True and result["production_verified"] is False
        checks["operator_example_decimal"] = result["result"]["status"] == "VERIFIED_DRAFT" and result["result"]["calculation"]["exact_result"] == "65186451"
        checks["operator_example_source_ids"] = {row["source_unit_id"] for row in result["result"]["citations"]} == {"table_cell-246", "table_cell-247"}
        draft = result["review"]
        review_path = "/v1/reviews/" + draft["draft_id"]
        checks["creator_cannot_finalize_review"] = client.post(review_path + "/events", json={
            "expected_revision": draft["revision"], "action": "accept", "comment": "Synthetic smoke only"}).status_code == 403
        checks["unregistered_document_denied"] = client.get("/v1/documents/fpt_unseen/pdf").status_code == 403
        pdf = client.get("/v1/documents/acb_dev2/pdf")
        receipt = read_json(ROOT / "runs/ingestion_acb_v4/facts_manifest.json")
        checks["protected_pdf_sha256"] = pdf.status_code == 200 and hashlib.sha256(pdf.content).hexdigest() == receipt["sources"]["pdf"]["sha256"]
        checks["protected_pdf_magic"] = pdf.content.startswith(b"%PDF-")
        client.headers["Authorization"] = "Bearer " + credential["reviewer_api_key"]
        checks["reviewer_cannot_author_draft"] = client.post("/v1/answer", json={
            "document_id": "acb_dev2", "question": spec["question"], "query_spec": spec}).status_code == 403
        detail = client.get(review_path)
        checks["reviewer_reads_immutable_snapshot"] = detail.status_code == 200 and detail.json()["snapshot"]["result"]["calculation"]["exact_result"] == "65186451"
        checks["review_catalog_identity_pinned"] = detail.json()["snapshot"]["catalog_identity"]["facts_sha256"] == receipt["fact_sha256"]
        comment = client.post(review_path + "/events", json={"expected_revision": draft["revision"], "action": "comment",
                              "comment": "Synthetic smoke review, not human quality acceptance"})
        checks["append_only_review_comment"] = comment.status_code == 200
        stale = client.post(review_path + "/events", json={"expected_revision": draft["revision"], "action": "accept", "comment": "Synthetic stale request"})
        checks["stale_review_revision_denied"] = stale.status_code == 409
        decision = client.post(review_path + "/events", json={"expected_revision": comment.json()["revision"], "action": "accept",
                               "comment": "Synthetic smoke acceptance, not a release decision"})
        checks["review_decision_never_releases_production"] = decision.status_code == 200 and decision.json()["human_review_status"] == "HUMAN_VERIFIED_DRAFT" and decision.json()["production_verified"] is False and decision.json()["automatic_release_authorized"] is False
    write_json(output / "operator_example.json", result)
    report = {"status": "PASS_LOCAL_SHADOW_SMOKE" if all(checks.values()) else "FAIL_LOCAL_SHADOW_SMOKE",
              "checks": checks, "timestamp": datetime.now(timezone.utc).isoformat(),
              "classification": "HUMAN_OPERATOR_QUERY_SPEC_NOT_NATURAL_LANGUAGE_BENCHMARK",
              "review_actions_simulated_for_smoke_only": True, "actual_human_quality_acceptance": False,
              "gold_content_reads": 0, "fpt_content_reads": 0, "gemini_calls": 0,
              "production_release_approved": False, "secrets_persisted": False,
              "pdf_read_only_mount_enforced": False}
    write_json(output / "smoke_report.json", report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not all(checks.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
