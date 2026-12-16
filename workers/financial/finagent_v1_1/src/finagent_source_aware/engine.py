"""Source scope pilot using the pinned Candidate A retrieval and response schema."""
from copy import deepcopy
from datetime import datetime, timezone
import math
import re
import uuid

from finagent_pilot.engine import CandidateAEngine, CONTRACT_VERSION, MODEL, ProviderUnavailable, _write_new
from finagent_pilot.retrieval import SELECTED_CONFIG_SHA256, canonical_hash, require
from .scope import ScopeIndex, VERSION


PILOT_VERSION = "candidate_A_source_scope_pilot_v1"
REVIEW_TEXT = ("Nguồn tìm được không chứng minh số liệu đúng phạm vi hoặc kỳ được hỏi. "
               "Cần kiểm tra lại bảng và trang nguồn.")


def _intent_for_scope(document_id, question):
    from finagent_pilot_sourceaware.request_scope import ANSWER_SCOPE

    context = ANSWER_SCOPE.get()
    if not context or context.get("document_id") != document_id:
        return question
    return "\n".join((question, context["original_question"], *context.get("clarifications", ())))


class SourceAwareEngine(CandidateAEngine):
    """Keep Candidate A retrieval and source contract; separately audit numeric scope."""

    def answer(self, question, request_id=None, actor=None):
        question = self._question(question)
        request_id = request_id or "pilot_a_" + uuid.uuid4().hex
        require(type(request_id) is str and re.fullmatch(r"[A-Za-z0-9_-]{1,120}", request_id),
            "invalid request ID")
        require(actor is None or type(actor) is dict and set(actor).issubset({"principal_id", "tenant_id"})
            and all(type(value) is str and 0 < len(value) <= 128 for value in actor.values()),
            "invalid actor audit metadata")
        require(self.provider is not None, "Gemini provider is not configured")
        directory = self.output / request_id
        with self._lock:
            # Request records are append-only. Transport has its own durable
            # crash/resume semantics; new user questions never read old answers.
            require(not directory.exists(), "request ID already used")
            self.verify()
            retrieved = self.retrieval.retrieve(question, request_id)
            row = retrieved["retrieval_row"]
            q = {"qa_id": request_id, "question": question}
            case = self.helpers["preparer"].build_case(q, row,
                context_proofs=self.document.context_proofs,
                registry=self.document.registry, manifest=self.document.manifest,
                index=self.document.index, cache=self.document.context_cache,
                encoding=self._token_encoding())
            prepared = case["prepared"]
            original_body = case["request_bodies"]["source_id"]
            original_hash = case["request_sha256"]["source_id"]
            require(original_hash == canonical_hash(original_body), "prepared request hash drift")
            scope = ScopeIndex(prepared)
            scope_intent = _intent_for_scope(self.document_id, question)
            body = scope.augment(original_body, scope_intent if scope_intent != question else None)
            body_hash = canonical_hash(body)
            encoding = self._token_encoding()
            estimated = math.ceil(1.5 * sum(len(encoding.encode(part["text"]))
                for part in body["systemInstruction"]["parts"] + body["contents"][0]["parts"]))
            self.verify()
            provenance = {"pilot_version": PILOT_VERSION, "request_id": request_id,
                "actor": deepcopy(actor),
                "document_id": self.document_id, "source_document_id": self.source_document_id,
                "question": question, "candidate_id": self.selected_config["candidate_id"],
                "candidate_config_sha256": SELECTED_CONFIG_SHA256,
                "retrieval_candidate_id": self.retrieval_config["candidate_id"],
                "model": MODEL, "contract_version": CONTRACT_VERSION,
                "temperature": 0, "maxOutputTokens": 2048,
                "request_body_sha256": body_hash,
                "input_token_estimate": estimated,
                "candidate_a_request_body_sha256": original_hash,
                "source_scope_contract_version": VERSION,
                "source_scope_annotations": deepcopy(scope.annotations),
                "catalog_identity": deepcopy(self.catalog_identity),
                "source_pins": deepcopy(self.document.input_pins),
                "implementation_pins": deepcopy(self.implementation_pins),
                "context_sha256": prepared["context_sha256"],
                "source_catalog_sha256": prepared["source_catalog_sha256"],
                "retrieval_trace": deepcopy(retrieved["retrieval_trace"]),
                "test_double": self.test_double, "Gold_content_reads": 0,
                "saved_predictions_read": False, "semantic_answer_verified": False,
                "human_review_required": True, "automatic_release_authorized": False,
                "created_at": datetime.now(timezone.utc).isoformat()}
            _write_new(directory / "prepared_request.json", {**provenance,
                "request_body": body, "prepared": prepared, "top5": case["hits"]})
            try:
                terminal = self.provider.generate(body, request_id, provenance["input_token_estimate"])
            except Exception as exc:
                # Provider exceptions may carry credentials. Persist class only;
                # the existing transport owns its redacted HTTP journal.
                _write_new(directory / "operational_failure.json", {"request_id": request_id,
                    "request_body_sha256": body_hash, "status": "OPERATIONAL_FAILURE",
                    "error_type": type(exc).__name__, "answer_generated": False})
                raise ProviderUnavailable("provider request failed: " + type(exc).__name__) from None
            require(type(terminal) is dict, "provider transport returned invalid terminal")
            if not terminal.get("api_ok") or terminal.get("status") != "RESPONSE_COMPLETE":
                _write_new(directory / "operational_failure.json", {"request_id": request_id,
                    "request_body_sha256": body_hash, "status": "OPERATIONAL_FAILURE",
                    "terminal_status": terminal.get("terminal_status"), "answer_generated": False})
                raise ProviderUnavailable("provider response incomplete or unavailable")
            if "request_sha256" in terminal:
                require(terminal["request_sha256"] == body_hash, "provider request identity drift")
            parsed = self.helpers["contract"].parse_id_answer(terminal.get("raw_text", terminal.get("text", "")), prepared)
            result = {**provenance, **parsed, "top5": deepcopy(case["hits"]),
                "context": deepcopy(prepared["evidence_payload"]),
                "source_catalog": deepcopy(prepared["source_catalog"]),
                "source_context_states": deepcopy(prepared.get("source_context_states", {})),
                "citations": deepcopy(parsed["citation_validation"]["resolved_citations"]),
                "requested_model": MODEL, "actual_model_version": terminal.get("actual_model_version"),
                "provider_metadata": {key: deepcopy(terminal.get(key)) for key in
                    ("finish_reason", "http_status", "attempts_total", "usage_metadata", "terminal_status")},
                "request_artifact": str(directory / "prepared_request.json"),
                "result_artifact": str(directory / "answer_draft.json")}
            require(all(self.validate_citation(citation) for citation in result["citations"]),
                "resolved citation differs from canonical source")
            if result["status"] == "ANSWER_DRAFT":
                findings = scope.contradictions(scope_intent, result["claims"])
                if findings:
                    # Raw provider content is restricted to the local request
                    # audit. It is not returned as a visible answer draft.
                    _write_new(directory / "withheld_model_draft.json", {
                        "request_id": request_id, "claims": parsed["claims"],
                        "raw_model_output": parsed.get("raw_model_output"),
                        "citations": parsed["citation_validation"]["resolved_citations"],
                        "findings": findings})
                    # Resolved citations repeat the model's claim text. Keep
                    # their source locators/quotes, but redact that repetition
                    # in both public projections.
                    for record in result["citations"] + result["citation_validation"]["resolved_citations"]:
                        record["claim_text"] = REVIEW_TEXT
                    result.update({"status": "NEEDS_REVIEW", "answer_text": REVIEW_TEXT,
                        "claims": [], "source_scope_findings": findings,
                        "raw_model_output": None})
                else:
                    result["source_scope_findings"] = []
            self.verify()
            _write_new(directory / "answer_draft.json", result)
            return result
