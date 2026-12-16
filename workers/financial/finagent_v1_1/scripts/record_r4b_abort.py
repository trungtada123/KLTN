"""Preserve a deliberately stopped schema-incompatible attempt, not a result."""

from datetime import datetime, timezone
from pathlib import Path
import shutil
import sys

OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
from finagent_v11.storage import digest, read_json, write_json


def record():
    failed = OWN / "runs/capability_r4b"
    if (failed / "prediction_lock.json").exists():
        raise ValueError("cannot abort a locked experiment")
    prereg = read_json(failed / "preregistration.json")
    calls = [read_json(path) for path in sorted((failed / "cloud").glob("call_*.json"))]
    link_calls = [call for call in calls if call.get("stage") == "metric_link"]
    if not link_calls or any(call.get("http_status") != 400 for call in link_calls):
        raise ValueError("systematic linker HTTP400 not established")
    write_json(failed / "failure.json", {
        "status": "ABORTED_NOT_SCORED", "reason": "SYSTEMATIC_METRIC_LINK_HTTP400_INVALID_ARGUMENT",
        "timestamp": datetime.now(timezone.utc).isoformat(), "agent_initiated_stop": True,
        "own_process_signal": "SIGINT", "gold_opened_for_scoring": False,
        "no_joint_prediction_lock": True, "partial_predictions_not_promoted": True,
        "cloud_attempts": len(calls), "linker_http400_count": len(link_calls),
        "audit_limitation": "No final access receipt because controlled SIGINT; code flow never reached Gold evaluation."})
    target = OWN / "runs/capability_r4b_schema_blocker"
    target.mkdir()
    for name, expected in prereg["implementation_pins"].items():
        path = Path(name).resolve()
        if not path.is_relative_to(OWN) or digest(path) != expected:
            raise ValueError("implementation drift before preservation")
        destination = target / "source_snapshot" / path.relative_to(OWN)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, destination)
    write_json(target / "preservation.json", {
        "classification": "ABORTED_UNSCORED_ATTEMPT_NOT_QUALITY_RESULT",
        "failed_artifact_pins": {p.relative_to(failed).as_posix(): digest(p)
                                 for p in sorted(failed.rglob("*")) if p.is_file()},
        "implementation_pins": prereg["implementation_pins"], "frozen_v1_modified": False,
        "gold_modified": False, "fpt_content_reads": 0, "predictions_reused": False})
    print("R4B_ABORT_PRESERVED_NOT_SCORED")


if __name__ == "__main__":
    record()
