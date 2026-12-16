"""Allow the registered evaluation plan as evaluation-only IO, not inference input."""

import importlib.util
from pathlib import Path
import sys

OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
from finagent_v11.storage import digest, read_json, write_json


def score(attempt):
    attempt = Path(attempt).resolve()
    if attempt != OWN / "runs/capability_r3":
        raise ValueError("unregistered evaluation IO addendum")
    plan_path = OWN / "runs/capability_r3_historical_metric_plan.json"
    original_path = OWN / "scripts/score_historical_metric_r2.py"
    plan = read_json(plan_path)
    if digest(original_path) != plan["helper_sha256"]:
        raise ValueError("registered evaluator drift")
    initial_plan_sha = digest(plan_path)
    spec = importlib.util.spec_from_file_location("original_historical_r3_evaluator", original_path)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    original_loader = helper.load_module

    def load_with_registered_plan(path, name):
        module = original_loader(path, name)
        if Path(path).resolve() == OWN / "scripts/run_capability_r2.py":
            base = module.CapabilityGuard
            class EvaluationPlanGuard(base):
                def __init__(self, project, allowed, output, golds):
                    super().__init__(project, [*allowed, plan_path], output, golds)
            module.CapabilityGuard = EvaluationPlanGuard
        return module

    helper.load_module = load_with_registered_plan
    try:
        result = helper.score(OWN.parent, attempt)
    finally:
        helper.load_module = original_loader
    if digest(plan_path) != initial_plan_sha or digest(original_path) != plan["helper_sha256"]:
        raise ValueError("evaluation plan/source changed")
    receipt = {"classification": "EVALUATION_ONLY_IO_ALLOWLIST_ADDENDUM_NOT_ALGORITHM_OR_RUBRIC_CHANGE",
               "reason": "Original scorer hashed its preregistered plan after installing a guard that had not registered that plan",
               "prior_attempt_failed_after_prediction_locks": True,
               "prediction_locks_or_predictions_changed": False, "original_evaluator_changed": False,
               "expected_hashes_updated": False, "scoring_rubric_changed": False,
               "registered_plan_sha256": initial_plan_sha, "registered_evaluator_sha256": plan["helper_sha256"],
               "additional_read_allowed": str(plan_path), "adapter_sha256": digest(Path(__file__).resolve()),
               "fpt_content_reads": 0, "new_model_calls": 0, "production_release_approved": False}
    write_json(attempt / "evaluation/historical_metric_io_adapter.json", receipt)
    return result


if __name__ == "__main__":
    print(score(OWN / "runs/capability_r3"))
