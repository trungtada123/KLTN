"""Post-lock comparison of persisted R5 outcomes, never accuracy evaluation."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path


SEAL_SHA256 = "6f84ba097e346822dff4bb60ddfb3ecafe5e5640d1c1822a43355a561d250123"
DATASETS = ("sawaco_dev", "acb_dev2")
ARMS = ("r4_control", "metadata_only", "witness_only", "query_only", "combined")
ACB_PARTIALS = {"r4_control": 15, "witness_only": 14, "query_only": 14}
RUNTIME_KEYS = frozenset({"latency_seconds", "elapsed_seconds", "answer_seconds",
                          "typed_build_seconds", "new_network_calls_this_branch", "gemini_calls"})
SCORE_KEYS = frozenset({"score", "dense_score", "bm25_score", "rrf_score",
                        "fact_rrf_score", "table_rrf_score"})
FIELD_KEYS = ("qa_id", "question", "status", "answer_text", "query_spec", "citations",
              "bindings", "answer_components", "retrieval", "operation", "formula",
              "operands", "value", "result", "source_id", "fact_id", "cell_id",
              "link_request_sha256", "link_catalog_sha256")


class ParityFailure(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise ParityFailure(message)


def forbidden(path):
    lower = str(path).lower().replace("\\", "/")
    parts = Path(path).parts
    return (Path(path).name.lower().startswith("qa_gold")
            or Path(path).name.lower() == ".env"
            or any("fpt" in str(part).lower() or "hpg" in str(part).lower() for part in parts)
            or ("/runs/" in lower and any(part in {"evaluation", "evaluations"} for part in parts)))


def allowed(path):
    value = Path(path).resolve()
    require(not forbidden(value), "forbidden content dependency: " + str(value))
    return value


def digest(path):
    path = allowed(path)
    require(path.is_file() and not path.is_symlink(), "missing/symlink file: " + str(path))
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def load(path):
    path = allowed(path)
    return json.loads(path.read_text(encoding="utf-8"))


def inside(root, relative):
    raw = root / relative
    value = allowed(raw)
    require(value.is_relative_to(root) and not raw.is_symlink(), "path escaped audited attempt")
    return value


def verify_pin_map(pins, root=None):
    require(isinstance(pins, dict), "pin map missing")
    for name, item in pins.items():
        path = inside(root, name) if root is not None else allowed(name)
        expected = item.get("sha256") if isinstance(item, dict) else item
        require(isinstance(expected, str) and digest(path) == expected, "hash drift: " + str(path))
        if isinstance(item, dict):
            require(path.stat().st_size == item.get("size_bytes"), "size drift: " + str(path))


def verify_completion(resumed, source, seal, attempt_pins, completion, lock, access):
    require(completion.get("classification") == "RESUMED_SAME_TASK_EXACT_PROVIDER_TRANSCRIPT_NOT_ALL_NEW_API"
            and "original_segment_observed_gold_reads" in completion
            and completion["original_segment_observed_gold_reads"] is None,
            "resume classification/audit scope changed")
    copied = {name: item for name, item in seal["artifacts"].items()
              if name.startswith("cloud/call_") or name.startswith("cloud/request_")}
    require(len(copied) == 847, "resume original cloud inventory count changed")
    for relative, item in copied.items():
        require(attempt_pins.get(relative) == item, "resume original cloud receipt bytes changed")
    calls = [load(path) for path in sorted((resumed / "cloud").glob("call_*.json"))]
    requests = [load(path) for path in sorted((resumed / "cloud").glob("request_*.json"))]
    total = len(calls)
    require([row.get("call_index") for row in calls] == list(range(1, total + 1))
            and 437 <= total <= 1200 and completion.get("cumulative_network_calls") == total
            and completion.get("new_process_network_calls") == total - 437,
            "resume network sequence/budget/accounting failed")
    require([row.get("request_index") for row in requests] == list(range(1, len(requests) + 1))
            and len(requests) >= 411 and completion.get("total_logical_requests") == len(requests)
            and completion.get("replayed_cache_hits") == 5,
            "resume logical request sequence/cache accounting failed")
    orphan = requests[410]
    require(orphan.get("request_index") == 411 and orphan.get("request_sha256") == calls[436].get("request_sha256")
            and orphan.get("status") == "TRANSPORT_FAILED" and orphan.get("error_type") == "ValueError"
            and orphan.get("disposition") == "INTERRUPTION_REQUEST_WALL_EXPIRED_NO_RETRY"
            and orphan.get("network_attempt_count") == 1 and orphan.get("network_calls_total") == 437
            and orphan.get("interrupted_request_not_retried") is True,
            "resume interrupted request outcome changed or was retried")
    by_request = {row["request_index"]: row for row in requests}
    for call in calls[437:]:
        receipt = by_request.get(call.get("request_index"), {})
        require(call.get("request_index", 0) > 411
                and all(receipt.get(key) == call.get(key)
                        for key in ("request_sha256", "stage", "requested_model")),
                "resume new call/request fingerprint changed")
    require(lock.get("gemini_calls") == total and access.get("network_calls") == total,
            "resume lock/access cumulative network accounting changed")


def verify_barrier(project, resumed, expected_seal_sha256):
    """No prediction JSON or JSONL bodies may be parsed before this returns."""
    project, resumed = Path(project).resolve(), allowed(resumed)
    runs = project / "finagent_v1_1/runs"
    require(resumed.is_relative_to(runs), "resumed attempt outside v1.1 runs")
    require(not (resumed / "failure.json").exists(), "failed attempt cannot be audited as locked")
    lock = load(resumed / "prediction_lock.json")
    require(lock.get("PREDICTIONS_LOCKED") is True, "joint prediction lock absent")
    require(lock.get("gold_reads_before_lock") == 0 and lock.get("fpt_content_reads") == 0
            and lock.get("hpg_source_bytes_read") == 0, "lock isolation declaration failed")
    prereg_path, access_path = resumed / "preregistration.json", resumed / "access_log.json"
    require(digest(prereg_path) == lock.get("preregistration_sha256"), "preregistration hash drift")
    require(digest(access_path) == lock.get("access_log_sha256"), "access log hash drift")
    prereg, access = load(prereg_path), load(access_path)
    require(access.get("gold_content_reads") == 0 and access.get("fpt_content_reads") == 0
            and access.get("hpg_source_bytes_read") == 0 and not access.get("denied_events"),
            "new process isolation audit failed")
    addendum = prereg.get("baseline_reference", {}).get("checkpoint_resume_addendum")
    require(isinstance(addendum, dict), "checkpoint resume addendum absent")
    seal_path = allowed(addendum.get("checkpoint_seal", ""))
    require(digest(seal_path) == expected_seal_sha256
            and addendum.get("checkpoint_seal_sha256") == expected_seal_sha256,
            "canonical checkpoint seal mismatch")
    seal = load(seal_path)
    source = allowed(seal.get("source_attempt", ""))
    require(source.is_relative_to(runs) and source != resumed
            and source == allowed(addendum.get("source_attempt", "")), "source checkpoint identity differs")
    require(seal.get("sealed_now_not_historical_write") is True
            and seal.get("terminal_receipt_count") == 410 and seal.get("network_calls") == 437
            and seal.get("orphan_request_index") == 411, "source interruption boundary changed")
    require(addendum.get("source_predictions_used_as_inference_input") is False
            and addendum.get("interrupted_request_not_retried") is True,
            "resume source isolation/disposition changed")
    artifacts = seal.get("artifacts")
    require(isinstance(artifacts, dict) and artifacts, "source checkpoint artifact seal absent")
    verify_pin_map(artifacts, source)
    actual_source = {p.relative_to(source).as_posix() for p in source.rglob("*") if p.is_file()}
    require(actual_source == set(artifacts), "source checkpoint inventory changed")
    require(digest(source / "preregistration.json") == seal.get("preregistration_sha256"),
            "source preregistration hash changed")
    # Source outcome completeness is a filename/inventory check, not a body read.
    expected_source = {f"sawaco_dev/{arm}.jsonl" for arm in ARMS}
    expected_source |= {f"acb_dev2/{arm}_question_{i:03d}.json"
                        for arm, count in ACB_PARTIALS.items() for i in range(1, count + 1)}
    require(expected_source <= set(artifacts), "eligible source aggregate/partial checkpoint gap")
    for arm, count in ACB_PARTIALS.items():
        found = {p.relative_to(source).as_posix() for p in (source / "acb_dev2").glob(f"{arm}_question_*.json")}
        expected = {f"acb_dev2/{arm}_question_{i:03d}.json" for i in range(1, count + 1)}
        require(found == expected, "source partial filename order/gap changed")
    for name in ("implementation_pins", "dependency_pins"):
        require(prereg.get(name), name + " empty") if name == "implementation_pins" else None
        verify_pin_map(prereg.get(name))
    attempt_pins = lock.get("attempt_artifacts")
    require(isinstance(attempt_pins, dict) and "checkpoint_resume_completion.json" in attempt_pins,
            "resume completion receipt is not locked")
    verify_pin_map(attempt_pins, resumed)
    completion = load(resumed / "checkpoint_resume_completion.json")
    require(completion.get("all_original_requests_replayed") is True
            and completion.get("replayed_request_count") == 410
            and completion.get("interrupted_request_materialized_as_failure") is True
            and completion.get("retained_network_calls") == 437
            and completion.get("source_predictions_used_as_inference_input") is False,
            "resume completion is not verified")
    verify_completion(resumed, source, seal, attempt_pins, completion, lock, access)
    expected_matrix = {(dataset, arm) for dataset in DATASETS
                       for arm in (*ARMS, "full_v1_live_recorded")}
    predictions = lock.get("predictions")
    require(isinstance(predictions, list) and len(predictions) == 12, "all twelve sets must be locked")
    items = {}
    for item in predictions:
        key = item.get("dataset"), item.get("arm")
        require(key in expected_matrix and key not in items, "matrix duplicate/unknown arm")
        path = allowed(item.get("path", ""))
        require(path == inside(resumed, f"{key[0]}/{key[1]}.jsonl") and item.get("qa_count") == 50,
                "prediction path/count contract differs")
        require(digest(path) == item.get("sha256"), "prediction hash drift")
        require(attempt_pins.get(path.relative_to(resumed).as_posix(), {}).get("sha256") == item["sha256"],
                "prediction is not in joint attempt artifact pins")
        items[key] = path
    require(set(items) == expected_matrix, "matrix incomplete")
    return {"project": project, "resumed": resumed, "source": source, "seal": seal,
            "seal_path": seal_path, "seal_sha256": expected_seal_sha256, "items": items,
            "lock_sha256": digest(resumed / "prediction_lock.json"),
            "resume_completion_sha256": digest(resumed / "checkpoint_resume_completion.json"),
            "preregistration_sha256": digest(prereg_path)}


def read_prediction_rows(path, *, jsonl):
    if jsonl:
        return [json.loads(line) for line in allowed(path).read_text(encoding="utf-8").splitlines()
                if line.strip()]
    return [load(path)]


def value_hash(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                         allow_nan=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def compare_records(old, new):
    differences, nonfinite = [], False

    def difference(path, a, b, *, key=None, missing=False):
        nonlocal nonfinite
        unsupported = any(isinstance(value, float) and not math.isfinite(value) for value in (a, b))
        nonfinite |= unsupported
        protected_value = any(segment in path for segment in
                              (".answer_components", ".answer_text", ".bindings", ".query_spec", ".calculation",
                               ".operands", ".citations", ".evidence", ".inputs", ".source", ".value", ".result"))
        category = ("runtime" if key in RUNTIME_KEYS and not protected_value else
                    "score" if key in SCORE_KEYS and path.startswith("$.retrieval.") and not protected_value else "behavior")
        if missing or unsupported:
            category = "behavior"
        differences.append({"path": path, "category": category,
                            "old_type": type(a).__name__, "new_type": type(b).__name__,
                            "old_value_sha256": value_hash(a), "new_value_sha256": value_hash(b),
                            "missing_field": missing, "unsupported_nonfinite": unsupported})

    def walk(a, b, path="$", key=None):
        if isinstance(a, float) and not math.isfinite(a) or isinstance(b, float) and not math.isfinite(b):
            difference(path, a, b, key=key)
        elif type(a) is not type(b):
            difference(path, a, b, key=key)
        elif isinstance(a, dict):
            for name in sorted(set(a) | set(b)):
                child = path + "." + name
                if name not in a or name not in b:
                    difference(child, a.get(name), b.get(name), key=name, missing=True)
                else:
                    walk(a[name], b[name], child, name)
        elif isinstance(a, list):
            if len(a) != len(b):
                difference(path + ".length", len(a), len(b))
            for i, (left, right) in enumerate(zip(a, b)):
                walk(left, right, f"{path}[{i}]", key)
        elif a != b:
            difference(path, a, b, key=key)

    walk(old, new)
    kinds = {row["category"] for row in differences}
    return {"behavior_equal": "behavior" not in kinds,
            "parsed_json_data_equivalent": not differences,
            "score_only": bool(differences) and kinds <= {"score", "runtime"} and "score" in kinds,
            "runtime_only": bool(differences) and kinds == {"runtime"},
            "unsupported_nonfinite": nonfinite, "differences": differences}


def present_keys(value):
    result = set()
    if isinstance(value, dict):
        result |= set(value)
        for child in value.values():
            result |= present_keys(child)
    elif isinstance(value, list):
        for child in value:
            result |= present_keys(child)
    return result


def run(project, resumed, output, *, expected_seal_sha256=SEAL_SHA256):
    output = allowed(output)
    require(not output.exists(), "audit output must be a new append-only directory")
    root_runs = Path(project).resolve() / "finagent_v1_1/runs"
    require(output.is_relative_to(root_runs) and not output.is_relative_to(Path(resumed).resolve()),
            "audit output must be external to prediction attempt")
    gate = verify_barrier(project, resumed, expected_seal_sha256)
    require(not output.is_relative_to(gate["source"]), "audit output cannot modify immutable source attempt")
    source, items = gate["source"], gate["items"]
    new_sets, ids = {}, {}
    # Every hash and the completion receipt have passed before the first body read.
    for (dataset, arm), path in sorted(items.items()):
        records = read_prediction_rows(path, jsonl=True)
        qa_ids = [row.get("qa_id") for row in records]
        require(len(records) == 50 and len(set(qa_ids)) == 50 and None not in qa_ids,
                "resumed predictions need fifty unique IDs")
        require(dataset not in ids or qa_ids == ids[dataset], "new matrix question order differs")
        ids[dataset] = qa_ids
        new_sets[dataset, arm] = records
    comparisons, availability, groups = [], defaultdict(Counter), []
    for dataset in DATASETS:
        for arm in ARMS:
            if dataset == "sawaco_dev":
                old_path = source / dataset / (arm + ".jsonl")
                old_rows = read_prediction_rows(old_path, jsonl=True)
                expected_count = 50
            elif arm in ACB_PARTIALS:
                expected_count = ACB_PARTIALS[arm]
                old_rows = [read_prediction_rows(source / dataset / f"{arm}_question_{i:03d}.json",
                                                jsonl=False)[0] for i in range(1, expected_count + 1)]
                old_path = source / dataset / f"{arm}_question_*.json"
            else:
                groups.append({"dataset": dataset, "arm": arm, "eligible_records": 0,
                               "unavailable_reason": "NO_SOURCE_CHECKPOINT_NOT_COUNTED_AS_MATCH"})
                continue
            require(len(old_rows) == expected_count and [row.get("qa_id") for row in old_rows] == ids[dataset][:expected_count],
                    "source eligible IDs/order do not match resumed predictions")
            results = []
            for index, old in enumerate(old_rows):
                new = new_sets[dataset, arm][index]
                result = compare_records(old, new)
                result.update(dataset=dataset, arm=arm, qa_id=old["qa_id"], index=index + 1,
                              old_path=str(old_path), new_path=str(items[dataset, arm]))
                results.append(result)
                old_keys, new_keys = present_keys(old), present_keys(new)
                for key in FIELD_KEYS:
                    state = ("present_both" if key in old_keys and key in new_keys else
                             "unavailable_both" if key not in old_keys and key not in new_keys else
                             "missing_one_side")
                    availability[key][state] += 1
            comparisons.extend(results)
            groups.append({"dataset": dataset, "arm": arm, "eligible_records": expected_count,
                           "behavior_equal_records": sum(row["behavior_equal"] for row in results),
                           "behavior_different_records": sum(not row["behavior_equal"] for row in results),
                           "score_only_records": sum(row["score_only"] for row in results),
                           "runtime_only_records": sum(row["runtime_only"] for row in results),
                           "unavailable_source_records": 50 - expected_count})
    require(len(comparisons) == 293, "eligible source outcome coverage changed")
    # Rehash after comparison as well; mutation cannot yield a parity claim.
    verify_barrier(project, resumed, expected_seal_sha256)
    report = {"status": "POST_LOCK_RESUME_PARITY_AUDITED_NOT_ACCURACY",
              "classification": "PINNED_INTERRUPTED_OUTCOMES_VS_REGENERATED_RESUME",
              "timestamp": datetime.now(timezone.utc).isoformat(),
              "source_attempt": str(source), "resumed_attempt": str(gate["resumed"]),
              "checkpoint_seal_sha256": gate["seal_sha256"],
              "prediction_lock_sha256": gate["lock_sha256"],
              "resume_completion_sha256": gate["resume_completion_sha256"],
              "prediction_sets_verified": 12, "eligible_records": len(comparisons),
              "behavior_equal_records": sum(row["behavior_equal"] for row in comparisons),
              "behavior_different_records": sum(not row["behavior_equal"] for row in comparisons),
              "score_only_records": sum(row["score_only"] for row in comparisons),
              "runtime_only_records": sum(row["runtime_only"] for row in comparisons),
              "unsupported_nonfinite_records": sum(row["unsupported_nonfinite"] for row in comparisons),
              "groups": groups, "field_availability": {key: dict(value) for key, value in availability.items()},
              "missing_both_fields_are_not_counted_as_matches": True,
              "runtime_keys_reported_separately": sorted(RUNTIME_KEYS),
              "score_keys_reported_separately": sorted(SCORE_KEYS),
              "score_comparison_tolerance": 0, "gold_content_reads": 0,
              "fpt_content_reads": 0, "hpg_source_bytes_read": 0, "api_calls": 0,
              "accuracy_evaluation_performed": False,
              "source_seal_created_after_interruption_not_historical_event_log": True,
              "source_complete_guard_event_log_available": False}
    output.mkdir(parents=True)
    def write(name, value):
        path = output / name
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    write("resume_parity_summary.json", report)
    write("resume_parity_records.json", comparisons)
    (output / "resume_parity_report.md").write_text(
        "# Doi chieu outcome R5 sau resume\n\n"
        "Day la kiem tra parity sau joint prediction lock, khong phai cham Gold hay accuracy.\n\n"
        f"- Da verify hash cua {report['prediction_sets_verified']} result sets truoc khi doc prediction bodies.\n"
        f"- So outcome cu co the doi chieu: {report['eligible_records']}.\n"
        f"- Giu nguyen behavior: {report['behavior_equal_records']}.\n"
        f"- Khac behavior: {report['behavior_different_records']}.\n"
        f"- Chi khac score/runtime: {report['score_only_records']}.\n"
        f"- Chi khac runtime: {report['runtime_only_records']}.\n"
        "- Truong thieu o ca hai phia duoc ghi unavailable, khong tinh la match.\n"
        "- Giua nguyen thu tu, ID, cau hoi, dap an, status, nguon, operands va cong thuc khi so sanh.\n"
        "- Score duoc so sanh exact, khong co tolerance hay chinh lai ranking.\n"
        "- Khong doc Gold/evaluation/FPT/HPG va khong goi API/model.\n"
        "- Seal nguon duoc tao sau gian doan; khong thay the complete source guard log lich su bi thieu.\n",
        encoding="utf-8")
    write("parity_hash_registry.json", {"self_reference": False, "artifacts": {
        path.name: {"sha256": digest(path), "size_bytes": path.stat().st_size}
        for path in sorted(output.iterdir()) if path.is_file()}})
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--resumed", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = run(args.project_root, args.resumed, args.output)
    print(json.dumps({key: result[key] for key in ("status", "prediction_sets_verified", "eligible_records",
          "behavior_equal_records", "behavior_different_records", "score_only_records", "runtime_only_records")}, indent=2))


if __name__ == "__main__":
    main()
