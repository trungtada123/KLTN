"""Post-lock operational telemetry only; never Gold or answer evaluation."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
from statistics import median


SEAL_HASH = "6f84ba097e346822dff4bb60ddfb3ecafe5e5640d1c1822a43355a561d250123"
TOKENS = ("promptTokenCount", "candidatesTokenCount", "totalTokenCount",
          "cachedContentTokenCount", "thoughtsTokenCount", "toolUsePromptTokenCount")
CALL_KEYS = ("call_index", "request_index", "stage", "attempt", "request_sha256",
             "requested_model", "actual_model_version", "http_status", "status",
             "latency_seconds", "retryable", "error_type", "usage")
REQUEST_KEYS = ("request_index", "stage", "status", "network_attempt_count", "network_calls_total",
                "request_sha256", "latency_seconds", "error_type", "disposition", "cache_source",
                "circuit_open", "secret_persisted")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def latencies(rows):
    known = sorted(row["latency_seconds"] for row in rows
                   if type(row.get("latency_seconds")) in {float, int}
                   and math.isfinite(row["latency_seconds"]))
    return {"known_count": len(known), "missing_count": len(rows) - len(known),
            "known_sum_seconds": sum(known) if known else None,
            "known_min_seconds": min(known) if known else None,
            "known_max_seconds": max(known) if known else None,
            "known_median_seconds": median(known) if known else None,
            "known_p95_nearest_rank_seconds": known[math.ceil(0.95 * len(known)) - 1] if known else None,
            "not_end_to_end_wall_time": True}


def summarize_calls(rows):
    usage = [row["usage"] for row in rows if isinstance(row.get("usage"), dict)]
    sums, available = {}, {}
    for key in TOKENS:
        values = [item[key] for item in usage if type(item.get(key)) is int]
        sums[key] = sum(values) if values else None
        available[key] = len(values)
    return {"network_attempts": len(rows),
            "http_status_counts": dict(Counter(str(row.get("http_status")) for row in rows)),
            "transport_status_counts": dict(Counter(str(row.get("status")) for row in rows)),
            "stage_counts": dict(Counter(str(row.get("stage")) for row in rows)),
            "requested_models": sorted({row["requested_model"] for row in rows if row.get("requested_model")}),
            "actual_models_on_reported_receipts": sorted({row["actual_model_version"] for row in rows
                                                          if row.get("actual_model_version")}),
            "actual_model_version_missing_receipts": sum(not row.get("actual_model_version") for row in rows),
            "usage_receipts": len(usage), "usage_missing_receipts": len(rows) - len(usage),
            "reported_token_sums": sums, "token_field_observed_receipt_counts": available,
            "network_latency": latencies(rows)}


def summarize_requests(rows):
    attempts = [row["network_attempt_count"] for row in rows
                if type(row.get("network_attempt_count")) is int]
    return {"logical_requests": len(rows),
            "terminal_status_counts": dict(Counter(str(row.get("status")) for row in rows)),
            "stage_counts": dict(Counter(str(row.get("stage")) for row in rows)),
            "error_type_counts": dict(Counter(str(row["error_type"]) for row in rows if row.get("error_type"))),
            "known_network_attempt_sum": sum(attempts),
            "network_attempt_count_missing_receipts": len(rows) - len(attempts),
            "circuit_open_true_count": sum(row.get("circuit_open") is True for row in rows),
            "logical_request_latency": latencies(rows)}


def split_calls(rows, retained_count):
    return ([row for row in rows if row["call_index"] <= retained_count],
            [row for row in rows if row["call_index"] > retained_count])


def metadata_rows(folder, prefix, fields):
    result = []
    for path in sorted(folder.glob(prefix + "_*.json")):
        source = read(path)
        result.append({key: source.get(key) for key in fields if key in source})
    return result


def run(project, output):
    project, output = Path(project).resolve(), Path(output).resolve()
    runs = project / "finagent_v1_1/runs"
    resumed = runs / "capability_r5_resume_20261021_a"
    source = runs / "capability_r5_outcomes_quota_20261021_b"
    discarded = runs / "capability_r5_outcomes_20261021_a"
    seal_path = runs / "capability_r5_interrupted_audit_20261021_a/checkpoint_seal.json"
    require(output.is_relative_to(runs) and not output.exists(), "Use a new v1.1 audit directory")
    require(all(not output.is_relative_to(path) for path in (resumed, source, discarded)), "Never write inside audited attempts")
    require(digest(seal_path) == SEAL_HASH, "Canonical seal changed")
    seal, lock = read(seal_path), read(resumed / "prediction_lock.json")
    require(lock.get("PREDICTIONS_LOCKED") is True and len(lock.get("predictions", [])) == 12,
            "Post-lock metadata audit only")
    completion_path = resumed / "checkpoint_resume_completion.json"
    completion = read(completion_path)
    require(completion.get("replayed_request_count") == 410 and completion.get("retained_network_calls") == 437
            and completion.get("cumulative_network_calls") == 536
            and completion.get("new_process_network_calls") == 99
            and completion.get("total_logical_requests") == 494,
            "Completed checkpoint boundary differs")
    relevant = [seal_path, resumed / "prediction_lock.json", completion_path,
                resumed / "preregistration.json", resumed / "access_log.json"]
    for path in (resumed, source, discarded):
        relevant.extend(sorted((path / "cloud").glob("call_*.json")))
        relevant.extend(sorted((path / "cloud").glob("request_*.json")))
    pins = {str(path): {"sha256": digest(path), "size_bytes": path.stat().st_size}
            for path in relevant}
    for path in (resumed / "cloud").iterdir():
        if path.name.startswith(("call_", "request_")) and path.suffix == ".json":
            item = lock["attempt_artifacts"].get("cloud/" + path.name)
            require(item == pins[str(path)], "Locked cloud receipt changed")
    require(lock["attempt_artifacts"].get(completion_path.name) == pins[str(completion_path)], "Completion hash changed")
    require(lock.get("preregistration_sha256") == digest(resumed / "preregistration.json")
            and lock.get("access_log_sha256") == digest(resumed / "access_log.json"), "Runtime metadata hash changed")
    for relative, item in seal["artifacts"].items():
        if relative.startswith(("cloud/call_", "cloud/request_")):
            require(pins[str(source / relative)] == item
                    and pins[str(resumed / relative)] == item, "Retained cloud receipt is not byte-exact")
    calls = metadata_rows(resumed / "cloud", "call", CALL_KEYS)
    requests = metadata_rows(resumed / "cloud", "request", REQUEST_KEYS)
    discarded_calls = metadata_rows(discarded / "cloud", "call", CALL_KEYS)
    discarded_requests = metadata_rows(discarded / "cloud", "request", REQUEST_KEYS)
    require([row.get("call_index") for row in calls] == list(range(1, 537)), "Live call index gap")
    require([row.get("request_index") for row in requests] == list(range(1, 495)), "Live request index gap")
    require(len(discarded_calls) == 127 and len(discarded_requests) == 122, "Discarded attempt counter differs")
    retained_calls, new_calls = split_calls(calls, 437)
    retained_requests = [row for row in requests if row["request_index"] <= 410]
    interrupted = [row for row in requests if row["request_index"] == 411]
    live_requests = [row for row in requests if row["request_index"] > 411]
    require(len(live_requests) == 83 and len(interrupted) == 1
            and interrupted[0].get("status") == "TRANSPORT_FAILED"
            and "latency_seconds" not in interrupted[0], "Orphan must remain failed with unknown latency")
    report = {
        "status": "POST_LOCK_OPERATIONAL_METADATA_AUDIT_NOT_ACCURACY",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "paths": {"retained_attempt": str(source), "resumed_attempt": str(resumed), "discarded_attempt": str(discarded)},
        "retained_original_segment": {"calls": summarize_calls(retained_calls), "requests": summarize_requests(retained_requests)},
        "new_resumed_segment": {"calls": summarize_calls(new_calls), "requests": summarize_requests(live_requests)},
        "unique_completed_attempt": {"calls": summarize_calls(calls), "requests": summarize_requests(requests)},
        "discarded_previous_attempt_separate": {"calls": summarize_calls(discarded_calls),
                                                "requests": summarize_requests(discarded_requests)},
        "completed_plus_discarded_for_resource_accounting_only": summarize_calls(calls + discarded_calls),
        "requests_accounting": {"total": 494, "replayed_terminal_requests": 410,
                                "interrupted_request_materialized_as_failure": 1,
                                "new_live_logical_requests": 83,
                                "replayed_cache_hits": sum(row.get("status") == "EXACT_REQUEST_CACHE_HIT" for row in retained_requests),
                                "new_cache_hits": sum(row.get("status") == "EXACT_REQUEST_CACHE_HIT" for row in live_requests)},
        "interrupted_request_411": {**interrupted[0], "latency_seconds": None,
                                   "latency_missing_not_imputed_zero": True},
        "per_stage": {stage: {"retained": summarize_calls([row for row in retained_calls if row.get("stage") == stage]),
                              "new": summarize_calls([row for row in new_calls if row.get("stage") == stage])}
                      for stage in sorted({row.get("stage") for row in calls})},
        "monetary_cost": None, "cost_currency": None, "pricing_not_pinned": True,
        "gold_content_reads": 0, "predictions_content_reads": 0,
        "provider_answer_text_inspected": False, "fpt_content_reads": 0, "hpg_content_reads": 0,
        "models_loaded": 0, "api_calls_in_this_audit": 0,
        "claims_scope": [
            "Original 437 retained calls are counted once, not once in source and again in resumed copies.",
            "Discarded 127 calls belong to a separate failed attempt; they are not new completed-attempt predictions.",
            "Usage sums include only reported provider fields; missing usage is unknown, not inferred as zero.",
            "Latency sums aggregate observed intervals and are not end-to-end wall time or a new live latency for replayed requests.",
            "Request 411 latency is missing; it is kept null, not zero and not recreated.",
            "Original segment guard log was not persisted; original observed Gold reads remain unknown.",
            "New process isolation claims are scoped to the resumed process audit, not recovered historical events.",
            "Metadata input hashes are sealed now; this audit is not a recovered historical hash-at-write log."]}
    require(all(digest(Path(path)) == item["sha256"] and Path(path).stat().st_size == item["size_bytes"]
                for path, item in pins.items()), "Metadata input changed during audit")
    output.mkdir(parents=True)
    def write(name, value):
        path = output / name
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    write("operational_metadata_summary.json", report)
    write("operational_metadata_input_hashes.json", {"sealed_now_not_historical_write": True, "artifacts": pins})
    write("cloud_metadata_projection.json", {"completed_attempt_calls": calls, "completed_attempt_requests": requests,
          "discarded_attempt_calls": discarded_calls, "discarded_attempt_requests": discarded_requests})
    write("operational_audit_hash_registry.json", {"self_reference": False, "artifacts": {
        path.name: {"sha256": digest(path), "size_bytes": path.stat().st_size}
        for path in (*sorted(output.iterdir()), Path(__file__)) if path.is_file()}})
    print(json.dumps({key: report[key] for key in ("status", "requests_accounting", "retained_original_segment",
        "new_resumed_segment", "unique_completed_attempt", "discarded_previous_attempt_separate", "monetary_cost")}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args()
    run(arguments.project_root, arguments.output)
