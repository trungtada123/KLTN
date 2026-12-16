"""Post-lock operational error replay, without Gold, inference retry or API calls."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import sys

OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))

from finagent_v11.intent_r4 import intent_request, parse_intent_r4
from finagent_v11.linked_engine_r4 import render_linked
from finagent_v11.metric_linking import build_link_request, validate_link_response
from finagent_v11.models import Fact, QuerySpec
from finagent_v11.storage import DevelopmentAccessGuard, digest, read_json, read_jsonl, write_json
from finagent_v11.structured_cloud_r4 import canonical_hash

CLASSIFICATION = "POST_LOCK_OPERATIONAL_DIAGNOSTIC_NOT_ACCURACY_REEVALUATION"


def _load_evaluator():
    path = OWN / "scripts/evaluate_capability_r4.py"
    spec = importlib.util.spec_from_file_location("_r4_diagnostic_evaluator_barrier", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def verify_postlock(project, output):
    evaluator = _load_evaluator()
    project, output = Path(project).resolve(), evaluator.boundary(output)
    if (output / "failure.json").exists() or not (output / "evaluation/summary.json").is_file():
        raise ValueError("diagnostic requires a completed, nonfailed evaluation")
    prereg = read_json(output / "preregistration.json")
    lock = read_json(output / "prediction_lock.json")
    access = read_json(output / "access_log.json")
    report_manifest = read_json(output / "report_manifest.json")
    if (lock.get("PREDICTIONS_LOCKED") is not True or lock.get("gold_reads_before_lock") != 0
            or digest(output / "preregistration.json") != lock.get("preregistration_sha256")
            or digest(output / "access_log.json") != lock.get("access_log_sha256")
            or report_manifest.get("prediction_lock_sha256") != digest(output / "prediction_lock.json")
            or report_manifest.get("preregistration_sha256") != digest(output / "preregistration.json")
            or report_manifest.get("classification") != "POST_LOCK_EVALUATION_ADDENDUM_NOT_PRODUCTION_ACCEPTANCE"
            or "evaluation/summary.json" not in report_manifest.get("artifacts", {})
            or access.get("gold_content_reads") != 0 or access.get("fpt_content_reads", 0) != 0
            or access.get("denied_events") not in (None, [])):
        raise ValueError("global lock/evaluation receipt/isolation drift")
    evaluator.validate_matrix(lock, prereg["policy"])
    if prereg["policy"] != read_json(OWN / "configs/capability_r4.json"):
        raise ValueError("R4 policy drift")
    datasets = read_json(OWN / "configs/datasets.json")["datasets"]
    golds = {project / datasets[name]["gold_path"] for name in evaluator.DATASETS}
    reserved = {Path(path) for path in DevelopmentAccessGuard(project, []).reserved}
    implementation = evaluator.verify_pins(prereg["implementation_pins"], golds | reserved)
    dependencies = evaluator.verify_pins(prereg["dependency_pins"], golds | reserved)
    sidecars = lock.get("attempt_artifacts")
    if not isinstance(sidecars, dict) or not sidecars:
        raise ValueError("missing original locked sidecars")
    for name, pin in sidecars.items():
        path = (output / name).resolve()
        if (not path.is_relative_to(output) or digest(path) != pin["sha256"]
                or path.stat().st_size != pin["size_bytes"]):
            raise ValueError("original prediction sidecar drift/escape")
    questions, rows, catalogs = {}, {}, {}
    for dataset in evaluator.DATASETS:
        path = project / datasets[dataset]["questions_path"]
        if path.resolve() not in dependencies or digest(path) != datasets[dataset]["questions_sha256"]:
            raise ValueError("unregistered/drifted inference questions")
        questions[dataset] = read_jsonl(path)
        evaluator.validate_questions(questions[dataset])
    for item in lock["predictions"]:
        dataset, arm = item["dataset"], item["arm"]
        path = Path(item["path"]).resolve()
        if (path != output / dataset / (arm + ".jsonl") or digest(path) != item["sha256"]
                or path.relative_to(output).as_posix() not in sidecars):
            raise ValueError("locked prediction path/hash drift")
        records = read_jsonl(path)
        expected = questions[dataset]
        if (len(records) != 50 or [r.get("qa_id") for r in records] != [r["qa_id"] for r in expected]
                or any(r.get("question") != q["question"] for r, q in zip(records, expected))):
            raise ValueError("prediction question/ID/order drift")
        rows[(dataset, arm)] = records
        if arm in evaluator.NEW_ARMS:
            facts_path = Path(item["facts_path"]).resolve()
            if facts_path not in dependencies:
                raise ValueError("replay fact catalog is not pinned")
            # Metadata/values remain exactly from the already pinned source-only catalog.
            # Do not invoke ingestion or a loader that could follow arbitrary source paths.
            facts = [Fact.from_dict(record) for record in read_jsonl(facts_path)]
            by_id = {fact.fact_id: fact for fact in facts}
            if len(by_id) != len(facts) or len({fact.source_document_id for fact in facts}) > 1:
                raise ValueError("replay catalog identity collision")
            catalogs[(dataset, arm)] = by_id
    return {"project": project, "output": output, "preregistration": prereg,
            "lock": lock, "rows": rows, "questions": questions, "catalogs": catalogs,
            "allowed": set(implementation) | set(dependencies), "golds": golds,
            "evaluator": evaluator}


def load_receipts(output, locked_sidecars):
    requests, calls = {}, {}
    for name in sorted(locked_sidecars):
        path = output / name
        if path.parent != output / "cloud":
            continue
        if path.name.startswith("request_") and path.suffix == ".json":
            receipt = read_json(path)
            index = receipt.get("request_index")
            if type(index) is not int or index in requests:
                raise ValueError("duplicate/invalid request receipt identity")
            requests[index] = receipt
        elif path.name.startswith("call_") and path.suffix == ".json":
            call = read_json(path)
            calls.setdefault(call.get("request_index"), []).append(call)
    return requests, calls


def matching_requests(request, model, requests):
    body = {"stage": request["stage"], "model": model, "system_prompt": request["system_prompt"],
            "user_prompt": request["user_prompt"], "response_schema": request["response_schema"],
            "temperature": 0, "max_output_tokens": 8192}
    expected = {"stage": request["stage"], "requested_model": model,
                "request_sha256": canonical_hash(body),
                "system_prompt_sha256": canonical_hash(request["system_prompt"]),
                "schema_sha256": canonical_hash(request["response_schema"]),
                "user_prompt_sha256": canonical_hash(request["user_prompt"])}
    return [index for index, receipt in sorted(requests.items())
            if all(receipt.get(key) == value for key, value in expected.items())]


def resolve_cached_request(index, requests):
    visited = set()
    while True:
        if index in visited or index not in requests:
            raise ValueError("cache receipt reference missing or cyclic")
        visited.add(index)
        receipt = requests[index]
        if receipt.get("status") != "EXACT_REQUEST_CACHE_HIT":
            return index, receipt
        source = receipt.get("cache_source")
        if type(source) is not int or source not in requests:
            raise ValueError("invalid cached request reference")
        original = requests[source]
        for field in ("stage", "requested_model", "request_sha256", "system_prompt_sha256", "schema_sha256", "user_prompt_sha256"):
            if receipt.get(field) != original.get(field):
                raise ValueError("cache source request fingerprint mismatch")
        index = source


def provider_text(call):
    payload = call.get("provider_response")
    candidates = payload.get("candidates") if isinstance(payload, dict) else None
    if (not isinstance(candidates, list) or len(candidates) != 1 or not isinstance(candidates[0], dict)
            or candidates[0].get("finishReason") != "STOP"):
        raise ValueError("saved provider response is not complete")
    content = candidates[0].get("content")
    parts = content.get("parts") if isinstance(content, dict) else None
    if (not isinstance(parts, list) or any(not isinstance(part, dict)
            or ("text" in part and not isinstance(part["text"], str)) for part in parts)):
        raise ValueError("saved provider text parts invalid")
    text = "".join(part.get("text", "") for part in parts if not part.get("thought"))
    if not text or len(text) > 60000:
        raise ValueError("saved provider text missing or oversized")
    return text


def classify_request(index, requests, calls, replay):
    source_index, receipt = resolve_cached_request(index, requests)
    observed = calls.get(source_index, [])
    info = {"request_index": index, "source_request_index": source_index,
            "cache_reused": source_index != index, "request_status": receipt.get("status"),
            "observed_http_statuses": [call.get("http_status") for call in observed],
            "observed_transport_statuses": [call.get("status") for call in observed]}
    if not observed:
        return {**info, "classification": "UNKNOWN_NO_NETWORK_CALL_RECEIPT"}
    complete = [call for call in observed if call.get("status") == "COMPLETE_PENDING_VALIDATION"]
    if complete:
        if len(complete) != 1:
            return {**info, "classification": "UNKNOWN_MULTIPLE_COMPLETE_CALLS"}
        try:
            text = provider_text(complete[0])
        except ValueError as error:
            return {**info, "classification": "SAVED_PROVIDER_RESPONSE_INTEGRITY_FAILURE",
                    "application_error_type": type(error).__name__, "application_error": str(error)}
        try:
            result = replay(text)
        except ValueError as error:
            return {**info, "classification": "APPLICATION_VALIDATOR_REJECTED_REPRODUCED",
                    "application_error_type": type(error).__name__, "application_error": str(error)[:1000]}
        return {**info, "classification": "UNKNOWN_ORIGINAL_ERROR_NOT_REPRODUCED",
                "replay_status": result.get("status") if isinstance(result, dict) else "ACCEPTED_QUERY_SPEC"}
    statuses = {call.get("status") for call in observed}
    if statuses == {"HTTP_FAILURE"}:
        return {**info, "classification": "TRANSPORT_HTTP_FAILURE"}
    if statuses == {"TIMEOUT"}:
        return {**info, "classification": "TRANSPORT_TIMEOUT"}
    if "INVALID_RESPONSE" in statuses:
        return {**info, "classification": "TRANSPORT_INVALID_PROVIDER_RESPONSE"}
    if statuses.issubset({"TIMEOUT", "HTTP_FAILURE"}):
        return {**info, "classification": "TRANSPORT_MIXED_HTTP_TIMEOUT"}
    return {**info, "classification": "UNKNOWN_TRANSPORT_OUTCOME"}


def diagnose_error(prediction, question, by_id, model, requests, calls):
    stage = prediction.get("stage")
    base = {"qa_id": prediction["qa_id"], "stage": stage,
            "original_status": prediction.get("status"), "prediction_modified": False}
    try:
        if stage == "intent":
            request = intent_request(question)
            replay = lambda text: parse_intent_r4(text, question)
        elif stage == "metric_link":
            spec = QuerySpec.from_dict(prediction["query_spec"])
            if spec.question != question:
                raise ValueError("saved query spec question changed")
            retrieval = prediction["retrieval"]
            link_request = build_link_request(spec, retrieval, by_id)
            request = {"stage": "metric_link", "system_prompt": link_request["system_prompt"],
                       "user_prompt": json.dumps(link_request["payload"], ensure_ascii=False),
                       "response_schema": link_request["response_schema"]}
            def replay(text):
                proposal = validate_link_response(text, spec, retrieval, by_id)
                return render_linked(spec, proposal, retrieval, by_id=by_id)
        else:
            return {**base, "classification": "UNKNOWN_STAGE_OR_NARRATIVE_REQUEST_NOT_RECONSTRUCTED"}
    except ValueError as error:
        return {**base, "classification": "LOCAL_REQUEST_BUILD_REJECTED_REPRODUCED",
                "application_error_type": type(error).__name__, "application_error": str(error)[:1000]}
    except (KeyError, TypeError):
        return {**base, "classification": "UNKNOWN_INSUFFICIENT_SAVED_REPLAY_INPUT"}
    matches = matching_requests(request, model, requests)
    if not matches:
        return {**base, "classification": "UNKNOWN_NO_EXACT_REQUEST_FINGERPRINT_MATCH"}
    observations = [classify_request(index, requests, calls, replay) for index in matches]
    signatures = {(row["classification"], row.get("application_error_type"), row.get("application_error")) for row in observations}
    if len(signatures) != 1:
        return {**base, "classification": "UNKNOWN_MULTIPLE_MATCHING_REQUEST_OUTCOMES", "request_observations": observations}
    first = observations[0]
    return {**base, **{key: first[key] for key in ("classification", "application_error_type", "application_error") if key in first},
            "request_correspondence": "EXACT_SINGLE_REQUEST" if len(matches) == 1 else "IDENTICAL_REQUEST_FINGERPRINT_CONSENSUS_ONLY",
            "request_observations": observations}


def report_text(result):
    lines = ["# Diagnostic Lỗi Vận Hành R4", "", f"`{CLASSIFICATION}`", "",
             "Chỉ replay validator trên response đã lưu sau joint lock/evaluation. Không gọi API, không retry, "
             "không sửa predictions, không đọc Gold/FPT và không tạo metric accuracy mới.", "",
             "| Phân loại | Số prediction ERROR theo nhánh |", "|---|---:|"]
    lines += [f"| {name} | {count} |" for name, count in sorted(result["classification_counts"].items())]
    lines += ["", "Một intent/narrative dùng chung có thể tạo ERROR lặp ở bốn nhánh; "
              "không được coi số ERROR theo nhánh là số network requests độc lập. "
              "Schema/provenance validation không chứng minh semantic correctness.", "",
              "Narrative request không đủ input để reconstruct chính xác được ghi UNKNOWN, không đoán nguyên nhân. "
              "Nhiều request cùng fingerprint chỉ được tổng hợp khi replay có cùng classification và exception; "
              "không xác nhận correspondence riêng từng lần khi không có request index trong prediction.", "",
              "## Exception Đã Replay", ""]
    grouped = Counter((row.get("stage"), row.get("application_error_type"), row.get("application_error"))
                      for row in result["per_error"] if row.get("application_error"))
    lines += [f"- {count} prediction: `{stage}` / `{kind}` / `{message}`."
              for (stage, kind, message), count in grouped.most_common()]
    lines += ["", "Unknown được giữ nguyên là unknown. Đây là diagnostic vận hành, không phải semantic audit "
              "hoặc lý do sửa một prediction đã khóa. Addendum có manifest riêng, không thay report manifest gốc.", ""]
    return "\n".join(lines)


def run(project, output):
    barrier = verify_postlock(project, output)
    output = barrier["output"]
    destinations = [output / "evaluation" / ("failure_diagnostic" + suffix) for suffix in (".json", ".md", "_manifest.json")]
    if any(path.exists() for path in destinations):
        raise FileExistsError("operational diagnostic is append-only")
    evaluator = barrier["evaluator"]
    runner = evaluator._load_source_module(OWN / "scripts/run_capability_r2.py", "_r4_diagnostic_no_gold_guard")
    guard = runner.CapabilityGuard(barrier["project"], barrier["allowed"], output, barrier["golds"])
    guard.install()
    # Keep predictions_locked False: this process must never open any Gold file.
    requests, calls = load_receipts(output, barrier["lock"]["attempt_artifacts"])
    findings = []
    model = barrier["preregistration"]["policy"]["model"]
    for (dataset, arm), predictions in barrier["rows"].items():
        if arm not in evaluator.NEW_ARMS:
            continue
        for prediction, question in zip(predictions, barrier["questions"][dataset]):
            if prediction.get("status") != "ERROR":
                continue
            findings.append({"dataset": dataset, "arm": arm,
                             **diagnose_error(prediction, question["question"], barrier["catalogs"][(dataset, arm)],
                                              model, requests, calls)})
    result = {"classification": CLASSIFICATION, "timestamp": datetime.now(timezone.utc).isoformat(),
              "classification_counts": dict(Counter(row["classification"] for row in findings)),
              "prediction_error_count": len(findings),
              "unique_dataset_question_stage_error_count": len({(r["dataset"], r["qa_id"], r["stage"]) for r in findings}),
              "per_error": findings, "gold_content_reads": guard.gold_reads_before_lock,
              "fpt_content_reads": 0, "api_calls": 0, "prediction_modified": False,
              "semantic_accuracy": None, "new_accuracy_rubric": False,
              "automatic_release_authorized": False,
              "guard_limit": "Closed Python flow/audit hooks, not a hostile-code OS sandbox."}
    if guard.denied or guard.network_attempts or guard.gold_reads_before_lock:
        raise ValueError("operational diagnostic isolation failure")
    write_json(destinations[0], result)
    with destinations[1].open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(report_text(result))
    write_json(destinations[2], {"classification": CLASSIFICATION,
               "helper_sha256": digest(Path(__file__).resolve()),
               "prediction_lock_sha256": digest(output / "prediction_lock.json"),
               "original_report_manifest_sha256": digest(output / "report_manifest.json"),
               "artifacts": {path.name: digest(path) for path in destinations[:2]},
               "self_hash_design": "Separate addendum manifest, no self-reference or original manifest mutation.",
               "gold_content_reads": 0, "api_calls": 0, "semantic_accuracy": None})
    return {"status": CLASSIFICATION, "prediction_errors": len(findings), "gold_content_reads": 0, "api_calls": 0}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, default=OWN.parent)
    parser.add_argument("--output", type=Path, default=OWN / "runs/capability_r4")
    args = parser.parse_args()
    print(json.dumps(run(args.project_root, args.output), ensure_ascii=False, indent=2))
