"""Append-only checkpoint from actual development, test and smoke receipts."""

import argparse
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import xml.etree.ElementTree as ET
import math
import os

from finagent_v11.storage import ROOT, digest, read_json, read_jsonl, verify_v1_integrity, write_json


def run_metrics(path):
    summary = read_json(path / "summary.json")
    budgets = []
    for item in summary["budgets"]:
        report = read_json(path / f"evaluation_k{item['candidate_budget']}.json")
        budgets.append({key: report[key] for key in ("candidate_budget", "qa_count", "answer_count", "coverage",
                                                    "strict_canonical_selective_accuracy", "strict_canonical_accuracy_all_questions", "counts")})
    calls = [read_json(p) for p in sorted((path / "cloud_receipts").glob("call_*.json"))]
    requests = [read_json(p) for p in sorted((path / "cloud_receipts").glob("request_*.json"))]
    new_calls = len(calls)
    if summary.get("resume_intent_attempt"):
        previous = Path(summary["resume_intent_attempt"]).resolve()
        if not previous.is_relative_to(ROOT):
            raise ValueError("resume receipt path outside v1.1")
        snapshot = read_json(path / "input_snapshot.json")
        for pinned_path, expected in snapshot["saved_intent_input_hashes"].items():
            if digest(pinned_path) != expected:
                raise ValueError("resumed intent provenance drift")
        calls = [read_json(p) for p in sorted((previous / "cloud_receipts").glob("call_*.json"))] + calls
        requests = [read_json(p) for p in sorted((previous / "cloud_receipts").glob("request_*.json"))] + requests
    intents = read_jsonl(path / "intent_proposals.jsonl")
    predictions = read_jsonl(path / "predictions_k40.jsonl")
    latencies = sorted(row["latency_seconds"] for row in intents)
    return {"path": str(path.relative_to(ROOT)), "summary_sha256": digest(path / "summary.json"),
            "prediction_lock_sha256": digest(path / "prediction_lock.json"), "budgets": budgets,
            "http_attempts": len(calls), "new_http_attempts": new_calls,
            "resumed_saved_intents": summary.get("resumed_saved_intents", 0),
            "http_status_counts": dict(Counter(str(c.get("http_status")) for c in calls)),
            "request_dispositions": dict(Counter(r.get("disposition", "UNSPECIFIED") for r in requests)),
            "model_versions": dict(Counter(c["actual_model_version"] for c in calls if c.get("actual_model_version"))),
            "provider_total_tokens": sum((c.get("usage") or {}).get("totalTokenCount", 0) for c in calls),
            "intent_latency_seconds": {"p50_nearest_rank": latencies[math.ceil(len(latencies) * .5) - 1],
                                       "p95_nearest_rank": latencies[math.ceil(len(latencies) * .95) - 1],
                                       "max": max(latencies), "sum_serial": sum(latencies),
                                       "definition": "Includes pacing and transient attempts; resumed rows use original measured proposal latency, excludes interruption."},
            "cost_monetary": "NOT_COMPUTED_BILLING_TIER_NOT_REGISTERED",
            "token_usage_scope": "Returned provider usage only; HTTP failures may lack usage receipts",
            "engine_budget_batch_seconds_excludes_cloud": {str(b["candidate_budget"]): b["runtime_seconds"] for b in summary["budgets"]},
            "intent_proposals_validated": sum(row["error_type"] is None for row in intents),
            "intent_validation_failures": dict(Counter(row["failure_reason"] for row in intents if row["error_type"])),
            "engine_reason_counts_k40": dict(Counter(reason for row in predictions for reason in row["reasons"])),
            "gold_reads_before_prediction_lock": summary["gold_reads_before_prediction_lock"],
            "llm_answer_generation_calls": summary["llm_answer_generation_calls"],
            "live_bge_embeddings_executed": summary["live_bge_embeddings_executed"]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--acb-run", type=Path, required=True)
    parser.add_argument("--sawaco-run", type=Path, required=True)
    parser.add_argument("--test-report", type=Path, required=True)
    parser.add_argument("--smoke", type=Path, required=True)
    parser.add_argument("--workbench-smoke", type=Path, required=True)
    parser.add_argument("--privacy-report", type=Path, required=True)
    parser.add_argument("--hpg-intake", type=Path)
    parser.add_argument("--hpg-facts-manifest", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(ROOT):
        raise ValueError("checkpoint must belong to v1.1")
    output.mkdir(parents=True, exist_ok=False)
    integrity = verify_v1_integrity(ROOT.parent)
    suites = ET.parse(args.test_report).getroot().findall("testsuite")
    tests = {name: sum(int(s.get(name, 0)) for s in suites) for name in ("tests", "failures", "errors", "skipped")}
    tests["passed"] = tests["tests"] - tests["failures"] - tests["errors"] - tests["skipped"]
    tests["junit_sha256"] = digest(args.test_report)
    tests["path"] = str(args.test_report.resolve().relative_to(ROOT))
    smoke = read_json(args.smoke)
    workbench = read_json(args.workbench_smoke)
    privacy = read_json(args.privacy_report)
    runs = {"acb_dev2": run_metrics(args.acb_run), "sawaco_dev": run_metrics(args.sawaco_run)}
    facts = {name: read_json(ROOT / path / "facts_manifest.json") for name, path in (
        ("acb_dev2", "runs/ingestion_acb_v4"), ("sawaco_dev", "runs/ingestion_sawaco_v4"))}
    status = {"status": "V11_INTERNAL_COPILOT_SHADOW_PROTOTYPE", "version": "1.1.0.dev1",
              "scope": "LOCAL_INTERNAL_REVIEW", "production_release_approved": False,
              "frozen_v1_modified": False, "v1_integrity": integrity,
              "tests": tests, "live_service_smoke": smoke, "live_workbench_smoke": workbench,
              "artifact_privacy_verification": privacy, "development_runs": runs,
              "typed_fact_catalogs": {name: {key: item[key] for key in (
                  "source_document_id", "fact_count", "fact_sha256", "diagnostics")} for name, item in facts.items()},
              "fpt_registration": read_json(ROOT / "datasets/unseen/fpt_registration.json"),
              "fpt_content_read_by_this_checkpoint": False,
              "heldout_generalization_proven": False, "answer_quality_production_accepted": False,
              "baseline_rag_only_v11_comparison": "NOT_RUN", "semantic_answer_audit_v11": "NOT_RUN",
              "review_decision_endpoint_implemented": True, "analyst_frontend_implemented": True,
              "release_blockers": ["LOW_AUTOMATIC_COVERAGE", "UNSEEN_TEST_NOT_RUN", "QUALITY_THRESHOLDS_NOT_APPROVED",
                                   "NARRATIVE_GENERATION_NOT_ENABLED", "LIVE_DENSE_ABLATION_NOT_RUN",
                                   "INDEPENDENT_RELEASE_HASH_ANCHOR_MISSING", "SSO_READONLY_VOLUME_GATEWAY_LOAD_REVIEW_PENDING"],
              "timestamp": datetime.now(timezone.utc).isoformat()}
    if args.hpg_intake:
        hpg = read_json(args.hpg_intake)
        status["new_development_source_intake"] = {
            key: hpg[key] for key in ("dataset_id", "role", "status", "source_document_id", "pdf_sha256",
                                     "requested_model", "actual_returned_model_version", "parser_requests", "tables", "registry",
                                     "gold_reads", "predictions_executed", "gemini_calls", "fpt_content_reads")}
        status["new_development_source_intake"]["intake_manifest_sha256"] = digest(args.hpg_intake)
        status["new_development_source_intake"]["source_human_review_accepted"] = False
    if args.hpg_facts_manifest:
        hpg_facts = read_json(args.hpg_facts_manifest)
        status["hpg_typed_fact_profile"] = {key: hpg_facts[key] for key in (
            "source_document_id", "fact_count", "fact_sha256", "diagnostics")}
        status["hpg_typed_fact_profile"]["profile_is_not_qa_accuracy"] = True
    if (tests["failures"] or tests["errors"] or tests["skipped"] or smoke["status"] != "PASS_LOCAL_SHADOW_SMOKE"
            or workbench["status"] != "PASS_LIVE_WORKBENCH_SMOKE" or privacy["status"] != "PASS_CONFIGURED_SECRET_LITERAL_SCAN"):
        raise ValueError("checkpoint testing or local smoke not clean")
    write_json(output / "status.json", status)
    source_pins = {}
    for directory in ("src", "scripts", "configs", "docs", "tests", "examples", "datasets", "static"):
        for path in sorted((ROOT / directory).rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                source_pins[str(path.relative_to(ROOT))] = digest(path)
    for name in ("README.md", "requirements.in", "requirements.lock", "pyproject.toml", ".gitignore"):
        source_pins[name] = digest(ROOT / name)
    write_json(output / "implementation_manifest.json", {
        "classification": "DEVELOPMENT_SNAPSHOT_NOT_RELEASE_FREEZE", "version": "1.1.0.dev1",
        "production_release_approved": False, "package_hashes": source_pins,
        "status_sha256": digest(output / "status.json"), "test_report_sha256": tests["junit_sha256"],
        "service_smoke_sha256": digest(args.smoke), "workbench_smoke_sha256": digest(args.workbench_smoke),
        "privacy_report_sha256": digest(args.privacy_report),
        "frozen_v1_manifest_sha256": integrity["manifest_sha256"], "self_reference": False})
    pointer = ROOT / "STATUS.json"
    if pointer.exists():
        with (output / "previous_status_pointer.json").open("xb") as stream:
            stream.write(pointer.read_bytes())
    next_pointer = output / "next_status_pointer.json"
    write_json(next_pointer, {**status, "checkpoint_path": str(output.relative_to(ROOT)),
                            "implementation_manifest_path": str((output / "implementation_manifest.json").relative_to(ROOT)),
                            "pointer_policy": "Mutable advisory pointer; versioned checkpoints and prior pointer bytes remain append-only"})
    os.replace(next_pointer, pointer)
    lines = ["# Checkpoint FinAgent v1.1", "", "## Kết luận", "",
             "Đã triển khai prototype copilot nội bộ có human review; **chưa production-approved**.",
             "V1, Gold và các run cũ giữ nguyên. ACB/SAWACO đều là DEV của v1.1, không phải test mới.", "",
             f"JUnit: {tests['passed']} testcase PASS (gồm subtests), {tests['failures']} fail, {tests['errors']} error, {tests['skipped']} skip.",
             "Live localhost API/workbench smoke PASS: auth, phân quyền, tìm dữ kiện, calculation plan do operator xác nhận, PDF SHA-256 và review append-only.",
             "Playwright desktop/mobile PASS. Review acceptance trong smoke là thao tác giả lập để test workflow, không phải human quality acceptance.",
             "Ví dụ operator: chênh lệch tổng tài sản ACB 65.186.451 Triệu VND, source cells 246/247.",
             "Ví dụ này **không** tính vào end-to-end NL accuracy.", "", "## DEV thực chạy", "",
             "Metric dưới đây là strict canonical evidence/calculation, **không phải semantic answer accuracy**.",
             "Không suy ra chất lượng tốt chỉ từ độ đúng có điều kiện trên vài câu được trả lời.", "",
             "| DEV | Budget | Draft có số | Coverage | Strict complete/correct | Calculation match |", "|---|---:|---:|---:|---:|---:|"]
    for name, run in runs.items():
        for item in run["budgets"]:
            counts = item["counts"]
            lines.append(f"| {name} | {item['candidate_budget']} | {item['answer_count']}/{item['qa_count']} | {item['coverage']:.0%} | {counts.get('strict_correct_answered', 0)}/{item['answer_count']} | {counts.get('calculation_result_match', 0)}/{counts.get('calculation_with_result', 0)} |")
    lines += ["", "Calculation dùng numeric Gold answer hoặc explicit result, native unit, operation và precision của Gold; không lấy số từ narrative.",
              "Predictions được khóa trước evaluation. Các attempt trước vẫn giữ, kể cả lỗi và 429.", ""]
    for name, run in runs.items():
        lines.append(f"- {name}: {run['http_attempts']} HTTP attempts; statuses `{run['http_status_counts']}`; intent validation PASS {run['intent_proposals_validated']}/50; tokens `{run['provider_total_tokens']}`; xem `{run['path']}`.")
        timing = run["intent_latency_seconds"]
        lines.append(f"- {name}: intent p50 {timing['p50_nearest_rank']:.2f}s / p95 {timing['p95_nearest_rank']:.2f}s, gồm pacing/retry; thời gian engine batch không bao gồm cloud. Chi phí tiền chưa tính vì chưa đăng ký billing tier.")
    lines += ["", "LLM chỉ đề xuất intent từ câu hỏi; không nhận facts/Gold, không sinh câu trả lời số.",
              "Retrieval đã chạy ở checkpoint này là BM25 fact/table fusion. Live BGE/FAISS ablation và baseline RAG-only v1.1 chưa chạy.",
              "Narrative generation chưa bật; các câu chưa đủ metadata hoặc còn ambiguity chuyển review/clarification.", "",
              "## Ranh Giới", "", "FPT chỉ đăng ký binary hash, chưa parse/đọc nội dung/author Gold/infer. Nó chưa được dùng để chỉnh v1.1.",
              "Cần freeze candidate/protocol và human duyệt quality thresholds trước khi mở test mới.",
              "Coverage thấp là release blocker thật. Không gỡ ambiguity gate hoặc dùng Gold để tạo prediction.",
              "Chưa ký release hash anchor, chưa enforce PDF volume read-only, chưa SSO/gateway/load test; không expose Internet.",
              "Xem `docs/production_acceptance_protocol.md` và `docs/security_review.md` cho điều kiện release.", ""]
    if args.hpg_intake:
        lines += ["## DEV HPG Mới", "", f"HPG đã parse thật một lần: {hpg['tables']} tables, {hpg['registry']['table_cells']} cells, {hpg['registry']['total_source_units']} source units.",
                  f"Requested `{hpg['requested_model']}`; actual `{hpg['actual_returned_model_version']}`; wrapper/module hashes và outputs pin trong intake manifest.",
                  "Đây là materialization nguồn, chưa phải source human acceptance, chưa author QA và chưa chạy retrieval/inference/Gemini HPG.",
                  "SDK parser nằm trong .parser_venv riêng; không thay v1 hoặc copilot runtime. FPT vẫn chưa được đọc.", ""]
    if args.hpg_facts_manifest:
        lines += [f"Typed-fact profile HPG: {hpg_facts['fact_count']} facts, quote/coordinate/context IDs khớp registry.",
                  f"Risk counts: `{hpg_facts['diagnostics']['counts']}`. Đây là diagnostic nguồn, không phải QA coverage.",
                  "Headers tương đối như 'Số cuối kỳ/Số đầu kỳ' chưa được resolve đầy đủ; không gán kỳ từ câu hỏi hoặc default năm.",
                  "Cần metadata review từ caption/comparative disclosure có canonical quotes trước khi author QA hoặc benchmark HPG.", ""]
    with (output / "development_report.md").open("x", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines))
    print(str(output / "development_report.md"))


if __name__ == "__main__":
    main()
