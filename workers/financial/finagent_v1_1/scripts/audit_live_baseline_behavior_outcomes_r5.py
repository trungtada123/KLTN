"""Failure-inclusive post-lock admission; frozen behavior comparisons unchanged."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys


OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
sys.path.insert(0, str(OWN / "scripts"))

import audit_live_baseline_behavior_r5 as original
import r5_outcome_reference_addendum as outcome_reference


CLASSIFICATION = "POST_LOCK_FAILURE_INCLUSIVE_REFERENCE_ADMISSION_SAME_COMPARISON_FUNCTIONS"
OUTPUT_NAME = "live_baseline_r5_behavior_audit_outcomes_20261021_a"


def require(condition, message):
    if not condition:
        raise ValueError("BLOCKED_R5_OUTCOME_BEHAVIOR_AUDIT: " + message)


def verify_gate(project, baseline):
    project, baseline = Path(project).resolve(), Path(baseline).resolve()
    require(project == OWN.parent and baseline.parent == OWN / "runs"
            and baseline.name.startswith("live_baseline_r5_"), "baseline boundary")
    # The exact approved validator owns terminal-outcome and status validation.
    reference = outcome_reference.verify_reference(project, baseline)
    reader = original.Reader()
    prereg = reader.json(baseline / "preregistration.json")
    lock = reader.json(baseline / "prediction_lock.json")
    require(prereg.get("policy", {}).get("revision") == "live_baseline_r5"
            and prereg["policy"].get("datasets") == list(original.DATASETS), "unregistered baseline policy")
    all_pins = {Path(path).resolve(): expected for path, expected in reference["pins"].items()}
    dependencies = {Path(path).resolve(): expected for path, expected in prereg["dependency_pins"].items()}
    frozen, package_pins = original.verify_frozen_package(project)
    registry_path = frozen / "FINAL_RUN_MANIFEST.json"
    require(reader.hash(registry_path) == original.FROZEN_RUN_REGISTRY_SHA256, "frozen run registry drift")
    registry = reader.json(registry_path)
    registered = {item["path"]: item["sha256"] for item in registry["artifacts"]}
    require(len(registered) == len(registry["artifacts"]), "duplicate frozen run artifact paths")
    artifacts = lock.get("attempt_artifacts")
    require(isinstance(artifacts, dict) and artifacts, "missing fresh artifact pins")
    for relative, pin in artifacts.items():
        path = original.inside(baseline, relative)
        require(isinstance(pin, dict) and path.is_file() and path.stat().st_size == pin.get("size_bytes")
                and reader.hash(path) == pin.get("sha256"), "fresh sidecar hash drift")
    contexts = {}
    for dataset in original.DATASETS:
        item = reference["predictions"][dataset]
        ids = item.get("qa_ids")
        require(isinstance(ids, list) and len(ids) == len(set(ids)) == 50
                and all(isinstance(value, str) and value for value in ids), "50 ordered QA IDs required")
        prefix = "runs/dev_regression" if dataset == "sawaco_dev" else "runs/acb_heldout/predictions"
        source_manifest = frozen / prefix / "prediction_manifest.json"
        expected_manifest = registered.get(prefix + "/prediction_manifest.json")
        require(expected_manifest and dependencies.get(source_manifest) == expected_manifest
                and all_pins.get(source_manifest) == expected_manifest
                and reader.hash(source_manifest) == expected_manifest, "recorded manifest lineage drift")
        recorded = reader.json(source_manifest)
        require(recorded.get("PREDICTIONS_LOCKED") is True and recorded.get("gold_reads_before_lock") == 0
                and recorded.get("qa_count") == 50 and recorded.get("qa_ids") == ids,
                "recorded reference lock/QA identity differs")
        recorded_pins = {entry["path"]: entry["sha256"] for entry in recorded["artifacts"]}
        require(len(recorded_pins) == len(recorded["artifacts"]), "duplicate recorded artifact paths")
        parity = prereg.get("recorded_parity_inputs", {}).get(dataset)
        require(isinstance(parity, dict) and all(name in parity for name in original.FILES),
                "recorded parity registry incomplete")
        paths = {}
        for name in original.FILES:
            fresh, expected = baseline / dataset / name, frozen / prefix / name
            pin = parity[name]
            require(isinstance(pin, dict) and Path(pin["path"]).resolve() == expected
                    and pin.get("sha256") == dependencies.get(expected) == all_pins.get(expected)
                    == recorded_pins.get(name), "recorded expected path/hash lineage drift")
            fresh_pin = artifacts.get(dataset + "/" + name)
            require(isinstance(fresh_pin, dict) and reader.hash(fresh) == fresh_pin["sha256"]
                    and reader.hash(expected) == pin["sha256"], "behavior artifact hash drift")
            paths[name] = {"fresh": str(fresh), "expected": str(expected),
                           "fresh_sha256": fresh_pin["sha256"], "expected_sha256": pin["sha256"]}
        contexts[dataset] = {"qa_ids": ids, "paths": paths}
    require(reader.hash(baseline / "prediction_lock.json") == reference["prediction_lock_sha256"],
            "joint lock drift after admission")
    return {"reader": reader, "baseline": baseline, "reference": reference, "contexts": contexts,
            "prediction_lock_sha256": reference["prediction_lock_sha256"], "frozen_source_pins": package_pins,
            "all_recorded_lineage_and_fresh_pins_verified_before_comparison_body_reads": True}


def write_json(path, value):
    with Path(path).open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
        handle.write("\n")


def audit(project, baseline, output):
    project, baseline, output = (Path(path).resolve() for path in (project, baseline, output))
    require(output.parent == OWN / "runs" and output.name == OUTPUT_NAME
            and output != baseline and not output.exists(), "new registered append-only audit required")
    barrier = verify_gate(project, baseline)
    reader, reference = barrier["reader"], barrier["reference"]
    sources = {str(Path(__file__).resolve()): reader.hash(__file__),
               str(Path(original.__file__).resolve()): reader.hash(original.__file__),
               str(Path(outcome_reference.__file__).resolve()): reader.hash(outcome_reference.__file__)}
    output.mkdir()
    write_json(output / "audit_input_receipt.json", {
        "classification": CLASSIFICATION, "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
        "stage": "POST_LOCK_BEFORE_BEHAVIOR_COMPARISON_BODY_READS", "baseline": str(baseline),
        "prediction_lock_sha256": barrier["prediction_lock_sha256"], "source_pins": sources,
        "pre_gold_preregistration_claim": False, "reference_gate": "r5_outcome_reference_addendum.verify_reference",
        "reference_gate_pin_count": len(reference["pins"]),
        "reference_gate_outcome_addendum": reference["outcome_reference_addendum"],
        "original_gate_used": False,
        "original_gate_not_used_reason": "Requires gemini_generation_complete=true; approved materialized outcomes retain parse failures and honest false completion flag.",
        "comparison_functions": ["audit_live_baseline_behavior_r5.Reader", "audit_live_baseline_behavior_r5.load_verified_jsonl",
                                 "audit_live_baseline_behavior_r5.compare_dataset"],
        "all_recorded_lineage_and_fresh_pins_verified_before_comparison_body_reads": True,
        "expected_artifact_paths_and_hashes": {name: context["paths"] for name, context in barrier["contexts"].items()},
        "frozen_source_pins": barrier["frozen_source_pins"], "gold_reads": 0, "fpt_reads": 0, "network_calls": 0,
        "ledger_scope": "Reader ledger covers metadata/hash lineage and comparison reads. Exact outcome validator and frozen-package verifier run separately; outcome validator internally reads saved predictions/final answers for status consistency, without inspecting accuracy."})
    results = {}
    for dataset, context in barrier["contexts"].items():
        bundles = [{}, {}]
        for name, paths in context["paths"].items():
            bundles[0][name] = original.load_verified_jsonl(reader, paths["fresh"], paths["fresh_sha256"])
            bundles[1][name] = original.load_verified_jsonl(reader, paths["expected"], paths["expected_sha256"])
        result = original.compare_dataset(*bundles, context["qa_ids"])
        for name, paths in context["paths"].items():
            result["artifacts"][name].update(paths, byte_exact=paths["fresh_sha256"] == paths["expected_sha256"],
                actual_row_count=len(bundles[0][name]), expected_row_count=len(bundles[1][name]))
        results[dataset] = result
    # Rehash already registered inputs to establish the read-only comparison boundary.
    for path, expected in reference["pins"].items():
        require(reader.hash(path) == expected, "baseline/reference pin changed during comparison")
    for path, expected in sources.items():
        require(reader.hash(path) == expected, "audit source changed during comparison")
    for dataset, result in results.items():
        write_json(output / (dataset + ".json"), result)
    summary = {"status": "POST_LOCK_FAILURE_INCLUSIVE_BEHAVIOR_AUDIT_COMPLETE_NOT_ACCURACY",
        "classification": CLASSIFICATION, "baseline": str(baseline), "prediction_lock_sha256": barrier["prediction_lock_sha256"],
        "qa_count": 100, "results": results, "gold_reads": 0, "fpt_reads": 0, "network_calls": 0,
        "predictions_modified": False, "evaluation_metrics_read": False, "semantic_accuracy": None,
        "automatic_release_authorized": False,
        "scope": "Persisted retrieval/ranking/route/K/operation/evidence/operand/formula/Decimal/readiness and prompt hashes; no generated-answer equality or accuracy claim."}
    write_json(output / "summary.json", summary)
    write_json(output / "access_log.json", {"events": reader.events, "gold_reads": 0, "fpt_reads": 0,
        "network_calls": 0, "evaluation_metrics_read": False,
        "ledger_scope": "Explicit comparison reader plus metadata/hashes; exact outcome admission and frozen package verifier reads are outside this ledger."})
    with (output / "report.md").open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(original.report_text(results))
        handle.write("\n## Outcome Admission Addendum\n\n"
            + CLASSIFICATION + ". The original generation-success admission gate was not called. "
            "The exact human-approved materialized-outcome validator admitted all 100 terminal outcomes, retaining failures. "
            "Comparison functions are unchanged. Missing fields remain UNAVAILABLE; zero primary mismatches does not establish full artifact equality. "
            "No generated-answer equality, Gold accuracy, semantic accuracy, or production acceptance is claimed.\n")
    files = sorted(path for path in output.iterdir() if path.is_file())
    write_json(output / "manifest.json", {"classification": CLASSIFICATION,
        "baseline_prediction_lock_sha256": barrier["prediction_lock_sha256"], "source_pins": sources,
        "artifacts": {path.name: {"sha256": reader.hash(path), "size_bytes": path.stat().st_size} for path in files},
        "manifest_self_hash": False, "baseline_or_frozen_artifacts_modified": False})
    return {"status": summary["status"], "output": str(output), "qa_count": 100,
        "reference_gate_pin_count": len(reference["pins"]),
        "results": {name: {"primary_behavior_mismatched_qa_count": value["primary_behavior_mismatched_qa_count"],
            "field_mismatch_observations": value["field_mismatch_observations"],
            "unavailable_field_observations": value["unavailable_field_observations"], "fields": value["fields"],
            "artifacts": {artifact: item["difference_classification"] for artifact, item in value["artifacts"].items()}}
            for name, value in results.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = audit(args.project_root, args.baseline, args.output)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
