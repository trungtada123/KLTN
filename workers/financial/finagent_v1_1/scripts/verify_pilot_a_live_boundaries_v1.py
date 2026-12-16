"""Read-only live pilot boundaries plus one rejected analyst review attempt.

Never calls /v1/answer, /v1/search, Gemini or a model encoder. Credentials remain
in memory. The only POST asks an analyst to confirm an existing draft and must
return 403 without changing its revision, immutable snapshot or event list.
"""

import argparse
from collections import deque
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "scripts")]
DOCUMENTS = {"sawaco_dev", "acb_dev2", "hpg_dev3"}
DEFAULT_OUTPUT = ROOT / "runs/pilot_a_integration_20261102_a/live_boundary_validation.json"


class BoundaryFailure(ValueError):
    pass


def require(condition, code):
    if not condition:
        raise BoundaryFailure(code)


def canonical_snapshot_sha(snapshot):
    payload = json.dumps(snapshot, ensure_ascii=True, allow_nan=False, sort_keys=True,
                         separators=(",", ":")) + "\n"
    return hashlib.sha256(payload.encode("utf8")).hexdigest()


def write_new(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    with os.fdopen(descriptor, "w", encoding="utf8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


class LocalClient:
    def __init__(self, credential):
        import requests

        self.session = requests.Session()
        self.session.trust_env = False
        self.base = credential["url"].rstrip("/")
        parsed = urlsplit(self.base)
        require(parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "::1", "localhost"}
                and parsed.port == 8788 and not parsed.username and not parsed.password
                and not parsed.query and not parsed.fragment and parsed.path in {"", "/"},
                "ONLY_LOCALHOST_8788_ALLOWED")
        self.tokens = {"analyst": credential["api_key"], "reviewer": credential["reviewer_api_key"]}
        self.recent = {role: deque() for role in self.tokens}
        self.http_checks = []

    def redact(self, value):
        for token in self.tokens.values():
            value = value.replace(token, "[REDACTED_CREDENTIAL]")
        return value

    def request(self, method, path, *, role=None, expected=200, headers=None, body=None, stream=False):
        # Keep the validation utility from ever becoming an inference caller.
        require(path.startswith("/") and not path.startswith("//")
                and not re.match(r"/v1/(?:answer|search)(?:[/?]|$)", path),
                "INFERENCE_ENDPOINT_FORBIDDEN_IN_BOUNDARY_VERIFIER")
        supplied = dict(headers or {})
        if role is not None:
            require(role in self.tokens, "UNKNOWN_VALIDATION_ROLE")
            supplied["Authorization"] = "Bearer " + self.tokens[role]
            window = self.recent[role]
            while window and time.monotonic() - window[0] >= 60:
                window.popleft()
            if len(window) >= 25:
                remaining = max(0, 60.2 - (time.monotonic() - window[0]))
                print("Waiting for the local read-request budget.", flush=True)
                while remaining > 0:
                    pause = min(30, remaining)
                    time.sleep(pause)
                    remaining -= pause
            window.append(time.monotonic())
        for attempt in range(2):
            response = self.session.request(method, self.base + path, headers=supplied,
                json=body, stream=stream, timeout=90, allow_redirects=False)
            if response.status_code != 429 or role is None or attempt:
                break
            response.close()
            # Earlier live-smoke reads can still occupy the server's rolling window.
            # A 429 has not processed this request. Only safe reads or the role-denied
            # analyst attempt are eligible here; inference endpoints are forbidden.
            print("Waiting for the existing local session rate window.", flush=True)
            delay = 61.0
            while delay > 0:
                pause = min(30, delay)
                time.sleep(pause)
                delay -= pause
        self.http_checks.append({"method": method, "path": path, "role": role or "unauthenticated",
                                 "status": response.status_code})
        require(response.status_code == expected, f"HTTP_STATUS_{method}_{path}_{response.status_code}_EXPECTED_{expected}")
        require(response.headers.get("cache-control") == "no-store", "RESPONSE_MUST_NOT_BE_CACHED")
        require(response.headers.get("x-content-type-options") == "nosniff", "MISSING_NOSNIFF")
        require(bool(re.fullmatch(r"[a-f0-9]{32}", response.headers.get("x-request-id", ""))),
                "MISSING_BOUNDARY_REQUEST_ID")
        return response

    def close(self):
        self.session.close()


def inspect_snapshot(client, detail, manifest, engines, analyst):
    snapshot, result = detail["snapshot"], detail["snapshot"]["result"]
    document_id = snapshot["document_id"]
    require(document_id in DOCUMENTS and document_id in engines, "DRAFT_DOCUMENT_ESCAPED_REGISTRATION")
    require(snapshot["created_by"] == analyst["principal_id"] and snapshot["tenant_id"] == analyst["tenant_id"],
            "DRAFT_AUTHOR_OR_TENANT_MISMATCH")
    digest = canonical_snapshot_sha(snapshot)
    require(digest == detail["snapshot_sha256"] == detail["draft_id"].split("-", 1)[1], "IMMUTABLE_SNAPSHOT_HASH_MISMATCH")
    require(detail["human_review_status"] == "PENDING_HUMAN_REVIEW" and not detail["events"],
            "UNEXPECTED_HUMAN_REVIEW_EVENT")
    require(detail["revision"] == digest, "UNEXPECTED_REVIEW_REVISION")
    for value in (snapshot, detail):
        require(value["production_verified"] is False and value["automatic_release_authorized"] is False
                and value["requires_human_review"] is True and value["quality_decision"] == "NO_GO",
                "INVALID_RELEASE_OR_QUALITY_FLAG")
    require(result["status"] in {"ANSWER_DRAFT", "ABSTAIN", "CITATION_INVALID_DRAFT"}, "UNEXPECTED_MODEL_DRAFT_STATUS")
    require(result["semantic_answer_verified"] is False and result["human_review_required"] is True,
            "CITATION_VALIDITY_MUST_NOT_BECOME_CONTENT_VERIFICATION")
    require(result["model"] == "gemini-3.5-flash-lite" and result["contract_version"] == "source_id_contract_v1",
            "OPERATING_MODEL_OR_CONTRACT_DRIFT")
    require(snapshot["request_id"] == result["request_id"] and snapshot["question"] == result["question"],
            "IMMUTABLE_REQUEST_IDENTITY_DRIFT")
    require(snapshot["request_body_sha256"] == result["request_body_sha256"], "BODY_HASH_NOT_SNAPSHOTTED")
    require(snapshot["raw_model_answer"] == result["raw_model_output"], "RAW_MODEL_OUTPUT_NOT_RETAINED")
    for field in ("claims", "citations", "top5", "citation_validation"):
        require(snapshot[field] == result[field], "SNAPSHOT_PROVENANCE_MISMATCH_" + field)
    for key in ("candidate_id", "retrieval_candidate_id", "candidate_config_sha256", "model", "contract_version"):
        require(snapshot["config_ids"][key] == result[key], "CONFIG_ID_NOT_SNAPSHOTTED_" + key)
    engine = engines[document_id]
    require(snapshot["catalog_identity"] == engine.catalog_identity, "REGISTERED_SOURCE_CATALOG_DRIFT")
    require(result["source_document_id"] == manifest["documents"][document_id]["source_document_id"],
            "DRAFT_SOURCE_AUTHORIZATION_FAILED")
    require(len(result["top5"]) == 5 and result["retrieval_trace"]["query_embedding_fresh"] is True,
            "FRESH_TOP5_PROVENANCE_MISSING")
    citations = result["citations"]
    for citation in citations:
        require(engine.validate_citation(citation), "CITATION_DIFFERS_FROM_FULL_CANONICAL_SOURCE")
        source = result["source_catalog"].get(citation["source_id"])
        require(isinstance(source, dict) and citation["quote"] == source["text"], "CITATION_NOT_IN_THIS_MODEL_INPUT")
        require(citation["source_document_id"] == engine.source_document_id, "CITATION_ESCAPED_REGISTERED_DOCUMENT")
        for key in ("page", "pdf_page", "table_id", "block_id", "row", "col", "cell_id"):
            if key in source:
                require(type(citation.get(key)) is type(source[key]) and citation.get(key) == source[key],
                        "CITATION_LOCATOR_MISMATCH_" + key)
    if result["status"] == "ANSWER_DRAFT":
        require(bool(citations) and result["citation_validation"]["valid"] is True, "ANSWER_WITHOUT_VALID_SOURCE_CITATIONS")
    return {"draft_id": detail["draft_id"], "document_id": document_id,
            "snapshot_sha256": digest, "request_id": result["request_id"],
            "request_body_sha256": result["request_body_sha256"], "model_status": result["status"],
            "citation_count": len(citations), "canonical_full_quotes_and_locators_valid": True,
            "human_review_status": detail["human_review_status"], "human_events": 0,
            "semantic_accuracy_scored": False}


def validate(client, manifest_path, report):
    from finagent_pilot.engine import CandidateAEngine

    manifest = json.loads(manifest_path.read_text(encoding="utf8"))
    require(set(manifest["documents"]) == DOCUMENTS, "MANIFEST_MUST_CONTAIN_ONLY_THREE_DEV_DOCUMENTS")
    health = client.request("GET", "/health").json()
    require(health["mode"] == "INTERNAL_PILOT_A" and health["requires_human_review"] is True
            and health["production_verified"] is False and health["quality_decision"] == "NO_GO", "INVALID_HEALTH_MODE")
    static = []
    for path, media in (("/", "text/html"), ("/assets/pilot_a_v1/app.js", "text/javascript"),
                        ("/assets/pilot_a_v1/style.css", "text/css"), ("/assets/vendor/lucide.js", "text/javascript")):
        response = client.request("GET", path)
        require(response.headers.get("content-type", "").startswith(media), "STATIC_MEDIA_TYPE_MISMATCH")
        require("connect-src 'self'" in response.headers.get("content-security-policy", ""), "STATIC_CSP_MISSING")
        require(all(token.encode() not in response.content for token in client.tokens.values()), "CREDENTIAL_IN_STATIC_ASSET")
        static.append({"path": path, "sha256": hashlib.sha256(response.content).hexdigest()})
    client.request("GET", "/assets/pilot_a_v1/unregistered.js", expected=404)
    client.request("GET", "/docs", expected=404)
    client.request("GET", "/openapi.json", expected=404)
    for path in ("/v1/session", "/v1/documents", "/v1/drafts"):
        client.request("GET", path, expected=401)
    client.request("GET", "/v1/documents", headers={"Authorization": "Bearer invalid-boundary-check-token"}, expected=401)
    for document_id in sorted(DOCUMENTS):
        client.request("GET", f"/v1/documents/{document_id}/pdf", expected=401)
    report["static_assets"] = static
    print("Static assets and unauthenticated boundaries passed.", flush=True)

    analyst = client.request("GET", "/v1/session", role="analyst").json()
    reviewer = client.request("GET", "/v1/session", role="reviewer").json()
    require(analyst["roles"] == ["analyst"] and reviewer["roles"] == ["reviewer"]
            and analyst["principal_id"] != reviewer["principal_id"]
            and analyst["tenant_id"] == reviewer["tenant_id"], "INDEPENDENT_LOCAL_REVIEW_ROLES_REQUIRED")
    catalog = client.request("GET", "/v1/documents", role="analyst").json()["documents"]
    require({row["document_id"] for row in catalog} == DOCUMENTS, "VISIBLE_DOCUMENT_SCOPE_DRIFT")
    for row in catalog:
        require(row["source_document_id"] == manifest["documents"][row["document_id"]]["source_document_id"]
                and row["top_k"] == 5 and row["pdf_available"] is True, "CATALOG_METADATA_DRIFT")
    client.request("GET", "/v1/documents/boundary_unknown_document/pdf", role="analyst", expected=403)
    client.request("GET", "/v1/documents/sawaco_dev/pdf?path=unregistered.pdf", role="analyst", expected=400)
    client.request("GET", "/v1/documents/sawaco_dev/pdf", role="analyst",
                   headers={"Range": "bytes=0-1,4-5"}, expected=416)
    report["registered_documents"] = sorted(DOCUMENTS)

    pdfs = []
    for document_id in sorted(DOCUMENTS):
        response = client.request("GET", f"/v1/documents/{document_id}/pdf", role="analyst", stream=True)
        digest, total, first = hashlib.sha256(), 0, b""
        try:
            require(response.headers.get("content-type", "").startswith("application/pdf"), "PDF_MEDIA_TYPE_MISMATCH")
            for chunk in response.iter_content(65536):
                total += len(chunk)
                require(total <= 134_217_728, "PDF_EXCEEDED_REGISTERED_SERVICE_BOUND")
                first = (first + chunk)[:32] if len(first) < 32 else first
                digest.update(chunk)
        finally:
            response.close()
        expected_sha = manifest["documents"][document_id]["pdf_sha256"]
        require(first.startswith(b"%PDF-") and digest.hexdigest() == expected_sha
                and response.headers.get("x-document-sha256") == expected_sha, "PDF_CONTENT_OR_HEADER_HASH_DRIFT")
        partial = client.request("GET", f"/v1/documents/{document_id}/pdf", role="analyst",
                                 headers={"Range": "bytes=0-31"}, expected=206)
        require(partial.content == first and partial.headers.get("content-range") == f"bytes 0-31/{total}",
                "PDF_SINGLE_RANGE_CONTENT_MISMATCH")
        pdfs.append({"document_id": document_id, "sha256": expected_sha, "bytes": total,
                     "full_hash_valid": True, "single_range_valid": True})
    report["registered_pdfs"] = pdfs
    print("Three registered PDF hashes and byte ranges passed.", flush=True)

    # Constructors load source metadata only. No index preparation, model() or
    # encoder method is called, and these verification engines have no provider.
    engines = {document_id: CandidateAEngine(ROOT, document_id, source_manifest=manifest_path, provider=None)
               for document_id in sorted(DOCUMENTS)}
    summaries = client.request("GET", "/v1/drafts", role="analyst").json()["drafts"]
    require(len(summaries) == 20, "EXPECTED_TWENTY_VISIBLE_LIVE_DRAFTS")
    require(summaries == sorted(summaries, key=lambda row: (row["created_at"], row["draft_id"]), reverse=True),
            "DRAFT_LIST_NOT_NEWEST_FIRST")
    require(all(isinstance(row.get("question"), str) and row["question"] for row in summaries), "DRAFT_QUESTION_LABEL_MISSING")
    details, proofs = [], []
    for index, summary in enumerate(summaries, 1):
        path = "/v1/drafts/" + summary["draft_id"]
        detail = client.request("GET", path, role="analyst").json()
        proofs.append(inspect_snapshot(client, detail, manifest, engines, analyst))
        details.append(detail)
        if index % 5 == 0:
            print(f"Validated {index}/20 immutable existing drafts.", flush=True)
    report["drafts"] = proofs
    target = details[0]
    path = "/v1/drafts/" + target["draft_id"]
    client.request("GET", path, expected=401)
    denied = client.request("POST", path + "/events", role="analyst", expected=403,
                            body={"expected_revision": target["revision"], "action": "confirm"})
    require(denied.json().get("detail") == "EXPLICIT_REVIEWER_REQUIRED", "ANALYST_CONFIRMATION_NOT_ROLE_DENIED")
    after = client.request("GET", path, role="analyst").json()
    require(after["revision"] == target["revision"] and after["snapshot"] == target["snapshot"]
            and after["events"] == target["events"] == [], "REJECTED_ANALYST_ATTEMPT_CHANGED_REVIEW")
    report["analyst_confirmation"] = {"http_status": 403, "role_denied": True,
        "draft_id": target["draft_id"], "snapshot_unchanged": True, "revision_unchanged": True, "events_added": 0}
    report["inference_calls"] = 0
    report["Gemini_calls"] = 0
    report["model_encoder_calls"] = 0
    report["human_approvals"] = 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--credentials", type=Path, default=ROOT / ".runtime_cache/pilot_a_v1/demo_access.json")
    parser.add_argument("--manifest", type=Path, default=ROOT / "configs/pilot_source_manifest.json")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    require(not args.output.exists(), "VALIDATION_REPORT_ALREADY_EXISTS_APPEND_ONLY")
    report = {"schema": "pilot_a_live_boundary_validation_v1", "started_at": datetime.now(timezone.utc).isoformat(),
              "status": "IN_PROGRESS", "scope": "LOCAL_HTTP_AUTH_STATIC_REGISTERED_PDF_IMMUTABLE_DRAFT_BOUNDARIES",
              "semantic_accuracy_scored": False, "production_approved": False, "quality_decision": "NO_GO"}
    client = None
    try:
        credential = json.loads(args.credentials.read_text(encoding="utf8"))
        client = LocalClient(credential)
        validate(client, args.manifest, report)
        report["status"] = "PASS_LIVE_BOUNDARY_VALIDATION"
    except Exception as exc:
        report["status"] = "FAIL_LIVE_BOUNDARY_VALIDATION"
        message = client.redact(str(exc)) if client is not None else type(exc).__name__
        report["failure"] = {"error_type": type(exc).__name__, "detail": message}
    finally:
        if client is not None:
            report["http_checks"] = client.http_checks
            client.close()
        report["completed_at"] = datetime.now(timezone.utc).isoformat()
        write_new(args.output, report)
    print(json.dumps({"status": report["status"], "report": str(args.output),
                      "inference_calls": 0, "Gemini_calls": 0, "human_approvals": 0}), flush=True)
    return 0 if report["status"].startswith("PASS_") else 1


if __name__ == "__main__":
    raise SystemExit(main())
