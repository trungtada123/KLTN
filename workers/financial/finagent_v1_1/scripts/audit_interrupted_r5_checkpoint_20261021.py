"""Metadata-only checkpoint seal; not a prediction lock or historical event log."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re


ARMS = ("r4_control", "metadata_only", "witness_only", "query_only", "combined")
DATASETS = ("sawaco_dev", "acb_dev2")


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def jsonl_metadata(path):
    ids, statuses = [], Counter()
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        ids.append(record.get("qa_id"))
        statuses[str(record.get("status"))] += 1
    return {"records": len(ids), "unique_ids": len(set(ids)), "qa_ids": ids,
            "statuses": dict(statuses), "no_missing_id": None not in ids}


def pin_path(path):
    if os.name == "nt" and path.startswith("/mnt/d/"):
        return Path("D:/" + path[len("/mnt/d/"):])
    return Path(path)


def forbidden_pin(path):
    value = str(path).lower().replace("\\", "/")
    if "/hpg" in value or "/ingestion_hpg" in value or "/fpt" in value:
        return "HPG_OR_FPT_NOT_OPENED"
    if "/qa_gold" in value or "/gold_" in value or value.endswith("/.env"):
        return "GOLD_OR_SECRET_CONTENT_NOT_OPENED"
    if "/evaluation/" in value or "/eval/" in value:
        return "EVALUATION_CONTENT_NOT_OPENED"
    return None


def run(project, attempt, output):
    project, attempt, output = project.resolve(), attempt.resolve(), output.resolve()
    assert attempt.is_relative_to(project / "finagent_v1_1" / "runs")
    assert output.is_relative_to(project / "finagent_v1_1" / "runs")
    assert not output.exists(), "Append-only audit output must be new"
    assert not output.is_relative_to(attempt)
    files = sorted(path for path in attempt.rglob("*") if path.is_file())
    inventory = [{"path": path.relative_to(attempt).as_posix(),
                  "size_bytes": path.stat().st_size, "sha256": sha256(path)}
                 for path in files]
    prereg = load(attempt / "preregistration.json")
    pin_checks = []
    for group in ("implementation_pins", "dependency_pins"):
        for key, expected in prereg[group].items():
            target = pin_path(key)
            skip = forbidden_pin(target)
            actual = None if skip or not target.is_file() else sha256(target)
            pin_checks.append({"group": group, "path": key, "expected": expected,
                               "actual": actual, "status": skip or
                               ("PASS" if actual == expected else "DRIFT_OR_MISSING")})
    cloud = attempt / "cloud"
    calls, requests = [], []
    for path in sorted(cloud.glob("call_*.json")):
        source = load(path)
        # Do not copy or inspect provider answer text, candidates, or contents.
        row = {key: source.get(key) for key in
               ("call_index", "request_index", "stage", "attempt", "request_sha256",
                "requested_model", "actual_model_version", "http_status", "status",
                "network_attempt_started", "latency_seconds", "retryable", "error_type")}
        row["usage"] = source.get("usage")
        calls.append(row)
    for path in sorted(cloud.glob("request_*.json")):
        source = load(path)
        requests.append({key: source.get(key) for key in
                         ("request_index", "stage", "requested_model", "request_sha256",
                          "system_prompt_sha256", "schema_sha256", "user_prompt_sha256",
                          "status", "network_attempt_count", "network_calls_total",
                          "circuit_open", "secret_persisted", "cache_source")})
    request_ids = {row["request_index"] for row in requests}
    call_request_ids = {row["request_index"] for row in calls}
    incomplete = sorted(call_request_ids - request_ids)
    by_request = defaultdict(list)
    for row in calls:
        by_request[row["request_index"]].append(row)
    datasets = {}
    for dataset in DATASETS:
        folder, data = attempt / dataset, {}
        question_config = prereg["dataset_configs"][dataset]
        qpath = project / question_config["questions_path"]
        assert sha256(qpath) == question_config["questions_sha256"]
        expected_ids = jsonl_metadata(qpath)["qa_ids"]
        data["questions_sha256"] = sha256(qpath)
        data["expected_qa_count"] = len(expected_ids)
        data["arms"] = {}
        for arm in ARMS:
            aggregate = folder / (arm + ".jsonl")
            checkpoints = sorted(folder.glob(arm + "_question_*.json"))
            check_ids, checkpoint_status = [], Counter()
            indices = []
            for path in checkpoints:
                record = load(path)
                check_ids.append(record.get("qa_id"))
                checkpoint_status[str(record.get("status"))] += 1
                indices.append(int(re.search(r"_question_(\d+)\.json$", path.name).group(1)))
            item = {"aggregate_exists": aggregate.exists(), "checkpoints": len(checkpoints),
                    "checkpoint_indices": indices, "checkpoint_unique_ids": len(set(check_ids)),
                    "checkpoint_qa_ids": check_ids, "checkpoint_statuses": dict(checkpoint_status),
                    "checkpoint_ids_equal_expected_prefix": check_ids == expected_ids[:len(check_ids)],
                    "checkpoint_indices_contiguous_from_one": indices == list(range(1, len(indices) + 1))}
            if aggregate.exists():
                item["aggregate"] = jsonl_metadata(aggregate)
                item["aggregate_ids_equal_expected_order"] = item["aggregate"]["qa_ids"] == expected_ids
                item["aggregate_sha256"] = sha256(aggregate)
            data["arms"][arm] = item
        data["shared_files"] = {}
        for name in ("queryspec_r4.jsonl", "queryspec_r5.jsonl", "narrative_shared.jsonl"):
            path = folder / name
            data["shared_files"][name] = jsonl_metadata(path) if path.exists() else None
        data["raw_live_files"] = [p.relative_to(attempt).as_posix()
                                  for p in sorted((folder / "raw_live").glob("*")) if p.is_file()]
        datasets[dataset] = data
    post_files = sorted(path for path in attempt.rglob("*") if path.is_file())
    stable = len(files) == len(post_files) and all(
        (attempt / row["path"]).stat().st_size == row["size_bytes"]
        and sha256(attempt / row["path"]) == row["sha256"] for row in inventory)
    assert stable, "Checkpoint changed during seal"
    statuses = Counter(str(row["status"]) for row in requests)
    report = {
        "status": "INTERRUPTED_CHECKPOINT_SEALED_NOW_NOT_PREDICTION_LOCK",
        "sealed_at_utc": datetime.now(timezone.utc).isoformat(),
        "attempt_path": str(attempt), "preregistration_timestamp": prereg["timestamp"],
        "preregistration_sha256": sha256(attempt / "preregistration.json"),
        "seal_is_current_observation_not_historical_event_log": True,
        "process_terminal_basis": "Parent verified process absent and old session handle missing; not inferred from files",
        "historical_missing_reads_or_requests_not_recovered": True,
        "file_count": len(inventory), "snapshot_stable_during_audit": stable,
        "pin_summary": dict(Counter(row["status"] for row in pin_checks)),
        "implementation_pin_count": len(prereg["implementation_pins"]),
        "dependency_pin_count": len(prereg["dependency_pins"]),
        "cloud": {"call_count": len(calls), "logical_request_receipt_count": len(requests),
                  "request_receipt_indices_contiguous_from_one": sorted(request_ids) == list(range(1, len(requests) + 1)),
                  "call_indices_contiguous_from_one": [row["call_index"] for row in calls] == list(range(1, len(calls) + 1)),
                  "request_statuses": dict(statuses),
                  "http_statuses": dict(Counter(str(row["http_status"]) for row in calls)),
                  "call_requests_without_terminal_request_receipt": incomplete,
                  "incomplete_request_calls": {str(key): by_request[key] for key in incomplete},
                  "call_stages": dict(Counter(str(row["stage"]) for row in calls)),
                  "last_completed_request": requests[-1] if requests else None,
                  "last_call": calls[-1] if calls else None},
        "datasets": datasets,
        "persisted_declarations_only": {"gold_reads": prereg.get("gold_reads"),
                                       "fpt_content_reads": prereg.get("fpt_content_reads"),
                                       "hpg_source_bytes_read": prereg.get("hpg_source_bytes_read")},
        "audit_gold_content_reads": 0, "audit_fpt_content_reads": 0,
        "audit_hpg_content_reads": 0, "audit_api_calls": 0,
        "provider_answer_text_analyzed": False,
        "predictions_complete": False, "evaluation_authorized": False,
        "joint_prediction_lock_exists": (attempt / "prediction_lock.json").exists(),
        "resume_constraints": [
            "Do not overwrite any file in interrupted attempt; use a new resume directory and pin this seal.",
            "Keep all outcomes/statuses without selective retry or dropping failures.",
            "Never treat this current seal as a recovered pre-interruption event log.",
            "Validate full fingerprints before exact successful request reuse; do not use Gold or evaluation.",
            "Carry forward 437 observed network attempts and incomplete request 411 attempt 1, not a reset budget.",
            "Request 411 has a persisted HTTP 429 call but no terminal request receipt; keep original unchanged and materialize interrupted outcome separately without retry.",
            "Missing checkpoints need deterministic regeneration or exact request replay, not copied expected predictions.",
            "Do not evaluate until all 12 sets are complete and jointly locked."]}
    output.mkdir(parents=True)
    def save(name, value):
        (output / name).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    save("checkpoint_files_sealed_now.json", inventory)
    save("pin_verification.json", pin_checks)
    save("cloud_call_metadata.json", calls)
    save("cloud_request_metadata.json", requests)
    save("interrupted_checkpoint_audit.json", report)
    save("checkpoint_seal.json", {
        "source_attempt": str(attempt),
        "artifacts": {row["path"]: {"sha256": row["sha256"], "size_bytes": row["size_bytes"]}
                      for row in inventory},
        "preregistration_sha256": report["preregistration_sha256"],
        "terminal_receipt_count": len(requests), "network_calls": len(calls),
        "orphan_request_index": incomplete[0] if len(incomplete) == 1 else incomplete,
        "sealed_now_not_historical_write": True, "timestamp": report["sealed_at_utc"],
        "integrity_checks": {"snapshot_stable_during_audit": stable,
                             "pin_summary": report["pin_summary"],
                             "preregistration_declared_gold_reads": prereg.get("gold_reads"),
                             "audit_gold_content_reads": 0,
                             "source_guard_complete_event_log_available": False,
                             "process_absence_checked_by_parent": True}})
    saved = [{"path": path.name, "sha256": sha256(path), "size_bytes": path.stat().st_size}
             for path in sorted(output.iterdir()) if path.is_file()]
    save("audit_hash_registry.json", {"self_reference": False, "artifacts": saved})
    print(json.dumps({"status": report["status"], "file_count": len(inventory),
                      "pin_summary": report["pin_summary"], "cloud": report["cloud"],
                      "output": str(output)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--attempt", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.project_root, args.attempt, args.output)
