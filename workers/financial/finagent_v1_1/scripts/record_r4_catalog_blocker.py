"""Preserve the failed, unscored R4 implementation before a structural fix."""

from pathlib import Path
import shutil
import sys

OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
from finagent_v11.storage import digest, read_json, write_json


def record():
    failed = OWN / "runs/capability_r4"
    failure = read_json(failed / "failure.json")
    prereg = read_json(failed / "preregistration.json")
    if failure["status"] != "INCOMPLETE_NOT_SCORED" or (failed / "prediction_lock.json").exists():
        raise ValueError("only the original unscored attempt may be archived")
    target = OWN / "runs/capability_r4_catalog_blocker"
    target.mkdir()
    for name, expected in prereg["implementation_pins"].items():
        path = Path(name).resolve()
        if not path.is_relative_to(OWN) or digest(path) != expected:
            raise ValueError("original implementation drift before preservation")
        destination = target / "source_snapshot" / path.relative_to(OWN)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, destination)
        if digest(destination) != expected:
            raise ValueError("snapshot mismatch")
    pins = {path.relative_to(failed).as_posix(): {"sha256": digest(path), "size_bytes": path.stat().st_size}
            for path in sorted(failed.rglob("*")) if path.is_file()}
    write_json(target / "failed_attempt_preservation.json", {
        "classification": "FAILED_UNSCORED_ATTEMPT_NO_STATUS_PROMOTION",
        "failed_attempt": str(failed), "failed_artifact_pins": pins,
        "implementation_pins": prereg["implementation_pins"],
        "gold_reads_before_lock": failure["gold_reads_before_lock"],
        "denied_events": failure["denied_events"], "cloud_attempts": failure["gemini_calls"],
        "root_cause": "CATALOG_CONTEXT_SOURCE_IDS_ARRAY_CAP_100_SOURCE_MAX_114",
        "next_attempt": "capability_r4b", "reuse_failed_predictions": False,
        "algorithm_ranking_or_numeric_rules_changed": False,
        "new_structural_guard": "CONTEXT_IDS_MAX_200_NO_TRUNCATION_DESCRIPTOR_PATH_MAX_100_UNCHANGED"})
    print("FAILED_R4_PRESERVED_NO_GOLD_SCORE")


if __name__ == "__main__":
    record()
