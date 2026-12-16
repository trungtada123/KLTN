"""Append-only completion after an interrupted runtime; no source/rule mutation."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import time

OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
from finagent_v11 import matched_benchmark as benchmark
from finagent_v11.engine import Copilot
from finagent_v11.experiments import load_catalog
from finagent_v11.models import QuerySpec
from finagent_v11.storage import (DevelopmentAccessGuard, digest, read_json, read_jsonl,
                                 resolve_sources, verify_v1_integrity, write_json, write_jsonl)


def saved_prefix(attempt, questions):
    rows, pins, gap = [], {}, False
    for question in questions:
        path = Path(attempt) / ("intent_" + question["qa_id"] + ".json")
        if not path.exists():
            gap = True
            continue
        if gap:
            raise ValueError("saved intents must form ordered prefix")
        row = read_json(path)
        benchmark.validate_intent_rows([row], [question])
        rows.append(row)
        pins[str(path)] = digest(path)
    return rows, pins


def interrupted_intent(question):
    spec = QuerySpec("lookup", (), question=question["question"],
                     clarification_reasons=("CLOUD_INTENT_VALIDATION_FAILED",))
    return {"qa_id": question["qa_id"], "query_spec": spec.to_dict(),
            "error_type": "InterruptedRuntime", "failure_reason": "INTERRUPTED_IN_FLIGHT_TRANSPORT_NOT_REQUERIED",
            "latency_seconds": None, "new_network_attempts": 0}


def resume(project):
    from dotenv import dotenv_values
    from finagent_v11.cloud_intent import GeminiIntentTransport
    from finagent_v11.intent_provider import StructuredIntentProvider

    project = Path(project).resolve()
    dataset = "acb_dev2"
    attempt = OWN / "runs/metadata_queryspec_matched_r1" / dataset
    if (attempt / "prediction_lock.json").exists() or (attempt / "recovery_manifest.json").exists():
        raise ValueError("attempt already completed/recovered")
    integrity = verify_v1_integrity(project)
    prereg = read_json(attempt / "preregistration.json")
    benchmark.verify_pins(prereg["dependency_pins"])
    benchmark.verify_pins(prereg["implementation_pins"])
    if prereg["implementation_pins"] != benchmark._implementation_pins():
        raise ValueError("pinned source set drift")
    context = resolve_sources(project, dataset)
    question_path = project / context["config"]["questions_path"]
    questions = read_jsonl(question_path)
    order = benchmark.validate_questions(questions)
    rows, saved_pins = saved_prefix(attempt, questions)
    receipts = attempt / "cloud_receipts"
    calls = [read_json(path) for path in sorted(receipts.glob("call_*.json"))]
    requests = [read_json(path) for path in sorted(receipts.glob("request_*.json"))]
    if (len(rows) != len(requests) or not 0 < len(rows) < 50 or len(calls) >= 100
            or [row["call_index"] for row in calls] != list(range(1, len(calls) + 1))):
        raise ValueError("incomplete runtime receipt boundary is not recoverable")
    original_count, original_calls = len(rows), len(calls)
    historical_pins = {**saved_pins, **{str(path): digest(path) for path in receipts.glob("*.json")},
                       str(attempt / "preregistration.json"): digest(attempt / "preregistration.json")}
    orphaned = [row for row in calls if row["request_index"] > original_count]
    if orphaned and ({row["request_index"] for row in orphaned} != {original_count + 1}
                     or any(row.get("http_status") == 200 for row in orphaned)):
        raise ValueError("orphaned response needs manual recovery review")
    secret = os.environ.get("GEMINI_API_KEY") or dotenv_values(project / "finagent_final/.env").get("GEMINI_API_KEY")
    if not secret:
        raise ValueError("private Gemini secret unavailable")
    guard = DevelopmentAccessGuard(project, [*context["sources"].values(), question_path])
    guard.install()
    write_json(attempt / "recovery_preregistration.json", {
        "classification": "APPEND_ONLY_RUNTIME_RECOVERY_NOT_NEW_ALGORITHM",
        "original_preregistration_sha256": digest(attempt / "preregistration.json"),
        "saved_intents_count": original_count, "historical_network_attempts": original_calls,
        "historical_input_pins": historical_pins, "helper_sha256": digest(__file__),
        "policy": "PRESERVE_SAVED_PREFIX_ORPHAN_AS_INTERRUPTED_FAILURE_NO_REQUERY_ONLY_MISSING_QUESTIONS",
        "same_source_prompt_model_parameters": True, "max_total_network_attempts": 100,
        "gold_content_reads": 0, "timestamp": datetime.now(timezone.utc).isoformat()})
    if orphaned:
        question = questions[len(rows)]
        row = interrupted_intent(question)
        row["observed_transport_seconds_before_interruption"] = sum(item["latency_seconds"] for item in orphaned)
        write_json(attempt / ("intent_" + question["qa_id"] + ".json"), row)
        rows.append(row)
        write_json(receipts / f"request_{len(rows):03d}.json", {
            "request_index": len(rows), "requested_model": prereg["intent_model"],
            "status": "INTERRUPTED_RUNTIME_NO_REQUERY", "network_attempt_count": len(orphaned),
            "http_status": None, "latency_seconds": None,
            "classification": "RECOVERY_RECEIPT_OBSERVED_ATTEMPTS_ONLY_NO_INVENTED_RESPONSE"})
    staging = attempt / "recovery_receipts"
    transport = GeminiIntentTransport(secret, model=prereg["intent_model"], receipt_directory=staging,
                                      max_calls=100, min_interval_seconds=6.5, max_attempts=2, max_wall_seconds=90)
    transport.calls, transport.requests = original_calls, len(rows)
    provider = StructuredIntentProvider(transport, enabled=True, model=prereg["intent_model"], max_attempts=1, timeout_seconds=60)
    for question in questions[len(rows):]:
        started = time.perf_counter()
        try:
            spec = provider.propose(question["question"])
            error, reason = None, None
        except (ValueError, RuntimeError) as exc:
            spec = QuerySpec("lookup", (), question=question["question"],
                             clarification_reasons=("CLOUD_INTENT_VALIDATION_FAILED",))
            error, reason = type(exc).__name__, transport._redact(str(exc.__cause__ or exc))[:2000]
        row = {"qa_id": question["qa_id"], "query_spec": spec.to_dict(), "error_type": error,
               "failure_reason": reason, "latency_seconds": time.perf_counter() - started}
        write_json(attempt / ("intent_" + question["qa_id"] + ".json"), row)
        rows.append(row)
        for path in sorted(staging.glob("*.json")):
            target = receipts / path.name
            if not target.exists():
                with target.open("xb") as handle:
                    handle.write(path.read_bytes())
            elif digest(target) != digest(path):
                raise ValueError("resume receipt collision")
        print(f"{dataset} resumed intent {len(rows)}/50 validated={error is None}", flush=True)
    benchmark.verify_pins(historical_pins)
    write_jsonl(attempt / "intent_proposals.jsonl", rows)
    new_specs = benchmark.validate_intent_rows(rows, questions)
    baseline = Path(prereg["baseline_attempt"])
    old_specs = benchmark.validate_intent_rows(read_jsonl(baseline / "intent_proposals.jsonl"), questions)
    old_path = OWN / "runs/ingestion_acb_v4/facts.jsonl"
    new_path = OWN / "runs/ingestion_acb_metadata_r1/facts.jsonl"
    old_facts, _ = load_catalog(old_path)
    new_facts, _ = load_catalog(new_path)
    pending = []
    for arm, (fact_version, spec_version) in benchmark.ARMS.items():
        facts, specs = (old_facts if fact_version == "old" else new_facts), (old_specs if spec_version == "old" else new_specs)
        for budget in benchmark.BUDGETS:
            engine = Copilot(facts, candidate_budget=budget)
            predictions, timings = [], []
            for question in questions:
                start = time.perf_counter()
                answer = engine.answer(question["question"], specs[question["qa_id"]])
                timings.append(time.perf_counter() - start)
                predictions.append({"qa_id": question["qa_id"], **answer})
            path = attempt / f"{arm}_k{budget}.jsonl"
            write_jsonl(path, predictions)
            pending.append({"arm": arm, "budget": budget, "path": str(path), "sha256": digest(path), "qa_count": 50,
                            "facts_sha256": digest(old_path if fact_version == "old" else new_path),
                            "engine_p50_seconds": benchmark._percentile(timings, .5), "engine_p95_seconds": benchmark._percentile(timings, .95)})
    all_calls = [read_json(path) for path in sorted(receipts.glob("call_*.json"))]
    latencies = [row["latency_seconds"] for row in rows if row["latency_seconds"] is not None]
    write_json(attempt / "runtime.json", {
        "python_version": sys.version, "requested_model": prereg["intent_model"],
        "actual_model_versions": dict(Counter(row["actual_model_version"] for row in all_calls if row.get("actual_model_version"))),
        "network_attempts": transport.calls, "http_status_counts": dict(Counter(str(row.get("http_status")) for row in all_calls)),
        "returned_provider_total_tokens": sum((row.get("usage") or {}).get("totalTokenCount", 0) for row in all_calls),
        "cost_monetary": "NOT_COMPUTED_BILLING_TIER_NOT_REGISTERED",
        "intent_p50_seconds": benchmark._percentile(latencies, .5), "intent_p95_seconds": benchmark._percentile(latencies, .95),
        "latency_definition": "Original/resumed observed request latency; interrupted request unknown and excluded, no fabricated total",
        "interrupted_intents_unknown_total_latency": len(orphaned) > 0,
        "retrieval_mode": "BM25_TYPED_FACT_TABLE_FUSION", "live_bge_executed": False,
        "llm_answer_generation_calls": 0, "production_release_approved": False})
    benchmark.verify_pins(prereg["dependency_pins"])
    benchmark.verify_pins(prereg["implementation_pins"])
    benchmark.validate_variant_matrix(pending)
    for item in pending:
        benchmark.verify_prediction_item(item, attempt, order)
    write_json(attempt / "recovery_manifest.json", {
        "status": "APPEND_ONLY_RECOVERY_COMPLETE", "saved_prefix_preserved": original_count,
        "historical_pins_unchanged": True, "orphan_request_requeried": False,
        "new_question_requests": 50 - original_count - bool(orphaned),
        "new_network_attempts": transport.calls - original_calls, "max_total_network_attempts": 100,
        "actual_total_network_attempts": transport.calls, "v1_integrity": integrity,
        "gold_content_reads": 0, "fpt_content_reads": 0})
    lock = {"PREDICTIONS_LOCKED": True, "dataset": dataset, "qa_order": order,
            "source_document_id": context["source_document_id"], "predictions": pending,
            "preregistration_sha256": digest(attempt / "preregistration.json"), "old_catalog": str(old_path), "new_catalog": str(new_path),
            "intent_sha256": digest(attempt / "intent_proposals.jsonl"), "runtime_sha256": digest(attempt / "runtime.json"),
            "cloud_receipt_pins": {str(path): digest(path) for path in receipts.glob("*.json")},
            "recovery_manifest_sha256": digest(attempt / "recovery_manifest.json"),
            "gold_reads_before_lock": 0, "gemini_network_attempts": transport.calls,
            "validated_intents": sum(row["error_type"] is None for row in rows),
            "llm_answer_generation_calls": 0, "fpt_content_reads": 0, "timestamp": datetime.now(timezone.utc).isoformat()}
    write_json(attempt / "prediction_lock.json", lock)
    write_json(attempt / "access_log.json", {"events": guard.events, "gold_content_reads": 0,
               "gold_reads_before_lock": 0, "llm_answer_generation_calls": 0, "fpt_content_reads": 0})
    return {"status": "MATCHED_DEV_PREDICTIONS_LOCKED_NOT_YET_EVALUATED", "dataset": dataset,
            "prediction_sets": 12, "validated_intents": lock["validated_intents"], "network_attempts": transport.calls}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, default=OWN.parent)
    args = parser.parse_args()
    print(json.dumps(resume(args.project_root), ensure_ascii=False, indent=2))
