"""Post-lock final-answer diagnostics and blinded source-review packets."""

import argparse
from collections import Counter
import hashlib
import importlib
import json
from pathlib import Path
import random
import sys
import tempfile

OWN = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.pycache_prefix = tempfile.mkdtemp(prefix="row_answer_evaluation_", dir=OWN / ".runtime_cache")
sys.path.insert(0, str(OWN / "src"))
sys.path.insert(0, str(OWN / "scripts"))

from finagent_v11.storage import digest, read_json, read_jsonl, write_json, write_jsonl
from finagent_v11.common_evaluation import evaluate_common
import measure_source_row_description as backend

ADAPTER_HASHES = {
    "evaluate_live_baseline_r5_research_inputs_addendum.py": "b539c3ea80ba52b2fe4281bd64b02ffa5ae8c2fbb3277dcc8beabba47ef81afb",
    "evaluate_live_baseline_r5_table_container_addendum.py": "c818b00ad6112ac745d224ff15e8a5b874a03a5c5e18aac310c3caa83fdc906e"}
for name, expected in ADAPTER_HASHES.items():
    backend.require(digest(OWN / "scripts" / name) == expected, "accepted evaluation adapter drift")
import evaluate_live_baseline_r5_research_inputs_addendum as adapters

REVIEW_SEED = 20261022
PROTOCOL = OWN / "docs/source_row_verbalization_protocol_20261022.md"


def outcome(answer, abstention_detector):
    if answer.get("generation_mode") == "deterministic_abstention":
        return "ABSTAINED"
    if answer.get("api_ok") is not True:
        return "API_FAILURE"
    if answer.get("parse_ok") is not True:
        return "PARSE_FAILURE"
    text = answer.get("answer_text") or ""
    if not text.strip():
        return "EMPTY"
    return "ABSTAINED" if abstention_detector(text) else "ANSWERED"


def review_record(dataset, arm, gold, answer, plan, candidate_row, registry):
    review_id = hashlib.sha256(f"{REVIEW_SEED}:{dataset}:{arm}:{plan['qa_id']}".encode()).hexdigest()[:20]
    by_source = {r["source_unit_id"]: r for r in registry}
    candidates = {r["candidate_id"]: r for r in candidate_row["candidates"]}
    used = answer.get("used_evidence_labels") or []
    allowed = plan.get("allowed_evidence") or []
    witnesses = []
    for item in allowed:
        candidate = candidates.get(item["evidence_id"], {})
        source_id = candidate.get("source_unit_id") or item["evidence_id"]
        witnesses.append({"label": item["label"], "used_by_model": item["label"] in used,
            "candidate": candidate, "allowed_evidence": item,
            "source_unit_id": source_id, "source_record": by_source.get(source_id)})
    record = {"review_id": review_id, "question": plan["question"], "answer": answer,
        "gold_reference": gold, "exact_structured_plan_context": plan,
        "source_witnesses": witnesses,
        "unknown_used_labels": [label for label in used if label not in {x["label"] for x in allowed}],
        "human_verdict": None, "human_review_status": "PENDING_HUMAN_REVIEW",
        "model_assisted_verdict": None, "automatic_release_authorized": False}
    return record, {"review_id": review_id, "dataset": dataset, "arm": arm, "qa_id": plan["qa_id"]}


def diagnostic_summary(dataset, arm, report, answers, abstention_detector):
    rows = report["final_answer"]["per_question"]
    status = Counter(outcome(answer, abstention_detector) for answer in answers)
    numeric = [row["NumericExactAccuracy"] for row in rows if row["NumericExactAccuracy"] is not None]
    return {"dataset": dataset, "arm": arm, "qa_count": len(answers), "outcomes": dict(status),
        "numeric_atom_diagnostic": {"matched": sum(bool(x) for x in numeric), "denominator": len(numeric),
            "accuracy_name_in_frozen_report": "NumericExactAccuracy",
            "interpretation": "NUMERIC_MATCH_ONLY_NOT_FINAL_CORRECTNESS_OR_SOURCE_UNIT_PERIOD_VALIDATION"},
        "final_answer_accuracy": None, "source_period_unit_correct_answers": None,
        "wrong_assertions": None, "narrative_semantic_accuracy": None,
        "human_review_status": "PENDING_HUMAN_REVIEW", "production_release_approved": False}


def run(output):
    import run_source_row_verbalization as runner
    output = runner.boundary(output)
    backend.require(not (output / "evaluation").exists() and not (output / "evaluation_failure.json").exists(),
                    "fresh append-only evaluation required")
    # This verifies all four terminal sets and pins before any Gold content.
    verified = runner.verify_generation_lock(output)
    prereg, layers = verified["preregistration"], verified["layers"]
    for path in (Path(__file__).resolve(), PROTOCOL):
        backend.require(prereg["implementation_pins"].get(str(path)) == digest(path), "evaluator/rubric not preregistered")
    frozen, frozen_pins, source_pins, contexts = backend.accepted_inputs(OWN.parent)
    benchmark, helpers, serializer, source_receipt = adapters.frozen_evaluation_modules(OWN.parent)
    source_before = dict(source_pins)
    golds = [contexts[d]["gold_path"] for d in backend.DATASETS]
    trace_path = OWN.parent / adapters.TRACE_PATH
    registered = set(prereg["input_pins"]) | set(prereg["implementation_pins"]) | set(source_pins)
    guard = backend.stage_guard(OWN.parent, output, registered | {trace_path}, golds=golds + [trace_path])
    guard.install()
    observations, reports, summaries, review, mapping = [], {}, [], [], []
    try:
        expected_ids = {d: [r["qa_id"] for r in layers[d, "control"]["structured_answer_plans.jsonl"]]
                        for d in backend.DATASETS}
        traces, trace_receipt = adapters.read_reference_traces(OWN.parent, expected_ids["sawaco_dev"])
        with backend.frozen_modules(frozen, frozen_pins, guard):
            with adapters.legacy_table_evidence_binding(observations):
                evaluator = adapters.research_evaluator(benchmark.evaluate_layers, traces, expected_ids,
                                                        helpers, observations, serializer=serializer)
                for dataset in backend.DATASETS:
                    context = contexts[dataset]
                    backend.require(digest(context["gold_path"]) == context["gold_sha256"], "Gold hash drift")
                    gold = read_jsonl(context["gold_path"])
                    tables, chunks, registry, original_raw = backend.source_data(context)
                    for arm in backend.ARMS:
                        current = layers[dataset, arm]
                        plans = current["structured_answer_plans.jsonl"]
                        answers = current["generation/final_answers.jsonl"]
                        backend.require([g["id"] for g in gold] == [p["qa_id"] for p in plans], "Gold ID/order drift")
                        backend.require(current["raw_top5.jsonl"] == original_raw, "raw retrieval drift")
                        report = evaluator(gold, current["raw_top5.jsonl"], current["atomic_rankings.jsonl"],
                            current["inference_trace.jsonl"], current["structure_candidates.jsonl"], current["e1_plans.jsonl"],
                            tables.get("tables", tables) if isinstance(tables, dict) else tables,
                            chunks, registry, final_answers=answers)
                        reports[dataset, arm] = {"frozen_diagnostics": report,
                            "plan_derived_structured_claims_only": serializer(evaluate_common(current["predictions.jsonl"], gold, registry)),
                            "final_semantic_accuracy": None}
                        summaries.append(diagnostic_summary(dataset, arm, report, answers, benchmark.is_abstention))
                        for target, answer, plan, candidates in zip(gold, answers, plans, current["structure_candidates.jsonl"]):
                            row, address = review_record(dataset, arm, target, answer, plan, candidates, registry)
                            review.append(row)
                            mapping.append(address)
                    backend.require(digest(context["gold_path"]) == context["gold_sha256"], "Gold changed during evaluation")
        backend.verify_pins(prereg["input_pins"], guard)
        backend.verify_pins(prereg["implementation_pins"], guard)
        backend.verify_pins(source_before, guard)
        backend.require(not guard.denied and len(review) == 200 and len({r["review_id"] for r in review}) == 200,
                        "evaluation isolation/review matrix failed")
        random.Random(REVIEW_SEED).shuffle(review)
        destination = output / "evaluation"
        destination.mkdir()
        for (dataset, arm), report in reports.items():
            write_json(destination / f"{dataset}_{arm}.json", report)
        write_jsonl(destination / "blinded_review_packets.jsonl", review)
        write_jsonl(destination / "review_mapping.jsonl", mapping)
        summary = {"status": "FINAL_ANSWER_DIAGNOSTICS_COMPLETE_SEMANTIC_REVIEW_PENDING",
            "qa_outcomes": 200, "result_sets": summaries, "gemini_calls_in_evaluation": 0,
            "human_accepted_answer_accuracy": None, "production_release_approved": False,
            "review_classification": "BLINDED_PACK_PENDING_REVIEW_NOT_FABRICATED_LABELS",
            "canonical_trace": trace_receipt, "frozen_evaluator_source": source_receipt,
            "schema_adapter_observations": observations,
            "prediction_lock_sha256": digest(output / "prediction_lock.json")}
        write_json(destination / "summary.json", summary)
        write_json(destination / "evaluation_access_log.json", {"events": guard.events,
            "denied_events": guard.denied, "gold_open_events_after_lock": guard.gold_content_reads,
            "gemini_calls": 0, "network_calls": 0, "fpt_content_reads": 0})
        lines = ["# Đáp Án Cuối: Diagnostic Sau Lock", "", "Đủ 200 outcomes, giữ API/JSON failures trong denominator.",
            "Numeric matching là diagnostic, không phải đúng số/nguồn/kỳ/đơn vị hoặc semantic accuracy.",
            "Structured claims được project từ backend, không tự chứng minh prose đúng.", "",
            "| Tập | Nhánh | Answered | Abstained | API lỗi | JSON lỗi | Empty | Numeric match |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |"]
        for row in summaries:
            counts, number = row["outcomes"], row["numeric_atom_diagnostic"]
            values = [row["dataset"], row["arm"], *[str(counts.get(k, 0)) for k in
                ("ANSWERED", "ABSTAINED", "API_FAILURE", "PARSE_FAILURE", "EMPTY")],
                f"{number['matched']}/{number['denominator']}"]
            lines.append("| " + " | ".join(values) + " |")
        lines += ["", "Pack review 200 records ẩn arm ở blinded_review_packets.jsonl; mapping lưu riêng.",
            "Human verdict chưa điền. Chưa promote service; FPT chưa mở."]
        (destination / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        write_json(destination / "report_manifest.json", {"files": backend.artifact_pins(destination),
            "prediction_lock_sha256": digest(output / "prediction_lock.json"), "self_reference": False})
        return summary
    except Exception as error:
        guard.active = False
        write_json(output / "evaluation_failure.json", {"status": "INCOMPLETE_EVALUATION",
            "error_type": type(error).__name__, "denied_events": guard.denied})
        raise
    finally:
        guard.active = False


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    result = run(args.output)
    print(json.dumps({"status": result["status"], "outcomes": result["qa_outcomes"]}))
