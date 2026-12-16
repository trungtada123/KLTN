"""Append-only R4 evaluation after the joint twelve-set prediction lock."""

import argparse
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
import types

OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))

from finagent_v11.common_evaluation import evaluate_common
from finagent_v11.evaluation_r4 import numeric_protocol_view
from finagent_v11.evaluation_v2 import (
    _expected_components, canonical_ids, decimal_scalar, evaluate_answers,
)
from finagent_v11.experiments import load_catalog
from finagent_v11.storage import (
    DevelopmentAccessGuard, digest, read_json, read_jsonl, resolve_sources, write_json, write_jsonl,
)

DATASETS = ("sawaco_dev", "acb_dev2")
NEW_ARMS = ("intent_only", "metadata_only", "linker_only", "combined")
ARMS = ("frozen_v1_recorded", "r3_recorded", *NEW_ARMS)
EXPECTED_ARMS = {
    "intent_only": {"metadata": "r1", "binding": "exact"},
    "metadata_only": {"metadata": "r2", "binding": "exact"},
    "linker_only": {"metadata": "r1", "binding": "model_source_id"},
    "combined": {"metadata": "r2", "binding": "model_source_id"},
}
FROZEN_MANIFEST_SHA256 = "d498cb78b5a2f8b4739bb29935a1c580a0264ef2995bad944ec15b81fd246b5f"
HISTORICAL_SOURCE = "src/finagent/evaluation/answer.py"
HISTORICAL_CLASSIFICATION = "DIAGNOSTIC_ONLY_HISTORICAL_NUMERIC_ATOMS_NOT_VERIFIED_ANSWER"


def boundary(output):
    output = Path(output)
    output = (OWN / output).resolve() if not output.is_absolute() else output.resolve()
    if output.parent != OWN / "runs" or not output.name.startswith("capability_r4"):
        raise ValueError("evaluation is restricted to a new capability_r4 attempt")
    return output


def validate_policy(policy):
    expected = {"revision": "capability_r4", "qa_count_per_dataset": 50,
                "primary_arm": "combined", "primary_budget": 40,
                "raw_dense_top_k": 20, "raw_bm25_top_k": 20, "raw_final_top_k": 5, "rrf_k": 60,
                "strict_numeric_protocol": "configs/benchmark_protocol_v2_r1.json",
                "status_projection": "evaluation_r4.numeric_protocol_view_STATUS_ONLY_RUBRIC_V2_UNCHANGED",
                "automatic_release_authorized": False, "historical_numeric_atom_diagnostic": True}
    if (not isinstance(policy, dict) or policy.get("arms") != EXPECTED_ARMS
            or set(policy.get("datasets", [])) != set(DATASETS)
            or len(policy.get("datasets", [])) != 2
            or set(policy.get("recorded_controls", [])) != {"frozen_v1_recorded", "r3_recorded"}
            or len(policy.get("recorded_controls", [])) != 2
            or any(type(policy.get(key)) is not type(value) or policy.get(key) != value
                   for key, value in expected.items())):
        raise ValueError("unregistered R4 policy/matrix")


def validate_matrix(lock, policy):
    validate_policy(policy)
    records = lock.get("predictions")
    if not isinstance(records, list) or any(not isinstance(item, dict) for item in records):
        raise ValueError("invalid prediction matrix")
    expected = {(dataset, arm) for dataset in DATASETS for arm in ARMS}
    observed = [(item.get("dataset"), item.get("arm")) for item in records]
    if (set(observed) != expected or len(observed) != len(expected)
            or any(type(item.get("qa_count")) is not int or item["qa_count"] != 50 for item in records)):
        raise ValueError("missing, duplicate or incomplete R4 prediction set")


def _pin_map(pins):
    if not isinstance(pins, dict) or not pins:
        raise ValueError("missing nonempty implementation/dependency pins")
    result = {}
    for name, expected in pins.items():
        if not isinstance(name, str) or not isinstance(expected, str) or not re.fullmatch("[0-9a-f]{64}", expected):
            raise ValueError("invalid pin format")
        path = Path(name).resolve()
        if path in result:
            raise ValueError("duplicate canonical pin path")
        result[path] = expected
    return result


def verify_pins(pins, forbidden=()):
    forbidden = {Path(path).resolve() for path in forbidden}
    result = _pin_map(pins)
    for path, expected in result.items():
        if path in forbidden or path.name.casefold().startswith("qa_gold"):
            raise ValueError("Gold/unseen content cannot be an inference dependency")
        if digest(path) != expected:
            raise ValueError("implementation/dependency drift: " + str(path))
    return result


def verify_sidecars(output, lock):
    pins = lock.get("attempt_artifacts")
    if not isinstance(pins, dict) or not pins:
        raise ValueError("prediction sidecar pins are required")
    for relative, pin in pins.items():
        if not isinstance(relative, str) or not isinstance(pin, dict):
            raise ValueError("invalid sidecar pin")
        path = (output / relative).resolve()
        if (not path.is_relative_to(output) or path == output
                or not isinstance(pin.get("sha256"), str)
                or type(pin.get("size_bytes")) is not int
                or digest(path) != pin["sha256"] or path.stat().st_size != pin["size_bytes"]):
            raise ValueError("prediction sidecar drift/escape")
    excluded = {"prediction_lock.json", "access_log.json"}
    for path in output.rglob("*"):
        if path.is_file() and path.relative_to(output).as_posix() not in set(pins) | excluded:
            raise ValueError("unregistered post-lock attempt artifact: " + str(path))


def validate_questions(rows):
    if (len(rows) != 50 or any(not isinstance(row, dict) or set(row) != {"qa_id", "question"}
                              for row in rows)):
        raise ValueError("expected fifty inference-only questions")
    ids = [row["qa_id"] for row in rows]
    if (any(not isinstance(value, str) or not value for value in ids) or len(set(ids)) != 50
            or any(not isinstance(row["question"], str) or not row["question"].strip() for row in rows)):
        raise ValueError("invalid inference question IDs/text")


def _required_implementation():
    return {Path(__file__).resolve(), OWN / "src/finagent_v11/evaluation_v2.py",
            OWN / "src/finagent_v11/evaluation_r4.py", OWN / "src/finagent_v11/common_evaluation.py",
            OWN / "configs/capability_r4.json", OWN / "configs/benchmark_protocol_v2_r1.json"}


def validate_pre_gold(project, output, contexts=None):
    """No Gold content is opened by this barrier, including on failed checks."""
    project, output = Path(project).resolve(), boundary(output)
    if (output / "failure.json").exists() or (output / "evaluation").exists():
        raise ValueError("failed or previously evaluated attempt cannot be scored")
    prereg = read_json(output / "preregistration.json")
    lock = read_json(output / "prediction_lock.json")
    access = read_json(output / "access_log.json")
    if (lock.get("PREDICTIONS_LOCKED") is not True or type(lock.get("gold_reads_before_lock")) is not int
            or lock["gold_reads_before_lock"] != 0 or not lock.get("timestamp")
            or digest(output / "preregistration.json") != lock.get("preregistration_sha256")
            or digest(output / "access_log.json") != lock.get("access_log_sha256")
            or access.get("gold_content_reads", access.get("gold_reads_before_lock")) != 0
            or access.get("denied_events") not in (None, [])
            or access.get("fpt_content_reads", 0) != 0):
        raise ValueError("global prediction lock/access isolation drift")
    policy = prereg.get("policy")
    validate_matrix(lock, policy)
    if policy != read_json(OWN / "configs/capability_r4.json"):
        raise ValueError("registered R4 policy drift")
    contexts = contexts or {dataset: resolve_sources(project, dataset) for dataset in DATASETS}
    if set(contexts) != set(DATASETS):
        raise ValueError("source context coverage mismatch")
    gold_paths = {project / context["config"]["gold_path"] for context in contexts.values()}
    reserved = DevelopmentAccessGuard(project, []).reserved
    forbidden = gold_paths | {Path(path) for path in reserved}
    implementation = verify_pins(prereg.get("implementation_pins"), forbidden)
    dependencies = verify_pins(prereg.get("dependency_pins"), forbidden)
    if not _required_implementation().issubset(implementation):
        raise ValueError("evaluator/rubric/policy must be registered before prediction")
    needed = {project / "finagent_final/FINAL_PIPELINE_MANIFEST.json",
              project / "finagent_final" / HISTORICAL_SOURCE}
    for context in contexts.values():
        needed.update((project / context["config"]["questions_path"], Path(context["sources"]["registry"])))
    if not needed.issubset(dependencies):
        raise ValueError("required question/source/frozen-metric dependency is not pinned")
    verify_sidecars(output, lock)
    questions_by_dataset = {}
    for dataset, context in contexts.items():
        path = project / context["config"]["questions_path"]
        if digest(path) != context["config"]["questions_sha256"]:
            raise ValueError("frozen questions drift")
        questions = read_jsonl(path)
        validate_questions(questions)
        questions_by_dataset[dataset] = questions
    pending, catalogs = [], {}
    for item in lock["predictions"]:
        dataset, arm = item["dataset"], item["arm"]
        path = Path(item["path"]).resolve()
        if (path != output / dataset / (arm + ".jsonl") or digest(path) != item.get("sha256")
                or path.relative_to(output).as_posix() not in lock["attempt_artifacts"]):
            raise ValueError("prediction path/hash/sidecar drift")
        rows = read_jsonl(path)
        questions = questions_by_dataset[dataset]
        if (len(rows) != 50 or [row.get("qa_id") for row in rows] != [q["qa_id"] for q in questions]
                or any(row.get("question") != q["question"] for row, q in zip(rows, questions))):
            raise ValueError("prediction IDs/order/questions drift")
        facts_path = item.get("facts_path")
        if arm in NEW_ARMS and not facts_path:
            raise ValueError("new R4 arms require a pinned fact catalog")
        if facts_path:
            facts_path = Path(facts_path).resolve()
            if facts_path not in dependencies or facts_path.parent / "facts_manifest.json" not in dependencies:
                raise ValueError("fact catalog/manifest not registered before prediction")
            receipt = read_json(facts_path.parent / "facts_manifest.json")
            sources = receipt.get("sources")
            if (not isinstance(sources, dict) or set(sources) != set(contexts[dataset]["sources"])
                    or any(Path(source["path"]).resolve() not in dependencies
                           or source["sha256"] != contexts[dataset]["source_hashes"][name]
                           for name, source in sources.items())):
                raise ValueError("catalog source dependency is unregistered or mismatched")
            facts, receipt = load_catalog(facts_path)
            if receipt["source_document_id"] != contexts[dataset]["source_document_id"]:
                raise ValueError("prediction catalog/document identity mismatch")
            catalogs[(dataset, arm)] = facts
        pending.append((item, rows))
    return {"preregistration": prereg, "lock": lock, "pending": pending, "catalogs": catalogs,
            "contexts": contexts, "allowed": set(implementation) | set(dependencies),
            "gold_paths": gold_paths, "access": access}


def _load_source_module(path, name):
    module = types.ModuleType(name)
    module.__file__ = str(path)
    exec(compile(Path(path).read_bytes(), str(path), "exec"), module.__dict__)
    return module


def frozen_metric(project):
    base = Path(project) / "finagent_final"
    manifest_path = base / "FINAL_PIPELINE_MANIFEST.json"
    if digest(manifest_path) != FROZEN_MANIFEST_SHA256:
        raise ValueError("frozen historical metric manifest drift")
    manifest = read_json(manifest_path)
    path = base / HISTORICAL_SOURCE
    expected = manifest["package_hashes"][HISTORICAL_SOURCE]
    if digest(path) != expected:
        raise ValueError("frozen historical metric source drift")
    metric = _load_source_module(path, "_r4_frozen_numeric_metric").numeric_gold_match
    return metric, {"source_path": str(path), "source_sha256": expected,
                    "manifest_sha256": FROZEN_MANIFEST_SHA256}


def historical_diagnostic(predictions, gold, registry, metric):
    if (not predictions or len(predictions) != len(gold)
            or [row.get("qa_id") for row in predictions] != [row.get("id", row.get("qa_id")) for row in gold]):
        raise ValueError("historical diagnostic prediction/Gold identity/order mismatch")
    rows = []
    for prediction, target in zip(predictions, gold):
        expected = _expected_components(target, canonical_ids(target, registry))
        supported = bool(expected) or bool(target.get("calculation")) or (
            decimal_scalar(target.get("gold_answer"), terminal_percent=True) is not None
            and target.get("category") != "narrative")
        text = prediction.get("answer_text")
        answered = prediction.get("status") in {"VERIFIED_DRAFT", "BASELINE_ANSWERED"} and isinstance(text, str) and bool(text.strip())
        result = metric(text, target.get("gold_answer")) if supported and answered else False
        rows.append({"qa_id": prediction["qa_id"], "supported_numeric": supported,
                     "answered": answered, "numeric_atoms_match": bool(result),
                     "historical_function_returned_none": result is None})
    supported = sum(row["supported_numeric"] for row in rows)
    matched = sum(row["numeric_atoms_match"] for row in rows)
    return {"classification": HISTORICAL_CLASSIFICATION, "qa_count": len(rows),
            "supported_numeric_qa": supported, "numeric_atom_match_count": matched,
            "numeric_atom_match_rate_supported_subset": matched / supported if supported else None,
            "numeric_atom_match_rate_all_questions": matched / len(rows),
            "unit_period_source_checked": False, "answer_accuracy": None, "semantic_accuracy": None,
            "historical_original_denominator_reproduced": False,
            "irrelevant_or_date_number_matches_possible": True, "per_question": rows}


def candidate_coverage(predictions, gold, registry, facts):
    if facts is None:
        return None
    by_id = {fact.fact_id: fact.source_unit_id for fact in facts}
    if len(by_id) != len(facts):
        raise ValueError("duplicate fact IDs in evaluation catalog")
    canonical_source_ids = {row["source_unit_id"] for row in registry}
    counts, rows = 0, []
    for prediction, target in zip(predictions, gold):
        selected = set()
        for retrieval in prediction.get("retrieval", {}).values():
            for candidate in retrieval.get("candidates", []):
                if candidate.get("fact_id"):
                    if candidate["fact_id"] not in by_id:
                        raise ValueError("candidate absent from pinned fact catalog")
                    selected.add(by_id[candidate["fact_id"]])
                elif candidate.get("source_unit_id") in canonical_source_ids:
                    selected.add(candidate["source_unit_id"])
                else:
                    raise ValueError("candidate absent from canonical registry")
        expected = set(canonical_ids(target, registry))
        complete = expected.issubset(selected)
        counts += int(complete)
        rows.append({"qa_id": prediction["qa_id"], "canonical_candidate_complete": complete,
                     "expected_source_ids": sorted(expected), "candidate_source_ids": sorted(selected)})
    return {"canonical_candidate_coverage_qa": counts,
            "canonical_candidate_coverage_rate": counts / len(predictions), "per_question": rows}


def operational_summary(output, access):
    """Only transport receipts, never infer money cost from missing price data."""
    calls = [read_json(path) for path in sorted((output / "cloud").glob("call_*.json"))]
    requests = [read_json(path) for path in sorted((output / "cloud").glob("request_*.json"))]
    def latency(rows):
        durations = sorted(row["latency_seconds"] for row in rows
                           if type(row.get("latency_seconds")) in (int, float))
        def percentile(fraction):
            if not durations:
                return None
            index = (len(durations) - 1) * fraction
            low = int(index)
            high = min(low + 1, len(durations) - 1)
            return durations[low] + (durations[high] - durations[low]) * (index - low)
        return {"count": len(durations), "sum_seconds": sum(durations),
                "p50_seconds": percentile(.5), "p95_seconds": percentile(.95)}
    provider_latency = latency(calls)
    per_stage = {}
    for stage in sorted({row.get("stage", "UNKNOWN") for row in calls + requests}):
        stage_calls = [call for call in calls if call.get("stage", "UNKNOWN") == stage]
        stage_requests = [request for request in requests if request.get("stage", "UNKNOWN") == stage]
        per_stage[stage] = {"network_attempts": len(stage_calls), "logical_requests": len(stage_requests),
                            "provider_attempt_latency": latency(stage_calls),
                            "request_latency_including_pacing_retries": latency(stage_requests),
                            "request_status_counts": dict(Counter(row.get("status", "UNKNOWN") for row in stage_requests))}
    arm_runtime = []
    for dataset in DATASETS:
        for arm in NEW_ARMS:
            path = output / dataset / (arm + "_runtime.json")
            if not path.exists():
                continue
            runtime = read_json(path)
            values = runtime.get("answer_seconds", [])
            arm_runtime.append({"dataset": dataset, "arm": arm,
                                "typed_build_seconds_shared_between_metadata_pair": runtime.get("typed_build_seconds"),
                                "branch_answer_latency": latency([{"latency_seconds": value} for value in values]),
                                "shared_intent_and_narrative_cost_excluded_from_branch": True,
                                "end_to_end_latency": None})
    usage = {name: sum(call["usage"][name] for call in calls
                       if isinstance(call.get("usage"), dict) and type(call["usage"].get(name)) is int)
             for name in ("promptTokenCount", "candidatesTokenCount", "totalTokenCount")}
    return {"network_call_receipts": len(calls), "reported_prediction_network_calls": access.get("network_calls"),
            "request_cache_hits": access.get("request_cache_hits", 0),
            "actual_model_versions": access.get("actual_model_versions", []),
            "http_status_counts": dict(Counter(str(call.get("http_status", "NO_HTTP_STATUS")) for call in calls)),
            "transport_status_counts": dict(Counter(call.get("status", "UNKNOWN") for call in calls)),
            "provider_latency_seconds_p50": provider_latency["p50_seconds"],
            "provider_latency_seconds_p95": provider_latency["p95_seconds"],
            "provider_attempt_latency": provider_latency,
            "logical_request_latency_including_pacing_retries": latency(requests),
            "per_stage": per_stage, "arm_runtime": arm_runtime,
            "shared_cost_accounting": "Do not sum shared typed-build or shared narrative/intent twice across arms.",
            "latency_scope": "PER_NETWORK_ATTEMPT_NOT_END_TO_END", "reported_usage_totals": usage,
            "monetary_cost": None, "cost_status": "NOT_ESTIMATED_WITHOUT_PINNED_PRICING",
            "evaluation_network_calls": 0}


def evaluate_sets(pending, golds, registries, protocol, metric, catalogs):
    reports, review = [], []
    for item, original in pending:
        dataset, arm = item["dataset"], item["arm"]
        gold, registry = golds[dataset], registries[dataset]
        rows = numeric_protocol_view(original)
        # Existing evaluators independently reject count, identity and order mismatch.
        common = evaluate_common(rows, gold, registry)
        report = {"dataset": dataset, "arm": arm, "common": common,
                  "predictions_sha256": item["sha256"], "semantic_accuracy": None,
                  "model_narrative_answered_draft_count": sum(
                      row.get("answer_kind") == "model_grounded_narrative"
                      and row.get("status") == "VERIFIED_DRAFT" for row in rows),
                  "status_projection": "ANSWERED_DRAFT_STATUS_ONLY_NOT_SEMANTIC_APPROVAL",
                  "historical_numeric_diagnostic": historical_diagnostic(rows, gold, registry, metric)}
        if arm != "frozen_v1_recorded":
            report["strict_v2"] = evaluate_answers(rows, gold, registry, protocol)
            coverage = candidate_coverage(rows, gold, registry, catalogs.get((dataset, arm)))
            report["candidate_coverage"] = coverage
            report["strict_v2"]["canonical_candidate_coverage_qa"] = (
                coverage["canonical_candidate_coverage_qa"] if coverage is not None else None)
        if arm in NEW_ARMS:
            for prediction, projected, target in zip(original, rows, gold):
                if projected.get("status") != "VERIFIED_DRAFT" or not prediction.get("answer_text"):
                    continue
                review.append({"dataset": dataset, "arm": arm, "qa_id": prediction["qa_id"],
                               "question": prediction["question"], "answer_text": prediction["answer_text"],
                               "original_status": prediction["status"],
                               "predictions_sha256": item["sha256"],
                               "citations": deepcopy(prediction.get("citations", [])),
                               "bindings": deepcopy(prediction.get("bindings", {})),
                               "calculation": deepcopy(prediction.get("calculation")),
                               "claims": deepcopy(prediction.get("claims", [])),
                               "gold_answer": deepcopy(target.get("gold_answer")),
                               "gold_evidence": deepcopy(target.get("evidence", [])),
                               "human_semantic_verdict": None,
                               "review_status": "PENDING_INDEPENDENT_HUMAN_REVIEW",
                               "semantic_accuracy": None, "automatic_release_authorized": False})
        reports.append(report)
    return reports, review


def _summary(report):
    def compact(value):
        return {key: item for key, item in value.items() if key != "per_question"}
    result = {"dataset": report["dataset"], "arm": report["arm"],
              "common": compact(report["common"]),
              "model_narrative_answered_draft_count": report["model_narrative_answered_draft_count"],
              "historical_numeric_diagnostic": compact(report["historical_numeric_diagnostic"])}
    if "strict_v2" in report:
        result["strict_v2"] = compact(report["strict_v2"])
        result["candidate_coverage"] = compact(report["candidate_coverage"]) if report["candidate_coverage"] is not None else None
    return result


def report_text(summary):
    lines = ["# Kết Quả Capability R4", "", "Chỉ là DEV SAWACO/ACB, không phải test FPT hoặc production acceptance.", "",
             "Mười hai bộ predictions và mọi sidecar đã được kiểm hash/ID/thứ tự trước khi mở Gold. "
             "Status projection chỉ giúp rubric V2 nhận diện model draft đã trả lời, không xác nhận semantic correctness.", "",
             "| Tập | Nhánh | Trả lời / 50 | Numeric đúng / 50 | Selective numeric | Calculation đúng | Candidate complete / 50 | Numeric atoms diagnostic |",
             "|---|---|---:|---:|---:|---:|---:|---:|"]
    for row in summary["results"]:
        strict = row.get("strict_v2")
        if strict:
            counts = strict["counts"]
            selective = strict["verified_numeric_selective_accuracy"]
            cells = [str(strict["answer_count"]), str(counts["numeric_answers_correct"]),
                     f"{selective:.2%}" if selective is not None else "null",
                     f"{counts['strict_calculation_match']}/{counts['calculation_qa']}",
                     str(strict.get("canonical_candidate_coverage_qa"))]
        else:
            cells = [str(row["common"].get("answer_count", "xem common")), "không dùng strict prose", "xem common", "xem common", "không so"]
        diagnostic = row["historical_numeric_diagnostic"]
        lines.append(f"| {row['dataset']} | {row['arm']} | {cells[0]} | {cells[1]} | {cells[2]} | {cells[3]} | {cells[4]} | "
                     f"{diagnostic['numeric_atom_match_count']}/{diagnostic['supported_numeric_qa']} |")
    lines += ["", "## Cách Đọc", "",
              "Bốn nhánh R4 dùng cùng question-only intent và cùng retrieval K40; factorial so metadata R1/R2 và exact/model linking. "
              "Tên metadata_only là đối chiếu trong factorial này, không có nghĩa chỉ đổi metadata so với R3. "
              "Full v1 và R3 là recorded controls, không phải inference mới.", "",
              "Numeric atoms dùng exact frozen matcher trên cùng supported-numeric subset V2, không phải semantic answer accuracy; "
              "có thể match số/ngày không liên quan và không kiểm đơn vị/kỳ/source. Không đổi câu trả lời để khớp rubric.", "",
              "Candidate coverage yêu cầu canonical evidence; không có catalog thì báo null, không tự tính 0. "
              "Đoạn trích narrative chờ review không tính là đáp án. Full semantic accuracy vẫn null cho đến independent review.", "",
              "## Giới Hạn", "", "Không promote service hoặc mở FPT theo kết quả này. "
              "Gold, predictions và v1 không bị sửa. Mô hình diễn giải/chọn ID có thể sai nghĩa dù schema, quotes và metadata hợp lệ. "
              "Packet human_semantic_review.jsonl là yêu cầu review, không phải nhãn tự chấm. "
              "Python audit hooks và closed flow không phải OS sandbox chống mã độc.", ""]
    operational = summary.get("operational")
    if operational:
        lines += ["## Vận Hành", "",
                  f"Network attempts: {operational['network_call_receipts']}; cache hits: {operational['request_cache_hits']}. "
                  f"HTTP statuses: {json.dumps(operational['http_status_counts'], ensure_ascii=False)}.", "",
                  f"Provider latency p50/p95: {operational['provider_latency_seconds_p50']} / "
                  f"{operational['provider_latency_seconds_p95']} giây, chỉ trên từng network attempt, không phải end-to-end. "
                  "Chi phí tiền vẫn null vì chưa có pricing pin; không coi thiếu usage hoặc billing data là miễn phí.", ""]
    return "\n".join(lines)


def evaluate(project, output):
    project, output = Path(project).resolve(), boundary(output)
    barrier = validate_pre_gold(project, output)
    runner = _load_source_module(OWN / "scripts/run_capability_r2.py", "_r4_postlock_guard")
    guard = runner.CapabilityGuard(project, barrier["allowed"], output, barrier["gold_paths"])
    guard.install()
    # No Gold IO before the complete joint barrier above has succeeded.
    guard.predictions_locked = True
    metric, metric_source = frozen_metric(project)
    golds, registries = {}, {}
    for dataset, context in barrier["contexts"].items():
        path = project / context["config"]["gold_path"]
        if digest(path) != context["config"]["gold_sha256"]:
            raise ValueError("accepted Gold hash drift")
        golds[dataset] = read_jsonl(path)
        registries[dataset] = read_jsonl(context["sources"]["registry"])
    prereg = barrier["preregistration"]
    protocol = read_json(OWN / prereg["policy"]["strict_numeric_protocol"])
    reports, review = evaluate_sets(barrier["pending"], golds, registries, protocol, metric, barrier["catalogs"])
    destination = output / "evaluation"
    destination.mkdir()
    for report in reports:
        write_json(destination / f"{report['dataset']}_{report['arm']}.json", report)
    summary = {"status": "CAPABILITY_R4_DEV_MEASURED_NOT_PRODUCTION_ACCEPTED", "results": [_summary(r) for r in reports],
               "policy": prereg["policy"], "timestamp": datetime.now(timezone.utc).isoformat(),
               "global_lock_verified_before_gold": True, "gold_reads_before_lock": 0,
               "gold_modified": False, "frozen_v1_modified": False, "predictions_modified": False,
               "fpt_content_reads": 0, "evaluation_network_calls": 0, "llm_evaluation_calls": 0,
               "semantic_accuracy": None, "human_review_packet_count": len(review),
               "historical_metric_source": metric_source, "service_promoted": False,
               "operational": operational_summary(output, barrier["access"]),
               "prediction_access_log_sha256": barrier["lock"]["access_log_sha256"]}
    write_json(destination / "summary.json", summary)
    write_json(destination / "runtime_summary.json", summary["operational"])
    write_jsonl(destination / "human_semantic_review.jsonl", review)
    write_json(destination / "access_log.json", {"events": guard.events, "gold_reads_before_lock": 0,
               "fpt_content_reads": 0, "network_calls": guard.network_attempts, "denied_events": guard.denied})
    for pins in (prereg["implementation_pins"], prereg["dependency_pins"]):
        verify_pins(pins, barrier["gold_paths"])
    with (output / "report.md").open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(report_text(summary))
    artifact_paths = sorted(path for path in destination.rglob("*") if path.is_file()) + [output / "report.md"]
    write_json(output / "report_manifest.json", {
        "classification": "POST_LOCK_EVALUATION_ADDENDUM_NOT_PRODUCTION_ACCEPTANCE",
        "prediction_lock_sha256": digest(output / "prediction_lock.json"),
        "preregistration_sha256": digest(output / "preregistration.json"),
        "artifacts": {path.relative_to(output).as_posix(): {"sha256": digest(path), "size_bytes": path.stat().st_size}
                      for path in artifact_paths},
        "self_hash_design": "Manifest is not hashed into itself.",
        "semantic_accuracy": None, "automatic_release_authorized": False,
    })
    return {"status": summary["status"], "result_sets": len(reports), "output": str(destination)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, default=OWN.parent)
    parser.add_argument("--output", type=Path, default=OWN / "runs/capability_r4")
    args = parser.parse_args()
    print(json.dumps(evaluate(args.project_root, args.output), ensure_ascii=False, indent=2))
