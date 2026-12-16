"""Read-only projection of saved full frozen-v1 runs, never a new prediction."""

from copy import deepcopy
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path

from .facts import _numeric


FROZEN_RUN_REGISTRY_SHA256 = "58bf6d7e25688a2c5f4aec3f9c4724b7137f5d7028f5e5274540f8444ab3b0e6"
FROZEN_PIPELINE_SHA256 = "d498cb78b5a2f8b4739bb29935a1c580a0264ef2995bad944ec15b81fd246b5f"
_DATASETS = {
    "sawaco_dev": {
        "prediction": "runs/dev_regression", "generation": "runs/generation",
        "questions": "phase9_9_reconstruction_audit/blocker_resolution/queries_dev_gold_stripped.jsonl",
        "dataset_id": "SAWACO_DEV",
    },
    "acb_dev2": {
        "prediction": "runs/acb_heldout/predictions", "generation": "runs/acb_heldout/generation",
        "questions": "heldout_acb_2025_h1/QA/questions_inference.jsonl",
        "dataset_id": "ACB_2025_H1_HELDOUT",
    },
}
_PREDICTION_FILES = (
    "structured_answer_plans.jsonl", "structure_candidates.jsonl", "inference_trace.jsonl",
    "e1_plans.jsonl", "dense_top20.jsonl", "bm25_top20.jsonl", "rrf_rankings.jsonl",
    "raw_top5.jsonl", "atomic_rankings.jsonl", "c2_predictions.jsonl",
    "operation_predictions.jsonl", "prediction_runtime.json", "raw_runtime.json",
)
_SOURCE_FIELDS = ("source_document_id", "page", "block_id", "table_id", "row", "col")
_METADATA_FIELDS = ("unit", "period_start", "period_end", "period_kind", "scope", "basis", "sign_convention")
_FULL_PIPELINE_DECISIONS = {
    "chunker": "C1", "model": "BAAI/bge-m3", "dense": "normalized_float32_FAISS_IP",
    "raw_dense_top_k": 20, "raw_bm25_top_k": 20, "raw_rrf_k": 60, "raw_top_k": 5,
    "atomic": "S2_HYBRID_RRF", "non_calculation_selector": "C2_TARGET",
    "matcher": "E1_CONSTRAINT_AWARE_K20", "verbalization": "PRODUCTION_PHASE9_6_CELL18",
}


def _require(condition, message):
    if not condition:
        raise ValueError("FROZEN_BASELINE_INTEGRITY: " + message)


def _inside(root, name):
    result = (root / name).resolve()
    _require(result.is_relative_to(root) and result != root, "path escapes root")
    return result


def _bytes(path, pins, expected=None, size=None):
    value = path.read_bytes()
    sha = hashlib.sha256(value).hexdigest()
    _require(expected is None or sha == expected, "hash drift: " + str(path))
    _require(size is None or len(value) == size, "size drift: " + str(path))
    pins[str(path)] = {"sha256": sha, "size_bytes": len(value)}
    return value


def _pairs(items):
    result = {}
    for key, value in items:
        _require(key not in result, "duplicate JSON key")
        result[key] = value
    return result


def _json(value):
    def invalid_constant(value):
        raise ValueError("nonfinite JSON constant: " + value)
    return json.loads(value, object_pairs_hook=_pairs, parse_constant=invalid_constant)


def _records(value):
    return [_json(line) for line in value.decode("utf-8").splitlines() if line.strip()]


def _artifact_map(records):
    answer = {}
    for record in records:
        _require(record["path"] not in answer, "duplicate artifact pin")
        answer[record["path"]] = record
    return answer


def _dataset(dataset):
    _require(dataset in _DATASETS, "unregistered dataset")
    return _DATASETS[dataset]


def baseline_input_paths(project, dataset, *, expected_run_registry_sha256=FROZEN_RUN_REGISTRY_SHA256,
                         expected_pipeline_sha256=FROZEN_PIPELINE_SHA256):
    """List explicit read dependencies so the caller can install its own guard."""
    project = Path(project).resolve()
    base = project / "finagent_final"
    config = _dataset(dataset)
    pins = {}
    registry = _json(_bytes(base / "FINAL_RUN_MANIFEST.json", pins, expected_run_registry_sha256))
    package = _json(_bytes(base / "FINAL_PIPELINE_MANIFEST.json", pins, expected_pipeline_sha256))
    prediction_name = config["prediction"] + "/prediction_manifest.json"
    item = _artifact_map(registry["artifacts"])[prediction_name]
    prediction = _json(_bytes(base / prediction_name, pins, item["sha256"], item["size_bytes"]))
    names = ["FINAL_RUN_MANIFEST.json", "FINAL_PIPELINE_MANIFEST.json",
             config["prediction"] + "/prediction_manifest.json",
             config["generation"] + "/generation_manifest.json",
             config["generation"] + "/final_answers.jsonl"]
    names += [config["prediction"] + "/" + name for name in _PREDICTION_FILES]
    names += list(package["package_hashes"])
    return list(dict.fromkeys([_inside(base, name) for name in names]
                             + [_inside(project, name) for name in prediction["input_hashes"]]))


def _ordered(records, ids, *, name, questions=None):
    _require(isinstance(records, list) and all(isinstance(row, dict) for row in records), "invalid " + name)
    _require([row.get("qa_id") for row in records] == ids, "identity/order mismatch: " + name)
    if questions is not None:
        _require(all(row.get("question") == question["question"] for row, question in zip(records, questions)),
                 "question mismatch: " + name)
    return {row["qa_id"]: row for row in records}


def _fingerprint(plan):
    value = {key: item for key, item in plan.items() if key != "plan_fingerprint"}
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _plain_scalar(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return str(number) if number.is_finite() else None


def _project_evidence(evidence, candidate, role=None, operand=None):
    identifier = candidate.get("source_unit_id") or evidence["evidence_id"]
    result = {"fact_id": identifier, "source_unit_id": identifier,
              "evidence_label": evidence["label"], "candidate_found": bool(candidate),
              "candidate_type": candidate.get("candidate_type", evidence.get("candidate_type")),
              "raw_value": evidence.get("value"), "metric": candidate.get("row_label"),
              "column_path": deepcopy(candidate.get("column_path") or []),
              "period_aliases": deepcopy(candidate.get("period_aliases") or [])}
    for field in _SOURCE_FIELDS + _METADATA_FIELDS:
        result[field] = candidate.get(field) if candidate.get(field) is not None else evidence.get(field)
    if operand:
        for field in _METADATA_FIELDS:
            if operand.get(field) is not None:
                result[field] = operand[field]
    result["value"] = _plain_scalar(operand.get("value")) if operand else _numeric(evidence.get("value"), result.get("unit"))
    if role:
        result["role"] = role
    result["projection_origin"] = "SAVED_FROZEN_BACKEND_PLAN_NOT_FINAL_ANSWER_CLAIM"
    result["unsupported_metadata"] = [field for field in ("unit", "period_end", "period_kind", "scope", "basis")
                                      if result.get(field) in (None, "", "unknown")]
    if result["value"] is None:
        result["numeric_projection_status"] = "NONNUMERIC_OR_AMBIGUOUS_NATIVE_SCALAR"
    return result


def _answer_status(answer):
    if answer.get("generation_mode") == "deterministic_abstention":
        return "BASELINE_ABSTENTION"
    if answer.get("api_ok") is not True:
        return "BASELINE_GENERATION_FAILURE"
    if answer.get("parse_ok") is not True:
        return "BASELINE_PARSE_FAILURE"
    return "BASELINE_ANSWERED" if answer.get("answer_text") else "BASELINE_EMPTY_ANSWER"


def project_saved_record(plan, answer, candidate_row, retrieval):
    """Expose saved values without completing metadata or rewriting model prose."""
    _require(plan.get("plan_fingerprint") == _fingerprint(plan), "plan fingerprint mismatch")
    _require(answer.get("plan_fingerprint") == plan["plan_fingerprint"], "generation/plan fingerprint mismatch")
    _require(answer.get("qa_id") == plan["qa_id"] == candidate_row.get("qa_id"), "record identity mismatch")
    candidates = {item["candidate_id"]: item for item in candidate_row.get("candidates", [])}
    _require(len(candidates) == len(candidate_row.get("candidates", [])), "duplicate candidate IDs")
    allowed = plan.get("allowed_evidence") or []
    _require(len({item["label"] for item in allowed}) == len(allowed), "duplicate evidence labels")
    _require([item["evidence_id"] for item in allowed] == plan.get("allowed_evidence_ids"), "plan evidence IDs mismatch")
    _require([item["label"] for item in allowed] == plan.get("allowed_evidence_labels"), "plan evidence labels mismatch")
    selected = [_project_evidence(item, candidates.get(item["evidence_id"], {})) for item in allowed]
    by_label = {item["evidence_label"]: item for item in selected}
    used = answer.get("used_evidence_labels") or []
    citations = [deepcopy(by_label[label]) for label in used if label in by_label]
    calculations = deepcopy(plan.get("calculation"))
    claims, role_projection = [], {}
    if calculations:
        allowed_by_id = {item["evidence_id"]: item for item in allowed}
        operands = calculations.get("operands") or []
        item_roles = [f"item_{index}" for index in range(1, len(operands) + 1)]
        if calculations.get("operation") in {"sum", "average"} and [item.get("role") for item in operands] == item_roles:
            role_projection = {old: f"term_{index}" for index, old in enumerate(item_roles, 1)}
        for operand in operands:
            evidence = allowed_by_id.get(operand.get("evidence_id"))
            if evidence:
                claim = _project_evidence(evidence, candidates.get(evidence["evidence_id"], {}),
                                          role_projection.get(operand.get("role"), operand.get("role")), operand)
                claim["original_role"] = operand.get("role")
                claims.append(claim)
        calculations["unit"] = calculations.get("unit", calculations.get("unit_hint"))
    else:
        claims = [dict(item, role=f"value_{index}") for index, item in enumerate(selected, 1)
                  if item.get("value") is not None]
    bindings = {item["role"]: deepcopy(item) for item in claims if item.get("role")}
    _require(len(bindings) == len(claims), "duplicate/missing projected roles")
    return {"qa_id": plan["qa_id"], "question": plan["question"],
            "status": _answer_status(answer), "answer_text": answer.get("answer_text", ""),
            "citations": citations, "selected_plan_citations": selected,
            "bindings": bindings, "answer_components": deepcopy(claims), "backend_claims": deepcopy(claims),
            "calculation": calculations, "query_spec": None, "retrieval": deepcopy(retrieval),
            "baseline_plan": deepcopy(plan), "baseline_generation": deepcopy(answer),
            "baseline_role_projection": role_projection,
            "projection_classification": "SAVED_FULL_FROZEN_V1_NOT_FRESH_INFERENCE_NOT_VERIFIED_V11_DRAFT",
            "unknown_used_evidence_labels": [label for label in used if label not in by_label],
            "unsupported_metadata": {item["source_unit_id"]: item["unsupported_metadata"] for item in selected},
            "baseline_structured_projection": {"selected_evidence": deepcopy(selected), "numeric_claims": deepcopy(claims),
                                                "calculation": deepcopy(calculations),
                                                "is_original_answer_text_verified": False}}


def load_frozen_baseline(project, dataset, questions, *, expected_run_registry_sha256=FROZEN_RUN_REGISTRY_SHA256,
                         expected_pipeline_sha256=FROZEN_PIPELINE_SHA256):
    """Verify the saved dependency chain, then project; never read Gold or call inference."""
    project = Path(project).resolve()
    base = project / "finagent_final"
    config, pins = _dataset(dataset), {}
    registry = _json(_bytes(base / "FINAL_RUN_MANIFEST.json", pins, expected_run_registry_sha256))
    package = _json(_bytes(base / "FINAL_PIPELINE_MANIFEST.json", pins, expected_pipeline_sha256))
    _require(registry["source_package_manifest_sha256"] == expected_pipeline_sha256, "registry/package identity mismatch")
    for name, expected in package["package_hashes"].items():
        _bytes(_inside(base, name), pins, expected)
    registry_pins = _artifact_map(registry["artifacts"])

    def registered(name):
        _require(name in registry_pins, "artifact absent from run registry: " + name)
        item = registry_pins[name]
        return _bytes(_inside(base, name), pins, item["sha256"], item["size_bytes"])

    prediction_name = config["prediction"] + "/prediction_manifest.json"
    prediction = _json(registered(prediction_name))
    generation = _json(registered(config["generation"] + "/generation_manifest.json"))
    _require(prediction.get("PREDICTIONS_LOCKED") is True and prediction.get("gold_reads_before_lock") == 0,
             "saved predictions not isolated and locked")
    _require(prediction.get("dataset_id") == config["dataset_id"], "saved dataset mismatch")
    _require(prediction.get("package_manifest_sha256") == expected_pipeline_sha256, "prediction/package mismatch")
    _require(generation.get("prediction_manifest_sha256") == pins[str(base / prediction_name)]["sha256"], "generation/prediction mismatch")
    _require(generation.get("gold_content_reads") == 0 and generation.get("guard") == "DIAGNOSTIC_ONLY",
             "generation isolation/contract mismatch")
    prediction_pins = _artifact_map(prediction["artifacts"])
    payloads = {}
    for name in _PREDICTION_FILES:
        _require(name in prediction_pins, "missing prediction dependency: " + name)
        item = prediction_pins[name]
        payloads[name] = _bytes(_inside(base, config["prediction"] + "/" + name), pins, item["sha256"], item["size_bytes"])
    for name, expected in prediction["input_hashes"].items():
        _bytes(_inside(project, name), pins, expected)
    _require(all(set(row) == {"qa_id", "question"} for row in questions), "questions must be inference-only")
    source_questions = _records(_bytes(_inside(project, config["questions"]), pins, prediction["input_hashes"][config["questions"]]))
    _require(source_questions == questions, "provided questions differ from frozen source questions/order")
    ids = [row["qa_id"] for row in questions]
    _require(len(set(ids)) == len(ids) and len(ids) == prediction.get("qa_count") == 50,
             "question count or unique IDs mismatch")
    _require(ids == prediction.get("qa_ids"), "manifest question order mismatch")
    plans = _ordered(_records(payloads["structured_answer_plans.jsonl"]), ids, name="plans", questions=questions)
    candidates = _ordered(_records(payloads["structure_candidates.jsonl"]), ids, name="candidates", questions=questions)
    _ordered(_records(payloads["inference_trace.jsonl"]), ids, name="inference trace", questions=questions)
    rankings = {name: _ordered(_records(payloads[name]), ids, name=name)
                for name in ("raw_top5.jsonl", "atomic_rankings.jsonl")}
    final_bytes = registered(config["generation"] + "/final_answers.jsonl")
    _require(hashlib.sha256(final_bytes).hexdigest() == generation.get("final_answers_sha256"), "generation answers hash mismatch")
    answers = _ordered(_records(final_bytes), ids, name="final answers")
    predictions = [project_saved_record(plans[identifier], answers[identifier], candidates[identifier],
                                       {name: rows[identifier] for name, rows in rankings.items()}) for identifier in ids]
    runtime = _json(payloads["prediction_runtime.json"])
    _require(runtime.get("cached_prediction_inputs") is False and runtime.get("gold_content_reads") == 0,
             "saved runtime cache/isolation mismatch")
    decisions = runtime.get("scientific_decisions") or {}
    _require(all(decisions.get(key) == value for key, value in _FULL_PIPELINE_DECISIONS.items()),
             "saved runtime is not the full frozen production pipeline")
    return {"predictions": predictions, "input_pins": pins,
            "provenance": {"classification": "SAVED_COMPLETE_FROZEN_V1_BASELINE_NOT_FRESH_RERUN",
                           "dataset": dataset, "qa_count": len(predictions),
                           "run_registry_sha256": expected_run_registry_sha256,
                           "package_manifest_sha256": expected_pipeline_sha256,
                           "historical_pipeline": deepcopy(decisions),
                           "historical_model_revision": deepcopy(runtime.get("model_revision")),
                           "historical_input_guard_exception": prediction.get("raw_input_guard_exception_applied"),
                           "historical_generation_manifest": generation,
                           "baseline_has_raw_dense_atomic_e1_production_verbalization": True,
                           "fresh_network_calls": 0, "fresh_model_calls": 0, "gold_content_reads": 0,
                           "original_answer_text_preserved": True,
                           "metadata_completed_from_gold_or_sources": False,
                           "final_answer_semantic_verification": "NOT_PERFORMED_BY_ADAPTER"}}
