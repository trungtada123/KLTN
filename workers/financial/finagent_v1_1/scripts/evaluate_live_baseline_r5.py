"""Đánh giá append-only full v1 live sau joint lock 100 predictions R5."""

import argparse
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import re
import sys

OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))

from finagent_v11.common_evaluation import evaluate_common
from finagent_v11.baseline import project_saved_record
from finagent_v11.evaluation_v2 import _expected_components, canonical_ids, decimal_scalar, evaluate_answers
from finagent_v11.storage import digest, read_json, read_jsonl, write_json, write_jsonl

DATASETS = ("sawaco_dev", "acb_dev2")
REQUIRED_LAYER_FILES = (
    "predictions.jsonl", "structured_answer_plans.jsonl", "structure_candidates.jsonl",
    "raw_top5.jsonl", "atomic_rankings.jsonl", "inference_trace.jsonl", "e1_plans.jsonl",
    "generation/final_answers.jsonl",
)
FROZEN_PIPELINE_SHA256 = "d498cb78b5a2f8b4739bb29935a1c580a0264ef2995bad944ec15b81fd246b5f"
HISTORICAL_SOURCE = "src/finagent/evaluation/answer.py"


def require(condition, message):
    if not condition:
        raise ValueError("BLOCKED_LIVE_BASELINE_EVALUATION: " + message)


def boundary(output):
    output = Path(output)
    output = (OWN / output).resolve() if not output.is_absolute() else output.resolve()
    require(output.parent == OWN / "runs" and output.name.startswith("live_baseline_r5_"),
            "chỉ đánh giá attempt live_baseline_r5 mới")
    return output


def resolve(project, name):
    path = Path(name)
    return path.resolve() if path.is_absolute() else (Path(project) / path).resolve()


def required_implementation():
    return {Path(__file__).resolve(), OWN / "src/finagent_v11/baseline.py",
            OWN / "src/finagent_v11/common_evaluation.py", OWN / "src/finagent_v11/evaluation_v2.py",
            OWN / "src/finagent_v11/storage.py", OWN / "configs/benchmark_protocol_v2_r1.json",
            OWN / "scripts/run_capability_r2.py"}


def verify_pins(pins, forbidden):
    require(isinstance(pins, dict) and bool(pins), "thiếu pins")
    found = {}
    for name, sha in pins.items():
        require(isinstance(name, str) and isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{64}", sha),
                "pin không hợp lệ")
        path = Path(name).resolve()
        require(path not in found, "pin trùng canonical path")
        require(path not in forbidden and not path.name.casefold().startswith("qa_gold")
                and "fpt" not in path.name.casefold(), "Gold/FPT không được là dependency inference")
        require(path.is_file() and digest(path) == sha, "dependency drift: " + str(path))
        found[path] = sha
    return found


def validate_policy(policy):
    require(isinstance(policy, dict) and policy.get("revision") == "live_baseline_r5"
            and policy.get("datasets") == list(DATASETS)
            and type(policy.get("qa_count_per_dataset")) is int and policy["qa_count_per_dataset"] == 50
            and policy.get("strict_numeric_protocol") == "configs/benchmark_protocol_v2_r1.json"
            and policy.get("automatic_release_authorized") is False,
            "policy/matrix chưa đăng ký")


def validate_questions(rows):
    require(len(rows) == 50 and all(isinstance(row, dict) and set(row) == {"qa_id", "question"} for row in rows),
            "cần đúng 50 inference-only questions")
    ids = [row["qa_id"] for row in rows]
    require(all(isinstance(value, str) and value for value in ids) and len(set(ids)) == 50
            and all(isinstance(row["question"], str) and row["question"].strip() for row in rows),
            "question ID/text không hợp lệ")


def verify_sidecars(output, lock):
    artifacts = lock.get("attempt_artifacts")
    require(isinstance(artifacts, dict) and bool(artifacts), "thiếu artifact pins")
    for name, pin in artifacts.items():
        require(isinstance(name, str) and isinstance(pin, dict), "artifact pin sai schema")
        path = (output / name).resolve()
        require(path.is_relative_to(output) and path != output and path.is_file()
                and isinstance(pin.get("sha256"), str) and type(pin.get("size_bytes")) is int
                and digest(path) == pin["sha256"] and path.stat().st_size == pin["size_bytes"],
                "sidecar drift/path escape: " + name)
    unpinned = {"prediction_lock.json", "access_log.json"}
    require(all(path.relative_to(output).as_posix() in set(artifacts) | unpinned
                for path in output.rglob("*") if path.is_file()), "artifact ngoài joint lock")


def validate_pre_gold(project, output):
    """Barrier đọc metadata/questions/predictions; tuyệt đối chưa đọc byte Gold."""
    project, output = Path(project).resolve(), boundary(output)
    require(not (output / "failure.json").exists() and not (output / "evaluation").exists()
            and not (output / "report.md").exists(), "attempt đã fail/đã được đánh giá")
    prereg, lock, access = [read_json(output / name) for name in (
        "preregistration.json", "prediction_lock.json", "access_log.json")]
    require(lock.get("PREDICTIONS_LOCKED") is True and bool(lock.get("timestamp"))
            and type(lock.get("gold_reads_before_lock")) is int and lock["gold_reads_before_lock"] == 0
            and digest(output / "preregistration.json") == lock.get("preregistration_sha256")
            and digest(output / "access_log.json") == lock.get("access_log_sha256")
            and type(access.get("gold_content_reads")) is int and access["gold_content_reads"] == 0
            and access.get("fpt_content_reads", 0) == 0 and access.get("denied_events") == [],
            "joint lock/access isolation không hợp lệ")
    validate_policy(prereg.get("policy"))
    configs = prereg.get("dataset_configs")
    require(isinstance(configs, dict) and set(configs) == set(DATASETS), "thiếu dataset config")
    fields = {"questions_path", "questions_sha256", "registry_path", "registry_sha256",
              "tables_path", "chunks_path", "gold_path", "gold_sha256", "source_document_id"}
    require(all(isinstance(config, dict) and fields.issubset(config) for config in configs.values()),
            "dataset config thiếu source identity/path/hash")
    gold_paths = {resolve(project, config["gold_path"]) for config in configs.values()}
    implementation = verify_pins(prereg.get("implementation_pins"), gold_paths)
    dependencies = verify_pins(prereg.get("dependency_pins"), gold_paths)
    require(required_implementation().issubset(implementation), "evaluator/rubric chưa pin trước predictions")
    require({project / "finagent_final/FINAL_PIPELINE_MANIFEST.json",
             project / "finagent_final" / HISTORICAL_SOURCE}.issubset(dependencies),
            "thiếu frozen metric dependencies")
    verify_sidecars(output, lock)
    matrix = lock.get("predictions")
    require(isinstance(matrix, list) and len(matrix) == 2
            and all(isinstance(item, dict) for item in matrix)
            and {item.get("dataset") for item in matrix} == set(DATASETS)
            and all(type(item.get("qa_count")) is int and item["qa_count"] == 50 for item in matrix),
            "cần joint lock đủ hai tập, 100 QA")
    questions, pending, layers = {}, [], {}
    for dataset in DATASETS:
        config = configs[dataset]
        paths = {key: resolve(project, config[key + "_path"]) for key in ("questions", "registry", "tables", "chunks")}
        require(set(paths.values()).issubset(dependencies), "source input không được pin")
        require(dependencies[paths["questions"]] == config["questions_sha256"]
                and dependencies[paths["registry"]] == config["registry_sha256"], "source/question metadata drift")
        qrows = read_jsonl(paths["questions"])
        validate_questions(qrows)
        questions[dataset] = qrows
        ids = [row["qa_id"] for row in qrows]
        item = next(item for item in matrix if item["dataset"] == dataset)
        path = Path(item["path"]).resolve()
        require(path == output / dataset / "predictions.jsonl" and digest(path) == item.get("sha256"),
                "prediction path/hash drift")
        data = {}
        for name in REQUIRED_LAYER_FILES:
            layer_path = output / dataset / name
            require(layer_path.relative_to(output).as_posix() in lock["attempt_artifacts"],
                    "layer thiếu joint-lock pin: " + name)
            rows = read_jsonl(layer_path)
            observed = [row.get("qa_id") for row in rows]
            if name == "e1_plans.jsonl":
                require(len(set(observed)) == len(observed) and set(observed).issubset(ids), "E1 có ID lạ/trùng")
            else:
                require(observed == ids, "layer count/ID/order drift: " + name)
            by_id = {row["qa_id"]: row for row in qrows}
            require(all("question" not in row or row["question"] == by_id[row["qa_id"]]["question"] for row in rows),
                    "question text drift: " + name)
            data[name] = rows
        require(all(row.get("question") == question["question"] for row, question
                    in zip(data["predictions.jsonl"], qrows)), "normalized question không nguyên văn")
        layers[dataset] = data
        pending.append((item, data["predictions.jsonl"]))
    return {"preregistration": prereg, "lock": lock, "access": access, "questions": questions,
            "pending": pending, "layers": layers, "gold_paths": gold_paths,
            "allowed": set(implementation) | set(dependencies)}


def strict_protocol_view(predictions):
    rows = deepcopy(predictions)
    for row in rows:
        if row.get("status") == "BASELINE_ANSWERED":
            row["status"] = "VERIFIED_DRAFT"
    return rows


def verify_projection(predictions, layers):
    indexes = {name: {row["qa_id"]: row for row in rows} for name, rows in layers.items()}
    for prediction in predictions:
        identifier = prediction["qa_id"]
        expected = project_saved_record(indexes["structured_answer_plans.jsonl"][identifier],
            indexes["generation/final_answers.jsonl"][identifier], indexes["structure_candidates.jsonl"][identifier],
            {name: indexes[name][identifier] for name in ("raw_top5.jsonl", "atomic_rankings.jsonl")})
        expected["reused_projection_adapter_classification"] = expected["projection_classification"]
        expected["projection_classification"] = "FRESH_FULL_FROZEN_V1_LIVE_BASELINE_NOT_RECORDED_PREDICTION"
        require(prediction == expected, "normalized projection khác exact source adapter: " + identifier)
    return True


def load_module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def frozen_metric(project):
    base = project / "finagent_final"
    manifest = base / "FINAL_PIPELINE_MANIFEST.json"
    require(digest(manifest) == FROZEN_PIPELINE_SHA256, "frozen pipeline manifest drift")
    package = read_json(manifest)
    path = base / HISTORICAL_SOURCE
    expected = package["package_hashes"][HISTORICAL_SOURCE]
    require(digest(path) == expected, "historical matcher source drift")
    return load_module(path, "_live_r5_exact_numeric_atoms").numeric_gold_match, {
        "source_path": str(path), "source_sha256": expected, "manifest_sha256": FROZEN_PIPELINE_SHA256}


def historical_diagnostic(predictions, gold, registry, metric):
    require([row["qa_id"] for row in predictions] == [row.get("id", row.get("qa_id")) for row in gold],
            "historical metric prediction/Gold ID/order mismatch")
    rows = []
    for prediction, target in zip(predictions, gold):
        components = _expected_components(target, canonical_ids(target, registry))
        supported = bool(components) or bool(target.get("calculation")) or (
            decimal_scalar(target.get("gold_answer"), terminal_percent=True) is not None
            and target.get("category") != "narrative")
        answered = prediction.get("status") == "BASELINE_ANSWERED" and bool(prediction.get("answer_text"))
        result = metric(prediction["answer_text"], target.get("gold_answer")) if supported and answered else False
        rows.append({"qa_id": prediction["qa_id"], "supported_numeric": supported, "answered": answered,
                     "numeric_atoms_match": bool(result), "historical_function_returned_none": result is None})
    supported, matched = sum(row["supported_numeric"] for row in rows), sum(row["numeric_atoms_match"] for row in rows)
    return {"classification": "DIAGNOSTIC_ONLY_HISTORICAL_NUMERIC_ATOMS_NOT_VERIFIED_ANSWER",
            "qa_count": len(rows), "supported_numeric_qa": supported, "numeric_atom_match_count": matched,
            "numeric_atom_match_rate_supported_subset": matched / supported if supported else None,
            "numeric_atom_match_rate_all_questions": matched / len(rows),
            "unit_period_source_checked": False, "semantic_accuracy": None, "answer_accuracy": None,
            "irrelevant_or_date_number_matches_possible": True, "per_question": rows}


def compare_artifact(fresh, recorded):
    fresh, recorded = Path(fresh), Path(recorded)
    a, b = fresh.read_bytes(), recorded.read_bytes()
    try:
        if fresh.suffix == ".jsonl":
            left, right = read_jsonl(fresh), read_jsonl(recorded)
        else:
            left, right = read_json(fresh), read_json(recorded)
    except (ValueError, UnicodeError):
        left, right = None, None
    list_values = isinstance(left, list) and isinstance(right, list)
    qa_rows = list_values and all(isinstance(row, dict) and "qa_id" in row for row in left + right)
    return {"fresh_path": str(fresh), "recorded_path": str(recorded),
            "fresh_sha256": digest(fresh), "recorded_sha256": digest(recorded), "byte_exact": a == b,
            "canonical_json_equal": left == right if left is not None and right is not None else None,
            "record_count_equal": len(left) == len(right) if list_values else None,
            "qa_id_order_equal": [row["qa_id"] for row in left] == [row["qa_id"] for row in right] if qa_rows else None,
            "classification": "POST_LOCK_PARITY_DIAGNOSTIC_NOT_ACCURACY"}


def verify_upstream_integrity(project, output, prereg, lock):
    """Joint-lock rồi mới so source upstream; chưa mở Gold để kiểm tra này."""
    results = {}
    dependencies = {Path(path).resolve(): sha for path, sha in prereg["dependency_pins"].items()}
    for dataset in DATASETS:
        config = prereg["dataset_configs"][dataset]
        comparisons = {}
        for name in ("upstream/chunks_c1.jsonl", "upstream/tables_reconstructed.json"):
            item = prereg.get("recorded_parity_inputs", {}).get(dataset, {}).get(name)
            require(isinstance(item, dict), "upstream thiếu accepted parity pin: " + name)
            expected = resolve(project, item["path"])
            fresh = output / dataset / name
            pin = lock["attempt_artifacts"].get(fresh.relative_to(output).as_posix(), {})
            require(dependencies.get(expected) == item.get("sha256") and digest(expected) == item["sha256"]
                    and digest(fresh) == pin.get("sha256"), "upstream accepted/fresh hash drift")
            comparisons[name] = compare_artifact(fresh, expected)
            require(comparisons[name]["canonical_json_equal"] is True, "upstream canonical content drift: " + name)
        manifest_path = output / dataset / "upstream/document_manifest.json"
        registry_path = output / dataset / "upstream/source_registry.jsonl"
        for path in (manifest_path, registry_path):
            pin = lock["attempt_artifacts"].get(path.relative_to(output).as_posix(), {})
            require(path.is_file() and digest(path) == pin.get("sha256"), "upstream identity artifact chưa lock/drift")
        manifest, registry = read_json(manifest_path), read_jsonl(registry_path)
        expected_registry_path = resolve(project, config["registry_path"])
        require(expected_registry_path in dependencies and digest(expected_registry_path) == dependencies[expected_registry_path],
                "upstream accepted registry không được pin/drift")
        expected_registry = read_jsonl(expected_registry_path)
        ids = [row.get("source_unit_id") for row in registry]
        require(manifest.get("source_document_id") == config["source_document_id"]
                and registry and all(row.get("source_document_id") == config["source_document_id"] for row in registry)
                and all(isinstance(identifier, str) and identifier for identifier in ids)
                and len(set(ids)) == len(ids)
                and set(ids) == {row.get("source_unit_id") for row in expected_registry},
                "upstream document/source registry identity drift")
        results[dataset] = {"canonical_artifacts": comparisons, "source_document_id_match": True,
                            "source_registry_ids_match": True, "source_unit_count": len(ids),
                            "checked_before_gold": True}
    return results


def recorded_parity(project, output, prereg):
    result = {}
    dependencies = {Path(path).resolve(): sha for path, sha in prereg["dependency_pins"].items()}
    for dataset, artifacts in prereg.get("recorded_parity_inputs", {}).items():
        require(dataset in DATASETS and isinstance(artifacts, dict), "recorded parity dataset/schema sai")
        comparisons = {}
        for name, item in artifacts.items():
            fresh = (output / dataset / name).resolve()
            expected = resolve(project, item["path"])
            require(fresh.is_relative_to(output / dataset) and fresh.is_file()
                    and dependencies.get(expected) == item.get("sha256") and digest(expected) == item["sha256"],
                    "recorded parity dependency chưa pin/drift")
            comparisons[name] = compare_artifact(fresh, expected)
        result[dataset] = comparisons
    return result


def runtime_summary(output, access):
    datasets = {}
    for dataset in DATASETS:
        receipts = {}
        for name in ("prediction_runtime.json", "raw_runtime.json", "generation/generation_runtime.json",
                     "generation/generation_manifest.json"):
            path = output / dataset / name
            if path.is_file():
                receipts[name] = read_json(path)
        datasets[dataset] = receipts
    return {"datasets": datasets, "prediction_network_calls": access.get("network_calls"),
            "actual_model_versions": access.get("actual_model_versions"), "monetary_cost": None,
            "cost_status": "NOT_ESTIMATED_WITHOUT_PINNED_PRICING", "evaluation_network_calls": 0,
            "note": "Runtime receipts nguyên bản; không suy latency end-to-end từ provider latency hoặc nhân chi phí shared."}


def compact(value):
    return {key: item for key, item in value.items() if key != "per_question"}


def report_text(summary):
    lines = ["# Baseline Full V1 Live R5", "", "Đây là DEV SAWACO/ACB, không phải test FPT hoặc production acceptance.", "",
             "Mở Gold chỉ sau khi joint lock đủ 100 predictions, kiểm hash, layer IDs và thứ tự questions. "
             "Không chỉnh Gold, expected hash, wording hoặc đáp án khi chấm.", "",
             "| Tập | Trả lời | Common structured claims đúng | Strict V2 đúng | Numeric atoms | Operand exact | Calculation numeric result |",
             "|---|---:|---:|---:|---:|---:|---:|"]
    for row in summary["results"]:
        common, strict, historical = row["common"], row["strict_v2"], row["historical_numeric_diagnostic"]
        counts = common["counts"]
        calc = row["notebook_layers"]["calculation"]
        values = calc["overall"]
        lines.append(f"| {row['dataset']} | {common['answer_count']}/{common['qa_count']} | "
                     f"{counts.get('answered_evidence_supported_structured_numeric_claims_correct', 0)} | "
                     f"{strict['counts']['numeric_answers_correct']} | "
                     f"{historical['numeric_atom_match_count']}/{historical['supported_numeric_qa']} | "
                     f"{values['OperandEvidenceExactMatch']} | {values['CalculationAccuracy']} |")
    lines += ["", "## Cách Đọc", "",
              "Common đánh giá backend structured claims và canonical nguồn, không tự chứng minh prose trả lời đúng nghĩa. "
              "Strict V2 giữ nguyên rubric và prose, chỉ project status BASELINE_ANSWERED sang VERIFIED_DRAFT để áp dụng cùng protocol; "
              "render contract của V2 có thể không phù hợp production prose, vì vậy đây là diagnostic có giới hạn, không phải điểm semantic tổng quát. "
              "Field overall_semantic_accuracy_bounds trong output V2 gốc được giữ nguyên nhưng không được diễn giải là cận hợp lệ "
              "của full semantic accuracy: rubric canonical có thể bỏ sót alternate evidence và chưa có prose review.", "",
              "Numeric atoms dùng exact historical matcher, nhưng không kiểm source/unit/period và có thể match số hoặc ngày không liên quan. "
              "Không gọi con số này là answer accuracy. Notebook CalculationAccuracy là numeric-result predicate; "
              "OperandEvidenceExactMatch, operation và roles được báo riêng, không đánh đồng tính đúng số với chọn đúng operands.", "",
              "Raw chunk, atomic ranking, candidate generation và evidence selection có metric riêng trong notebook_layers; "
              "không trộn Complete@5 giữa các tầng. Full semantic accuracy = null; narrative và mọi prose đã trả lời chờ review độc lập.", "",
              "## Giới Hạn", "", "Không promote service, không đọc FPT, không điều chỉnh pipeline theo kết quả lần chạy này. "
              "Parity với run đã lưu chỉ là kiểm tra đóng gói; generation live có thể khác vì provider runtime, không phải mọi khác biệt đều là lỗi. "
              "Chi phí tiền = null khi chưa có bảng giá pin. Audit hooks không phải OS sandbox chống mã độc.", ""]
    return "\n".join(lines)


def evaluate(project, output):
    project, output = Path(project).resolve(), boundary(output)
    barrier = validate_pre_gold(project, output)
    for item, predictions in barrier["pending"]:
        verify_projection(predictions, barrier["layers"][item["dataset"]])
    upstream_integrity = verify_upstream_integrity(project, output, barrier["preregistration"], barrier["lock"])
    guard_module = load_module(OWN / "scripts/run_capability_r2.py", "_live_r5_evaluation_guard")
    guard = guard_module.CapabilityGuard(project, barrier["allowed"], output, barrier["gold_paths"])
    guard.install()
    guard.predictions_locked = True
    metric, metric_source = frozen_metric(project)
    sys.path.insert(0, str(project / "finagent_final/src"))
    from finagent.evaluation.benchmark import evaluate_layers
    protocol = read_json(OWN / barrier["preregistration"]["policy"]["strict_numeric_protocol"])
    reports, review = [], []
    for item, predictions in barrier["pending"]:
        dataset = item["dataset"]
        config = barrier["preregistration"]["dataset_configs"][dataset]
        gold_path = resolve(project, config["gold_path"])
        require(digest(gold_path) == config["gold_sha256"], "accepted Gold hash drift")
        gold = read_jsonl(gold_path)
        registry = read_jsonl(resolve(project, config["registry_path"]))
        require(all(row.get("source_document_id") == config["source_document_id"] for row in registry),
                "registry document identity drift")
        layers = barrier["layers"][dataset]
        notebook = evaluate_layers(gold, layers["raw_top5.jsonl"], layers["atomic_rankings.jsonl"],
            layers["inference_trace.jsonl"], layers["structure_candidates.jsonl"], layers["e1_plans.jsonl"],
            read_json(resolve(project, config["tables_path"])), read_jsonl(resolve(project, config["chunks_path"])),
            registry, final_answers=layers["generation/final_answers.jsonl"])
        strict = evaluate_answers(strict_protocol_view(predictions), gold, registry, protocol)
        common = evaluate_common(predictions, gold, registry)
        report = {"dataset": dataset, "arm": "fresh_full_frozen_v1", "predictions_sha256": item["sha256"],
                  "common": common, "strict_v2": strict, "notebook_layers": notebook,
                  "strict_projection": "STATUS_ONLY_FULL_PROSE_PRESERVED_NOT_SEMANTIC_APPROVAL",
                  "strict_v2_semantic_bounds_interpretation": "NOT_VALIDATED_AS_BOUNDS_ON_FULL_SEMANTIC_CORRECTNESS",
                  "historical_numeric_diagnostic": historical_diagnostic(predictions, gold, registry, metric),
                  "semantic_accuracy": None, "answer_accuracy": None, "automatic_release_authorized": False}
        reports.append(report)
        for prediction, target in zip(predictions, gold):
            if prediction.get("status") == "BASELINE_ANSWERED":
                review.append({"dataset": dataset, "qa_id": prediction["qa_id"], "question": prediction["question"],
                               "answer_text": prediction["answer_text"], "citations": deepcopy(prediction.get("citations", [])),
                               "bindings": deepcopy(prediction.get("bindings", {})), "calculation": deepcopy(prediction.get("calculation")),
                               "gold_answer": deepcopy(target.get("gold_answer")), "gold_evidence": deepcopy(target.get("evidence")),
                               "human_semantic_verdict": None, "review_status": "PENDING_INDEPENDENT_HUMAN_REVIEW",
                               "automatic_release_authorized": False})
        require(digest(gold_path) == config["gold_sha256"], "Gold đã thay đổi trong evaluation")
    parity = recorded_parity(project, output, barrier["preregistration"])
    destination = output / "evaluation"
    destination.mkdir()
    for report in reports:
        write_json(destination / (report["dataset"] + ".json"), report)
    summary_results = []
    for report in reports:
        row = {key: value for key, value in report.items() if key not in {"common", "strict_v2", "notebook_layers", "historical_numeric_diagnostic"}}
        row.update({"common": compact(report["common"]), "strict_v2": compact(report["strict_v2"]),
                    "historical_numeric_diagnostic": compact(report["historical_numeric_diagnostic"]),
                    "notebook_layers": {key: compact(value) if isinstance(value, dict) else value
                                        for key, value in report["notebook_layers"].items()}})
        summary_results.append(row)
    summary = {"status": "LIVE_BASELINE_R5_DEV_MEASURED_NOT_PRODUCTION_ACCEPTED", "results": summary_results,
               "timestamp": datetime.now(timezone.utc).isoformat(), "prediction_lock_verified_before_gold": True,
               "qa_count": 100, "gold_reads_before_lock": 0, "semantic_accuracy": None,
               "narrative_semantic_accuracy": None, "human_review_count": len(review),
               "historical_metric_source": metric_source, "runtime": runtime_summary(output, barrier["access"]),
               "recorded_parity": parity, "upstream_integrity": upstream_integrity,
               "gold_modified": False, "frozen_v1_modified": False,
               "predictions_modified": False, "fpt_content_reads": 0, "evaluation_network_calls": 0,
               "service_promoted": False}
    write_json(destination / "summary.json", summary)
    write_json(destination / "runtime_summary.json", summary["runtime"])
    write_json(destination / "recorded_parity.json", parity)
    write_jsonl(destination / "human_semantic_review.jsonl", review)
    write_json(destination / "access_log.json", {"events": guard.events, "gold_reads_before_lock": 0,
               "fpt_content_reads": 0, "network_calls": guard.network_attempts, "denied_events": guard.denied})
    prereg = barrier["preregistration"]
    verify_pins(prereg["implementation_pins"], barrier["gold_paths"])
    verify_pins(prereg["dependency_pins"], barrier["gold_paths"])
    with (output / "report.md").open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(report_text(summary))
    paths = sorted(path for path in destination.rglob("*") if path.is_file()) + [output / "report.md"]
    write_json(output / "report_manifest.json", {"classification": "POST_LOCK_EVALUATION_NOT_PRODUCTION_ACCEPTANCE",
               "prediction_lock_sha256": digest(output / "prediction_lock.json"),
               "preregistration_sha256": digest(output / "preregistration.json"),
               "artifacts": {path.relative_to(output).as_posix(): {"sha256": digest(path), "size_bytes": path.stat().st_size}
                             for path in paths}, "self_hash_design": "Manifest không tự hash chính nó.",
               "semantic_accuracy": None, "automatic_release_authorized": False})
    return {"status": summary["status"], "result_sets": len(reports), "qa_count": 100, "output": str(destination)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, default=OWN.parent)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(evaluate(args.project_root, args.output), ensure_ascii=False, indent=2))
