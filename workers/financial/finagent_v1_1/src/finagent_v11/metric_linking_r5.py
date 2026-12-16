"""Index-only witness proposals resolved through the unchanged R4 source gates."""

from copy import deepcopy
import hashlib
import json

from . import metric_linking as r4


LINK_PROMPT_VERSION = "source_grounded_metric_linking_r5_index_witness_v1"
WITNESS_RESOLUTION = "FULL_DESCRIPTOR_ITEM_ZERO_BASED"
_R4_QUOTE_DIRECTIVE = (
    "Provide exact, nonempty quote witnesses from allowed descriptor fields of the cited candidate. "
)
_R5_INDEX_DIRECTIVE = (
    "Provide exact descriptor-index witnesses from allowed fields of the cited candidate. "
)
_R4_SEMANTIC_CAVEAT = "Schema validation and copied quotes do not prove semantic correctness."
_R5_SEMANTIC_CAVEAT = "Schema validation and resolved descriptor items do not prove semantic correctness."
if (r4.SYSTEM_PROMPT.count(_R4_QUOTE_DIRECTIVE) != 1
        or r4.SYSTEM_PROMPT.count(_R4_SEMANTIC_CAVEAT) != 1):
    raise ValueError("R4 witness prompt changed; review the explicit R5 adaptation")
SYSTEM_PROMPT = r4.SYSTEM_PROMPT.replace(_R4_QUOTE_DIRECTIVE, _R5_INDEX_DIRECTIVE).replace(
    _R4_SEMANTIC_CAVEAT, _R5_SEMANTIC_CAVEAT,
) + (
    " For this R5 contract, do not copy or paraphrase witness quote text. Each evidence item "
    "contains exactly fact_id, field and item_index. The field is one of metric, metric_path, "
    "column_path, table_title. For the scalar fields metric and table_title, item_index must "
    "be 0. For metric_path and column_path, item_index selects a zero-based array item as "
    "shown in the catalog. The backend resolves the full verbatim descriptor item and then "
    "applies every R4 source, role, metadata, ambiguity and relationship gate unchanged. "
    "Choosing a descriptor index is not proof that its financial meaning satisfies the question."
)

LINK_RESPONSE_SCHEMA = deepcopy(r4.LINK_RESPONSE_SCHEMA)
LINK_RESPONSE_SCHEMA["properties"]["decisions"]["items"]["properties"]["evidence"]["items"] = {
    "type": "object", "additionalProperties": False,
    "required": ["fact_id", "field", "item_index"],
    "properties": {
        "fact_id": {"type": "string", "minLength": 1, "maxLength": 2000},
        "field": {"type": "string", "enum": list(r4.WITNESS_FIELDS)},
        "item_index": {"type": "integer", "minimum": 0, "maximum": 99},
    },
}
PROMPT_SHA256 = hashlib.sha256(SYSTEM_PROMPT.encode("utf-8")).hexdigest()
SCHEMA_SHA256 = r4._hash(LINK_RESPONSE_SCHEMA)


def build_link_request_r5(spec, candidates_by_role, by_id):
    """Preserve R4 candidates/catalog, changing only witness expression and version pins."""
    request = r4.build_link_request(spec, candidates_by_role, by_id)
    request["system_prompt"] = SYSTEM_PROMPT
    request["prompt_sha256"] = PROMPT_SHA256
    request["payload"]["prompt_version"] = LINK_PROMPT_VERSION
    request["payload"]["witness_resolution"] = WITNESS_RESOLUTION
    schema = deepcopy(LINK_RESPONSE_SCHEMA)
    schema["properties"]["decisions"]["items"]["properties"]["role"]["enum"] = [
        operand.role for operand in spec.operands
    ]
    request["response_schema"] = schema
    request["schema_sha256"] = r4._hash(schema)
    request["catalog_sha256"] = request["payload"]["catalog"]["catalog_sha256"]
    if len(r4._canonical(request["payload"])) > r4.MAX_REQUEST_CHARACTERS:
        raise ValueError("link request exceeds budget; do not truncate descriptors")
    del request["request_sha256"]
    request["request_sha256"] = r4._hash(request)
    return request


def _parse_index_response(response):
    if isinstance(response, str):
        if len(response) > r4.MAX_RESPONSE_CHARACTERS:
            raise ValueError("link response exceeds budget")
        response = json.loads(response, parse_constant=r4._reject_constant,
                              object_pairs_hook=r4._unique_keys)
    if not isinstance(response, dict) or len(r4._canonical(response)) > r4.MAX_RESPONSE_CHARACTERS:
        raise ValueError("link response must be bounded JSON")
    result = deepcopy(response)
    decisions = result.get("decisions")
    if not isinstance(decisions, list):
        raise ValueError("link response decisions must be a list")
    # Check integer indices ourselves; R4's schema validator deliberately has no numeric type.
    for decision in decisions:
        if not isinstance(decision, dict) or not isinstance(decision.get("evidence"), list):
            raise ValueError("link response decision requires an evidence list")
        for witness in decision["evidence"]:
            if not isinstance(witness, dict) or set(witness) != {"fact_id", "field", "item_index"}:
                raise ValueError("index witness has unexpected or missing fields")
            index = witness["item_index"]
            if type(index) is not int or not 0 <= index <= 99:
                raise ValueError("witness item_index must be an integer in 0..99")
            del witness["item_index"]
            witness["quote"] = "pending canonical descriptor resolution"
    # All remaining shape, enum, list and text bounds are exactly the R4 contract.
    r4._validate_schema(result, r4.LINK_RESPONSE_SCHEMA)
    return response, result


def resolve_witness_response(response, spec, candidates_by_role, by_id, *, expected_catalog_sha256):
    """Resolve complete descriptor items only after checking the request's catalog identity."""
    request = build_link_request_r5(spec, candidates_by_role, by_id)
    if (not isinstance(expected_catalog_sha256, str)
            or expected_catalog_sha256 != request["catalog_sha256"]):
        raise ValueError("witness catalog hash mismatch")
    indexed, resolved = _parse_index_response(response)
    candidates, verified = r4._inputs(spec, candidates_by_role, by_id)
    for original, decision in zip(indexed["decisions"], resolved["decisions"]):
        role = decision["role"]
        if role not in candidates:
            raise ValueError("link response role coverage mismatch")
        referenced = ({decision["selected_fact_id"]} if decision["decision"] == "selected"
                      else set(decision["alternative_fact_ids"]))
        for index_witness, witness in zip(original["evidence"], decision["evidence"]):
            fact_id = witness["fact_id"]
            if fact_id not in referenced or fact_id not in candidates[role]:
                raise ValueError("index witness refers outside proposed role candidates")
            source = getattr(verified[fact_id], witness["field"])
            index = index_witness["item_index"]
            if isinstance(source, (tuple, list)):
                if index >= len(source):
                    raise ValueError("witness item_index outside descriptor array")
                quote = source[index]
            else:
                if index != 0:
                    raise ValueError("scalar descriptor witness requires item_index 0")
                quote = source
            if not isinstance(quote, str) or not quote.strip():
                raise ValueError("witness descriptor item must be nonempty text")
            witness["quote"] = quote
    # Do not split or truncate a long item to satisfy R4's exact-quote response limits.
    r4._validate_schema(resolved, r4.LINK_RESPONSE_SCHEMA)
    return resolved


def validate_link_response_r5(response, spec, candidates_by_role, by_id, *, expected_catalog_sha256):
    """Adapt witness expression only; never authorize semantic correctness or release."""
    resolved = resolve_witness_response(
        response, spec, candidates_by_role, by_id,
        expected_catalog_sha256=expected_catalog_sha256,
    )
    result = r4.validate_link_response(resolved, spec, candidates_by_role, by_id)
    result.update({
        "prompt_version": LINK_PROMPT_VERSION,
        "prompt_sha256": PROMPT_SHA256,
        "schema_sha256": SCHEMA_SHA256,
        "catalog_sha256": expected_catalog_sha256,
        "witness_resolution": WITNESS_RESOLUTION,
        "resolved_response_sha256": r4._hash(resolved),
        "validation_backend": "UNCHANGED_R4_VALIDATE_LINK_RESPONSE",
    })
    return result
