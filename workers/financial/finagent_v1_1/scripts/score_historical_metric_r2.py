"""Additive post-lock historical numeric-atoms diagnostic, never answer verification."""

import argparse
from datetime import datetime, timezone
import importlib.util
from pathlib import Path
import sys

OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))

from finagent_v11.evaluation_v2 import _expected_components, canonical_ids, decimal_scalar
from finagent_v11.storage import digest, read_json, read_jsonl, write_json


MANIFEST_SHA256 = "d498cb78b5a2f8b4739bb29935a1c580a0264ef2995bad944ec15b81fd246b5f"
SOURCE_RELATIVE = "src/finagent/evaluation/answer.py"
PLAN_NAME = "capability_r2_historical_metric_plan.json"
CLASSIFICATION = "DIAGNOSTIC_ONLY_HISTORICAL_NUMERIC_ATOMS_NOT_VERIFIED_ANSWER"
POLICY = {
    "classification": CLASSIFICATION,
    "function": "numeric_gold_match",
    "answered_statuses": ["BASELINE_ANSWERED", "VERIFIED_DRAFT"],
    "source_excerpt_counts_as_answered": False,
    "subset": "SAME_EVALUATION_V2_SUPPORTED_NUMERIC_CONTRACT",
    "gold_subset_used_to_rewrite_predictions": False,
    "status": "ADDITIVE_DIAGNOSTIC_NOT_PRIMARY_NUMERIC_ACCURACY",
    "original_prose_unchanged": True,
    "unit_period_source_checks": False,
    "irrelevant_or_date_number_matches_possible": True,
    "historical_original_denominator_reproduced": False,
    "llm_judge_calls": 0,
    "posthoc_best_arm_selection": False,
}


def load_module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def frozen_metric(project):
    base = Path(project).resolve() / "finagent_final"
    manifest = base / "FINAL_PIPELINE_MANIFEST.json"
    if digest(manifest) != MANIFEST_SHA256:
        raise ValueError("frozen evaluation manifest drift")
    expected = read_json(manifest)["package_hashes"][SOURCE_RELATIVE]
    source = base / SOURCE_RELATIVE
    if digest(source) != expected:
        raise ValueError("frozen historical metric source drift")
    module = load_module(source, "finagent_frozen_historical_numeric_metric_r2")
    return module.numeric_gold_match, {"manifest_sha256": MANIFEST_SHA256,
                                      "source_path": str(source), "source_sha256": expected}


def register(project, output=None):
    _, source = frozen_metric(project)
    plan = {"phase": "CAPABILITY_R2_PRE_GOLD_ADDITIVE_DIAGNOSTIC_REGISTRATION",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "helper_sha256": digest(Path(__file__).resolve()), "frozen_source": source,
            "policy": POLICY, "gold_content_reads": 0,
            "real_gold_scored": False, "production_release_approved": False}
    attempt = Path(output).resolve() if output is not None else OWN / "runs/capability_r2"
    if attempt.parent != OWN / "runs" or not attempt.name.startswith(("capability_r2", "capability_r3")):
        raise ValueError("unregistered historical metric attempt")
    destination = OWN / "runs" / (attempt.name + "_historical_metric_plan.json")
    plan["attempt_path"] = str(attempt)
    write_json(destination, plan)
    return {"status": "HISTORICAL_METRIC_REGISTERED_NOT_SCORED",
            "plan_path": str(destination), "plan_sha256": digest(destination)}


def evaluate_historical(predictions, gold_rows, registry, numeric_gold_match):
    """Pure in-memory grading; production caller verifies every lock before Gold IO."""
    ids = [row.get("qa_id") for row in predictions]
    gold_ids = [row.get("id", row.get("qa_id")) for row in gold_rows]
    if not ids or ids != gold_ids or len(set(ids)) != len(ids):
        raise ValueError("prediction/Gold identity/order mismatch")
    rows = []
    for prediction, target in zip(predictions, gold_rows):
        expected_ids = canonical_ids(target, registry)
        expected = _expected_components(target, expected_ids)
        supported = bool(expected) or bool(target.get("calculation")) or (
            decimal_scalar(target.get("gold_answer"), terminal_percent=True) is not None
            and target.get("category") != "narrative")
        text = prediction.get("answer_text")
        answered = prediction.get("status") in POLICY["answered_statuses"] and isinstance(text, str) and bool(text.strip())
        result = numeric_gold_match(text, target.get("gold_answer")) if answered and supported else False
        rows.append({"qa_id": prediction["qa_id"], "supported_numeric": supported, "answered": answered,
                     "numeric_atoms_match": bool(result),
                     "historical_function_returned_none": result is None,
                     "status": prediction.get("status"), "answer_text_changed": False,
                     "final_answer_verified": False})
    supported_count = sum(row["supported_numeric"] for row in rows)
    matched = sum(row["numeric_atoms_match"] for row in rows)
    return {"classification": CLASSIFICATION, "qa_count": len(rows),
            "supported_numeric_qa": supported_count, "numeric_atom_match_count": matched,
            "numeric_atom_match_rate_supported_subset": matched / supported_count if supported_count else None,
            "numeric_atom_match_rate_all_questions": matched / len(rows),
            "answered_supported_numeric_qa": sum(row["answered"] and row["supported_numeric"] for row in rows),
            "supported_numeric_no_gold_atoms_count": sum(row["historical_function_returned_none"] for row in rows),
            "answer_accuracy": None, "semantic_accuracy": None,
            "unit_period_source_checked": False, "llm_judge_calls": 0,
            "historical_original_denominator_reproduced": False, "per_question": rows}


def verify_sidecars(output, lock):
    expected = lock.get("attempt_artifacts")
    if not isinstance(expected, dict) or not expected:
        raise ValueError("missing original prediction sidecar pins")
    for name, pin in expected.items():
        path = (output / name).resolve()
        if not path.is_relative_to(output) or digest(path) != pin["sha256"] or path.stat().st_size != pin["size_bytes"]:
            raise ValueError("original prediction sidecar drift")
    excluded = {"prediction_lock.json", "access_log.json", "report.md", "report_manifest.json"}
    for path in output.rglob("*"):
        if not path.is_file():
            continue
        name = path.relative_to(output).as_posix()
        if name in expected or name in excluded or name.startswith("evaluation/"):
            continue
        raise ValueError("unexpected post-lock inference sidecar: " + name)


def score(project, output):
    project, output = Path(project).resolve(), Path(output).resolve()
    runner = load_module(OWN / "scripts/run_capability_r2.py", "capability_r2_historical_barrier")
    output = runner.configure_revision(output)
    if (output / "failure.json").exists():
        raise ValueError("failed attempt cannot be scored")
    plan_path = OWN / "runs" / (output.name + "_historical_metric_plan.json")
    plan = read_json(plan_path)
    if (plan.get("helper_sha256") != digest(Path(__file__).resolve()) or plan.get("policy") != POLICY
            or plan.get("attempt_path") != str(output)):
        raise ValueError("registered historical metric plan drift")
    metric, source = frozen_metric(project)
    if plan.get("frozen_source") != source:
        raise ValueError("registered frozen historical source drift")
    prereg, lock = read_json(output / "preregistration.json"), read_json(output / "prediction_lock.json")
    if (lock.get("PREDICTIONS_LOCKED") is not True or lock.get("gold_reads_before_lock") != 0
            or digest(output / "preregistration.json") != lock.get("preregistration_sha256")
            or digest(output / "access_log.json") != lock.get("access_log_sha256")
            or prereg["policy"] != read_json(runner.CONFIG)):
        raise ValueError("global prediction lock/policy drift")
    runner.verify_pins(prereg["implementation_pins"])
    runner.verify_pins(prereg["dependency_pins"])
    runner.validate_prediction_matrix(lock, prereg["policy"])
    verify_sidecars(output, lock)
    contexts, dependencies = runner.contexts_and_dependencies(project)
    pending = []
    for item in lock["predictions"]:
        path = Path(item["path"]).resolve()
        if (path.parent != output / item["dataset"] or digest(path) != item["sha256"]
                or item.get("qa_count") != 50):
            raise ValueError("prediction hash/path/count drift")
        if item.get("runtime_path") and digest(item["runtime_path"]) != item["runtime_sha256"]:
            raise ValueError("prediction runtime drift")
        rows = read_jsonl(path)
        questions = read_jsonl(project / contexts[item["dataset"]]["config"]["questions_path"])
        if len(rows) != 50 or [row.get("qa_id") for row in rows] != [row["qa_id"] for row in questions]:
            raise ValueError("prediction identity/order drift")
        if any(row.get("question") != question["question"] for row, question in zip(rows, questions)):
            raise ValueError("prediction question text drift")
        pending.append((item, rows))
    guard = runner.CapabilityGuard(project, dependencies, output,
                                   [project / item["config"]["gold_path"] for item in contexts.values()])
    guard.install()
    guard.predictions_locked = True
    golds, registries = {}, {}
    for dataset, context in contexts.items():
        path = project / context["config"]["gold_path"]
        if digest(path) != context["config"]["gold_sha256"]:
            raise ValueError("original Gold drift")
        golds[dataset] = read_jsonl(path)
        registries[dataset] = read_jsonl(context["sources"]["registry"])
    results = [{"dataset": item["dataset"], "arm": item["arm"],
                **evaluate_historical(rows, golds[item["dataset"]], registries[item["dataset"]], metric)}
               for item, rows in pending]
    report = {"classification": CLASSIFICATION, "policy": POLICY, "results": results,
              "registration_plan_sha256": digest(plan_path), "frozen_source": source,
              "global_prediction_lock_verified_before_gold": True, "gold_reads_before_lock": 0,
              "gold_modified": False, "predictions_modified": False,
              "guard_events": guard.events, "production_release_approved": False}
    destination = output / "evaluation"
    destination.mkdir(exist_ok=True)
    write_json(destination / "historical_numeric_atom_report.json", report)
    lines = ["# Diagnostic Numeric Atoms Theo Metric Frozen", "", f"`{CLASSIFICATION}`", "",
             "Cùng exact frozen function và cùng supported-numeric subset v2 cho mọi nhánh. "
             "Đây không phải answer accuracy được xác minh và không phải tái hiện mẫu số historical gốc. "
             "Metric có thể match số không liên quan hoặc ngày trong prose, không kiểm unit/kỳ/source. "
             "Source excerpts không tính answered. Không dùng kết quả để chọn nhánh tốt nhất sau đo.", "",
             "| Tập | Nhánh | Numeric atoms match / supported numeric | Match / toàn bộ QA |",
             "|---|---|---:|---:|"]
    for result in results:
        lines.append(f"| {result['dataset']} | {result['arm']} | {result['numeric_atom_match_count']}/"
                     f"{result['supported_numeric_qa']} | {result['numeric_atom_match_count']}/{result['qa_count']} |")
    lines += ["", "Strict v2 và common structured-claims report vẫn là các rubric riêng; "
              "không relabel numeric atoms thành semantic accuracy hoặc production acceptance.", ""]
    with (destination / "historical_numeric_atom_report.md").open("x", encoding="utf-8", newline="\n") as stream:
        stream.write("\n".join(lines))
    return {"status": "HISTORICAL_NUMERIC_DIAGNOSTIC_SCORED_NOT_ANSWER_VERIFIED", "result_sets": len(results)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, default=OWN.parent)
    parser.add_argument("--output", type=Path, default=OWN / "runs/capability_r2")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--register", action="store_true")
    mode.add_argument("--score", action="store_true")
    args = parser.parse_args()
    print(register(args.project_root, args.output) if args.register else score(args.project_root, args.output))
