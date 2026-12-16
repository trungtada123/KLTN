"""Đánh giá ablation R5 append-only sau joint lock 12 bộ predictions."""

import argparse
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
sys.path.insert(0, str(OWN / "scripts"))

import evaluate_capability_r4 as r4
import evaluate_live_baseline_r5 as live
from finagent_v11.common_evaluation import evaluate_common
from finagent_v11.evaluation_r4 import numeric_protocol_view
from finagent_v11.evaluation_v2 import evaluate_answers
from finagent_v11.experiments import load_catalog
from finagent_v11.storage import digest, load_facts, read_json, read_jsonl, write_json, write_jsonl

DATASETS = ("sawaco_dev", "acb_dev2")
NEW_ARMS = ("r4_control", "metadata_only", "witness_only", "query_only", "combined")
BASELINE_ARM = "full_v1_live_recorded"
ARMS = (*NEW_ARMS, BASELINE_ARM)
EXPECTED_ARMS = {
    "r4_control": {"metadata": "r2", "intent": "r4", "binding": "quote_r4"},
    "metadata_only": {"metadata": "r5", "intent": "r4", "binding": "quote_r4"},
    "witness_only": {"metadata": "r2", "intent": "r4", "binding": "index_r5"},
    "query_only": {"metadata": "r2", "intent": "r5", "binding": "quote_r4"},
    "combined": {"metadata": "r5", "intent": "r5", "binding": "index_r5"},
}


def require(condition, message):
    if not condition:
        raise ValueError("BLOCKED_CAPABILITY_R5_EVALUATION: " + message)


def boundary(output):
    output = Path(output)
    output = (OWN / output).resolve() if not output.is_absolute() else output.resolve()
    require(output.parent == OWN / "runs" and output.name.startswith("capability_r5_"), "attempt R5 mới là bắt buộc")
    return output


def required_implementation():
    return {Path(__file__).resolve(), OWN / "scripts/evaluate_capability_r4.py",
            OWN / "scripts/evaluate_live_baseline_r5.py", OWN / "scripts/run_capability_r2.py",
            OWN / "src/finagent_v11/common_evaluation.py", OWN / "src/finagent_v11/evaluation_r4.py",
            OWN / "src/finagent_v11/evaluation_v2.py", OWN / "src/finagent_v11/experiments.py",
            OWN / "configs/capability_r5.json", OWN / "configs/benchmark_protocol_v2_r1.json"}


def validate_policy(policy):
    require(isinstance(policy, dict) and policy.get("revision") == "capability_r5"
            and policy.get("datasets") == list(DATASETS) and type(policy.get("qa_count_per_dataset")) is int
            and policy["qa_count_per_dataset"] == 50 and policy.get("primary_arm") == "combined"
            and type(policy.get("primary_budget")) is int and policy["primary_budget"] == 40
            and policy.get("arms") == EXPECTED_ARMS
            and policy.get("recorded_controls") == [BASELINE_ARM]
            and all(type(policy.get(key)) is int and policy[key] == expected for key, expected in {
                "raw_dense_top_k": 20, "raw_bm25_top_k": 20, "raw_final_top_k": 5, "rrf_k": 60}.items())
            and policy.get("strict_numeric_protocol") == "configs/benchmark_protocol_v2_r1.json"
            and policy.get("automatic_release_authorized") is False, "policy/matrix R5 chưa đăng ký")


def verify_baseline_reference(project, prereg, dependencies, questions, controls):
    reference = prereg.get("baseline_reference")
    require(isinstance(reference, dict) and isinstance(reference.get("predictions"), dict)
            and set(reference["predictions"]) == set(DATASETS), "baseline reference thiếu hai tập")
    root = live.resolve(project, reference["path"])
    require(root.parent == OWN / "runs" and root.name.startswith("live_baseline_r5_"), "baseline reference sai boundary")
    require(not (root / "failure.json").exists(), "baseline reference đã fail")
    for name in ("prediction_lock", "preregistration", "access_log"):
        path = root / (name + ".json")
        require(path in dependencies and dependencies[path] == reference.get(name + "_sha256")
                and digest(path) == reference[name + "_sha256"], "baseline reference metadata drift")
    lock, access = read_json(root / "prediction_lock.json"), read_json(root / "access_log.json")
    require(lock.get("PREDICTIONS_LOCKED") is True and type(lock.get("gold_reads_before_lock")) is int
            and lock["gold_reads_before_lock"] == 0 and lock.get("qa_count") == 100
            and lock.get("fresh_live_baseline") is True and lock.get("gemini_generation_complete") is True
            and lock.get("preregistration_sha256") == reference["preregistration_sha256"]
            and lock.get("access_log_sha256") == reference["access_log_sha256"]
            and access.get("gold_content_reads") == 0 and access.get("fpt_content_reads", 0) == 0
            and access.get("denied_events", access.get("denied")) == [], "baseline reference lock/isolation sai")
    items = lock.get("predictions")
    require(isinstance(items, list) and len(items) == 2 and {item.get("dataset") for item in items} == set(DATASETS),
            "baseline reference joint matrix không đủ")
    for dataset in DATASETS:
        item = next(item for item in items if item["dataset"] == dataset)
        registration = reference["predictions"][dataset]
        path = live.resolve(project, registration["path"])
        require(path == root / dataset / "predictions.jsonl" and path in dependencies
                and type(item.get("qa_count")) is int and item["qa_count"] == 50
                and digest(path) == dependencies[path] == registration.get("sha256") == item.get("sha256")
                and Path(item["path"]).resolve() == path, "baseline reference predictions drift")
        rows = read_jsonl(path)
        require(len(rows) == 50 and [row.get("qa_id") for row in rows] == [q["qa_id"] for q in questions[dataset]]
                and all(row.get("question") == q["question"] for row, q in zip(rows, questions[dataset])),
                "baseline reference questions khác R5")
        require(controls[dataset].read_bytes() == path.read_bytes(), "baseline control không phải byte-exact copy")
    return {"classification": "RECORDED_FRESH_RUN_REFERENCE_NOT_NEW_EMBEDDINGS_OR_GENERATION",
            "path": str(root), "prediction_lock_sha256": reference["prediction_lock_sha256"],
            "copied_predictions_byte_exact": True, "reference_question_count": 100}


def verify_r5_source_metadata(project, prereg, dependencies):
    """Kiểm chain source-only và pin metadata; không mở năm HPG sources bị loại."""
    verification = prereg.get("source_metadata_verification")
    require(isinstance(verification, dict) and all(type(verification.get(key)) is int and verification[key] == value
            for key, value in {"pin_metadata_entries_verified": 21, "input_pins_rehashed": 16,
                               "hpg_input_pins_skipped": 5, "hpg_source_bytes_read": 0}.items()),
            "R5 source metadata verification sai matrix/isolation")
    root = live.resolve(project, verification["root"])
    require(root.parent == OWN / "runs" and root.name.startswith("source_metadata_r5_"), "R5 source metadata boundary sai")
    source_pins = verification.get("pins")
    require(isinstance(source_pins, dict) and source_pins and all(
        Path(path).resolve() in dependencies and dependencies[Path(path).resolve()] == sha
        for path, sha in source_pins.items()), "R5 source metadata pins chưa đăng ký")
    for name in ("preregistration.json", "summary.json", "access_log.json"):
        path = root / name
        require(str(path) in source_pins and path in dependencies, "R5 source metadata chain thiếu pin")
    source_prereg, summary = read_json(root / "preregistration.json"), read_json(root / "summary.json")
    require(source_prereg.get("stage") == "R5_SOURCE_ONLY_CATALOG_BUILD"
            and source_prereg.get("questions_allowed") is False and source_prereg.get("predictions_allowed") is False
            and source_prereg.get("network_allowed") is False and source_prereg.get("not_accuracy_experiment") is True
            and all(type(summary.get(key)) is int and summary[key] == 0 for key in (
                "question_reads", "gold_content_reads", "prediction_reads", "gemini_calls", "fpt_content_reads")),
            "R5 source metadata source-only/isolation sai")
    inputs, checks = source_prereg.get("input_pins"), verification.get("pin_checks")
    require(isinstance(inputs, dict) and len(inputs) == 21 and isinstance(checks, list) and len(checks) == 21,
            "R5 source metadata 21 inputs không đủ")
    check_map = {Path(item["path"]).resolve(): item for item in checks}
    require(len(check_map) == 21 and set(check_map) == {Path(path).resolve() for path in inputs}, "R5 source metadata input/check mismatch")
    hpg = source_prereg.get("datasets", {}).get("hpg_dev3", {})
    hpg_names = {live.resolve(project, name) for name in [hpg.get("receipt_path", ""), *hpg.get("sources", {}).values()]}
    skipped = {path for path, item in check_map.items() if item.get("status") == "SKIPPED_NOT_IN_EXPERIMENT"}
    require(len(hpg_names) == 5 and skipped == hpg_names and not skipped.intersection(dependencies)
            and all(check_map[path].get("bytes_read") == 0 for path in skipped), "R5 source metadata HPG skip drift")
    for name, pin in inputs.items():
        path = Path(name).resolve()
        require(isinstance(pin, dict) and isinstance(pin.get("sha256"), str) and type(pin.get("size_bytes")) is int
                and type(pin.get("hash_only")) is bool, "R5 source metadata pin schema sai")
        if path in skipped:
            continue
        require(check_map[path].get("status") == "PASS_REHASHED" and path in dependencies
                and dependencies[path] == pin["sha256"] and path.stat().st_size == pin["size_bytes"],
                "R5 source metadata used input drift")
    receipts = {}
    for dataset in DATASETS:
        config = prereg["dataset_configs"][dataset]
        entry = source_prereg["datasets"][dataset]
        require(entry.get("source_document_id") == config["source_document_id"]
                and live.resolve(project, entry["sources"]["registry"]) == live.resolve(project, config["registry_path"]),
                "R5 source metadata canonical document/registry mismatch")
        path = root / dataset / "facts_manifest.json"
        require(path in dependencies and str(path) in source_pins, "R5 facts manifest chưa pin")
        receipt = read_json(path)
        require(receipt == summary.get("datasets", {}).get(dataset) and receipt.get("source_only") is True
                and receipt.get("dataset") == dataset and receipt.get("source_document_id") == config["source_document_id"]
                and receipt.get("validation", {}).get("passed") is True, "R5 source metadata summary/receipt mismatch")
        artifacts = receipt.get("artifact_hashes")
        require(isinstance(artifacts, dict) and set(artifacts) == {
            "facts.jsonl", "metadata_derivations.jsonl", "source_hierarchy.json", "unresolved_numeric_cells.jsonl"},
            "R5 source metadata artifact matrix sai")
        require(all(path.parent / name in dependencies and dependencies[path.parent / name] == sha
                    for name, sha in artifacts.items()), "R5 source metadata artifacts chưa pin")
        require(live.resolve(project, verification["catalogs"][dataset]) == path.parent / "facts.jsonl"
                and live.resolve(project, prereg["catalogs"][dataset]["r5"]) == path.parent / "facts.jsonl",
                "R5 source metadata catalog path drift")
        receipts[dataset] = receipt
    return receipts


def load_r5_catalog(path, receipt, document_id):
    require(digest(path) == receipt["artifact_hashes"]["facts.jsonl"], "R5 fact hash drift")
    facts = load_facts(path)
    require(type(receipt.get("diagnostics", {}).get("fact_count")) is int
            and len(facts) == receipt["diagnostics"]["fact_count"]
            and len({fact.fact_id for fact in facts}) == len(facts)
            and all(fact.source_document_id == document_id for fact in facts), "R5 fact count/identity drift")
    return facts


def validate_pre_gold(project, output):
    """Không hash/đọc Gold cho đến khi đủ 12 bộ predictions và toàn bộ pins hợp lệ."""
    project, output = Path(project).resolve(), boundary(output)
    require(not (output / "failure.json").exists() and not (output / "evaluation").exists()
            and not (output / "report.md").exists(), "attempt đã fail/đã đánh giá")
    prereg, lock, access = [read_json(output / name) for name in (
        "preregistration.json", "prediction_lock.json", "access_log.json")]
    require(lock.get("PREDICTIONS_LOCKED") is True and bool(lock.get("timestamp"))
            and type(lock.get("gold_reads_before_lock")) is int and lock["gold_reads_before_lock"] == 0
            and digest(output / "preregistration.json") == lock.get("preregistration_sha256")
            and digest(output / "access_log.json") == lock.get("access_log_sha256")
            and type(access.get("gold_content_reads")) is int and access["gold_content_reads"] == 0
            and access.get("fpt_content_reads", 0) == 0 and access.get("denied_events") == [],
            "joint lock/access isolation sai")
    validate_policy(prereg.get("policy"))
    require(prereg["policy"] == read_json(OWN / "configs/capability_r5.json"), "policy file drift")
    configs = prereg.get("dataset_configs")
    require(isinstance(configs, dict) and set(configs) == set(DATASETS), "dataset configs không đủ")
    fields = {"questions_path", "questions_sha256", "registry_path", "registry_sha256",
              "gold_path", "gold_sha256", "source_document_id"}
    require(all(isinstance(config, dict) and fields.issubset(config) for config in configs.values()), "source identity/path/hash thiếu")
    gold_paths = {live.resolve(project, config["gold_path"]) for config in configs.values()}
    implementation = live.verify_pins(prereg.get("implementation_pins"), gold_paths)
    dependencies = live.verify_pins(prereg.get("dependency_pins"), gold_paths)
    require(required_implementation().issubset(implementation), "evaluator/rubric chưa pin trước inference")
    require({project / "finagent_final/FINAL_PIPELINE_MANIFEST.json",
             project / "finagent_final" / r4.HISTORICAL_SOURCE}.issubset(dependencies), "thiếu exact frozen metric pins")
    r5_receipts = verify_r5_source_metadata(project, prereg, dependencies)
    live.verify_sidecars(output, lock)
    items = lock.get("predictions")
    expected = {(dataset, arm) for dataset in DATASETS for arm in ARMS}
    require(isinstance(items, list) and len(items) == 12 and all(isinstance(item, dict) for item in items)
            and {(item.get("dataset"), item.get("arm")) for item in items} == expected
            and all(type(item.get("qa_count")) is int and item["qa_count"] == 50 for item in items),
            "cần đủ joint matrix 12 bộ, mỗi bộ 50 QA")
    questions, pending, catalogs, controls = {}, [], {}, {}
    for dataset, config in configs.items():
        qpath, registry = [live.resolve(project, config[key]) for key in ("questions_path", "registry_path")]
        require(qpath in dependencies and registry in dependencies and dependencies[qpath] == config["questions_sha256"]
                and dependencies[registry] == config["registry_sha256"], "source/questions không pin/drift")
        questions[dataset] = read_jsonl(qpath)
        live.validate_questions(questions[dataset])
    for item in items:
        dataset, arm = item["dataset"], item["arm"]
        path = Path(item["path"]).resolve()
        require(path == output / dataset / (arm + ".jsonl") and digest(path) == item.get("sha256")
                and path.relative_to(output).as_posix() in lock["attempt_artifacts"], "prediction path/hash drift")
        rows, qrows = read_jsonl(path), questions[dataset]
        require(len(rows) == 50 and [row.get("qa_id") for row in rows] == [q["qa_id"] for q in qrows]
                and all(row.get("question") == q["question"] for row, q in zip(rows, qrows)), "prediction IDs/order/questions drift")
        if arm == BASELINE_ARM:
            require(not item.get("facts_path"), "baseline reference không dùng R5 catalog")
            controls[dataset] = path
        else:
            require(isinstance(item.get("facts_path"), str), "new arm thiếu catalog")
            facts_path = Path(item["facts_path"]).resolve()
            registered_catalog = prereg.get("catalogs", {}).get(dataset, {}).get(EXPECTED_ARMS[arm]["metadata"])
            require(isinstance(registered_catalog, str) and Path(registered_catalog).resolve() == facts_path,
                    "arm catalog khác metadata đã đăng ký")
            manifest = facts_path.parent / "facts_manifest.json"
            require(facts_path in dependencies and manifest in dependencies, "catalog/manifest chưa pin")
            if EXPECTED_ARMS[arm]["metadata"] == "r5":
                receipt = r5_receipts[dataset]
                facts = load_r5_catalog(facts_path, receipt, configs[dataset]["source_document_id"])
            else:
                receipt = read_json(manifest)
                sources = receipt.get("sources")
                require(isinstance(sources, dict) and sources and all(
                    isinstance(source, dict) and Path(source.get("path", "")).resolve() in dependencies
                    and dependencies[Path(source["path"]).resolve()] == source.get("sha256")
                    for source in sources.values()), "catalog source dependency không pin/Gold ẩn")
                registry_path = live.resolve(project, configs[dataset]["registry_path"])
                require(any(Path(source["path"]).resolve() == registry_path for source in sources.values()), "catalog khác canonical registry")
                facts, receipt = load_catalog(facts_path)
            require(receipt.get("source_document_id") == configs[dataset]["source_document_id"], "catalog/document mismatch")
            catalogs[(dataset, arm)] = facts
        pending.append((item, rows))
    baseline = verify_baseline_reference(project, prereg, dependencies, questions, controls)
    return {"preregistration": prereg, "lock": lock, "access": access, "questions": questions,
            "pending": pending, "catalogs": catalogs, "baseline_reference": baseline,
            "gold_paths": gold_paths, "allowed": set(implementation) | set(dependencies)}


def evaluate_sets(pending, golds, registries, protocol, metric, catalogs):
    reports, review = [], []
    for item, original in pending:
        dataset, arm = item["dataset"], item["arm"]
        gold, registry = golds[dataset], registries[dataset]
        rows = live.strict_protocol_view(original) if arm == BASELINE_ARM else numeric_protocol_view(original)
        common = evaluate_common(original if arm == BASELINE_ARM else rows, gold, registry)
        strict = evaluate_answers(rows, gold, registry, protocol)
        coverage = r4.candidate_coverage(rows, gold, registry, catalogs.get((dataset, arm)))
        strict["canonical_candidate_coverage_qa"] = coverage["canonical_candidate_coverage_qa"] if coverage else None
        report = {"dataset": dataset, "arm": arm, "predictions_sha256": item["sha256"], "common": common,
                  "strict_v2": strict, "candidate_coverage": coverage,
                  "historical_numeric_diagnostic": r4.historical_diagnostic(rows, gold, registry, metric),
                  "status_projection": "STATUS_ONLY_FULL_PROSE_PRESERVED_NOT_SEMANTIC_APPROVAL",
                  "strict_v2_semantic_bounds_interpretation": "NOT_VALIDATED_AS_BOUNDS_ON_FULL_SEMANTIC_CORRECTNESS",
                  "narrative_answered_draft_count": sum(
                      row.get("answer_kind") == "model_grounded_narrative" and row.get("status") == "VERIFIED_DRAFT" for row in rows),
                  "semantic_accuracy": None, "answer_accuracy": None, "automatic_release_authorized": False}
        reports.append(report)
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
    def latency(rows):
        values = sorted(row["latency_seconds"] for row in rows if type(row.get("latency_seconds")) in (int, float))
        def percentile(fraction):
            if not values:
                return None
            index = (len(values) - 1) * fraction
            lower, upper = int(index), min(int(index) + 1, len(values) - 1)
            return values[lower] + (values[upper] - values[lower]) * (index - lower)
        return {"count": len(values), "sum_seconds": sum(values), "p50_seconds": percentile(.5), "p95_seconds": percentile(.95)}
    arm_runtime = []
    for dataset in DATASETS:
        for arm in NEW_ARMS:
            path = output / dataset / (arm + "_runtime.json")
            if path.is_file():
                arm_runtime.append({"dataset": dataset, "arm": arm, "runtime": read_json(path)})
    return {"network_attempts": len(calls), "logical_requests": len(requests), "request_cache_hits": access.get("request_cache_hits", 0),
            "actual_model_versions": access.get("actual_model_versions", []),
            "http_status_counts": dict(Counter(str(row.get("http_status", "NO_HTTP_STATUS")) for row in calls)),
            "request_status_counts": dict(Counter(row.get("status", "UNKNOWN") for row in requests)),
            "provider_attempt_latency": latency(calls), "request_latency_including_pacing_retries": latency(requests),
            "reported_usage_totals": {name: sum(row["usage"][name] for row in calls if isinstance(row.get("usage"), dict)
                                              and type(row["usage"].get(name)) is int)
                                      for name in ("promptTokenCount", "candidatesTokenCount", "totalTokenCount")},
            "arm_runtime": arm_runtime, "monetary_cost": None, "cost_status": "NOT_ESTIMATED_WITHOUT_PINNED_PRICING",
            "shared_cost_accounting": "Không cộng trùng shared intent/narrative/build cost giữa các nhánh; recorded full v1 không có network mới.",
            "evaluation_network_calls": 0}


def report_text(summary):
    lines = ["# Kết Quả Capability R5", "", "DEV SAWACO/ACB; FPT chưa mở và không phải production acceptance.", "",
             "Mười hai bộ predictions được khóa và kiểm source/dependency/control-copy trước khi mở Gold. "
             "Full v1 là reference của lần baseline live vừa chạy, được copy byte-exact; không gọi đó là embeddings/generation mới trong ablation.", "",
             "| Tập | Nhánh | Trả lời / 50 | Strict numeric / 50 | Selective numeric | Strict calculation | Candidate complete / 50 | Historical numeric atoms |",
             "|---|---|---:|---:|---:|---:|---:|---:|"]
    for row in summary["results"]:
        strict, historical = row["strict_v2"], row["historical_numeric_diagnostic"]
        counts, selective = strict["counts"], strict["verified_numeric_selective_accuracy"]
        selective_text = f"{selective:.2%}" if selective is not None else "null"
        complete = row["candidate_coverage"]["canonical_candidate_coverage_qa"] if row["candidate_coverage"] else "null"
        lines.append(f"| {row['dataset']} | {row['arm']} | {strict['answer_count']} | {counts['numeric_answers_correct']} | "
                     f"{selective_text} | {counts['strict_calculation_match']}/{counts['calculation_qa']} | {complete} | "
                     f"{historical['numeric_atom_match_count']}/{historical['supported_numeric_qa']} |")
    lines += ["", "## Cách Đọc", "",
              "Primary combined K40 được chọn trước predictions. Các nhánh đối chứng mô tả chính xác trong policy; "
              "không chọn nhánh tốt nhất theo từng QA bằng Gold. Cùng strict V2/common structured claims và historical numeric matcher, không đổi rubric.", "",
              "Cả năm nhánh mới dùng R3 typed hybrid retrieval và R4 linked_engine/render; tác động metadata/witness/QuerySpec "
              "phải được đối chiếu với fresh r4_control cùng kiến trúc. "
              "Full v1 live copy là baseline kiến trúc/candidate pool riêng; chênh lệch so với nó không được quy cho riêng một factor "
              "metadata, witness hay QuerySpec.", "",
              "Strict V2 chỉ project status để nhận diện draft, giữ nguyên prose/số/nguồn. Full v1 dùng production prose nên render contract V2 "
              "có giới hạn; đọc thêm common structured claims, không gán prose accuracy bằng backend-claim accuracy. "
              "Output V2 overall_semantic_accuracy_bounds được giữ nguyên nhưng không được xem là cận đã xác nhận của full semantic accuracy.", "",
              "Historical numeric atoms không kiểm source, kỳ hoặc đơn vị; có thể match số/ngày không liên quan. "
              "Không gọi metric này là semantic accuracy. Candidate coverage dùng canonical source IDs, không tự tính null thành 0. "
              "Narrative và mọi prose answer chờ independent human review; full semantic accuracy = null.", "",
              "## Giới Hạn", "", "Không sửa Gold/v1/predictions, không promote service, không đọc FPT. "
              "HPG chỉ source-only, không góp điểm accuracy nếu chưa có Gold độc lập trước predictions. "
              "Chi phí tiền null khi chưa có pricing pin; provider latency không phải end-to-end latency. "
              "Audit hook bảo vệ closed flow, không phải OS sandbox chống mã độc.", ""]
    return "\n".join(lines)


def evaluate(project, output):
    project, output = Path(project).resolve(), boundary(output)
    barrier = validate_pre_gold(project, output)
    guard_module = r4._load_source_module(OWN / "scripts/run_capability_r2.py", "_r5_postlock_guard")
    guard = guard_module.CapabilityGuard(project, barrier["allowed"], output, barrier["gold_paths"])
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
    compact_results = []
    for report in reports:
        row = {key: value for key, value in report.items() if key not in {"common", "strict_v2", "historical_numeric_diagnostic", "candidate_coverage"}}
        row.update({key: live.compact(report[key]) if report[key] is not None else None
                    for key in ("common", "strict_v2", "historical_numeric_diagnostic", "candidate_coverage")})
        compact_results.append(row)
    summary = {"status": "CAPABILITY_R5_DEV_MEASURED_NOT_PRODUCTION_ACCEPTED", "results": compact_results,
               "timestamp": datetime.now(timezone.utc).isoformat(), "policy": barrier["preregistration"]["policy"],
               "joint_lock_verified_before_gold": True, "gold_reads_before_lock": 0,
               "comparison_interpretation": {
                   "factor_effect_reference": "r4_control",
                   "shared_new_arm_architecture": "R3_TYPED_HYBRID_WITH_R4_LINKED_ENGINE_RENDER",
                   "full_v1_reference_role": "SEPARATE_ARCHITECTURE_CANDIDATE_BASELINE_NOT_SINGLE_FACTOR_ABLATION"},
               "baseline_reference": barrier["baseline_reference"], "historical_metric_source": metric_source,
               "semantic_accuracy": None, "narrative_semantic_accuracy": None, "human_review_count": len(review),
               "gold_modified": False, "frozen_v1_modified": False, "predictions_modified": False,
               "fpt_content_reads": 0, "evaluation_network_calls": 0, "service_promoted": False,
               "operational": operational_summary(output, barrier["access"])}
    write_json(destination / "summary.json", summary)
    write_json(destination / "runtime_summary.json", summary["operational"])
    write_jsonl(destination / "human_semantic_review.jsonl", review)
    write_json(destination / "access_log.json", {"events": guard.events, "gold_reads_before_lock": 0,
               "fpt_content_reads": 0, "network_calls": guard.network_attempts, "denied_events": guard.denied})
    for pins in (barrier["preregistration"]["implementation_pins"], barrier["preregistration"]["dependency_pins"]):
        live.verify_pins(pins, barrier["gold_paths"])
    with (output / "report.md").open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(report_text(summary))
    paths = sorted(path for path in destination.rglob("*") if path.is_file()) + [output / "report.md"]
    write_json(output / "report_manifest.json", {"classification": "POST_LOCK_EVALUATION_NOT_PRODUCTION_ACCEPTANCE",
               "prediction_lock_sha256": digest(output / "prediction_lock.json"),
               "preregistration_sha256": digest(output / "preregistration.json"),
               "artifacts": {path.relative_to(output).as_posix(): {"sha256": digest(path), "size_bytes": path.stat().st_size} for path in paths},
               "self_hash_design": "Manifest không tự hash chính nó.", "semantic_accuracy": None,
               "automatic_release_authorized": False})
    return {"status": summary["status"], "result_sets": len(reports), "output": str(destination)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, default=OWN.parent)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(evaluate(args.project_root, args.output), ensure_ascii=False, indent=2))
