"""Danh gia R6 append-only sau joint lock bon bo predictions DEV."""

import argparse
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import sys

OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
sys.path.insert(0, str(OWN / "scripts"))

import evaluate_capability_r4 as r4
import evaluate_live_baseline_r5 as live
from finagent_v11.baseline import FROZEN_RUN_REGISTRY_SHA256
from finagent_v11.common_evaluation import evaluate_common
from finagent_v11.evaluation_r4 import numeric_protocol_view
from finagent_v11.evaluation_v2 import evaluate_answers
from finagent_v11.experiments import load_catalog
from finagent_v11.storage import digest, read_json, read_jsonl, write_json, write_jsonl


DATASETS = ("sawaco_dev", "acb_dev2")
ARMS = ("r4_control", "query_r6")
EXPECTED_ARMS = {
    "r4_control": {"metadata": "r2", "intent": "r4", "binding": "quote_r4"},
    "query_r6": {"metadata": "r2", "intent": "r6", "binding": "quote_r4"},
}
SCIENTIFIC_CHANGE = "QUESTION_ONLY_INTENT_R6"
CONFIG_FIELDS = {"questions_path", "questions_sha256", "registry_path", "registry_sha256",
                 "gold_path", "gold_sha256", "source_document_id", "tables_path", "chunks_path"}
ITEM_FIELDS = {"dataset", "arm", "path", "sha256", "qa_count", "facts_path", "runtime_path", "runtime_sha256"}


def require(condition, message):
    if not condition:
        raise ValueError("BLOCKED_CAPABILITY_R6_EVALUATION: " + message)


def boundary(output):
    output = Path(output)
    output = (OWN / output).resolve() if not output.is_absolute() else output.resolve()
    require(output.parent == OWN / "runs" and output.name.startswith("capability_r6_"), "can attempt R6 moi")
    return output


def required_implementation():
    scripts = ("run_capability_r6.py", "intent_r6.py", "evaluate_capability_r6.py", "run_capability_r5.py",
               "run_capability_r4.py", "run_capability_r2.py", "run_live_baseline_r5.py",
               "run_capability_r5_quota_schedule.py", "r5_outcome_reference_addendum.py",
               "evaluate_capability_r4.py", "evaluate_live_baseline_r5.py")
    return set((OWN / "src").rglob("*.py")) | {OWN / "scripts" / name for name in scripts} | {
        OWN / "configs/capability_r6.json", OWN / "configs/benchmark_protocol_v2_r1.json"}


def required_catalog_pins():
    pins = {
        "runs/ingestion_sawaco_metadata_r2/facts_manifest.json": "b4eea9a0b37320699c9cb23569671da0ec5dbb2de909971afd36cb117f0abe13",
        "runs/ingestion_sawaco_metadata_r2/facts.jsonl": "70b0ff5c0ea8f6b40d15ffe316394d8c97ba06fb7f9df202bfeabcb38cf39e80",
        "runs/ingestion_acb_metadata_r2/facts_manifest.json": "75e95b9466b6f559c7c1a75add878f749b92fd1bcfaf76bb66e6496969132258",
        "runs/ingestion_acb_metadata_r2/facts.jsonl": "9c98a0fed2707a148142907fd2512b5a623ea39bd3c513576644f791b236e92f",
    }
    return {OWN / name: value for name, value in pins.items()}


def sha256(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def validate_policy(policy):
    expected = {"revision": "capability_r6", "datasets": list(DATASETS), "qa_count_per_dataset": 50,
                "primary_arm": "query_r6", "primary_budget": 40, "arms": EXPECTED_ARMS, "recorded_controls": [],
                "retrieval": "R3_TYPED_HYBRID_LIVE_UNCHANGED", "model": "gemini-3.5-flash-lite", "temperature": 0,
                "raw_dense_top_k": 20, "raw_bm25_top_k": 20, "raw_final_top_k": 5, "rrf_k": 60,
                "strict_numeric_protocol": "configs/benchmark_protocol_v2_r1.json", "automatic_release_authorized": False,
                "scientific_change": SCIENTIFIC_CHANGE, "intent_policy": "INDEPENDENT_QUESTION_ONLY_R4_AND_R6_IN_SAME_RUN",
                "wire_schema_policy": "R6_INTENT_AND_LINKER_SIZE_CONSTRAINT_PROJECTION_FULL_LOCAL_VALIDATION",
                "max_user_prompt_characters": 300000, "max_network_calls": 600, "max_attempts": 2,
                "request_wall_seconds": 90, "request_timeout_seconds": 45, "min_interval_seconds": 3.0,
                "narrative_evidence_budget": 3, "human_approved_empty_bm25_guard_exception": True,
                "predictions_before_gold": "JOINT_ALL_4_RESULT_SETS",
                "status_projection": "evaluation_r4.numeric_protocol_view_STATUS_ONLY_RUBRIC_V2_UNCHANGED",
                "fpt_content_reads": 0, "hpg_gold_or_predictions": False, "hpg_source_bytes_read": 0,
                "semantic_accuracy": "PENDING_INDEPENDENT_REVIEW_NOT_SELF_JUDGE", "historical_numeric_atom_diagnostic": True}
    require(isinstance(policy, dict) and set(policy) == set(expected)
            and all(type(policy[key]) is type(value) and policy[key] == value for key, value in expected.items()),
            "policy/matrix R6 sai")


def pin_map(pins, forbidden):
    require(isinstance(pins, dict) and pins, "thieu implementation/dependency pins")
    result = {}
    for name, value in pins.items():
        require(isinstance(name, str) and Path(name).is_absolute() and sha256(value), "pin schema sai")
        path = Path(name).resolve()
        require(path not in result and path not in forbidden and not path.name.casefold().startswith("qa_gold")
                and not ("fpt" in path.name.casefold())
                and not ("hpg" in path.as_posix().casefold() and path.suffix.casefold() in {".pdf", ".jsonl"}),
                "Gold/FPT/HPG hoac pin canonical trung")
        result[path] = value
    return result


def verify_pins(pins, forbidden):
    result = pin_map(pins, forbidden)
    for path, expected in result.items():
        require(path.is_file() and digest(path) == expected, "dependency drift: " + str(path))
    return result


def verify_frozen_dependencies(project, dependencies, forbidden):
    root = project / "finagent_final"
    manifest = root / "FINAL_PIPELINE_MANIFEST.json"
    registry = root / "FINAL_RUN_MANIFEST.json"
    require({manifest, registry, root / r4.HISTORICAL_SOURCE}.issubset(dependencies), "thieu frozen metric/package pins")
    require(dependencies[manifest] == r4.FROZEN_MANIFEST_SHA256
            and dependencies[registry] == FROZEN_RUN_REGISTRY_SHA256, "frozen manifest identity drift")
    package = read_json(manifest).get("package_hashes")
    require(isinstance(package, dict) and package, "frozen package manifest schema sai")
    for name, expected in package.items():
        path = (root / name).resolve()
        require(path.is_relative_to(root) and path != root and path not in forbidden and sha256(expected)
                and dependencies.get(path) == expected, "frozen package dependency chua pin")
    registration = read_json(registry)
    require(registration.get("source_package_manifest_sha256") == dependencies[manifest], "frozen run/package mismatch")


def verify_sidecars(output, lock, forbidden):
    pins = lock.get("attempt_artifacts")
    require(isinstance(pins, dict) and pins, "thieu sidecar pins")
    paths = {}
    for name, pin in pins.items():
        require(isinstance(name, str) and not Path(name).is_absolute() and isinstance(pin, dict)
                and set(pin) == {"sha256", "size_bytes"} and sha256(pin.get("sha256"))
                and type(pin.get("size_bytes")) is int and pin["size_bytes"] >= 0, "sidecar schema sai")
        path = (output / name).resolve()
        require(path.is_relative_to(output) and path != output and path not in forbidden
                and name == path.relative_to(output).as_posix() and path not in paths,
                "sidecar path escape/Gold")
        paths[path] = pin
    for path, pin in paths.items():
        require(path.is_file() and digest(path) == pin["sha256"] and path.stat().st_size == pin["size_bytes"],
                "sidecar drift")
    require(output / "preregistration.json" in paths, "preregistration chua pin trong joint lock")
    excluded = {output / "prediction_lock.json", output / "access_log.json"}
    require(all(path.resolve() in set(paths) | excluded for path in output.rglob("*") if path.is_file()),
            "sidecar ngoai joint lock")
    return paths


def validate_rows(rows, questions, arm):
    require(isinstance(rows, list) and len(rows) == 50 and all(isinstance(row, dict) for row in rows)
            and [row.get("qa_id") for row in rows] == [row["qa_id"] for row in questions]
            and all(row.get("question") == question["question"] for row, question in zip(rows, questions)),
            "prediction count/ID/order/question drift")
    require(all(isinstance(row.get("status"), str) and row["status"]
                and isinstance(row.get("answer_text"), str) and isinstance(row.get("citations"), list)
                and all(isinstance(item, dict) for item in row["citations"])
                and isinstance(row.get("bindings"), dict)
                and row.get("candidate_revision") == "capability_r6" and row.get("benchmark_arm") == arm
                and row.get("human_review_required") is True and row.get("automatic_release_authorized") is False
                for row in rows), "prediction schema/approval sai")


def nonnegative_number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def validate_runtime(runtime, rows):
    require(isinstance(runtime, dict) and type(runtime.get("gold_content_reads")) is int
            and runtime["gold_content_reads"] == 0 and nonnegative_number(runtime.get("typed_build_seconds"))
            and isinstance(runtime.get("answer_seconds"), list) and len(runtime["answer_seconds"]) == 50
            and all(nonnegative_number(value) for value in runtime["answer_seconds"])
            and runtime.get("status_counts") == dict(Counter(row["status"] for row in rows))
            and all(type(value) is int for value in runtime["status_counts"].values()), "runtime schema/count drift")


def validate_pre_gold(project, output):
    """Kiem tra het matrix va pins truoc bat ky hash/doc byte Gold nao."""
    project, output = Path(project).resolve(), boundary(output)
    require(not any((output / name).exists() for name in ("failure.json", "evaluation", "report.md", "report_manifest.json")),
            "attempt da fail/da danh gia")
    prereg, lock, access = [read_json(output / name) for name in ("preregistration.json", "prediction_lock.json", "access_log.json")]
    require(isinstance(prereg, dict) and isinstance(lock, dict) and isinstance(access, dict), "metadata schema sai")
    require(prereg.get("stage") == "PRE_GOLD" and prereg.get("scientific_change") == SCIENTIFIC_CHANGE
            and type(prereg.get("gold_reads")) is int and prereg["gold_reads"] == 0
            and isinstance(prereg.get("runtime_packages"), dict) and prereg["runtime_packages"]
            and prereg.get("old_predictions_used_for_inference") is False
            and prereg.get("all_terminal_outcomes_retained") is True
            and prereg.get("selective_retry_or_repair") is False and prereg.get("recorded_controls") == []
            and prereg.get("automatic_release_authorized") is False
            and all(type(prereg.get(key)) is int and prereg[key] == 0 for key in ("fpt_content_reads", "hpg_source_bytes_read")),
            "preregistration isolation sai")
    require(lock.get("PREDICTIONS_LOCKED") is True and isinstance(lock.get("timestamp"), str) and lock["timestamp"]
            and lock.get("production_release_approved") is False
            and all(type(lock.get(name)) is int and lock[name] == 0
                    for name in ("gold_reads_before_lock", "fpt_content_reads", "hpg_source_bytes_read"))
            and all(type(access.get(name)) is int and access[name] == 0
                    for name in ("gold_content_reads", "fpt_content_reads", "hpg_source_bytes_read"))
            and type(lock.get("gemini_calls")) is int and lock["gemini_calls"] >= 0
            and type(access.get("network_calls")) is int and access["network_calls"] == lock["gemini_calls"]
            and isinstance(access.get("events"), list) and access.get("denied_events") == []
            and isinstance(access.get("actual_model_versions"), list)
            and all(isinstance(value, str) and value.strip() for value in access["actual_model_versions"])
            and (lock["gemini_calls"] == 0 or len(access["actual_model_versions"]) == 1)
            and digest(output / "preregistration.json") == lock.get("preregistration_sha256")
            and digest(output / "access_log.json") == lock.get("access_log_sha256"), "joint lock/access isolation sai")
    validate_policy(prereg.get("policy"))
    require(prereg["policy"] == read_json(OWN / "configs/capability_r6.json"), "policy file drift")
    configs, catalog_paths = prereg.get("dataset_configs"), prereg.get("catalogs")
    require(isinstance(configs, dict) and set(configs) == set(DATASETS)
            and all(isinstance(config, dict) and CONFIG_FIELDS.issubset(config)
                    and all(isinstance(config[key], str) and config[key] for key in CONFIG_FIELDS)
                    and all(sha256(config[key]) for key in ("questions_sha256", "registry_sha256", "gold_sha256"))
                    for config in configs.values())
            and isinstance(catalog_paths, dict) and set(catalog_paths) == set(DATASETS)
            and all(isinstance(value, dict) and set(value) == {"r2"} and isinstance(value["r2"], str)
                    and Path(value["r2"]).is_absolute() for value in catalog_paths.values()), "dataset/catalog schema sai")
    gold_paths = {live.resolve(project, config["gold_path"]) for config in configs.values()}
    require(len(gold_paths) == 2, "Gold identity trung")
    # Validate all pin names before hashing any file, including malformed late entries.
    pin_map(prereg.get("implementation_pins"), gold_paths)
    pin_map(prereg.get("dependency_pins"), gold_paths)
    implementation = verify_pins(prereg["implementation_pins"], gold_paths)
    dependencies = verify_pins(prereg["dependency_pins"], gold_paths)
    require(required_implementation().issubset(implementation), "implementation/evaluator chua pin truoc inference")
    require(all(dependencies.get(path) == expected for path, expected in required_catalog_pins().items()),
            "accepted R2 catalog/manifest pin drift")
    registry_path = OWN / "configs/datasets.json"
    require(registry_path in dependencies, "dataset registry chua pin")
    registered = read_json(registry_path)
    registered = registered.get("datasets", registered)
    require(isinstance(registered, dict), "dataset registry schema sai")
    for dataset, config in configs.items():
        canonical = registered.get(dataset)
        require(isinstance(canonical, dict) and all(
            key not in canonical or (live.resolve(project, canonical[key]) == live.resolve(project, config[key])
                                     if key.endswith("_path") else canonical[key] == config[key])
            for key in CONFIG_FIELDS), "canonical source/Gold identity drift")
        if "source_root" in canonical:
            root = live.resolve(project, canonical["source_root"])
            prefix = "runs/dev_regression" if dataset == "sawaco_dev" else "runs/acb_heldout/predictions"
            expected_paths = {"registry_path": root / "phase8/source_registry/source_registry.jsonl",
                              "tables_path": root / "output/tables_reconstructed.json",
                              "chunks_path": project / "finagent_final" / prefix / "upstream/chunks_c1.jsonl"}
            require(all(live.resolve(project, config[key]) == path for key, path in expected_paths.items()),
                    "canonical registry/tables/C1 identity drift")
            manifest = root / "phase8/source_registry/document_manifest.json"
            require(manifest in dependencies, "canonical document manifest chua pin")
            document = read_json(manifest)
            pdf_sha = document.get("pdf", {}).get("sha256")
            require(sha256(pdf_sha) and document.get("source_document_id") == config["source_document_id"]
                    and config["source_document_id"] == "doc_" + pdf_sha[:24], "canonical document/PDF identity drift")
    verify_frozen_dependencies(project, dependencies, gold_paths)
    artifacts = verify_sidecars(output, lock, gold_paths)
    items = lock.get("predictions")
    expected = {(dataset, arm) for dataset in DATASETS for arm in ARMS}
    require(isinstance(items, list) and len(items) == 4 and all(isinstance(item, dict) and set(item) == ITEM_FIELDS
            and isinstance(item["dataset"], str) and isinstance(item["arm"], str) for item in items)
            and {(item.get("dataset"), item.get("arm")) for item in items} == expected
            and all(type(item.get("qa_count")) is int and item["qa_count"] == 50
                    and all(isinstance(item[key], str) and Path(item[key]).is_absolute()
                            for key in ("path", "facts_path", "runtime_path"))
                    and sha256(item["sha256"]) and sha256(item["runtime_sha256"]) for item in items),
            "can joint matrix bon bo, moi bo 50 QA")
    questions, pending, catalogs = {}, [], {}
    for dataset, config in configs.items():
        paths = {key: live.resolve(project, config[key + "_path"]) for key in ("questions", "registry", "tables", "chunks")}
        require(set(paths.values()).issubset(dependencies) and not set(paths.values()).intersection(gold_paths)
                and dependencies[paths["questions"]] == config["questions_sha256"]
                and dependencies[paths["registry"]] == config["registry_sha256"], "source/question pin drift")
        qrows = read_jsonl(paths["questions"])
        live.validate_questions(qrows)
        questions[dataset] = qrows
        source_rows = read_jsonl(paths["registry"])
        require(source_rows and all(row.get("source_document_id") == config["source_document_id"] for row in source_rows),
                "canonical registry/document identity drift")
        facts_path = Path(catalog_paths[dataset]["r2"]).resolve()
        manifest = facts_path.parent / "facts_manifest.json"
        require(facts_path in dependencies and manifest in dependencies, "catalog/manifest chua pin")
        receipt = read_json(manifest)
        sources = receipt.get("sources")
        require(isinstance(sources, dict) and sources and all(
            isinstance(item, dict) and isinstance(item.get("path"), str) and Path(item["path"]).is_absolute()
            and Path(item["path"]).resolve() in dependencies
            and dependencies[Path(item["path"]).resolve()] == item.get("sha256") for item in sources.values())
            and {paths["registry"], paths["tables"]}.issubset({Path(item["path"]).resolve() for item in sources.values()}),
            "catalog source pins/identity sai")
        require(type(receipt.get("fact_count")) is int and receipt["fact_count"] >= 0
                and receipt.get("source_document_id") == config["source_document_id"], "catalog document/count sai")
        facts, receipt = load_catalog(facts_path)
        require(len({fact.fact_id for fact in facts}) == len(facts), "catalog fact IDs trung")
        for arm in ARMS:
            catalogs[(dataset, arm)] = facts
    for item in items:
        dataset, arm = item["dataset"], item["arm"]
        path, runtime = Path(item["path"]).resolve(), Path(item["runtime_path"]).resolve()
        require(path == output / dataset / (arm + ".jsonl") and runtime == output / dataset / (arm + "_runtime.json")
                and path in artifacts and runtime in artifacts
                and artifacts[path]["sha256"] == item["sha256"] and artifacts[runtime]["sha256"] == item["runtime_sha256"]
                and Path(item["facts_path"]).resolve() == Path(catalog_paths[dataset]["r2"]).resolve(),
                "prediction/runtime/catalog path/hash drift")
        rows = read_jsonl(path)
        validate_rows(rows, questions[dataset], arm)
        validate_runtime(read_json(runtime), rows)
        pending.append((item, rows))
    return {"preregistration": prereg, "lock": lock, "access": access, "pending": pending, "catalogs": catalogs,
            "questions": questions, "gold_paths": gold_paths, "allowed": set(implementation) | set(dependencies)}


def evaluate_sets(pending, golds, registries, protocol, metric, catalogs):
    reports, review = [], []
    for item, original in pending:
        dataset, arm = item["dataset"], item["arm"]
        gold, registry = golds[dataset], registries[dataset]
        rows = numeric_protocol_view(original)
        strict = evaluate_answers(rows, gold, registry, protocol)
        coverage = r4.candidate_coverage(rows, gold, registry, catalogs.get((dataset, arm)))
        strict["canonical_candidate_coverage_qa"] = coverage["canonical_candidate_coverage_qa"] if coverage else None
        reports.append({"dataset": dataset, "arm": arm, "predictions_sha256": item["sha256"],
                        "common": evaluate_common(rows, gold, registry), "strict_v2": strict, "candidate_coverage": coverage,
                        "historical_numeric_diagnostic": r4.historical_diagnostic(rows, gold, registry, metric),
                        "status_projection": "STATUS_ONLY_RUBRIC_V2_UNCHANGED_NOT_SEMANTIC_APPROVAL",
                        "narrative_answered_draft_count": sum(row.get("answer_kind") == "model_grounded_narrative"
                                                               and row.get("status") == "VERIFIED_DRAFT" for row in rows),
                        "semantic_accuracy": None, "narrative_semantic_accuracy": None,
                        "automatic_release_authorized": False})
        for prediction, projected, target in zip(original, rows, gold):
            if projected.get("status") != "VERIFIED_DRAFT" or not prediction.get("answer_text"):
                continue
            review.append({"dataset": dataset, "arm": arm, "qa_id": prediction["qa_id"], "question": prediction["question"],
                           "answer_text": prediction["answer_text"], "original_status": prediction["status"],
                           "predictions_sha256": item["sha256"], "citations": deepcopy(prediction.get("citations", [])),
                           "bindings": deepcopy(prediction.get("bindings", {})), "calculation": deepcopy(prediction.get("calculation")),
                           "gold_answer": deepcopy(target.get("gold_answer")), "gold_evidence": deepcopy(target.get("evidence")),
                           "human_semantic_verdict": None, "review_status": "PENDING_INDEPENDENT_HUMAN_REVIEW",
                           "semantic_accuracy": None, "automatic_release_authorized": False})
    return reports, review


def operational_summary(output, access):
    calls = [read_json(path) for path in sorted((output / "cloud").glob("call_*.json"))]
    requests = [read_json(path) for path in sorted((output / "cloud").glob("request_*.json"))]

    def latency(values):
        values = sorted(value for value in values if nonnegative_number(value))

        def percentile(fraction):
            if not values:
                return None
            index = (len(values) - 1) * fraction
            lower, upper = int(index), min(int(index) + 1, len(values) - 1)
            return values[lower] + (values[upper] - values[lower]) * (index - lower)

        return {"count": len(values), "sum_seconds": sum(values), "p50_seconds": percentile(.5), "p95_seconds": percentile(.95)}

    runtimes = []
    for dataset in DATASETS:
        for arm in ARMS:
            runtime = read_json(output / dataset / (arm + "_runtime.json"))
            runtimes.append({"dataset": dataset, "arm": arm, "runtime": runtime,
                             "branch_answer_latency": latency(runtime["answer_seconds"]), "end_to_end_latency": None})
    usage_fields = ("promptTokenCount", "candidatesTokenCount", "totalTokenCount")
    return {"network_attempts": len(calls), "reported_network_calls": access["network_calls"], "logical_requests": len(requests),
            "actual_model_versions": access["actual_model_versions"], "request_cache_hits": access.get("request_cache_hits", 0),
            "http_status_counts": dict(Counter(str(row.get("http_status", "NO_HTTP_STATUS")) for row in calls)),
            "request_status_counts": dict(Counter(row.get("status", "UNKNOWN") for row in requests)),
            "provider_attempt_latency": latency([row.get("latency_seconds") for row in calls]),
            "logical_request_latency_including_pacing_retries": latency([row.get("latency_seconds") for row in requests]),
            "reported_usage_totals": {name: sum(row["usage"][name] for row in calls
                                                if isinstance(row.get("usage"), dict) and type(row["usage"].get(name)) is int)
                                      for name in usage_fields},
            "usage_receipts_missing": sum(not isinstance(row.get("usage"), dict) for row in calls),
            "arm_runtime": runtimes, "monetary_cost": None, "cost_status": "NOT_ESTIMATED_WITHOUT_PINNED_PRICING",
            "shared_cost_accounting": "Khong cong trung typed-build va chi phi dung chung giua hai nhanh.",
            "evaluation_network_calls": 0}


def report_text(summary):
    lines = ["# Kết Quả Capability R6", "", "DEV SAWACO/ACB: 100 câu hỏi, hai nhánh mới, 200 outcomes.", "",
             "Bốn bộ predictions được khóa và kiểm pins/ID/thứ tự trước khi đọc Gold của lần chạy này. Đây là tối ưu DEV "
             "trên dữ liệu đã từng được xem, không phải đánh giá held-out chưa từng thấy. Chỉ question-only intent thay đổi; "
             "hai nhánh cùng metadata R2, quote linker R4, retrieval hybrid R3 K40 và engine Decimal.", "",
             "| Tập | Nhánh | Trả lời / 50 | Strict numeric / 50 | Calculation đúng | Candidate complete / 50 |",
             "|---|---|---:|---:|---:|---:|"]
    for row in summary["results"]:
        strict, coverage = row["strict_v2"], row["candidate_coverage"]
        counts = strict["counts"]
        complete = coverage["canonical_candidate_coverage_qa"] if coverage else "null"
        lines.append(f"| {row['dataset']} | {row['arm']} | {strict['answer_count']} | {counts['numeric_answers_correct']} | "
                     f"{counts['strict_calculation_match']}/{counts['calculation_qa']} | {complete} |")
    lines += ["", "Common structured claims, strict numeric/calculation và candidate coverage được báo cáo riêng trong JSON. "
              "Failed outcomes vẫn nằm trong mẫu số 50. Narrative và full semantic accuracy vẫn null, chờ independent human review.", "",
              "Historical numeric atoms chỉ là diagnostic theo exact frozen matcher, không phải semantic answer accuracy. "
              "Không đổi rubric, không self-judge và không selective retry.", "",
              "Latency là provider attempt, logical request và branch answer; end-to-end chưa đo thì null. "
              "Chi phí tiền null vì chưa có pricing pin; usage thiếu không có nghĩa là miễn phí.", "",
              "FPT chưa mở; HPG không tham gia. Gold, frozen v1, R5 và predictions được giữ nguyên. "
              "Không promote service hay chấp thuận production từ kết quả DEV này.", ""]
    return "\n".join(lines)


def evaluate(project, output):
    project, output = Path(project).resolve(), boundary(output)
    barrier = validate_pre_gold(project, output)
    runner = r4._load_source_module(OWN / "scripts/run_capability_r2.py", "_r6_postlock_guard")
    guard = runner.CapabilityGuard(project, barrier["allowed"], output, barrier["gold_paths"])
    guard.install()
    guard.predictions_locked = True
    metric, metric_source = r4.frozen_metric(project)
    golds, registries = {}, {}
    for dataset, config in barrier["preregistration"]["dataset_configs"].items():
        path = live.resolve(project, config["gold_path"])
        require(digest(path) == config["gold_sha256"], "accepted Gold hash drift")
        golds[dataset] = read_jsonl(path)
        registries[dataset] = read_jsonl(live.resolve(project, config["registry_path"]))
    protocol = read_json(OWN / barrier["preregistration"]["policy"]["strict_numeric_protocol"])
    reports, review = evaluate_sets(barrier["pending"], golds, registries, protocol, metric, barrier["catalogs"])
    destination = output / "evaluation"
    destination.mkdir()
    for report in reports:
        write_json(destination / f"{report['dataset']}_{report['arm']}.json", report)
    results = []
    for report in reports:
        row = dict(report)
        for key in ("common", "strict_v2", "candidate_coverage", "historical_numeric_diagnostic"):
            row[key] = live.compact(report[key]) if report[key] is not None else None
        results.append(row)
    summary = {"status": "CAPABILITY_R6_DEV_MEASURED_NOT_PRODUCTION_ACCEPTED", "timestamp": datetime.now(timezone.utc).isoformat(),
               "results": results, "policy": barrier["preregistration"]["policy"], "joint_lock_verified_before_gold": True,
               "gold_reads_before_lock": 0, "comparison_interpretation": {"factor_effect_reference": "r4_control",
                   "only_changed_factor": SCIENTIFIC_CHANGE, "both_arms_fresh": True,
                   "shared_architecture": "R2_METADATA_R4_QUOTE_LINKER_R3_TYPED_HYBRID_K40_DECIMAL_ENGINE"},
               "historical_metric_source": metric_source, "semantic_accuracy": None, "narrative_semantic_accuracy": None,
               "human_review_count": len(review), "gold_modified": False, "frozen_v1_modified": False, "r5_modified": False,
               "predictions_modified": False, "fpt_content_reads": 0, "hpg_source_bytes_read": 0,
               "evaluation_network_calls": 0, "llm_evaluation_calls": 0, "service_promoted": False,
               "automatic_release_authorized": False, "operational": operational_summary(output, barrier["access"])}
    write_json(destination / "summary.json", summary)
    write_json(destination / "runtime_summary.json", summary["operational"])
    write_jsonl(destination / "human_semantic_review.jsonl", review)
    write_json(destination / "access_log.json", {"events": guard.events, "gold_reads_before_lock": 0,
               "fpt_content_reads": 0, "hpg_source_bytes_read": 0, "network_calls": guard.network_attempts,
               "denied_events": guard.denied})
    for pins in (barrier["preregistration"]["implementation_pins"], barrier["preregistration"]["dependency_pins"]):
        verify_pins(pins, barrier["gold_paths"])
    with (output / "report.md").open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(report_text(summary))
    paths = sorted(path for path in destination.rglob("*") if path.is_file()) + [output / "report.md"]
    write_json(output / "report_manifest.json", {"classification": "POST_LOCK_R6_EVALUATION_NOT_PRODUCTION_ACCEPTANCE",
               "prediction_lock_sha256": digest(output / "prediction_lock.json"),
               "preregistration_sha256": digest(output / "preregistration.json"),
               "artifacts": {path.relative_to(output).as_posix(): {"sha256": digest(path), "size_bytes": path.stat().st_size}
                             for path in paths}, "self_hash_design": "Manifest khong tu hash chinh no.",
               "semantic_accuracy": None, "automatic_release_authorized": False})
    return {"status": summary["status"], "result_sets": len(reports), "output": str(destination)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, default=OWN.parent)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(evaluate(args.project_root, args.output), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
