"""Additive R5 reference boundary for human-approved failure-inclusive outcomes.

The frozen R5 runner and evaluator remain byte-identical. Only their reference
validator is temporarily bound to this module; the runner also adds this file
and the evaluator entrypoint to its existing implementation pin registry.
The original _preregister writes the returned baseline_reference, including the
addendum below, once before any new predictions. No policy file is rewritten.
"""

import argparse
from contextlib import contextmanager
import hashlib
import importlib
import json
from pathlib import Path
import sys


OWN = Path(__file__).resolve().parents[1]
DATASETS = ("sawaco_dev", "acb_dev2")
APPROVAL = "HUMAN_APPROVED_PRE_GOLD_OUTCOME_COLLECTION"
ADAPTER_CLASSIFICATION = "ADDITIVE_OUTCOME_REFERENCE_BOUNDARY_NOT_SCIENTIFIC_ALGORITHM_CHANGE"
ADAPTER_FILES = ("r5_outcome_reference_addendum.py", "evaluate_capability_r5_outcomes.py")
CORE_PINS = {
    "run_capability_r5.py": "562e189cafc70ef4196d83d3fec50e5e97acc7d46609146c82f57611b283699b",
    "evaluate_capability_r5.py": "336a9aee2a6120b80996cfbf73b2bb38c4cbd9b6714507bdd8c448fe3176e55f",
}
BASELINE_ADDENDUM = {
    "schema_version": "baseline_outcome_collection_addendum_r5_v1", "status": APPROVAL,
    "generation_outcomes_materialized": True, "success_not_required": True,
    "scientific_algorithms_changed": False, "added_before_generation": True,
    "collection_claim_scope": "TARGET_COLLECTION_PROTOCOL_ACTUAL_RESULT_RECORDED_IN_JOINT_LOCK",
}


def require(condition, message):
    if not condition:
        raise ValueError("R5_OUTCOME_REFERENCE: " + message)


def safe(path):
    path = Path(path).resolve()
    parts = [part.casefold() for part in path.parts]
    require(not any(part.startswith("qa_gold") or "fpt" in part or part.startswith("hpg_")
                    or part == "ingestion_hpg_v1" for part in parts) and path.name != ".env",
            "Gold/FPT/HPG/secret path prohibited")
    return path


def digest(path):
    with safe(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def read_json(path):
    def pairs(items):
        value = {}
        for key, item in items:
            require(key not in value, "duplicate JSON key")
            value[key] = item
        return value

    def invalid(value):
        raise ValueError("Nonfinite JSON value: " + value)

    return json.loads(safe(path).read_bytes(), object_pairs_hook=pairs, parse_constant=invalid)


def read_jsonl(path):
    return [json.loads(line) for line in safe(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def inside(root, relative):
    root = Path(root).resolve()
    path = safe(root / relative)
    require(not Path(relative).is_absolute() and path != root and path.is_relative_to(root), "artifact boundary escape")
    require(not any(part.casefold() in {"evaluation", "evaluations"} for part in path.relative_to(root).parts),
            "evaluation artifacts prohibited before the joint lock")
    return path


def verify_core_sources(project):
    own = Path(project).resolve() / "finagent_v1_1"
    pins = {}
    for name, expected in CORE_PINS.items():
        path = own / "scripts" / name
        require(digest(path) == expected, "original R5 source drift: " + name)
        pins[str(path)] = expected
    return pins


def adapter_implementation_pins(project):
    own = Path(project).resolve() / "finagent_v1_1"
    return {str(own / "scripts" / name): digest(own / "scripts" / name) for name in ADAPTER_FILES}


def _verify_pins(project, pins, label):
    require(isinstance(pins, dict) and pins, "missing " + label + " pins")
    result = {}
    for name, expected in pins.items():
        path = safe(name)
        require(path.is_relative_to(project) and isinstance(expected, str) and len(expected) == 64,
                "invalid " + label + " pin")
        require(digest(path) == expected, label + " pin drift")
        result[str(path)] = expected
    return result


def _verify_artifacts(root, artifacts):
    require(isinstance(artifacts, dict) and artifacts, "missing baseline artifact registry")
    pins = {}
    for relative, item in artifacts.items():
        path = inside(root, relative)
        expected = item.get("sha256") if isinstance(item, dict) else item
        require(isinstance(expected, str) and digest(path) == expected, "baseline artifact drift: " + relative)
        if isinstance(item, dict) and "size_bytes" in item:
            require(type(item["size_bytes"]) is int and path.stat().st_size == item["size_bytes"], "artifact size drift")
        pins[str(path)] = expected
    return pins


def _counts(answers):
    return {"qa_count": len(answers), "terminal_outcomes": len(answers),
            "api_failures": sum(row.get("api_ok") is not True for row in answers),
            "parse_failures": sum(row.get("parse_ok") is False for row in answers),
            "parse_failures_after_api_success": sum(row.get("api_ok") is True and row.get("parse_ok") is False for row in answers),
            "api_and_parse_success_count": sum(row.get("api_ok") is True and row.get("parse_ok", True) is True for row in answers),
            "all_outcomes_retained": True}


def _status(answer):
    if answer.get("generation_mode") == "deterministic_abstention":
        return "BASELINE_ABSTENTION"
    if answer.get("api_ok") is not True:
        return "BASELINE_GENERATION_FAILURE"
    if answer.get("parse_ok") is not True:
        return "BASELINE_PARSE_FAILURE"
    return "BASELINE_ANSWERED" if answer.get("answer_text") else "BASELINE_EMPTY_ANSWER"


def verify_reference(project, baseline):
    """Validate a joint 100-outcome reference while retaining failed outcomes.

    Content is inspected only to validate count/order/status and saved outcome
    identity. This reference is still copied only after all ten new R5 sets.
    """
    project, baseline = Path(project).resolve(), safe(baseline)
    own = project / "finagent_v1_1"
    require(baseline.parent == own / "runs" and baseline.name.startswith("live_baseline_r5_"),
            "fresh baseline canonical boundary required")
    require(not (baseline / "failure.json").exists(), "infrastructure-failed baseline cannot be a control")
    core = verify_core_sources(project)
    lock = read_json(baseline / "prediction_lock.json")
    require(lock.get("PREDICTIONS_LOCKED") is True and type(lock.get("gold_reads_before_lock")) is int
            and lock["gold_reads_before_lock"] == 0 and lock.get("fresh_live_baseline") is True
            and type(lock.get("qa_count")) is int and lock["qa_count"] == 100
            and lock.get("generation_outcomes_materialized") is True,
            "baseline joint materialized outcome lock/isolation invalid")
    pins = {str(baseline / "prediction_lock.json"): digest(baseline / "prediction_lock.json")}
    for name in ("preregistration", "access_log", "outcome_collection_receipt"):
        path = baseline / (name + ".json")
        require(digest(path) == lock.get(name + "_sha256"), "baseline lock metadata drift: " + name)
        pins[str(path)] = lock[name + "_sha256"]
    prereg, access = read_json(baseline / "preregistration.json"), read_json(baseline / "access_log.json")
    addendum = prereg.get("outcome_collection_addendum", {})
    require(prereg.get("stage") == "PRE_GOLD" and isinstance(addendum, dict)
            and all(type(addendum.get(key)) is type(value) and addendum[key] == value for key, value in BASELINE_ADDENDUM.items()),
            "human-approved pre-Gold outcome addendum was not registered")
    require(access.get("gold_content_reads") == 0 and access.get("gold_reads_before_lock", 0) == 0
            and access.get("fpt_content_reads") == 0 and access.get("old_predictions_used_for_inference") is False
            and access.get("denied_events", access.get("denied")) == [], "baseline isolation receipt invalid")
    pins.update(_verify_pins(project, prereg.get("implementation_pins"), "baseline implementation"))
    pins.update(_verify_pins(project, prereg.get("dependency_pins"), "baseline dependency"))
    pins.update(core)
    artifacts = _verify_artifacts(baseline, lock.get("attempt_artifacts"))
    pins.update(artifacts)
    receipt_path = baseline / "outcome_collection_receipt.json"
    require(str(receipt_path) in artifacts and artifacts[str(receipt_path)] == lock["outcome_collection_receipt_sha256"],
            "outcome collection receipt absent from artifact registry")
    receipt = read_json(receipt_path)
    require(receipt.get("schema_version") == BASELINE_ADDENDUM["schema_version"] and receipt.get("status") == APPROVAL
            and type(receipt.get("qa_count")) is int and receipt["qa_count"] == 100
            and receipt.get("generation_outcomes_materialized") is True, "outcome collection receipt invalid")
    items = lock.get("predictions")
    require(isinstance(items, list) and len(items) == 2 and all(isinstance(item, dict) for item in items)
            and {item.get("dataset") for item in items} == set(DATASETS), "joint baseline matrix incomplete")
    predictions, counts, complete = {}, {}, []
    for dataset in DATASETS:
        item = next(item for item in items if item["dataset"] == dataset)
        path, runtime = baseline / dataset / "predictions.jsonl", baseline / dataset / "prediction_runtime.json"
        final = baseline / dataset / "generation/final_answers.jsonl"
        generation_path = baseline / dataset / "generation/generation_manifest.json"
        require(item.get("arm") == "full_v1_live" and type(item.get("qa_count")) is int and item["qa_count"] == 50
                and Path(item.get("path", "")).resolve() == path and Path(item.get("runtime_path", "")).resolve() == runtime,
                "baseline canonical prediction/runtime path changed")
        for artifact in (path, runtime, final, generation_path):
            require(str(artifact) in artifacts, "required baseline outcome artifact absent")
        require(digest(path) == item.get("sha256") == artifacts[str(path)]
                and digest(runtime) == item.get("runtime_sha256") == artifacts[str(runtime)], "baseline prediction/runtime drift")
        rows, answers, generation = read_jsonl(path), read_jsonl(final), read_json(generation_path)
        ids = item.get("qa_ids")
        require(isinstance(ids, list) and len(ids) == len(set(ids)) == 50
                and all(isinstance(value, str) and value for value in ids)
                and len(rows) == len(answers) == 50
                and [row.get("qa_id") for row in rows] == [row.get("qa_id") for row in answers] == ids,
                "baseline 50 terminal outcomes/QA order incomplete")
        require(all(isinstance(row.get("question"), str) and row["question"].strip() for row in rows),
                "baseline question schema invalid")
        require(all(type(answer.get("api_ok")) is bool and ("parse_ok" not in answer or type(answer["parse_ok"]) is bool)
                    for answer in answers), "terminal outcome state schema invalid")
        for row, answer in zip(rows, answers):
            require(canonical(row.get("baseline_generation")) == canonical(answer)
                    and row.get("status") == _status(answer)
                    and row.get("answer_text") == answer.get("answer_text", ""),
                    "baseline generation/status projection drift")
        require(generation.get("qa_count") == generation.get("generated_answer_count") == 50
                and generation.get("final_answers_sha256") == artifacts[str(final)]
                and type(generation.get("gemini_generation_complete")) is bool
                and generation.get("gold_files_opened_by_wrapper") is False
                and generation.get("frozen_source_modified") is False
                and generation.get("contract") == "PRODUCTION_CELL18_NOT_ABLATION"
                and generation.get("guard") == "DIAGNOSTIC_ONLY", "frozen generation outcome identity invalid")
        counts[dataset] = _counts(answers)
        flag_success = counts[dataset]["api_and_parse_success_count"] == 50
        require(not generation["gemini_generation_complete"] or flag_success, "generation success flag contradicts outcome errors")
        complete.append(generation["gemini_generation_complete"] and flag_success)
        predictions[dataset] = dict(item)
    successful = all(value["api_and_parse_success_count"] == 50 for value in counts.values())
    require(canonical(receipt.get("per_dataset_counts")) == canonical(counts)
            and canonical(lock.get("per_dataset_counts")) == canonical(counts), "outcome counts drift")
    require(type(receipt.get("all_generation_successful")) is bool and receipt["all_generation_successful"] == successful
            and type(lock.get("all_generation_successful")) is bool and lock["all_generation_successful"] == successful
            and type(receipt.get("gemini_generation_complete")) is bool and receipt["gemini_generation_complete"] == all(complete)
            and type(lock.get("gemini_generation_complete")) is bool and lock["gemini_generation_complete"] == all(complete),
            "outcome completion/success flags contradict persisted results")
    adapter_pins = adapter_implementation_pins(project)
    provenance = {"schema_version": "r5_outcome_reference_boundary_addendum_v1", "status": APPROVAL,
                  "classification": ADAPTER_CLASSIFICATION, "baseline_gemini_generation_complete": all(complete),
                  "generation_outcomes_materialized": True, "baseline_all_generation_successful": successful,
                  "per_dataset_counts": counts, "outcome_collection_receipt_path": str(receipt_path),
                  "outcome_collection_receipt_sha256": lock["outcome_collection_receipt_sha256"],
                  "success_gate_replaced_only_by_registered_materialized_outcomes": True,
                  "pre_gold_reference_content_usage": "BOUNDARY_VALIDATION_ONLY_NOT_SCIENTIFIC_INPUT",
                  "baseline_failure_statuses_and_prose_unchanged": True, "scientific_algorithms_changed": False,
                  "new_arm_inference_unchanged": True, "old_metric_functions_unchanged": True,
                  "original_r5_source_pins": core, "adapter_implementation_pins": adapter_pins}
    return {"path": str(baseline), "classification": "RECORDED_FRESH_RUN_REFERENCE",
            "used_as_input_to_new_predictions": False, "prediction_lock_sha256": pins[str(baseline / "prediction_lock.json")],
            "preregistration_sha256": lock["preregistration_sha256"], "access_log_sha256": lock["access_log_sha256"],
            "predictions": predictions, "pins": pins, "outcome_reference_addendum": provenance}


def evaluator_verify_reference(project, prereg, dependencies, questions, controls):
    """Post-lock reference validator; the unchanged evaluator owns the Gold gate."""
    reference = prereg.get("baseline_reference")
    require(prereg.get("stage") == "PRE_GOLD" and isinstance(reference, dict), "R5 preregistration/reference absent")
    current = verify_reference(project, reference.get("path", ""))
    require(canonical(reference) == canonical(current), "preregistered outcome reference/addendum drift")
    registered = prereg.get("implementation_pins", {})
    require(all(registered.get(path) == expected for path, expected in adapter_implementation_pins(project).items()),
            "outcome boundary/evaluator wrapper not pinned before predictions")
    normalized = {Path(path).resolve(): expected for path, expected in dependencies.items()}
    require(all(normalized.get(Path(path)) == expected for path, expected in current["pins"].items()),
            "outcome reference pins missing from R5 dependency registry")
    for dataset in DATASETS:
        path = Path(current["predictions"][dataset]["path"])
        rows = read_jsonl(path)
        targets = questions.get(dataset)
        require(isinstance(targets, list) and len(targets) == 50
                and [row["qa_id"] for row in rows] == [row.get("qa_id") for row in targets]
                and all(row["question"] == target.get("question") for row, target in zip(rows, targets)),
                "baseline reference question/count/order differs from R5")
        require(safe(controls[dataset]).read_bytes() == safe(path).read_bytes(), "baseline control must be a byte-exact copy")
    return {"classification": "RECORDED_FRESH_RUN_REFERENCE_NOT_NEW_EMBEDDINGS_OR_GENERATION",
            "path": current["path"], "prediction_lock_sha256": current["prediction_lock_sha256"],
            "copied_predictions_byte_exact": True, "reference_question_count": 100,
            "outcome_reference_addendum": current["outcome_reference_addendum"]}


@contextmanager
def runner_bindings(runner, project):
    verify_core_sources(project)
    original_validator, original_pins = runner.verify_baseline_reference, runner.implementation_pins

    def additive_pins():
        return {**original_pins(), **adapter_implementation_pins(project)}

    runner.verify_baseline_reference, runner.implementation_pins = verify_reference, additive_pins
    try:
        yield
    finally:
        runner.verify_baseline_reference, runner.implementation_pins = original_validator, original_pins


def run_stage(project, output, baseline, stage):
    require(stage in {"preflight", "predict", "evaluate"}, "unregistered R5 outcome stage")
    verify_core_sources(project)
    if stage == "evaluate":
        prereg = read_json(Path(output).resolve() / "preregistration.json")
        require(safe(baseline) == safe(prereg.get("baseline_reference", {}).get("path", "")),
                "CLI baseline differs from preregistered baseline reference")
        return evaluate(project, output)
    sys.path.insert(0, str(OWN / "scripts"))
    runner = importlib.import_module("run_capability_r5")
    with runner_bindings(runner, project):
        result = getattr(runner, stage)(project, output, baseline)
    return {**result, "outcome_reference_boundary": ADAPTER_CLASSIFICATION,
            "outcome_reference_protocol_status": APPROVAL, "old_scientific_algorithms_unchanged": True}


def evaluate(project, output):
    verify_core_sources(project)
    sys.path.insert(0, str(OWN / "scripts"))
    evaluator = importlib.import_module("evaluate_capability_r5")
    original = evaluator.verify_baseline_reference
    evaluator.verify_baseline_reference = evaluator_verify_reference
    try:
        result = evaluator.evaluate(project, output)
    finally:
        evaluator.verify_baseline_reference = original
    return {**result, "outcome_reference_boundary": ADAPTER_CLASSIFICATION,
            "outcome_reference_protocol_status": APPROVAL, "old_metric_functions_unchanged": True}


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, default=OWN.parent)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--stage", choices=("preflight", "predict", "evaluate"), required=True)
    args = parser.parse_args(argv)
    return run_stage(args.project_root, args.output, args.baseline, args.stage)


if __name__ == "__main__":
    print(json.dumps(main(), ensure_ascii=False, indent=2))
