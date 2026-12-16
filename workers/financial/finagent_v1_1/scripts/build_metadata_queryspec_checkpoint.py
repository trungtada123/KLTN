"""Append-only matched benchmark checkpoint, not a production acceptance."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))

from finagent_v11.matched_benchmark import verify_pins, verify_prediction_item, validate_variant_matrix
from finagent_v11.storage import digest, read_json, verify_v1_integrity, write_json


def build(attempt, junit, privacy, output, local_attempt):
    attempt, output = Path(attempt).resolve(), Path(output).resolve()
    if not attempt.is_relative_to(OWN / "runs") or not output.is_relative_to(OWN / "runs"):
        raise ValueError("checkpoint paths must stay within v1.1 runs")
    summary_path = attempt / "evaluation/summary.json"
    result = read_json(summary_path)
    if result["status"] != "MATCHED_DEV_BENCHMARK_COMPLETE_NOT_PRODUCTION_ACCEPTANCE" or len(result["results"]) != 30:
        raise ValueError("benchmark has not completed all result sets")
    from run_local_queryspec_ablation import verify_local_locks, verify_cloud_locks
    local_attempt = Path(local_attempt).resolve()
    verify_local_locks(OWN.parent, local_attempt)
    verify_cloud_locks(OWN.parent, attempt)
    local_summary_path = local_attempt / "evaluation/summary.json"
    local_result = read_json(local_summary_path)
    if (local_result["status"] != "LOCAL_QUERYSPEC_ABLATION_COMPLETE_NOT_PRODUCTION_ACCEPTANCE"
            or len(local_result["results"]) != 12):
        raise ValueError("local QuerySpec ablation has not completed")
    for dataset in ("sawaco_dev", "acb_dev2"):
        lock = read_json(attempt / dataset / "prediction_lock.json")
        prereg_path = attempt / dataset / "preregistration.json"
        prereg = read_json(prereg_path)
        if not lock["PREDICTIONS_LOCKED"] or digest(prereg_path) != lock["preregistration_sha256"]:
            raise ValueError("prediction lock drift")
        verify_pins(prereg["dependency_pins"])
        verify_pins(prereg["implementation_pins"])
        verify_pins(lock["cloud_receipt_pins"])
        validate_variant_matrix(lock["predictions"])
        for item in lock["predictions"]:
            verify_prediction_item(item, attempt / dataset, lock["qa_order"])
    suites = ET.parse(junit).getroot().findall("testsuite")
    tests = {name: sum(int(suite.get(name, 0)) for suite in suites) for name in ("tests", "failures", "errors", "skipped")}
    if tests["failures"] or tests["errors"] or tests["skipped"]:
        raise ValueError("technical suite is not fully green")
    privacy_report = read_json(privacy)
    if privacy_report["status"] != "PASS_CONFIGURED_SECRET_LITERAL_SCAN":
        raise ValueError("configured secret scan failed")
    integrity = verify_v1_integrity(OWN.parent)
    output.mkdir(parents=True, exist_ok=False)
    catalogs = {}
    for name, directory in (("acb_dev2", "ingestion_acb_metadata_r1"),
                            ("sawaco_dev", "ingestion_sawaco_metadata_r1"),
                            ("hpg_source_only", "ingestion_hpg_metadata_r1")):
        root = OWN / "runs" / directory
        receipt = read_json(root / "facts_manifest.json")
        if digest(root / "facts.jsonl") != receipt["fact_sha256"]:
            raise ValueError("reconstructed catalog drift")
        verify_pins({pin["path"]: pin["sha256"] for pin in receipt["sources"].values()})
        catalogs[name] = read_json(root / "source_profile.json")
    primary = [report for report in [*result["results"], *local_result["results"]] if report["candidate_budget"] == 40]
    status = {
        "status": "V11_METADATA_QUERYSPEC_DEV_MEASURED_NOT_PRODUCTION_ACCEPTED",
        "version": "1.1.0.dev2", "candidate_revision": "metadata_queryspec_r1",
        "prediction_record_version_label": "1.1.0.dev1",
        "prediction_version_label_is_legacy_not_algorithm_identity": True,
        "algorithm_identity_authority": "preregistration.implementation_pins_and_fact_hashes",
        "benchmark_protocol": result["protocol"], "primary_results": primary,
        "benchmark_summary": str(summary_path.relative_to(OWN)), "benchmark_summary_sha256": digest(summary_path),
        "local_ablation_summary": str(local_summary_path.relative_to(OWN)), "local_ablation_summary_sha256": digest(local_summary_path),
        "technical_tests_junit": tests, "test_report_path": str(Path(junit).resolve().relative_to(OWN)),
        "metadata_catalogs": catalogs, "privacy_verification": privacy_report,
        "v1_integrity": integrity, "frozen_v1_modified": False, "gold_modified": False,
        "fpt_content_read": False, "hpg_gold_or_qa_created": False,
        "unseen_generalization_proven": False, "overall_semantic_accuracy_proven": False,
        "production_release_approved": False,
        "service_catalog_upgrade_executed_by_this_task": False,
        "checkpoint_not_algorithm_or_test_freeze": True,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    write_json(output / "status.json", status)
    pinned = {}
    for directory in ("src", "scripts", "configs", "docs", "tests"):
        for path in sorted((OWN / directory).rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix in {".py", ".ps1", ".json", ".md", ".cjs"}:
                pinned[str(path.relative_to(OWN))] = digest(path)
    snapshots = output / "source_snapshot"
    for relative, expected in pinned.items():
        target = snapshots / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((OWN / relative).read_bytes())
        if digest(target) != expected:
            raise ValueError("byte-exact source checkpoint failed")
    write_json(output / "implementation_manifest.json", {
        "classification": "DEVELOPMENT_CHECKPOINT_NOT_RELEASE_FREEZE", "package_pins": pinned,
        "source_snapshot_directory": str(snapshots.relative_to(OWN)), "source_snapshot_byte_exact": True,
        "status_sha256": digest(output / "status.json"), "v1_integrity": integrity,
        "production_release_approved": False})
    advisory = OWN / "STATUS.json"
    if advisory.exists():
        (output / "previous_STATUS.json").write_bytes(advisory.read_bytes())
    advisory.write_text(json.dumps(status, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    verify_pins({OWN / path: expected for path, expected in pinned.items()})
    return {"status": status["status"], "checkpoint": str(output), "v1_integrity": integrity,
            "primary_result_sets": len(primary), "package_pins": len(pinned)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--attempt", type=Path, required=True)
    parser.add_argument("--junit", type=Path, required=True)
    parser.add_argument("--privacy", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--local-attempt", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(build(args.attempt, args.junit, args.privacy, args.output, args.local_attempt), ensure_ascii=False, indent=2))
