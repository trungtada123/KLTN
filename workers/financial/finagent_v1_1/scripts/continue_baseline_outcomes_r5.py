"""Collect all pre-Gold baseline outcomes under the explicit human amendment."""

import argparse
from copy import deepcopy
import hashlib
import importlib
import json
from pathlib import Path
import sys
import time


OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
sys.path.insert(0, str(OWN / "scripts"))

import resume_live_baseline_r5 as resume
from finagent_v11 import frozen_generation_r5 as frozen_generation
from finagent_v11.frozen_generation_r5 import generate_frozen_plans
from finagent_v11.frozen_reference_r5 import _frozen_imports, verify_frozen_package
from finagent_v11.storage import digest, read_jsonl, write_json, write_jsonl


POLICY = "HUMAN_APPROVED_PRE_GOLD_OUTCOME_COLLECTION"
SCHEMA = "baseline_outcome_collection_addendum_r5_v1"
APPROVAL_TEXT = "Đồng ý, giữ lỗi để chấm đủ 100 câu"
FAILED_RESUME = "live_baseline_r5_resume_20261021_a"
GENERATION_FILES = frozenset({"final_answers.jsonl", "generation_access_log.json",
    "generation_manifest.json", "generation_runtime.json", "generation_status.json",
    "verbalization_guard_diagnostic.json"})


def require(condition, message):
    if not condition:
        raise ValueError("BASELINE_OUTCOMES_R5: " + message)


def boundary(source_attempt, failed_resume_attempt, output):
    paths = tuple(Path(path) for path in (source_attempt, failed_resume_attempt, output))
    require(all(path.is_absolute() for path in paths), "absolute attempt paths required")
    source, failed, output = (path.resolve() for path in paths)
    require(source == OWN / "runs" / resume.SOURCE_ATTEMPT and failed == OWN / "runs" / FAILED_RESUME,
            "same current-task source attempts required")
    require(output.parent == OWN / "runs" and output.name.startswith("live_baseline_r5_outcomes_20261021_"),
            "new dated outcomes attempt required")
    require(not output.exists(), "append-only attempt already exists")
    return source, failed, output


def metadata(*, generation_executed):
    value = resume.provenance(generation_executed=generation_executed)
    value.update({"generation_outcome_policy": POLICY,
        "retained_generation_attempt": FAILED_RESUME, "retained_generation_qa_count": 50,
        "new_generation_qa_count_in_process": 50 if generation_executed else 0,
        "new_generation_datasets_in_process": ["acb_dev2"] if generation_executed else [],
        "all_100_generation_executed_in_this_process": False,
        "selective_retry_performed": False, "failures_repaired_or_filtered": False,
        "inference_provenance_scope":
            "ORIGINAL_2026_10_20_DETERMINISTIC_CHECKPOINT_RETAINED_2026_10_21_SAW50_AND_NEW_ACB50_OUTCOMES",
        "retained_source_attempt_runtime_event_log_available": False,
        "retained_source_isolation_evidence":
            "PINNED_ORIGINAL_GUARD_CONTROL_FLOW_AND_ZERO_GOLD_FAILURE_RECEIPT_NOT_COMPLETE_RUNTIME_EVENT_LOG"})
    return value


def outcome_counts(answers):
    return {"qa_count": len(answers), "terminal_outcomes": len(answers),
        "api_failures": sum(row.get("api_ok") is not True for row in answers),
        "parse_failures": sum(row.get("parse_ok") is False for row in answers),
        "parse_failures_after_api_success": sum(row.get("api_ok") is True and row.get("parse_ok") is False for row in answers),
        "api_and_parse_success_count": sum(row.get("api_ok") is True and row.get("parse_ok", True) is True for row in answers),
        "all_outcomes_retained": True}


def validate_outcomes(plans, answers):
    require(isinstance(answers, list) and len(answers) == len(plans) == 50
            and [row.get("qa_id") for row in answers] == [row["qa_id"] for row in plans],
            "all 50 terminal outcomes required in exact question order")
    common = {"qa_id", "plan_fingerprint", "generation_mode", "provider", "model", "api_ok",
              "answer_text", "used_evidence_labels", "copied_result"}
    for plan, row in zip(plans, answers):
        require(isinstance(row, dict) and row.get("plan_fingerprint") == plan["plan_fingerprint"]
                and type(row.get("api_ok")) is bool and isinstance(row.get("answer_text"), str)
                and isinstance(row.get("used_evidence_labels"), list)
                and all(isinstance(label, str) for label in row["used_evidence_labels"])
                and (row.get("model") is None or isinstance(row["model"], str)),
                "outcome schema/fingerprint differs from exact production output")
        if plan["status"] != "ready":
            require(set(row) == common and row["generation_mode"] == "deterministic_abstention"
                    and row["provider"] == "deterministic" and row["model"] is None and row["api_ok"] is True,
                    "non-ready outcome differs from frozen abstention schema")
        else:
            require(row["generation_mode"] == "llm" and row["provider"] == "google_gemini",
                    "ready plan requires frozen production outcome")
            if row["api_ok"] is False:
                require(set(row) == common | {"api_error"} and row["answer_text"] == ""
                        and row["used_evidence_labels"] == [] and row["copied_result"] is None,
                        "API failure schema differs from frozen output")
            elif row.get("parse_ok") is False:
                require(set(row) == common | {"parse_ok", "raw_content"}
                        and isinstance(row["raw_content"], str) and row["answer_text"] == ""
                        and row["used_evidence_labels"] == [] and row["copied_result"] is None,
                        "parse failure schema differs from frozen output")
            else:
                require(set(row) == common | {"parse_ok"} and row["parse_ok"] is True,
                        "parsed outcome schema differs from frozen output")
    return outcome_counts(answers)


def generation_identity(project, plans):
    root, pins = verify_frozen_package(project)
    with _frozen_imports(root, pins):
        modules = [importlib.import_module("finagent.verbalization." + name)
                   for name in ("production", "prompts", "diagnostics", "common")]
        return frozen_generation._identity(*modules, pins, plans)


def sealed_read(root, relative, seals, events, purpose):
    path = root / relative
    resolved = path.resolve()
    require(resolved.is_relative_to(root) and not path.is_symlink()
            and all(not part.casefold().startswith("qa_gold") and "fpt" not in part.casefold()
                    and part.casefold() != ".env" for part in resolved.parts), "forbidden reader path")
    value = path.read_bytes()
    seal = {"sha256": hashlib.sha256(value).hexdigest(), "size_bytes": len(value)}
    require(relative not in seals or seals[relative] == seal, "sealed source changed during verification")
    seals[relative] = seal
    events.append({"path": str(resolved), "access": "read", "purpose": purpose,
                   "phase": "EXPLICIT_PRE_GOLD_OUTCOME_SOURCE_READER", "before_guard_install": True})
    return value


def safe_pins(project, pins):
    require(isinstance(pins, dict) and pins, "source pins absent")
    for name in pins:
        path = Path(name)
        require(path.is_absolute() and all(not part.casefold().startswith("qa_gold")
                and "fpt" not in part.casefold() and part.casefold() != ".env" for part in path.parts),
                "forbidden source pin")
    return pins


def generation_bundle(project, root, dataset, plans, *, seals, events):
    prefix = dataset + "/generation/"
    directory = root / dataset / "generation"
    require(directory.is_dir() and {path.name for path in directory.iterdir()} == GENERATION_FILES,
            "exact six generation artifacts required")
    payloads = {name: sealed_read(root, prefix + name, seals, events, "retained_or_materialized_generation")
                for name in sorted(GENERATION_FILES)}
    manifest = json.loads(payloads["generation_manifest.json"])
    require(manifest.get("classification") == resume.LIVE_CLASSIFICATION
            and manifest.get("guard") == "DIAGNOSTIC_ONLY" and manifest.get("guard_can_gate_retry_repair") is False
            and manifest.get("contract") == "PRODUCTION_CELL18_NOT_ABLATION"
            and manifest.get("predictions_modified") is False and manifest.get("frozen_source_modified") is False
            and manifest.get("gold_files_opened_by_wrapper") is False
            and manifest.get("caller_access_guard_required") is True
            and manifest.get("automatic_release_authorized") is False,
            "generation contract/isolation changed")
    require(set(manifest.get("artifacts", {})) == GENERATION_FILES - {"generation_manifest.json"},
            "generation artifact manifest incomplete")
    for name, expected in manifest["artifacts"].items():
        require(seals[prefix + name]["sha256"] == expected, "generation artifact differs from original manifest pin")
    require(manifest.get("final_answers_sha256") == manifest["artifacts"]["final_answers.jsonl"],
            "final answer pin inconsistent")
    identity = generation_identity(project, plans)
    require(all(manifest.get(key) == expected for key, expected in identity.items()),
            "generation frozen code/protocol/prompt/plan identity drift")
    answers = [json.loads(line) for line in payloads["final_answers.jsonl"].decode("utf-8").splitlines() if line.strip()]
    counts = validate_outcomes(plans, answers)
    runtime, access, status = [json.loads(payloads[name]) for name in (
        "generation_runtime.json", "generation_access_log.json", "generation_status.json")]
    require(access.get("gold_files_opened_by_wrapper") is False and access.get("secret_value_logged") is False
            and access.get("predictions_modified") is False and access.get("caller_access_guard_required") is True,
            "generation access declarations differ")
    require(status.get("qa_count") == 50 and manifest.get("qa_count") == manifest.get("generated_answer_count") == 50
            and isinstance(runtime.get("calls"), list) and type(manifest.get("gemini_network_calls")) is int
            and manifest["gemini_network_calls"] == len(runtime["calls"])
            and manifest.get("actual_model_versions") == runtime.get("actual_model_versions")
            and type(runtime.get("network_budget_exhausted")) is bool
            and manifest.get("network_budget_exhausted") == runtime["network_budget_exhausted"],
            "generation runtime/count declarations inconsistent")
    diagnostics = json.loads(payloads["verbalization_guard_diagnostic.json"])
    require(isinstance(diagnostics, list) and [row.get("qa_id") for row in diagnostics] == [row["qa_id"] for row in plans],
            "generation diagnostic outcome matrix differs")
    complete = counts["api_and_parse_success_count"] == 50 and not runtime["network_budget_exhausted"]
    require(manifest.get("gemini_generation_complete") is complete
            and manifest.get("status") == ("GENERATION_COMPLETE" if complete else "GENERATION_INCOMPLETE"),
            "generation success flag does not describe actual outcomes")
    return {"manifest": manifest, "answers": answers, "counts": counts}


def verify_failed_resume(project, source, failed, verified):
    require(not any((failed / name).exists() for name in ("prediction_lock.json", "access_log.json", "evaluation", "report.md"))
            and not (failed / "acb_dev2/generation").exists(), "source attempt is not the accepted failed partial resume")
    seals, events = {}, []
    prereg = json.loads(sealed_read(failed, "preregistration.json", seals, events, "failed_resume_preregistration"))
    original = verified["preregistration"]
    for name in ("policy", "dataset_configs", "recorded_parity_inputs"):
        require(prereg.get(name) == original[name], "failed resume preregistered identity changed")
    require(prereg.get("stage") == "PRE_GOLD" and prereg.get("classification") == resume.CLASSIFICATION
            and Path(prereg.get("source_attempt", "")).resolve() == source
            and prereg.get("resumed_from_same_fresh_attempt") is True
            and prereg.get("embeddings_executed_in_resume_process") is False
            and prereg.get("cached_historical_final_predictions_used") is False
            and prereg.get("gold_content_reads") == prereg.get("fpt_content_reads") == 0,
            "failed resume provenance/isolation changed")
    for group in ("implementation_pins", "dependency_pins"):
        require(all(prereg.get(group, {}).get(name) == expected for name, expected in original[group].items()),
                "original expected pins changed")
        safe_pins(project, prereg[group])
    for path in (Path(resume.__file__).resolve(), Path(resume.__file__).with_name("verify_live_baseline_checkpoint_r5.py").resolve()):
        require(prereg["implementation_pins"].get(str(path)) == digest(path), "original resume helper implementation unpinned/drifted")
    resume.live_baseline.verify_pins(resume.merge_pins(prereg["implementation_pins"], prereg["dependency_pins"]))
    for name, hash_key in (("checkpoint_receipt.json", "checkpoint_receipt_sha256"),
                           ("checkpoint_reader_events.json", "checkpoint_reader_events_sha256")):
        value = sealed_read(failed, name, seals, events, "failed_resume_checkpoint_receipt")
        require(seals[name]["sha256"] == prereg.get(hash_key), "failed resume checkpoint receipt drift")
        if name == "checkpoint_receipt.json":
            receipt = json.loads(value)
            require(receipt.get("status") == "CHECKPOINT_VALIDATED_FOR_RESUMPTION"
                    and receipt.get("checkpoint_files") == verified["receipt"]["checkpoint_files"]
                    and Path(receipt.get("source_attempt", "")).resolve() == source,
                    "failed resume checkpoint seal/source identity differs")
    for name, expected in verified["receipt"]["checkpoint_files"].items():
        sealed_read(failed, name, seals, events, "failed_resume_copied_deterministic_checkpoint")
        require(seals[name] == expected, "failed resume deterministic copy differs")
    failure = json.loads(sealed_read(failed, "failure.json", seals, events, "preserved_failed_resume_failure_receipt"))
    require(failure.get("status") == "INCOMPLETE_NOT_SCORED" and failure.get("gold_reads_before_lock") == 0
            and failure.get("denied") == [] and failure.get("secret_value_persisted") is False
            and failure.get("classification") == resume.CLASSIFICATION,
            "failed resume failure receipt isolation invalid")
    generated = generation_bundle(project, failed, "sawaco_dev", verified["inputs"]["sawaco_dev"]["structured_plans"],
                                  seals=seals, events=events)
    require(generated["counts"]["api_failures"] == 0 and generated["counts"]["parse_failures"] == 2
            and generated["manifest"]["gemini_generation_complete"] is False,
            "retained SAW outcomes differ from the human-approved observed bundle")
    pins = {str(failed / name): pin["sha256"] for name, pin in seals.items()}
    receipt = {"schema_version": "retained_same_fresh_generation_verification_r5_v1",
        "status": "RETAINED_GENERATION_VERIFIED_PRE_GOLD", "source_attempt": str(failed),
        "sealed_at": resume.live_baseline.now(), "source_files": seals,
        "seal_scope": "SEALED_NOW_MANIFEST_ARTIFACT_PINS_CHECKED_NOT_A_RECONSTRUCTED_RUNTIME_EVENT_LOG",
        "source_failure_receipt_preserved": True, "source_failure_not_promoted_to_pass": True,
        "source_generation_manifest_preserved": True, "source_generation_success": False,
        "source_gold_reads_declared_in_failure_receipt": 0,
        "source_denied_events_declared_in_failure_receipt": [], "original_complete_runtime_eventlog_available": False,
        "generation_artifact_hashes_match_original_manifest": True,
        "generation_outcomes": generated["counts"], "gold_content_reads_observed_by_reader": 0,
        "external_network_calls": 0}
    return {"preregistration": prereg, "receipt": receipt, "pins": pins,
            "events": events, "generation": generated}


def project_outcomes(data, answers):
    validate_outcomes(data["structured_plans"], answers)
    indexes = {name: {row["qa_id"]: row for row in data[name]} for name in (
        "structure_candidates", "raw_top5", "atomic_rankings")}
    result = []
    for plan, answer in zip(data["structured_plans"], answers):
        identifier = plan["qa_id"]
        row = resume.project_saved_record(plan, answer, indexes["structure_candidates"][identifier],
            {"raw_top5.jsonl": indexes["raw_top5"][identifier], "atomic_rankings.jsonl": indexes["atomic_rankings"][identifier]})
        row["reused_projection_adapter_classification"] = row["projection_classification"]
        row["projection_classification"] = resume.PROJECTION_COMPATIBILITY
        result.append(row)
    return result


def copy_retained_generation(failed, output, receipt, events):
    for name in sorted(GENERATION_FILES):
        relative = "sawaco_dev/generation/" + name
        value = (failed / relative).read_bytes()
        events.append({"path": str(failed / relative), "access": "read", "purpose": "byte_exact_retained_generation_copy",
                       "before_guard_install": True})
        pin = receipt["source_files"][relative]
        require(hashlib.sha256(value).hexdigest() == pin["sha256"] and len(value) == pin["size_bytes"],
                "retained generation drift before copy")
        target = output / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as handle:
            handle.write(value)


def write_context(output):
    text = f"""# Thu Đủ Outcomes Trước Gold

Người dùng đã phê duyệt: "{APPROVAL_TEXT}". Chính sách bổ sung là `{POLICY}`.
Đây là thay đổi điều kiện thu kết quả trước Gold, không thay đổi thuật toán.
Giữ nguyên attempt cũ, failure receipt và manifest GENERATION_INCOMPLETE.

Embeddings/deterministic checkpoint thuộc lần fresh cùng tác vụ ngày 2026-10-20.
Tiến trình này không chạy embeddings. Giữ nguyên byte 50 outcomes SAW đã chạy
ngày 2026-10-21, bao gồm hai parse failures; không gọi lại SAW. Chỉ chạy mới
50 outcomes ACB bằng cell18 frozen, giữ cả API/parse failures. Không sửa JSON,
repair, retry chọn lọc hoặc bỏ câu lỗi. Retry/fallback bên trong cell18 vẫn nguyên.
Không tuyên bố cả 100 generation được chạy mới trong tiến trình này.

`generation_outcomes_materialized=true` nghĩa là đủ 100 terminal outcomes.
`all_generation_successful` và `gemini_generation_complete` mô tả thành công
thực tế; có lỗi thì false. Joint prediction lock không có nghĩa generation
thành công toàn bộ. Failures vẫn là nonanswers/failures trong mẫu số 50/100.
Preregistration mô tả mục tiêu collection; receipt và joint lock ghi kết quả thực.

`prediction_runtime.json` giữ nguyên byte và cờ fresh chỉ thuộc lần 2026-10-20.
`fresh_live_baseline=true` và projection compatibility chứa chữ FRESH chỉ mô tả
baseline fresh ban đầu cùng tác vụ; không phải bằng chứng embeddings mới ngày 21.
Đọc báo cáo evaluator nguyên bản phải kèm phụ lục này; semantic accuracy vẫn chờ
review độc lập, không suy ra từ API/parse flags.

Thiếu event log gốc và checkpoint hashes-at-write của lần 20/10. Failure receipt
của resume trước khai báo Gold0/denied[] nhưng không phải event log runtime đầy đủ.
Seal mới là hash kiểm tra hiện tại; generation artifact pins trong manifest cũ
được kiểm tra riêng. Không tái tạo hoặc bịa sự kiện. Reader ledger chỉ ghi các
đọc checkpoint/generation được quan sát; không là audit toàn hệ điều hành.
Không đọc Gold/FPT hoặc chạy evaluator trong script này.
`network_calls` chỉ đếm external/API, không phải tổng sự kiện socket;
probe runtime cục bộ có ledger tại checkpoint_receipt.json#/runtime_bootstrap.
"""
    for name in ("README.md", "context_addendum.md"):
        with (output / name).open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(text)


def run(source_attempt, failed_resume_attempt, output, *, preflight=False):
    source, failed, output = boundary(source_attempt, failed_resume_attempt, output)
    project, started, guard, generation_started, stage = OWN.parent, time.perf_counter(), None, False, "VERIFY_CHECKPOINT"
    output.mkdir()
    try:
        verified = resume.validate_checkpoint_result(resume.verify_checkpoint(project, source), source)
        stage = "VERIFY_RETAINED_GENERATION"
        retained = verify_failed_resume(project, source, failed, verified)
        original = verified["preregistration"]
        events = deepcopy(verified["events"]) + retained["events"]
        approval = {"schema_version": SCHEMA, "status": POLICY, "approval_text": APPROVAL_TEXT,
            "recorded_at": resume.live_baseline.now(), "original_user_message_timestamp": "UNKNOWN",
            "recorded_at_is_execution_time_not_original_user_message_time": True,
            "approved_before_gold": True, "gold_content_reads_before_approval_recording": 0,
            "evaluation_executed_before_approval_recording": False, "approval_scope":
                "RETAIN_SAW50_FAILURES_AND_COLLECT_ACB50_WITHOUT_SELECTIVE_RETRY_OR_REPAIR"}
        addendum = {"schema_version": SCHEMA, "status": POLICY, "generation_outcomes_materialized": True,
            "success_not_required": True, "scientific_algorithms_changed": False, "added_before_generation": True,
            "collection_claim_scope": "TARGET_COLLECTION_PROTOCOL_ACTUAL_RESULT_RECORDED_IN_JOINT_LOCK"}
        for name, value in (("checkpoint_receipt.json", verified["receipt"]),
                            ("retained_generation_receipt.json", retained["receipt"]),
                            ("outcome_approval_receipt.json", approval)):
            write_json(output / name, value)
        if not preflight:
            resume.copy_checkpoint(source, output, verified["receipt"], events)
            copy_retained_generation(failed, output, retained["receipt"], events)
            for dataset in resume.DATASETS:
                write_json(output / dataset / "resume_provenance.json", {
                    **metadata(generation_executed=True), "dataset": dataset,
                    "generation_in_this_process": dataset == "acb_dev2",
                    "retained_generation_byte_exact": dataset == "sawaco_dev",
                    "original_prediction_runtime_preserved_byte_exact": True})
        write_json(output / "checkpoint_reader_events.json", {"events": events,
            "original_runtime_events_reconstructed": False, "events_are_observed_explicit_reader_calls": True})
        write_context(output)
        document = OWN / "docs/live_baseline_r5_outcome_addendum_20261021.md"
        require(document.is_file(), "approved outcome addendum document absent")
        addendum.update({"approval_document_path": str(document), "approval_document_sha256": digest(document)})
        implementations = resume.merge_pins(original["implementation_pins"],
            retained["preregistration"]["implementation_pins"], resume.resume_implementation_pins(),
            {str(Path(__file__).resolve()): digest(__file__)})
        dependencies = resume.merge_pins(original["dependency_pins"], verified["pins"],
            retained["preregistration"]["dependency_pins"], retained["pins"], {str(document): digest(document)})
        output_pins = {str(path): digest(path) for path in output.rglob("*") if path.is_file()}
        dependencies = resume.merge_pins(dependencies, output_pins)
        all_pins = resume.merge_pins(implementations, dependencies)
        resume.live_baseline.verify_pins(all_pins)
        prereg = {**deepcopy(original), **metadata(generation_executed=not preflight),
            "timestamp": resume.live_baseline.now(), "original_preregistration_timestamp": original["timestamp"],
            "source_attempt": str(source), "retained_generation_source_attempt": str(failed),
            "implementation_pins": implementations, "dependency_pins": dependencies,
            "original_implementation_pins": deepcopy(original["implementation_pins"]),
            "original_dependency_pins": deepcopy(original["dependency_pins"]),
            "outcome_collection_addendum": addendum,
            "outcome_approval_receipt_sha256": digest(output / "outcome_approval_receipt.json"),
            "checkpoint_receipt_sha256": digest(output / "checkpoint_receipt.json"),
            "retained_generation_receipt_sha256": digest(output / "retained_generation_receipt.json"),
            "checkpoint_reader_events_sha256": digest(output / "checkpoint_reader_events.json"),
            "gold_content_reads": 0, "fpt_content_reads": 0, "secret_value_persisted": False,
            "cached_prediction_inputs": False, "cached_same_fresh_task_deterministic_checkpoint_used": True,
            "preflight_only": preflight}
        if not preflight:
            packages = resume.runtime_versions()
            resume.live_baseline.verify_runtime_versions(packages)
            prereg["resume_runtime_packages"] = packages
            secret = resume.live_baseline.load_secret()
            prereg["secret_present"] = True
        write_json(output / "preregistration.json", prereg)
        all_pins[str(output / "preregistration.json")] = digest(output / "preregistration.json")
        if preflight:
            write_json(output / "preflight.json", {"status": "PREFLIGHT_ONLY_NOT_INFERENCE",
                "external_network_calls": 0, "new_generation_calls": 0, "secret_loaded": False,
                "retained_generation_outcomes_verified": 50, "gold_content_reads": 0})
            return {"status": "PREFLIGHT_ONLY_NOT_INFERENCE", "output": str(output)}
        stage = "BOOTSTRAP_RUNTIME"
        resume.live_baseline.configure_runtime(project)
        golds = [(project / config["gold_path"]).resolve() for config in original["dataset_configs"].values()]
        guard = resume.live_baseline.LiveBaselineGuard(project, all_pins, output, golds)
        guard.install()
        stage = "ACB_GENERATION"
        generation_started = True
        guard.generation_enabled = True
        try:
            generated = generate_frozen_plans(verified["inputs"]["acb_dev2"]["structured_plans"],
                output / "acb_dev2/generation", project_root=project, api_key=secret)
        finally:
            guard.generation_enabled = False
        del secret
        validate_outcomes(verified["inputs"]["acb_dev2"]["structured_plans"], generated["answers"])
        materialized = generation_bundle(project, output, "acb_dev2", verified["inputs"]["acb_dev2"]["structured_plans"],
                                        seals={}, events=[])
        require(materialized["answers"] == generated["answers"] and materialized["manifest"] == generated["manifest"],
                "returned outcomes differ from persisted production bundle")
        datasets = {"sawaco_dev": retained["generation"], "acb_dev2": materialized}
        stage = "PROJECT_ALL_OUTCOMES"
        items = []
        for dataset, bundle in datasets.items():
            directory, data = output / dataset, verified["inputs"][dataset]
            write_jsonl(directory / "predictions.jsonl", project_outcomes(data, bundle["answers"]))
            items.append({"dataset": dataset, "arm": "full_v1_live", "qa_count": 50, "qa_ids": data["qa_ids"],
                "path": str(directory / "predictions.jsonl"), "sha256": digest(directory / "predictions.jsonl"),
                "runtime_path": str(directory / "prediction_runtime.json"),
                "runtime_sha256": digest(directory / "prediction_runtime.json")})
        resume.live_baseline.validate_matrix(items)
        complete = all(bundle["manifest"]["gemini_generation_complete"] for bundle in datasets.values())
        successful = all(bundle["counts"]["api_and_parse_success_count"] == 50 for bundle in datasets.values())
        per_dataset = {dataset: bundle["counts"] for dataset, bundle in datasets.items()}
        outcome_receipt = {**metadata(generation_executed=True), **addendum,
            "schema_version": SCHEMA, "status": POLICY, "qa_count": 100, "terminal_outcomes": 100,
            "generation_outcomes_materialized": True, "collection_claim_scope": "OBSERVED_JOINT_100_TERMINAL_OUTCOMES",
            "gemini_generation_complete": complete, "all_generation_successful": successful,
            "per_dataset_counts": per_dataset, "approval_receipt_sha256": digest(output / "outcome_approval_receipt.json"),
            "outcomes_collected_before_gold": True, "gold_content_reads": 0, "fpt_content_reads": 0,
            "selective_retry_performed": False, "scientific_algorithms_changed": False,
            "retained_generation_qa_count": 50, "new_generation_qa_count_in_process": 50}
        write_json(output / "outcome_collection_receipt.json", outcome_receipt)
        stage = "VERIFY_PRE_LOCK_PINS"
        resume.live_baseline.verify_pins(all_pins, guard)
        require(guard.gold_reads_before_lock == 0 and guard.denied == [], "joint isolation gate failed")
        artifacts = {path.relative_to(output).as_posix(): {"sha256": digest(path), "size_bytes": path.stat().st_size}
                     for path in sorted(output.rglob("*")) if path.is_file()}
        generation_receipts = {dataset: {key: bundle["manifest"][key] for key in (
            "status", "gemini_generation_complete", "gemini_network_calls", "actual_model_versions")}
            for dataset, bundle in datasets.items()}
        write_json(output / "access_log.json", {**metadata(generation_executed=True),
            "events": guard.events, "checkpoint_reader_events": events, "denied": guard.denied,
            "denied_events": guard.denied, "network_events": guard.network_events,
            "network_calls": materialized["manifest"]["gemini_network_calls"],
            "retained_generation_network_calls_not_executed_in_process": retained["generation"]["manifest"]["gemini_network_calls"],
            "actual_model_versions": sorted({version for bundle in datasets.values() for version in bundle["manifest"]["actual_model_versions"]}),
            "generation_receipts": generation_receipts, "gold_content_reads": 0, "gold_reads_before_lock": 0,
            "fpt_content_reads": 0, "old_predictions_used_for_inference": False, "secret_value_persisted": False,
            "generation_outcomes_materialized": True, "all_generation_successful": successful,
            "gemini_generation_complete": complete, "per_dataset_counts": per_dataset,
            "limitation": "Closed Python flow plus explicit checkpoint/generation readers; no complete earlier runtime event log."})
        write_json(output / "prediction_lock.json", {**metadata(generation_executed=True),
            "status": "PREDICTIONS_LOCKED", "PREDICTIONS_LOCKED": True, "timestamp": resume.live_baseline.now(),
            "qa_count": 100, "terminal_outcomes": 100, "gold_reads_before_lock": 0, "predictions": items,
            "preregistration_sha256": digest(output / "preregistration.json"),
            "access_log_sha256": digest(output / "access_log.json"), "attempt_artifacts": artifacts,
            "outcome_collection_receipt_sha256": digest(output / "outcome_collection_receipt.json"),
            "generation_outcomes_materialized": True, "all_generation_successful": successful,
            "gemini_generation_complete": complete, "per_dataset_counts": per_dataset,
            "elapsed_seconds": time.perf_counter() - started, "production_release_approved": False})
        guard.predictions_locked = True
        return {"status": "PREDICTIONS_LOCKED_NOT_EVALUATED", "qa_count": 100,
                "generation_outcomes_materialized": True, "gemini_generation_complete": complete, "output": str(output)}
    except Exception as error:
        if guard:
            guard.generation_enabled = False
        write_json(output / "failure.json", {**metadata(generation_executed=generation_started),
            "status": "INCOMPLETE_NOT_SCORED", "stage": stage, "error_type": type(error).__name__,
            "exception_message_persisted": False, "gold_reads_before_lock": guard.gold_reads_before_lock if guard else 0,
            "denied": guard.denied if guard else [], "secret_value_persisted": False,
            "elapsed_seconds": time.perf_counter() - started})
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-attempt", type=Path, required=True)
    parser.add_argument("--failed-resume-attempt", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--preflight", action="store_true")
    args = parser.parse_args()
    try:
        result = run(args.source_attempt, args.failed_resume_attempt, args.output, preflight=args.preflight)
    except Exception as error:
        print(json.dumps({"status": "INCOMPLETE_NOT_SCORED", "error_type": type(error).__name__,
                          "exception_message_persisted": False}), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
