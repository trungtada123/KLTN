"""Aggregate pinned R5 evaluation flags without opening source or answer bodies."""

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path


OWN = Path(__file__).resolve().parents[1]
DATASETS = {"sawaco_dev": 12, "acb_dev2": 7}
NEW_ARMS = ("r4_control", "witness_only", "metadata_only", "query_only", "combined")
BASELINE = "full_v1_live_recorded"
ARMS = (*NEW_ARMS, BASELINE)
NUMERIC = "answered_evidence_supported_structured_numeric_claims_correct"
CANDIDATE = "canonical_candidate_complete"
CHECKS = ("operation_match", "operand_source_match", "operand_value_match", "result_numeric_match")
SOURCE = OWN / "runs/capability_r5_resume_20261021_a"
OUTPUT = OWN / "runs/capability_r5_postlock_diagnosis_20261021_a"
MANIFEST_SHA = "0e40a0425eb6907acd479f22f96b63897bfd6d5d0b2f6be149d6cbe78e31d4e8"
LOCK_SHA = "32244d04698996cd0560b2201477cefa4e51f992f8e0945f237faf908e1c60cd"


def require(condition, message):
    if not condition:
        raise ValueError("BLOCKED_R5_POSTLOCK_DIAGNOSIS: " + message)


def digest(path):
    hasher = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(block)
    return hasher.hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def pin_check(path, pin):
    require(isinstance(pin, dict) and type(pin.get("size_bytes")) is int
            and path.stat().st_size == pin["size_bytes"], "artifact size mismatch: " + str(path))
    require(digest(path) == pin.get("sha256"), "artifact hash mismatch: " + str(path))


def verify_source(source, manifest_sha=MANIFEST_SHA, lock_sha=LOCK_SHA):
    """Finish every hash-only check before any evaluation per-question JSON parse."""
    source = Path(source).resolve()
    require(digest(source / "report_manifest.json") == manifest_sha, "report manifest hash mismatch")
    require(digest(source / "prediction_lock.json") == lock_sha, "prediction lock hash mismatch")
    manifest = read_json(source / "report_manifest.json")
    lock = read_json(source / "prediction_lock.json")
    evaluation_names = {f"evaluation/{dataset}_{arm}.json" for dataset in DATASETS for arm in ARMS}
    expected = evaluation_names | {"evaluation/access_log.json", "evaluation/human_semantic_review.jsonl",
                                  "evaluation/runtime_summary.json", "evaluation/summary.json", "report.md"}
    artifacts = manifest.get("artifacts")
    require(isinstance(artifacts, dict) and set(artifacts) == expected and len(artifacts) == 17,
            "report artifact matrix must contain exactly 17 pinned paths")
    require(manifest.get("prediction_lock_sha256") == lock_sha
            and manifest.get("classification") == "POST_LOCK_EVALUATION_NOT_PRODUCTION_ACCEPTANCE"
            and manifest.get("semantic_accuracy") is None
            and manifest.get("automatic_release_authorized") is False, "report manifest metadata mismatch")
    for name, pin in sorted(artifacts.items()):
        pin_check(source / name, pin)
    require(lock.get("PREDICTIONS_LOCKED") is True and isinstance(lock.get("timestamp"), str)
            and bool(lock["timestamp"]) and lock.get("production_release_approved") is False
            and all(type(lock.get(key)) is int and lock[key] == 0 for key in (
                "gold_reads_before_lock", "fpt_content_reads", "hpg_source_bytes_read")), "lock metadata mismatch")
    metadata = {}
    for name in ("preregistration", "access_log"):
        path = source / (name + ".json")
        sha = digest(path)
        require(sha == lock.get(name + "_sha256"), "lock metadata hash mismatch: " + name)
        metadata[name + ".json"] = {"sha256": sha, "size_bytes": path.stat().st_size}
    require(manifest.get("preregistration_sha256") == lock["preregistration_sha256"], "preregistration pin mismatch")
    predictions = lock.get("predictions")
    matrix = {(dataset, arm) for dataset in DATASETS for arm in ARMS}
    require(isinstance(predictions, list) and len(predictions) == 12
            and all(isinstance(item, dict) for item in predictions)
            and {(item.get("dataset"), item.get("arm")) for item in predictions} == matrix,
            "prediction lock must contain 12 unique dataset/arm pairs")
    prediction_pins = []
    for item in predictions:
        relative = f"{item['dataset']}/{item['arm']}.jsonl"
        path = source / relative
        require(Path(item.get("path", "")).resolve() == path and type(item.get("qa_count")) is int
                and item["qa_count"] == 50, "prediction boundary or QA count mismatch")
        pin = lock.get("attempt_artifacts", {}).get(relative)
        require(isinstance(pin, dict) and pin.get("sha256") == item.get("sha256"), "prediction hash pin mismatch")
        pin_check(path, pin)
        prediction_pins.append({"dataset": item["dataset"], "arm": item["arm"], "path": str(path), **pin})
    pins = {"classification": "DETERMINISTIC_POST_LOCK_METRIC_DIAGNOSIS_NOT_NEW_EVALUATION",
            "source_run": str(source), "report_manifest_sha256": manifest_sha, "prediction_lock_sha256": lock_sha,
            "report_artifacts_verified": 17, "prediction_hashes_verified": 12,
            "lock_metadata_verified": True, "metadata_pins": metadata, "report_artifacts": artifacts,
            "prediction_pins": prediction_pins,
            "read_policy": {"evaluation_per_question_json_parses_after_complete_barrier": 12,
                            "prediction_body_parses": 0, "human_semantic_review_body_parses": 0,
                            "gold_content_reads": 0, "fpt_content_reads": 0, "hpg_source_content_reads": 0,
                            "provider_answer_body_parses": 0, "new_model_or_api_calls": 0,
                            "prediction_files_and_all_report_artifacts_hash_only_before_barrier": True}}
    return pins, lock


def strict_bool(row, key):
    require(type(row.get(key)) is bool, "expected true/false (no null/coercion): " + key)
    return row[key]


def ordered_ids(rows):
    require(isinstance(rows, list) and len(rows) == 50, "each per-question arm must contain exactly 50 rows")
    ids = [row.get("qa_id") for row in rows]
    require(all(isinstance(value, str) and value for value in ids) and len(set(ids)) == 50,
            "per-question IDs must be 50 unique nonempty strings")
    return ids


def validate_report(value):
    dataset, arm = value.get("dataset"), value.get("arm")
    require(dataset in DATASETS and arm in ARMS, "unknown dataset or arm")
    common = value["common"]
    ids = ordered_ids(common["per_question"])
    require(type(common.get("qa_count")) is int and common["qa_count"] == 50, "common QA count mismatch")
    for row in common["per_question"]:
        for key in (NUMERIC, "supported_numeric", "answered", "structured_numeric_claims_correct"):
            strict_bool(row, key)
        require(isinstance(row.get("status"), str) and bool(row["status"]), "missing status")
        calculation = row.get("calculation_checks")
        if calculation is not None:
            require(isinstance(calculation, dict), "calculation checks must be an object or null")
            for key in CHECKS:
                strict_bool(calculation, key)
    denominator = common.get("denominators", {})
    require(all(type(denominator.get(key)) is int and denominator[key] == expected for key, expected in (
        ("all_questions", 50), ("supported_numeric_qa", 40), ("all_gold_calculation_traces", DATASETS[dataset]))),
        "reported denominators mismatch")
    require(sum(row["supported_numeric"] for row in common["per_question"]) == 40, "expected 40 supported numeric rows")
    require(sum(row.get("calculation_checks") is not None for row in common["per_question"]) == DATASETS[dataset],
            "all calculation rows (including failed/abstained) are required")
    candidate = value.get("candidate_coverage")
    if arm == BASELINE:
        require(candidate is None, "recorded baseline candidate coverage must remain null")
    else:
        require(isinstance(candidate, dict) and ordered_ids(candidate.get("per_question")) == ids,
                "candidate/common exact ID order mismatch")
        for row in candidate["per_question"]:
            strict_bool(row, CANDIDATE)
    return ids


def load_evaluations(source, lock):
    reports = {dataset: {} for dataset in DATASETS}
    for item in lock["predictions"]:
        dataset, arm = item["dataset"], item["arm"]
        value = read_json(Path(source) / "evaluation" / f"{dataset}_{arm}.json")
        require(value.get("dataset") == dataset and value.get("arm") == arm
                and value.get("predictions_sha256") == item["sha256"], "evaluation identity/prediction pin mismatch")
        validate_report(value)
        reports[dataset][arm] = value
    for dataset, arms in reports.items():
        control = arms["r4_control"]["common"]["per_question"]
        expected = [row["qa_id"] for row in control]
        supported = [row["supported_numeric"] for row in control]
        calculations = [row.get("calculation_checks") is not None for row in control]
        for arm in ARMS:
            rows = arms[arm]["common"]["per_question"]
            require([row["qa_id"] for row in rows] == expected, "exact 50-ID order mismatch versus r4_control")
            require([row["supported_numeric"] for row in rows] == supported
                    and [row.get("calculation_checks") is not None for row in rows] == calculations,
                    "supported numeric/calculation cohort differs across arms: " + dataset)
    return reports


def cohort(ids):
    return {"count": len(ids), "ids": ids}


def paired_cohorts(control, changed):
    require(validate_report(control) == validate_report(changed), "exact ID order mismatch versus r4_control")
    require(control["dataset"] == changed["dataset"] and changed["arm"] in NEW_ARMS, "invalid paired arms")
    result = {"reference": "r4_control", "arm": changed["arm"], "qa_count": 50}
    for name, container, flag in (("cited_numeric", "common", NUMERIC), ("candidate", "candidate_coverage", CANDIDATE)):
        groups = {"gains": [], "losses": [], "both_true": [], "both_false": []}
        for before, after in zip(control[container]["per_question"], changed[container]["per_question"]):
            old, new = strict_bool(before, flag), strict_bool(after, flag)
            group = "both_true" if old and new else "both_false" if not old and not new else "gains" if new else "losses"
            groups[group].append(before["qa_id"])
        result[name] = {key: cohort(ids) for key, ids in groups.items()}
        result[name]["net_gain"] = len(groups["gains"]) - len(groups["losses"])
    transitions = defaultdict(list)
    for before, after in zip(control["common"]["per_question"], changed["common"]["per_question"]):
        transitions[(before["status"], after["status"])].append(before["qa_id"])
    result["status_transitions"] = [{"from": old, "to": new, **cohort(ids)}
                                     for (old, new), ids in sorted(transitions.items())]
    return result


def arm_diagnosis(value):
    validate_report(value)
    rows = value["common"]["per_question"]
    calculations = [row for row in rows if row.get("calculation_checks") is not None]
    result = {"qa_count": 50, "supported_numeric_qa": 40,
              "common_summary": {key: val for key, val in value["common"].items() if key != "per_question"},
              "cited_numeric_correct": cohort([row["qa_id"] for row in rows if row[NUMERIC]]),
              "candidate_available": None, "candidate_binding_gap": None,
              "calculation_components": {"denominator": DATASETS[value["dataset"]],
                  "denominator_definition": "ALL_NON_NULL_COMMON_CALCULATION_CHECKS_INCLUDING_NONANSWERS",
                  "not_full_calculation_accuracy": True, **{
                      key: cohort([row["qa_id"] for row in calculations if row["calculation_checks"][key]]) for key in CHECKS}}}
    if value["arm"] == BASELINE:
        return result
    available = {row["qa_id"] for row in value["candidate_coverage"]["per_question"] if row[CANDIDATE]}
    result["candidate_available"] = cohort([row["qa_id"] for row in rows if row["qa_id"] in available])
    numeric = [row for row in rows if row["supported_numeric"]]
    candidate_numeric = [row for row in numeric if row["qa_id"] in available]
    gap = [row for row in candidate_numeric if not row[NUMERIC]]
    result["candidate_binding_gap"] = {
        "supported_numeric_denominator": 40,
        "definition": "supported_numeric AND canonical_candidate_complete AND NOT " + NUMERIC,
        "candidate_available_supported_numeric": cohort([row["qa_id"] for row in candidate_numeric]),
        "candidate_available_cited_numeric_failed": cohort([row["qa_id"] for row in gap]),
        "claimed_but_metric_failed": cohort([row["qa_id"] for row in gap if row["answered"]]),
        "claimed_structured_numeric_incorrect_or_missing": cohort([
            row["qa_id"] for row in gap if row["answered"] and not row["structured_numeric_claims_correct"]]),
        "claimed_structured_numeric_correct_but_cited_evidence_failed": cohort([
            row["qa_id"] for row in gap if row["answered"] and row["structured_numeric_claims_correct"]]),
        "abstained_or_not_answered": cohort([row["qa_id"] for row in gap if not row["answered"]]),
        "semantic_or_causal_verdict": None}
    return result


def render_report(summary, cohorts):
    lines = ["# Chẩn đoán R5 sau khóa", "",
             "Chỉ tổng hợp các cờ metric đã có trong evaluation được pin. Không chấm lại, không sửa rubric/Gold, không gọi model/API.", "",
             "Đã kiểm tra hash và size của đủ 17 artifact báo cáo; hash lock, metadata lock và đủ 12 prediction được kiểm tra trước khi parse per-question.", "",
             f"- Report manifest SHA256: `{MANIFEST_SHA}`", f"- Prediction lock SHA256: `{LOCK_SHA}`", "",
             "Cờ số được trích dẫn: `common.per_question[]." + NUMERIC + "`.",
             "Cờ candidate: `candidate_coverage.per_question[].canonical_candidate_complete`. Tất cả là boolean thật; mỗi arm có đúng 50 ID duy nhất, cùng thứ tự với r4_control.", ""]
    for dataset, arms in summary["datasets"].items():
        lines += ["## " + dataset, "", "| Arm | Candidate /50 | Số được trích dẫn đúng /50 | Gain/loss số | Gain/loss candidate |", "|---|---:|---:|---:|---:|"]
        for arm in ARMS:
            item = arms[arm]
            candidate = item["candidate_available"]
            pair = cohorts["datasets"][dataset].get(arm)
            numeric_delta = f"{pair['cited_numeric']['gains']['count']}/{pair['cited_numeric']['losses']['count']}" if pair else "N/A"
            candidate_delta = f"{pair['candidate']['gains']['count']}/{pair['candidate']['losses']['count']}" if pair else "N/A"
            lines.append(f"| {arm} | {candidate['count'] if candidate is not None else 'N/A (null)'} | {item['cited_numeric_correct']['count']} | {numeric_delta} | {candidate_delta} |")
        lines += ["", "Trên đúng 40 câu supported_numeric:", "",
                  "| Arm | Có candidate | Candidate có, metric số không đạt | Đã trả lời, metric không đạt | Không trả lời |", "|---|---:|---:|---:|---:|"]
        for arm in NEW_ARMS:
            gap = arms[arm]["candidate_binding_gap"]
            counts = [gap[key]["count"] for key in ("candidate_available_supported_numeric", "candidate_available_cited_numeric_failed", "claimed_but_metric_failed", "abstained_or_not_answered")]
            lines.append("| " + arm + " | " + " | ".join(map(str, counts)) + " |")
        lines += ["", f"Các cờ thành phần calculation, mẫu số toàn bộ {DATASETS[dataset]} câu có calculation_checks khác null:", "",
                  "| Arm | operation_match | operand_source_match | operand_value_match | result_numeric_match |", "|---|---:|---:|---:|---:|"]
        for arm in ARMS:
            checks = arms[arm]["calculation_components"]
            lines.append("| " + arm + " | " + " | ".join(f"{checks[key]['count']}/{checks['denominator']}" for key in CHECKS) + " |")
        lines.append("")
    lines += ["result_numeric_match chỉ là khớp kết quả số, không phải độ đúng toàn bộ phép tính. Các cờ thành phần được giữ riêng; không tạo metric/rubric mới.", "",
              "Khoảng candidate→binding ở đây là cohort quan sát từ các cờ có sẵn, chưa phải kết luận nguyên nhân. Nhóm đã trả lời nhưng metric không đạt bao gồm số sai/thiếu hoặc evidence trích dẫn chưa đủ; nhóm không trả lời được tách riêng. Không kết luận đúng/sai ngữ nghĩa của văn bản.", "",
              "Baseline full_v1_live_recorded chỉ dùng common summary đã tính; candidate là null, không đổi thành 0. Không dùng baseline để suy ra candidate gain/loss.", "",
              "cohorts.json ghi count và ID cho gains/losses, both_true/both_false và mọi status transition. summary.json ghi ID từng thành phần calculation và từng nhóm candidate→binding. source_pins.json ghi nguồn cùng pin đã xác minh.", "",
              "Chẩn đoán dev hậu khóa, không phải production acceptance; semantic accuracy và automatic release không được suy diễn.", ""]
    return "\n".join(lines)


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def diagnose(source=SOURCE, output=OUTPUT):
    source, output = Path(source).resolve(), Path(output).resolve()
    require(output.parent == OWN / "runs" and output.name.startswith("capability_r5_postlock_diagnosis_")
            and output != source and not output.exists(), "a fresh append-only diagnosis output is required")
    pins, lock = verify_source(source)
    reports = load_evaluations(source, lock)
    summary = {"classification": pins["classification"], "source_report_manifest_sha256": MANIFEST_SHA,
               "source_prediction_lock_sha256": LOCK_SHA, "semantic_accuracy": None,
               "automatic_release_authorized": False,
               "datasets": {dataset: {arm: arm_diagnosis(arms[arm]) for arm in ARMS} for dataset, arms in reports.items()}}
    cohorts = {"reference_arm": "r4_control", "numeric_flag": "common.per_question[]." + NUMERIC,
               "candidate_flag": "candidate_coverage.per_question[]." + CANDIDATE,
               "datasets": {dataset: {arm: paired_cohorts(arms["r4_control"], arms[arm]) for arm in NEW_ARMS}
                            for dataset, arms in reports.items()}}
    output.mkdir()
    pins["diagnostic_implementation_sha256"] = digest(Path(__file__))
    write_json(output / "source_pins.json", pins)
    write_json(output / "summary.json", summary)
    write_json(output / "cohorts.json", cohorts)
    (output / "report.md").write_text(render_report(summary, cohorts), encoding="utf-8")
    manifest = {"classification": pins["classification"], "source_report_manifest_sha256": MANIFEST_SHA,
                "source_prediction_lock_sha256": LOCK_SHA,
                "artifacts": {path.name: {"sha256": digest(path), "size_bytes": path.stat().st_size}
                              for path in sorted(output.iterdir()) if path.is_file()},
                "self_hash_design": "Manifest does not hash itself.", "semantic_accuracy": None,
                "automatic_release_authorized": False}
    write_json(output / "diagnosis_manifest.json", manifest)
    return {"output": str(output), "diagnosis_manifest_sha256": digest(output / "diagnosis_manifest.json"),
            "report_artifacts_verified": 17, "prediction_hashes_verified": 12}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    print(json.dumps(diagnose(args.source, args.output), ensure_ascii=False))
