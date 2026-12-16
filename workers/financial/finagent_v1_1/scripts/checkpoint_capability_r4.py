"""Measured DEV checkpoint only; never a release or an unseen-test freeze."""

import argparse
from datetime import datetime, timezone
from pathlib import Path
import shutil
import sys
import xml.etree.ElementTree as ET

OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
from finagent_v11.storage import digest, read_json, verify_v1_integrity, write_json


def checkpoint(output, test_report):
    output = Path(output).resolve()
    if output.parent != OWN / "runs" or not output.name.startswith("capability_r4"):
        raise ValueError("checkpoint outside R4 boundary")
    prereg = read_json(output / "preregistration.json")
    lock = read_json(output / "prediction_lock.json")
    if lock.get("PREDICTIONS_LOCKED") is not True or (output / "failure.json").exists():
        raise ValueError("unaccepted prediction attempt")
    report_manifest = read_json(output / "report_manifest.json")
    for relative, record in report_manifest["artifacts"].items():
        path = (output / relative).resolve()
        if not path.is_relative_to(output) or digest(path) != record["sha256"]:
            raise ValueError("measured report drift")
    if digest(output / "prediction_lock.json") != report_manifest["prediction_lock_sha256"]:
        raise ValueError("prediction lock drift")
    for pins in (prereg["implementation_pins"], prereg["dependency_pins"]):
        if any(digest(path) != expected for path, expected in pins.items()):
            raise ValueError("registered source/dependency drift")
    tests = ET.parse(test_report).getroot()
    suites = list(tests.iter("testsuite"))
    counts = {name: sum(int(suite.get(name, 0)) for suite in suites)
              for name in ("tests", "failures", "errors", "skipped")}
    if counts["failures"] or counts["errors"] or not counts["tests"]:
        raise ValueError("technical tests have failures/errors")
    summary = read_json(output / "evaluation/summary.json")
    integrity = verify_v1_integrity(OWN.parent)
    target = output / "checkpoint"
    target.mkdir()
    status_path = OWN / "STATUS.json"
    if status_path.exists():
        shutil.copyfile(status_path, target / "previous_STATUS.json")
    snapshot, package_pins = target / "source_snapshot", {}
    for name, expected in prereg["implementation_pins"].items():
        path = Path(name).resolve()
        if not path.is_relative_to(OWN):
            raise ValueError("implementation snapshot outside own project")
        relative = path.relative_to(OWN)
        destination = snapshot / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, destination)
        if digest(destination) != expected:
            raise ValueError("snapshot byte mismatch")
        package_pins[relative.as_posix()] = expected
    write_json(target / "implementation_manifest.json", {
        "classification": "MEASURED_DEV_CHECKPOINT_NOT_RELEASE_FREEZE", "package_pins": package_pins})
    status = {"status": "CAPABILITY_R4_DEV_MEASURED_NOT_PRODUCTION_ACCEPTED", "version": "1.1.0.dev4",
              "candidate_revision": "capability_r4", "primary_arm": "combined",
              "benchmark_summary": (output / "evaluation/summary.json").relative_to(OWN).as_posix(),
              "benchmark_summary_sha256": digest(output / "evaluation/summary.json"),
              "report_path": (output / "report.md").relative_to(OWN).as_posix(),
              "primary_results": [row for row in summary["results"] if row["arm"] == "combined"],
              "test_report": str(Path(test_report).resolve()), "test_report_sha256": digest(test_report),
              "technical_tests_junit": counts, "v1_integrity": integrity,
              "gold_modified": False, "frozen_v1_modified": False, "fpt_content_read": False,
              "full_semantic_accuracy_proven": False, "unseen_generalization_proven": False,
              "service_promoted": False, "production_release_approved": False,
              "checkpoint_not_release_or_test_freeze": True,
              "timestamp": datetime.now(timezone.utc).isoformat()}
    write_json(target / "status.json", status)
    # STATUS is a mutable pointer; the old bytes and all scientific runs are archived.
    shutil.copyfile(target / "status.json", status_path)
    return status


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=OWN / "runs/capability_r4")
    parser.add_argument("--tests", type=Path, default=OWN / "runs/tests_capability_r4_final.xml")
    args = parser.parse_args()
    result = checkpoint(args.output, args.tests)
    print(result["status"])
