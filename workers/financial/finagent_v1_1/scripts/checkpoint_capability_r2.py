"""Snapshot a measured DEV revision, without promoting it to a service/test freeze."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
from finagent_v11.storage import digest, read_json, verify_v1_integrity, write_json


def checkpoint(attempt, junit, privacy, additional_junit=None):
    attempt, junit, privacy = map(lambda path: Path(path).resolve(), (attempt, junit, privacy))
    if attempt.parent != OWN / "runs" or not attempt.name.startswith(("capability_r2", "capability_r3")):
        raise ValueError("unregistered checkpoint boundary")
    prereg = read_json(attempt / "preregistration.json")
    lock = read_json(attempt / "prediction_lock.json")
    if lock.get("PREDICTIONS_LOCKED") is not True or digest(attempt / "preregistration.json") != lock["preregistration_sha256"]:
        raise ValueError("prediction/preregistration lock drift")
    for path, expected in prereg["implementation_pins"].items():
        if digest(path) != expected:
            raise ValueError("source drift before checkpoint")
    for item in lock["predictions"]:
        if digest(item["path"]) != item["sha256"]:
            raise ValueError("prediction drift before checkpoint")
    result_path = attempt / "evaluation/summary.json"
    results = read_json(result_path)
    publication = read_json(attempt / "report_manifest.json")
    if (publication["summary_sha256"] != digest(result_path)
            or publication["report_sha256"] != digest(attempt / "report.md")):
        raise ValueError("publication drift")
    suites = list(ET.parse(junit).getroot().iter("testsuite"))
    tests = {name: sum(int(suite.get(name, 0)) for suite in suites)
             for name in ("tests", "failures", "errors", "skipped")}
    if not tests["tests"] or any(tests[name] for name in ("failures", "errors", "skipped")):
        raise ValueError("full technical test receipt is not green")
    additional = None
    if additional_junit is not None:
        additional_junit = Path(additional_junit).resolve()
        extra_suites = list(ET.parse(additional_junit).getroot().iter("testsuite"))
        extra_counts = {name: sum(int(suite.get(name, 0)) for suite in extra_suites)
                        for name in ("tests", "failures", "errors", "skipped")}
        if not extra_counts["tests"] or any(extra_counts[name] for name in ("failures", "errors", "skipped")):
            raise ValueError("addendum test receipt failed")
        additional = {"counts": extra_counts, "path": str(additional_junit.relative_to(OWN)),
                      "sha256": digest(additional_junit), "classification": "FOCUSED_ADDENDUM_NOT_ADDITIVE_UNIQUE_TOTAL"}
    scan = read_json(privacy)
    if scan["status"] != "PASS_CONFIGURED_SECRET_LITERAL_SCAN":
        raise ValueError("secret literal scan failed")
    integrity = verify_v1_integrity(OWN.parent)
    registration = read_json(OWN / "configs/datasets.json")
    for config in registration["datasets"].values():
        if digest(OWN.parent / config["gold_path"]) != config["gold_sha256"]:
            raise ValueError("original Gold changed")
    output = attempt / "checkpoint"
    output.mkdir(exist_ok=False)
    pins = {}
    for directory in ("src", "scripts", "configs", "docs", "tests"):
        for path in sorted((OWN / directory).rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix in {".py", ".json", ".md", ".ps1", ".cjs"}:
                relative = str(path.relative_to(OWN))
                pins[relative] = digest(path)
                target = output / "source_snapshot" / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(path.read_bytes())
                if digest(target) != pins[relative]:
                    raise ValueError("source snapshot is not byte-exact")
    status = {
        "status": results["status"], "version": "1.1.0.dev3",
        "candidate_revision": attempt.name, "algorithm_identity_authority": "preregistration.implementation_pins",
        "prediction_version_labels_are_not_algorithm_identity": True,
        "benchmark_summary": str(result_path.relative_to(OWN)), "benchmark_summary_sha256": digest(result_path),
        "report_path": str((attempt / "report.md").relative_to(OWN)),
        "primary_arm": results["policy"]["primary_arm"],
        "primary_results": [row for row in results["results"] if row["arm"] == results["policy"]["primary_arm"]],
        "technical_tests_junit": tests, "test_report_path": str(junit.relative_to(OWN)),
        "test_report_sha256": digest(junit), "privacy_verification": scan,
        "additional_technical_tests": additional,
        "v1_integrity": integrity, "frozen_v1_modified": False, "gold_modified": False,
        "fpt_content_read": False, "hpg_qa_accuracy_measured": False,
        "full_semantic_accuracy_proven": False, "unseen_generalization_proven": False,
        "production_release_approved": False, "service_promoted": False,
        "checkpoint_not_release_or_test_freeze": True,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    readiness = attempt / "evaluation/production_readiness_v2.json"
    if readiness.exists():
        status["production_readiness_report"] = str(readiness.relative_to(OWN))
        status["production_readiness_sha256"] = digest(readiness)
    write_json(output / "status.json", status)
    write_json(output / "implementation_manifest.json", {
        "classification": "MEASURED_DEV_CHECKPOINT_NOT_RELEASE_FREEZE", "package_pins": pins,
        "source_snapshot_byte_exact": True, "status_sha256": digest(output / "status.json"),
        "preregistration_sha256": digest(attempt / "preregistration.json"),
        "prediction_lock_sha256": digest(attempt / "prediction_lock.json"),
        "production_release_approved": False})
    advisory = OWN / "STATUS.json"
    if advisory.exists():
        (output / "previous_STATUS.json").write_bytes(advisory.read_bytes())
    advisory.write_text(json.dumps(status, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")
    return {"status": status["status"], "checkpoint": str(output), "source_pins": len(pins),
            "v1_integrity": integrity}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--attempt", type=Path, required=True)
    parser.add_argument("--junit", type=Path, required=True)
    parser.add_argument("--privacy", type=Path, required=True)
    parser.add_argument("--additional-junit", type=Path)
    args = parser.parse_args()
    print(json.dumps(checkpoint(args.attempt, args.junit, args.privacy, args.additional_junit), ensure_ascii=False, indent=2))
