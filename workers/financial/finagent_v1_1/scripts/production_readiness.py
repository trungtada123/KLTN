"""Fail-closed readiness inventory, not a deployment command or model evaluator."""

import argparse
import math
from pathlib import Path
import sys

OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
from finagent_v11.storage import digest, read_json, write_json


def assess(policy, summary, receipts):
    if not isinstance(receipts, dict):
        raise ValueError("explicit readiness receipts required")
    checks = {name: receipts.get(name) is True for name in policy["required_evidence"]}
    checks["HUMAN_APPROVED_THRESHOLDS"] = policy.get("human_approved") is True
    primary = [row for row in summary.get("results", []) if row.get("arm") == summary["policy"]["primary_arm"]]
    targets = policy["proposed_quality_targets"]
    observed = []
    for row in primary:
        metrics = row.get("strict_v2", {})
        values = {"answer_coverage_min": metrics.get("coverage"),
                  "verified_numeric_selective_accuracy_min": metrics.get("verified_numeric_selective_accuracy"),
                  "strict_calculation_accuracy_min": metrics.get("calculation_accuracy_all_calculation_questions")}
        matched = {key: type(value) in (int, float) and value >= targets[key] for key, value in values.items()}
        observed.append({"dataset": row["dataset"], "metrics": values, "target_checks": matched})
    checks["PROPOSED_NUMERIC_TARGETS"] = bool(primary) and all(all(item["target_checks"].values()) for item in observed)
    integrity = receipts.get("CANONICAL_CITATION_INTEGRITY")
    checks["CANONICAL_CITATION_INTEGRITY_TARGET"] = (type(integrity) in (int, float)
        and math.isfinite(integrity) and 0 <= integrity <= 1
        and integrity >= targets.get("canonical_citation_integrity_min", 1.0))
    checks["NEW_TEST_EVIDENCE_NOT_DEV_ONLY"] = receipts.get("UNSEEN_DOCUMENT_EVALUATION_AFTER_FREEZE") is True
    return {"status": "READY_FOR_LIMITED_PILOT_REVIEW" if all(checks.values()) else "NOT_READY_FOR_PRODUCTION",
            "checks": checks, "missing_or_failed": [key for key, passed in checks.items() if not passed],
            "observed_dev_only": observed, "quality_targets_proposed_not_approved": not policy.get("human_approved"),
            "proposed_targets_reached_does_not_authorize_release": True,
            "automatic_release_authorized": False, "deployment_executed": False,
            "independent_semantic_review_not_inferred_from_numeric_score": True,
            "receipt_bools_are_inventory_not_cryptographic_evidence": True}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--attempt", type=Path, required=True)
    parser.add_argument("--report-version", type=int, default=1)
    args = parser.parse_args()
    attempt = args.attempt.resolve()
    if attempt.parent != OWN / "runs" or not attempt.name.startswith(("capability_r2", "capability_r3")):
        raise ValueError("unregistered readiness output")
    if not 1 <= args.report_version <= 99:
        raise ValueError("invalid readiness report version")
    policy_path = OWN / "configs/production_acceptance_proposal.json"
    summary_path = attempt / "evaluation/summary.json"
    policy, summary = read_json(policy_path), read_json(summary_path)
    # No external acceptance is inferred from technical tests or a DEV score.
    report = assess(policy, summary, {})
    report.update(policy_sha256=digest(policy_path), summary_sha256=digest(summary_path))
    name = "production_readiness.json" if args.report_version == 1 else f"production_readiness_v{args.report_version}.json"
    write_json(attempt / "evaluation" / name, report)
    print(report["status"])
