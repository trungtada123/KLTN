"""Post-lock interpretation/review packaging, without inference or new scores."""

from datetime import datetime, timezone
from pathlib import Path
import shutil
import sys

OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
from finagent_v11.storage import digest, read_json, read_jsonl, write_json, write_jsonl


def run():
    output = OWN / "runs/capability_r4c"
    lock = read_json(output / "prediction_lock.json")
    manifest = read_json(output / "report_manifest.json")
    if not lock.get("PREDICTIONS_LOCKED") or digest(output / "prediction_lock.json") != manifest["prediction_lock_sha256"]:
        raise ValueError("accepted prediction/evaluation lock required")
    destination = output / "evaluation/interpretation_addendum.md"
    if destination.exists():
        raise FileExistsError("append-only interpretation")
    shutil.copyfile(OWN / "docs/capability_r4_decision.md", destination)
    primary = [row for row in read_jsonl(output / "evaluation/human_semantic_review.jsonl") if row["arm"] == "combined"]
    packet = output / "evaluation/primary_human_semantic_review.jsonl"
    write_jsonl(packet, primary)
    record = {"classification": "POST_LOCK_INTERPRETATION_NO_PREDICTION_OR_RUBRIC_MUTATION",
              "timestamp": datetime.now(timezone.utc).isoformat(), "primary_review_records": len(primary),
              "primary_review_verdicts": "PENDING_NO_AUTOMATIC_SEMANTIC_PASS",
              "prediction_lock_sha256": digest(output / "prediction_lock.json"),
              "original_report_manifest_sha256": digest(output / "report_manifest.json"),
              "artifacts": {path.name: digest(path) for path in (destination, packet)},
              "helper_sha256": digest(Path(__file__)),
              "gold_modified": False, "predictions_modified": False,
              "new_accuracy_metric": False, "new_inference_calls": 0,
              "production_release_approved": False,
              "self_hash_design": "Separate addendum registry; no original manifest update or self-hash."}
    write_json(output / "evaluation/interpretation_addendum_manifest.json", record)
    print("POST_LOCK_INTERPRETATION_PACKAGED", len(primary))


if __name__ == "__main__":
    run()
