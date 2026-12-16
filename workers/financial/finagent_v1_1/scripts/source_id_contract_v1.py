"""Pure source-ID draft contract; structural validity never grants release."""
from copy import deepcopy
import hashlib
import json
import math

try:
    from .citation_contract_v1 import COMMON_SYSTEM_PROMPT
except ImportError:  # Direct script-directory imports used by the existing runner.
    from citation_contract_v1 import COMMON_SYSTEM_PROMPT


CONTRACT_VERSION = "source_id_contract_v1"
CLASSIFICATION = "NEW_SOURCE_ID_FULL_CANONICAL_QUOTE_NOT_HISTORICAL_CONTRACT"
MAX_RESPONSE_CHARS = 200000
MAX_CLAIMS = 20
MAX_CLAIM_CHARS = 12000
MAX_SOURCE_IDS = 20
MAX_ID_CHARS = 500
MAX_CATALOG_SOURCES = 10000
MAX_SOURCE_TEXT_CHARS = 2000000
MAX_PREPARED_CHARS = 64000000
MAX_MATERIALIZED_QUOTE_CHARS = 20000000

SYSTEM_PROMPT = COMMON_SYSTEM_PROMPT + "\n\n" + """Nếu đủ bằng chứng, trả status="ANSWER" và claims gồm 1 đến 20 tuyên bố.
Mỗi claim chỉ gồm text là nguyên câu trả lời tiếng Việt và source_ids gồm 1 đến
20 ID khác nhau có thật trong citation index của input. Trích đủ các nguồn của
từng đầu vào cho phép tính hoặc tổng hợp. Backend lấy toàn bộ text nguyên văn
của đúng ID bạn chọn; không cung cấp quote hoặc tự tạo locator. Giữ precision
cell/block/table/chunk của nguồn. Chọn ID đúng không tự chứng minh đáp án đúng nghĩa.
Nếu evidence không đủ, trả status="ABSTAIN", claims=[].
CHỈ trả JSON với chính xác status và claims; mỗi claim chỉ có text và source_ids.
Không markdown, không field khác, không tự tuyên bố human acceptance.
""".strip()

RESPONSE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["status", "claims"],
    "properties": {
        "status": {"type": "string", "enum": ["ANSWER", "ABSTAIN"]},
        "claims": {"type": "array", "maxItems": MAX_CLAIMS, "items": {
            "type": "object", "additionalProperties": False,
            "required": ["text", "source_ids"],
            "properties": {
                "text": {"type": "string", "minLength": 1, "maxLength": MAX_CLAIM_CHARS},
                "source_ids": {"type": "array", "minItems": 1, "maxItems": MAX_SOURCE_IDS,
                    "uniqueItems": True, "items": {"type": "string", "minLength": 1,
                        "maxLength": MAX_ID_CHARS}},
            },
        }},
    },
}


def _require(condition, code):
    if not condition:
        raise ValueError(code)


def _fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode("utf8")).hexdigest()


def _bounded_json(value, *, max_chars, max_nodes=10000, max_depth=30, annotations=False):
    """Bound work before recursion/copying, including already-parsed dictionaries."""
    stack, nodes, chars = [(value, 0)], 0, 0
    while stack:
        item, depth = stack.pop()
        nodes += 1
        _require(nodes <= max_nodes and depth <= max_depth, "JSON_SIZE_OR_DEPTH_LIMIT")
        if isinstance(item, dict):
            _require(len(item) <= max_nodes - nodes, "JSON_SIZE_OR_DEPTH_LIMIT")
            for key, child in item.items():
                _require(type(key) is str, "NON_STRING_JSON_KEY")
                chars += len(key)
                if annotations:
                    lower = key.casefold()
                    _require(not any(word in lower for word in ("gold", "adjudicat", "expected_answer", "expected_trace"))
                        and lower not in {"category", "answer_text", "answer_components", "trap_note",
                            "calculation_trace", "routing_label", "top5_support_label", "information_required"},
                        "ANNOTATION_IN_SOURCE_INPUT")
                stack.append((child, depth + 1))
        elif isinstance(item, list):
            _require(len(item) <= max_nodes - nodes, "JSON_SIZE_OR_DEPTH_LIMIT")
            stack.extend((child, depth + 1) for child in item)
        elif type(item) is str:
            chars += len(item)
        elif item is None or type(item) in (bool, int):
            pass
        elif type(item) is float:
            _require(math.isfinite(item), "NONFINITE_JSON")
        else:
            raise ValueError("NON_JSON_VALUE")
        _require(chars <= max_chars, "JSON_CHARACTER_LIMIT")


def _optional_locator(value):
    return value is None or (type(value) is str and 1 <= len(value) <= MAX_ID_CHARS)


def validate_prepared_input(prepared):
    """Raise ValueError on catalog/integrity drift; never mutate caller data.

    Existing preparation hashes, when supplied, are verified using the exact old
    canonical hash. Run-level input/code pins remain the runner's responsibility.
    """
    _require(type(prepared) is dict, "PREPARED_MUST_BE_OBJECT")
    document = prepared.get("source_document_id")
    _require(type(document) is str and bool(document.strip()), "INVALID_DOCUMENT_ID")
    catalog = prepared.get("source_catalog")
    _require(type(catalog) is dict and len(catalog) <= MAX_CATALOG_SOURCES, "INVALID_SOURCE_CATALOG")
    _bounded_json(catalog, max_chars=MAX_PREPARED_CHARS, max_nodes=500000, annotations=True)
    if "source_catalog_sha256" in prepared:
        _require(prepared["source_catalog_sha256"] == _fingerprint(catalog), "SOURCE_CATALOG_HASH_DRIFT")
    if "evidence_payload" in prepared:
        payload = prepared["evidence_payload"]
        _require(type(payload) is dict and payload.get("source_document_id") == document,
            "EVIDENCE_DOCUMENT_DRIFT")
        _bounded_json(payload, max_chars=MAX_PREPARED_CHARS, max_nodes=500000, annotations=True)
    if "context_sha256" in prepared:
        _require("evidence_payload" in prepared and prepared["context_sha256"] == _fingerprint(prepared["evidence_payload"]),
            "CONTEXT_HASH_DRIFT")
    for source_id, source in catalog.items():
        _require(type(source_id) is str and 1 <= len(source_id) <= MAX_ID_CHARS
            and type(source) is dict and source.get("source_id") == source_id, "SOURCE_IDENTITY_DRIFT")
        _require(source.get("source_document_id") == document, "CROSS_DOCUMENT_SOURCE")
        text = source.get("text")
        _require(type(text) is str and bool(text.strip()) and len(text) <= MAX_SOURCE_TEXT_CHARS,
            "INVALID_SOURCE_TEXT")
        page, pdf_page = source.get("page"), source.get("pdf_page")
        _require(type(page) is int and page >= 1 and type(pdf_page) is int and pdf_page == page,
            "SOURCE_PAGE_DRIFT")
        _require(all(_optional_locator(source.get(key)) for key in ("table_id", "cell_id", "block_id")),
            "INVALID_SOURCE_LOCATOR")
        precision, source_type = source.get("locator_precision"), source.get("source_type")
        _require(type(precision) is str and precision in {"CELL", "TABLE", "BLOCK", "CHUNK_PAGE"},
            "INVALID_LOCATOR_PRECISION")
        _require(type(source_type) is str and bool(source_type.strip()), "INVALID_SOURCE_TYPE")
        if precision == "CELL":
            _require(source_type == "table_cell" and bool(source.get("table_id"))
                and source.get("cell_id") == source_id
                and type(source.get("row")) is int and source["row"] >= 0
                and type(source.get("col")) is int and source["col"] >= 0, "INVALID_CELL_LOCATOR")
        else:
            _require(all(source.get(key) is None for key in ("row", "col", "cell_id")),
                "NON_CELL_HAS_CELL_LOCATOR")
            if precision == "TABLE":
                _require(source_type == "table" and bool(source.get("table_id")), "INVALID_TABLE_LOCATOR")
            elif precision == "BLOCK":
                _require(source_type not in ("table", "table_cell") and source.get("table_id") is None
                    and bool(source.get("block_id")), "INVALID_BLOCK_LOCATOR")
            else:
                _require(source_type != "table_cell", "INVALID_CHUNK_LOCATOR")
        grounding = source.get("grounding")
        if grounding is not None:
            _require(type(grounding) is dict, "INVALID_SOURCE_GROUNDING")
            for key in ("page", "pdf_page"):
                if key in grounding:
                    _require(type(grounding[key]) is int and grounding[key] == page, "GROUNDING_PAGE_DRIFT")
            if "source_document_id" in grounding:
                _require(grounding["source_document_id"] == document, "GROUNDING_DOCUMENT_DRIFT")
            for key in ("row", "col", "cell_id", "table_id", "block_id"):
                if key in grounding:
                    _require(type(grounding[key]) is type(source.get(key))
                        and grounding[key] == source.get(key), "GROUNDING_LOCATOR_DRIFT")


def build_id_request(prepared):
    """Build Gemini REST body from the unchanged prepared factual user payload."""
    validate_prepared_input(prepared)
    prompt = prepared.get("user_prompt")
    _require(type(prompt) is str and 0 < len(prompt) <= MAX_PREPARED_CHARS, "INVALID_USER_PROMPT")
    return {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0, "maxOutputTokens": 2048,
            "responseFormat": {"text": {"mimeType": "APPLICATION_JSON", "schema": deepcopy(RESPONSE_SCHEMA)}}},
    }


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, "DUPLICATE_JSON_KEY")
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError("NONFINITE_JSON")


def parse_id_answer(raw, prepared):
    """Keep invalid drafts visible; materialize only IDs actually selected.

    Deep/oversized parsed objects are retained by reference only in
    raw_model_output rather than recursively copied; they are never mutated.
    All bounded JSON dictionaries and emitted source metadata are independent
    snapshots. No text, case, Unicode, whitespace, or locator is repaired.
    """
    errors, citations, resolved = [], [], []
    validation = {"valid": False, "status": "CITATION_INVALID_DRAFT", "errors": errors,
        "resolved_citations": resolved, "verification_scope": "SELECTED_INPUT_ID_FULL_CANONICAL_TEXT_AND_LOCATOR_ONLY",
        "semantic_answer_verified": False, "human_review_required": True, "automatic_release_authorized": False}
    result = {"status": "CITATION_INVALID_DRAFT", "answer_text": "", "claims": [], "citations": citations,
        "citation_validation": validation, "raw_model_output": raw,
        "semantic_answer_verified": False, "human_review_required": True, "automatic_release_authorized": False}
    try:
        if type(raw) is str:
            _require(len(raw) <= MAX_RESPONSE_CHARS, "RESPONSE_CHARACTER_LIMIT")
            parsed = json.loads(raw, object_pairs_hook=_pairs, parse_constant=_reject_constant)
        else:
            parsed = raw
        _bounded_json(parsed, max_chars=MAX_RESPONSE_CHARS)
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        code = "RESPONSE_LIMIT_EXCEEDED" if str(exc) in {
            "RESPONSE_CHARACTER_LIMIT", "JSON_SIZE_OR_DEPTH_LIMIT", "JSON_CHARACTER_LIMIT"} else "INVALID_RESPONSE_JSON"
        errors.append({"code": code})
        return result
    if type(raw) is not str:
        result["raw_model_output"] = deepcopy(raw)
    if type(parsed) is dict and type(parsed.get("claims")) is list:
        result["claims"] = deepcopy(parsed["claims"])
        result["answer_text"] = "\n".join(claim["text"] for claim in parsed["claims"]
            if type(claim) is dict and type(claim.get("text")) is str)
    try:
        validate_prepared_input(prepared)
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        errors.append({"code": "PREPARED_INPUT_INVALID", "reason": str(exc)})
        return result
    if type(parsed) is not dict or set(parsed) != {"status", "claims"}:
        errors.append({"code": "MISSING_OR_EXTRA_RESPONSE_FIELDS"})
        return result
    status, claims = parsed["status"], parsed["claims"]
    if type(status) is not str or status not in {"ANSWER", "ABSTAIN"}:
        errors.append({"code": "INVALID_STATUS"})
    if type(claims) is not list or len(claims) > MAX_CLAIMS:
        errors.append({"code": "INVALID_CLAIMS"})
        return result
    if status == "ABSTAIN":
        if claims:
            errors.append({"code": "INVALID_ABSTENTION_CONTRACT"})
        if not errors:
            result["status"] = "ABSTAIN"
            validation.update(valid=True, status="VALID_ABSTENTION")
        return result
    if status == "ANSWER" and not claims:
        errors.append({"code": "ANSWER_REQUIRES_CLAIMS"})
    total_quote_chars = 0
    for claim_index, claim in enumerate(claims):
        if type(claim) is not dict or set(claim) != {"text", "source_ids"}:
            errors.append({"code": "INVALID_CLAIM_FIELDS", "claim_index": claim_index})
            continue
        text, source_ids = claim["text"], claim["source_ids"]
        if type(text) is not str or not text.strip() or len(text) > MAX_CLAIM_CHARS:
            errors.append({"code": "INVALID_CLAIM_TEXT", "claim_index": claim_index})
            continue
        if type(source_ids) is not list or not 1 <= len(source_ids) <= MAX_SOURCE_IDS:
            errors.append({"code": "INVALID_SOURCE_IDS", "claim_index": claim_index})
            continue
        seen = set()
        for id_index, source_id in enumerate(source_ids):
            location = {"claim_index": claim_index, "source_id_index": id_index}
            if type(source_id) is not str or not source_id.strip() or not 1 <= len(source_id) <= MAX_ID_CHARS:
                errors.append({"code": "INVALID_SOURCE_ID", **location})
                continue
            if source_id in seen:
                errors.append({"code": "DUPLICATE_SOURCE_ID", **location, "source_id": source_id})
                continue
            seen.add(source_id)
            if source_id not in prepared["source_catalog"]:
                errors.append({"code": "SOURCE_ID_NOT_IN_INPUT", **location, "source_id": source_id})
                continue
            source = prepared["source_catalog"][source_id]
            total_quote_chars += len(source["text"])
            if total_quote_chars > MAX_MATERIALIZED_QUOTE_CHARS:
                errors.append({"code": "CITATION_MATERIALIZATION_LIMIT", **location})
                continue
            citation = {"source_id": source_id, "quote": source["text"], "claim_text": text}
            citations.append(citation)
            record = {key: deepcopy(value) for key, value in source.items() if key != "text"}
            record.update(citation, quote_start=0, quote_end=len(source["text"]),
                citation_index=len(citations) - 1, claim_index=claim_index)
            resolved.append(record)
    if not errors:
        result["status"] = "ANSWER_DRAFT"
        validation.update(valid=True, status="CITATION_STRUCTURALLY_VALID_DRAFT")
    return result
