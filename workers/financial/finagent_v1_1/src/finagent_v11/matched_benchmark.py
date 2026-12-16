"""Paired DEV ablations: inference-only inputs, all locks before Gold grading."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import time

from .engine import Copilot
from .experiments import load_catalog
from .models import QuerySpec
from .storage import (ROOT, DevelopmentAccessGuard, digest, read_json, read_jsonl,
                      resolve_sources, verify_v1_integrity, write_json, write_jsonl)

BUDGETS = (10, 20, 40)
PROTOCOL_SHA256 = "48873722490190c9325f56b0f2e3a1d131b60ef6d1448857baabd1142f1ea32b"
PROTOCOL_PATH = ROOT / "configs/benchmark_protocol_v2_r1.json"
ARMS = {"engine_only": ("old", "old"), "metadata_only": ("new", "old"),
        "queryspec_only": ("old", "new"), "combined": ("new", "new")}
DATASETS = {
    "sawaco_dev": ("ingestion_sawaco_v4", "experiments_sawaco_v11_cloud_c_resumed"),
    "acb_dev2": ("ingestion_acb_v4", "experiments_acb_v11_cloud_c"),
}


def validate_questions(rows, count=50):
    if len(rows) != count or any(set(row) != {"qa_id", "question"} for row in rows):
        raise ValueError("questions must have exact inference-only schema/count")
    ids = [row["qa_id"] for row in rows]
    if (len(set(ids)) != count or any(not isinstance(i, str) or not i for i in ids)
            or any(not isinstance(row["question"], str) or not row["question"].strip() for row in rows)):
        raise ValueError("questions require unique nonempty identities/text")
    return ids


def validate_intent_rows(rows, questions):
    if [row["qa_id"] for row in rows] != [row["qa_id"] for row in questions]:
        raise ValueError("intent order/count mismatch")
    specs = {}
    for row, question in zip(rows, questions):
        spec = QuerySpec.from_dict(row["query_spec"])
        if spec.question != question["question"]:
            raise ValueError("intent changed original question")
        specs[row["qa_id"]] = spec
    return specs


def verify_pins(pins):
    for path, expected in pins.items():
        if digest(path) != expected:
            raise ValueError("pinned dependency drift: " + str(path))


def validate_variant_matrix(items):
    observed = [(item["arm"], item["budget"]) for item in items]
    expected = {(arm, budget) for arm in ARMS for budget in BUDGETS}
    if len(observed) != len(expected) or set(observed) != expected:
        raise ValueError("missing or duplicate matched variant")


def verify_prediction_item(item, boundary, order):
    path = Path(item["path"]).resolve()
    if not path.is_relative_to(Path(boundary).resolve()) or digest(path) != item["sha256"]:
        raise ValueError("prediction path/hash drift")
    rows = read_jsonl(path)
    if len(rows) != item["qa_count"] or [row["qa_id"] for row in rows] != order:
        raise ValueError("prediction count/order drift")
    return rows


def _implementation_pins():
    return {str(path): digest(path) for path in sorted((ROOT / "src").rglob("*.py"))}


def _percentile(values, fraction):
    if not values:
        return None
    values = sorted(values)
    return values[max(0, min(len(values) - 1, int((len(values) - 1) * fraction)))]


def predict_dataset(project, dataset, new_catalog, output, model):
    """No Gold or evaluator import in this stage. Cloud receives question only."""
    from dotenv import dotenv_values
    from .cloud_intent import GeminiIntentTransport
    from .intent_provider import StructuredIntentProvider, SYSTEM_PROMPT, INTENT_JSON_SCHEMA

    project, output = Path(project).resolve(), Path(output).resolve()
    if dataset not in DATASETS or not output.is_relative_to(ROOT / "runs"):
        raise ValueError("unregistered matched DEV attempt")
    integrity = verify_v1_integrity(project)
    context = resolve_sources(project, dataset)
    old_name, baseline_name = DATASETS[dataset]
    old_path = ROOT / "runs" / old_name / "facts.jsonl"
    new_path = Path(new_catalog).resolve() / "facts.jsonl"
    old_facts, old_receipt = load_catalog(old_path)
    new_facts, new_receipt = load_catalog(new_path)
    for receipt in (old_receipt, new_receipt):
        if (receipt["source_document_id"] != context["source_document_id"] or
                {k: v["sha256"] for k, v in receipt["sources"].items()} != context["source_hashes"]):
            raise ValueError("matched catalog source identity drift")
    question_path = project / context["config"]["questions_path"]
    questions = read_jsonl(question_path)
    order = validate_questions(questions)
    if digest(question_path) != context["config"]["questions_sha256"]:
        raise ValueError("question hash drift")
    baseline = ROOT / "runs" / baseline_name
    old_lock = read_json(baseline / "prediction_lock.json")
    if (old_lock.get("PREDICTIONS_LOCKED") is not True or old_lock["dataset"] != dataset or
            old_lock["questions_sha256"] != digest(question_path) or
            old_lock["facts_sha256"] != digest(old_path)):
        raise ValueError("baseline lock identity mismatch")
    intent_path = baseline / "intent_proposals.jsonl"
    old_specs = validate_intent_rows(read_jsonl(intent_path), questions)
    pins = {str(question_path): digest(question_path), str(old_path): digest(old_path),
            str(new_path): digest(new_path), str(intent_path): digest(intent_path),
            str(baseline / "prediction_lock.json"): digest(baseline / "prediction_lock.json"),
            **{str(path): context["source_hashes"][name] for name, path in context["sources"].items()}}
    for item in old_lock["predictions"]:
        if digest(item["path"]) != item["sha256"]:
            raise ValueError("baseline prediction drift")
        pins[item["path"]] = item["sha256"]
    protocol_path = PROTOCOL_PATH
    verify_pins({protocol_path: PROTOCOL_SHA256})
    pins[str(protocol_path)] = digest(protocol_path)
    code = _implementation_pins()
    secret = os.environ.get("GEMINI_API_KEY") or dotenv_values(project / "finagent_final/.env").get("GEMINI_API_KEY")
    if not secret:
        raise ValueError("private Gemini secret unavailable")
    output.mkdir(parents=True, exist_ok=False)
    guard = DevelopmentAccessGuard(project, [*context["sources"].values(), question_path])
    guard.install()
    preregistration = {
        "dataset": dataset, "classification": "DEVELOPMENT_SEEN_DATA_NOT_HELDOUT",
        "arms": {"baseline_saved": {"rerun": False}, **{name: {"metadata": pair[0], "queryspec": pair[1]}
                                                        for name, pair in ARMS.items()}},
        "budgets": list(BUDGETS), "primary_budget": 40, "posthoc_budget_selection": False,
        "intent_policy": "ONE_NEW_CLOUD_INTENT_PER_QUESTION_SHARED_ACROSS_ARMS_AND_BUDGETS",
        "intent_model": model, "temperature": 0, "max_output_tokens": 4096,
        "semantic_repair_or_fallback": False, "transport_max_attempts": 2, "max_network_calls": 100,
        "system_prompt_sha256": hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest(),
        "schema_sha256": hashlib.sha256(json.dumps(INTENT_JSON_SCHEMA, sort_keys=True).encode()).hexdigest(),
        "dependency_pins": pins, "implementation_pins": code, "baseline_attempt": str(baseline),
        "v1_integrity": integrity, "gold_reads": 0, "fpt_content_reads": 0,
        "llm_answer_generation_calls": 0, "timestamp": datetime.now(timezone.utc).isoformat(),
        "limitation": "Saved baseline and new cloud intents are not paired identical model draws; metadata arms reuse identical saved/new intents respectively.",
    }
    write_json(output / "preregistration.json", preregistration)
    transport = GeminiIntentTransport(secret, model=model, receipt_directory=output / "cloud_receipts",
                                      max_calls=100, min_interval_seconds=6.5, max_attempts=2, max_wall_seconds=90)
    provider = StructuredIntentProvider(transport, enabled=True, model=model, max_attempts=1, timeout_seconds=60)
    intent_rows = []
    for index, question in enumerate(questions, 1):
        started = time.perf_counter()
        try:
            spec = provider.propose(question["question"])
            error_type, reason = None, None
        except (ValueError, RuntimeError) as exc:
            spec = QuerySpec("lookup", (), question=question["question"],
                             clarification_reasons=("CLOUD_INTENT_VALIDATION_FAILED",))
            error_type = type(exc).__name__
            reason = transport._redact(str(exc.__cause__ or exc))[:2000]
        row = {"qa_id": question["qa_id"], "query_spec": spec.to_dict(), "error_type": error_type,
               "failure_reason": reason, "latency_seconds": time.perf_counter() - started}
        intent_rows.append(row)
        write_json(output / ("intent_" + question["qa_id"] + ".json"), row)
        print(f"{dataset} intent {index}/50 validated={error_type is None}", flush=True)
    write_jsonl(output / "intent_proposals.jsonl", intent_rows)
    new_specs = validate_intent_rows(intent_rows, questions)
    pending = []
    for arm, (fact_version, spec_version) in ARMS.items():
        facts = old_facts if fact_version == "old" else new_facts
        specs = old_specs if spec_version == "old" else new_specs
        for budget in BUDGETS:
            engine = Copilot(facts, candidate_budget=budget)
            rows, timings = [], []
            for question in questions:
                start = time.perf_counter()
                result = engine.answer(question["question"], specs[question["qa_id"]])
                timings.append(time.perf_counter() - start)
                rows.append({"qa_id": question["qa_id"], **result})
            path = output / f"{arm}_k{budget}.jsonl"
            write_jsonl(path, rows)
            pending.append({"arm": arm, "budget": budget, "path": str(path), "sha256": digest(path),
                            "qa_count": len(rows), "facts_sha256": digest(old_path if fact_version == "old" else new_path),
                            "engine_p50_seconds": _percentile(timings, .5), "engine_p95_seconds": _percentile(timings, .95)})
    verify_pins(pins)
    verify_pins(code)
    calls = [read_json(path) for path in sorted((output / "cloud_receipts").glob("call_*.json"))]
    latencies = [row["latency_seconds"] for row in intent_rows]
    runtime = {"python_version": sys.version, "requested_model": model,
               "actual_model_versions": dict(Counter(row.get("actual_model_version") for row in calls
                                                       if row.get("actual_model_version"))),
               "network_attempts": transport.calls,
               "http_status_counts": dict(Counter(str(row.get("http_status")) for row in calls)),
               "returned_provider_total_tokens": sum((row.get("usage") or {}).get("totalTokenCount", 0) for row in calls),
               "cost_monetary": "NOT_COMPUTED_BILLING_TIER_NOT_REGISTERED",
               "intent_p50_seconds": _percentile(latencies, .5), "intent_p95_seconds": _percentile(latencies, .95),
               "latency_definition": "Observed intent proposal incl pacing/retries; engine timings exclude cloud",
               "retrieval_mode": "BM25_TYPED_FACT_TABLE_FUSION", "live_bge_executed": False,
               "llm_answer_generation_calls": 0, "production_release_approved": False}
    write_json(output / "runtime.json", runtime)
    receipt_pins = {str(path): digest(path) for path in sorted((output / "cloud_receipts").glob("*.json"))}
    lock = {"PREDICTIONS_LOCKED": True, "dataset": dataset, "qa_order": order,
            "source_document_id": context["source_document_id"], "predictions": pending,
            "preregistration_sha256": digest(output / "preregistration.json"),
            "old_catalog": str(old_path), "new_catalog": str(new_path),
            "intent_sha256": digest(output / "intent_proposals.jsonl"),
            "runtime_sha256": digest(output / "runtime.json"), "cloud_receipt_pins": receipt_pins,
            "gold_reads_before_lock": guard.gold_reads_before_lock, "gemini_network_attempts": transport.calls,
            "validated_intents": sum(row["error_type"] is None for row in intent_rows),
            "llm_answer_generation_calls": 0, "fpt_content_reads": 0, "timestamp": datetime.now(timezone.utc).isoformat()}
    for item in pending:
        verify_prediction_item(item, output, order)
    validate_variant_matrix(pending)
    write_json(output / "prediction_lock.json", lock)
    write_json(output / "access_log.json", {"events": guard.events,
               "gold_content_reads": 0, "gold_reads_before_lock": guard.gold_reads_before_lock,
               "llm_answer_generation_calls": 0, "fpt_content_reads": 0})
    return {"dataset": dataset, "status": "MATCHED_DEV_PREDICTIONS_LOCKED_NOT_YET_EVALUATED",
            "prediction_sets": len(pending), "gemini_network_attempts": transport.calls,
            "validated_intents": lock["validated_intents"], "gold_reads": 0}


def evaluate_matched(project, attempt_root):
    """Verify BOTH datasets/all variants before allowing either Gold content read."""
    from .evaluation_v2 import evaluate_answers
    project, attempt_root = Path(project).resolve(), Path(attempt_root).resolve()
    if not attempt_root.is_relative_to(ROOT / "runs"):
        raise ValueError("evaluation boundary must belong to v1.1")
    integrity = verify_v1_integrity(project)
    protocol = read_json(PROTOCOL_PATH)
    verify_pins({PROTOCOL_PATH: PROTOCOL_SHA256})
    pending, contexts = [], {}
    for dataset in DATASETS:
        attempt = attempt_root / dataset
        prereg = read_json(attempt / "preregistration.json")
        lock = read_json(attempt / "prediction_lock.json")
        if (lock.get("PREDICTIONS_LOCKED") is not True or lock["dataset"] != dataset
                or lock["preregistration_sha256"] != digest(attempt / "preregistration.json")
                or lock["gold_reads_before_lock"] != 0
                or lock["intent_sha256"] != digest(attempt / "intent_proposals.jsonl")
                or lock["runtime_sha256"] != digest(attempt / "runtime.json")):
            raise ValueError("new prediction lock drift")
        verify_pins(prereg["dependency_pins"])
        verify_pins(prereg["implementation_pins"])
        verify_pins(lock["cloud_receipt_pins"])
        context = resolve_sources(project, dataset)
        contexts[dataset] = context
        questions = read_jsonl(project / context["config"]["questions_path"])
        order = validate_questions(questions)
        if lock["qa_order"] != order:
            raise ValueError("matched order changed")
        validate_variant_matrix(lock["predictions"])
        for item in lock["predictions"]:
            rows = verify_prediction_item(item, attempt, order)
            pending.append((dataset, item, rows))
        baseline = Path(prereg["baseline_attempt"])
        old_lock = read_json(baseline / "prediction_lock.json")
        for item in old_lock["predictions"]:
            rows = verify_prediction_item(item, baseline, order)
            pending.append((dataset, {**item, "arm": "baseline_saved"}, rows))
    # Two guards would intersect read permissions. One guard permits the two Golds
    # only here, after the complete verification barrier above.
    allowed = [path for ctx in contexts.values() for path in ctx["sources"].values()]
    gold_paths = {dataset: project / ctx["config"]["gold_path"] for dataset, ctx in contexts.items()}
    guard = DevelopmentAccessGuard(project, [*allowed, *gold_paths.values()])
    guard.install()
    guard.predictions_locked = True
    evaluation = attempt_root / "evaluation"
    evaluation.mkdir(exist_ok=False)
    golds, registries = {}, {}
    for dataset, context in contexts.items():
        if digest(gold_paths[dataset]) != context["config"]["gold_sha256"]:
            raise ValueError("original Gold drift")
        golds[dataset] = read_jsonl(gold_paths[dataset])
        registries[dataset] = read_jsonl(context["sources"]["registry"])
    summaries = []
    for dataset, item, rows in pending:
        report = evaluate_answers(rows, golds[dataset], registries[dataset], protocol)
        facts_path = read_json(attempt_root / dataset / "prediction_lock.json")[
            "new_catalog" if item["arm"] in {"metadata_only", "combined"} else "old_catalog"]
        facts, _ = load_catalog(facts_path)
        by_fact = {fact.fact_id: fact.source_unit_id for fact in facts}
        represented = {fact.source_unit_id for fact in facts}
        represented_qa = candidate_qa = 0
        for prediction, result in zip(rows, report["per_question"]):
            expected = set(result["expected_source_ids"])
            represented_qa += int(bool(expected) and expected.issubset(represented))
            candidates = {by_fact.get(c["fact_id"]) for role in prediction.get("retrieval", {}).values()
                          for c in role.get("candidates", [])}
            candidate_qa += int(bool(expected) and expected.issubset(candidates))
        report.update(dataset=dataset, arm=item["arm"], candidate_budget=item["budget"],
                      predictions_sha256=item["sha256"], canonical_fact_coverage_qa=represented_qa,
                      canonical_candidate_coverage_qa=candidate_qa,
                      predictions_rerun_during_evaluation=False)
        write_json(evaluation / f"{dataset}_{item['arm']}_k{item['budget']}.json", report)
        summaries.append({key: value for key, value in report.items() if key != "per_question"})
    result = {"status": "MATCHED_DEV_BENCHMARK_COMPLETE_NOT_PRODUCTION_ACCEPTANCE", "protocol": protocol,
              "results": summaries, "v1_integrity": integrity, "gold_modified": False,
              "gold_reads_before_all_locks": 0, "fpt_content_reads": 0,
              "gemini_evaluation_calls": 0, "production_release_approved": False}
    write_json(evaluation / "summary.json", result)
    write_json(evaluation / "access_log.json", {"events": guard.events, "all_predictions_locked_before_gold": True})
    lines = ["# Benchmark Metadata và QuerySpec", "", "Đây là DEV đã xem, không phải test độc lập mới.",
             "Cùng protocol v2-r1 cho baseline và mọi nhánh; K40 là primary đã đăng ký trước, không chọn K sau khi chấm.", "",
             "| Dataset | Nhánh | Trả lời/50 | Numeric đúng/50 | Calculation đúng/tổng | Evidence complete | Candidate complete/50 |",
             "|---|---|---:|---:|---:|---:|---:|"]
    for report in summaries:
        if report["candidate_budget"] != 40:
            continue
        c = report["counts"]
        lines.append(f"| {report['dataset']} | {report['arm']} | {report['answer_count']}/50 | "
                     f"{c.get('numeric_answers_correct', 0)}/50 | {c.get('strict_calculation_match', 0)}/{c.get('calculation_qa', 0)} | "
                     f"{c.get('canonical_evidence_complete_answered', 0)}/{report['answer_count']} | {report['canonical_candidate_coverage_qa']}/50 |")
    lines += ["", "Numeric đúng không phải overall semantic accuracy: narrative/text cần review độc lập theo protocol.",
              "Coverage thấp vẫn được giữ trong mẫu số 50. Không dùng citation completeness làm thay answer accuracy.",
              "Nhánh metadata_only và engine_only dùng cùng intent cũ; combined và queryspec_only dùng cùng intent mới.",
              "Cloud intent cũ/mới là hai lần gọi khác nhau: chênh lệch QuerySpec gồm tác động prompt/validator và biến thiên model/API, không chứng minh nhân quả thuần túy.",
              "HPG chưa có Gold được human review nên không báo accuracy; FPT vẫn chưa đọc nội dung.",
              "FinAgent v1 và Gold gốc không thay đổi. Chưa có production acceptance."]
    with (evaluation / "report.md").open("x", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    return {"status": result["status"], "report": str(evaluation / "report.md"), "result_sets": len(summaries)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=("predict", "evaluate"))
    parser.add_argument("--project-root", type=Path, default=ROOT.parent)
    parser.add_argument("--dataset", choices=tuple(DATASETS))
    parser.add_argument("--new-catalog", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model", default="gemini-3.5-flash-lite")
    args = parser.parse_args()
    if args.stage == "predict":
        if not args.dataset or not args.new_catalog:
            parser.error("predict requires dataset and new-catalog")
        result = predict_dataset(args.project_root, args.dataset, args.new_catalog, args.output, args.model)
    else:
        result = evaluate_matched(args.project_root, args.output)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
