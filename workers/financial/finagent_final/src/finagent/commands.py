"""Production/evaluation commands run in separate audited processes."""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path

from .config import configure_runtime
from .io.artifacts import ArtifactIO, IntegrityFailure, file_hash, verify_prediction_lock
from .pipeline import PACKAGE_ROOT, PROJECT_ROOT, read_config


def prediction_directory(dataset):
    return PACKAGE_ROOT / ("runs/dev_regression" if dataset == "dev" else "runs/acb_heldout/predictions")


def registered_predictions(directory):
    manifest = verify_prediction_lock(directory)
    root = Path(directory).resolve()
    allowed = {root / item["path"]: item["sha256"] for item in manifest["artifacts"]}
    allowed[root / "prediction_manifest.json"] = file_hash(root / "prediction_manifest.json")
    return manifest, allowed


def verbalize(dataset, output=None):
    configure_runtime(PACKAGE_ROOT)
    from .config.runtime import load_environment_secrets
    load_environment_secrets(PACKAGE_ROOT)
    from .config.integrity import verify_package_manifest
    verify_package_manifest(PACKAGE_ROOT)
    predictions = prediction_directory(dataset)
    manifest, allowed = registered_predictions(predictions)
    out = Path(output) if output else predictions.parent / "generation"
    io = ArtifactIO(PROJECT_ROOT, PACKAGE_ROOT, out, allowed, "production_verbalization")
    if any(out.iterdir()):
        raise IntegrityFailure("Generation output already exists; use a new immutable attempt")
    io.install_guard()
    plans = io.read_jsonl(predictions / "structured_answer_plans.jsonl")
    if len(plans) != manifest["qa_count"]:
        raise IntegrityFailure("Incomplete production plans")
    from .verbalization.production import ProductionVerbalizer
    client = ProductionVerbalizer()
    class Transport:
        calls = 0
        def get(self, *args, **kwargs):
            self.calls += 1
            return client.transport.get(*args, **kwargs)
        def post(self, *args, **kwargs):
            self.calls += 1
            return client.transport.post(*args, **kwargs)
    if client.api_key:
        base = client.transport
        transport = Transport()
        # Keep the historical requests call shapes; only observe total network calls.
        transport.get = lambda *args, **kwargs: observed_call(base.get, transport, *args, **kwargs)
        transport.post = lambda *args, **kwargs: observed_call(base.post, transport, *args, **kwargs)
        client.transport = transport
    metadata = client.prepare()
    io.write_json("generation_status.json", {**metadata, "qa_count": len(plans), "prediction_manifest_sha256": allowed[predictions / "prediction_manifest.json"],
                  "gold_content_reads": 0, "gemini_generation_complete": False})
    if not client.ready:
        print(metadata["status"], flush=True)
        return {"gemini_generation_complete": False, "status": metadata["status"]}
    answers = client.generate(plans)
    io.write_jsonl("final_answers.jsonl", answers)
    # The historical verbalization guard runs only after persisted generation; diagnostic, never gate/repair.
    from .verbalization.diagnostics import diagnose_answers
    io.write_json("verbalization_guard_diagnostic.json", diagnose_answers(plans, answers))
    complete = len(answers) == len(plans) and all(row.get("api_ok") and row.get("parse_ok", True) for row in answers)
    record = {"status": "GENERATION_COMPLETE" if complete else "GENERATION_INCOMPLETE", "gemini_generation_complete": complete,
              "qa_count": len(answers), "gemini_network_calls": getattr(client.transport, "calls", 0),
              "guard": "DIAGNOSTIC_ONLY", "predictions_modified": False, "gold_content_reads": 0,
              "final_answers_sha256": file_hash(out / "final_answers.jsonl"),
              "prediction_manifest_sha256": allowed[predictions / "prediction_manifest.json"]}
    io.write_json("generation_manifest.json", record)
    io.write_json("generation_access_log.json", {"events": io.audit, "gold_content_reads": 0})
    print(record["status"], flush=True)
    return record


def observed_call(function, transport, *args, **kwargs):
    transport.calls += 1
    return function(*args, **kwargs)


def evaluate(dataset, output=None):
    configure_runtime(PACKAGE_ROOT)
    from .config.runtime import load_environment_secrets
    load_environment_secrets(PACKAGE_ROOT)
    from .config.integrity import verify_package_manifest
    verify_package_manifest(PACKAGE_ROOT)
    predictions = prediction_directory(dataset)
    manifest, allowed = registered_predictions(predictions)
    out = Path(output) if output else predictions.parent / "evaluation"
    if dataset == "dev":
        out = Path(output) if output else PACKAGE_ROOT / "runs/dev_evaluation"
    generation_dir = predictions.parent / "generation"
    generation_manifest_path = generation_dir / "generation_manifest.json"
    generation_ready = False
    if generation_manifest_path.is_file():
        generation = json.loads(generation_manifest_path.read_bytes())
        final_path = generation_dir / "final_answers.jsonl"
        if generation.get("gemini_generation_complete") is True and generation.get("prediction_manifest_sha256") == allowed[predictions / "prediction_manifest.json"]:
            if file_hash(final_path) != generation["final_answers_sha256"]:
                raise IntegrityFailure("Locked production answer drift")
            allowed[final_path] = generation["final_answers_sha256"]
            allowed[generation_manifest_path] = file_hash(generation_manifest_path)
            generation_ready = True
    io = ArtifactIO(PROJECT_ROOT, PACKAGE_ROOT, out, allowed, "heldout_evaluation" if dataset == "acb" else "dev_evaluation")
    if any(out.iterdir()):
        raise IntegrityFailure("Evaluation output already exists; immutable results must not be overwritten")
    io.install_guard()
    tables = io.read_json(predictions / "upstream/tables_reconstructed.json")["tables"]
    chunks = io.read_jsonl(predictions / "upstream/chunks_c1.jsonl")
    registry = io.read_jsonl(predictions / "upstream/source_registry.jsonl")
    final_answers = io.read_jsonl(generation_dir / "final_answers.jsonl") if generation_ready else None
    from .evaluation import evaluate_layers, evaluate_heldout
    try:
        if dataset == "acb":
            contract = read_config("heldout_input_contract.json")
            gold_path = PROJECT_ROOT / contract["gold_path"]
            result = evaluate_heldout(io, predictions, gold_path, contract["gold_sha256"], tables, chunks, registry,
                                      final_answers=final_answers,
                                      candidate_filename="structure_candidates.jsonl")
            gold_ok = file_hash(gold_path) == contract["gold_sha256"]
        else:
            gold_path = PROJECT_ROOT / "landingai_parser/QA/qa_gold.jsonl"
            # DEV Gold is evaluation-only and opened after all fresh predictions are locked.
            io.allowed_inputs[gold_path] = None
            gold_rows = io.read_jsonl(gold_path)
            from .evaluation.calculation import (gold_operation, gold_evidence_ids_from_trace, gold_role_map, expected_result_from_trace)
            trace_path = PROJECT_ROOT / "landingai_parser/phase8/evidence/calculation_traces.jsonl"
            io.allowed_inputs[trace_path] = "4e78f17843292203d5a9fe629007ffabc09f83d4e9dc953b179198b7e14b7d55"
            reference_traces = io.read_jsonl(trace_path)
            gold_by_qa = {row["id"]: row for row in gold_rows}
            gold_specs = {}
            for trace in reference_traces:
                qa_id = trace["qa_id"]
                operation = gold_operation(qa_id, trace, gold_by_qa)
                gold_specs[qa_id] = {"gold_operation": operation,
                    "gold_evidence_ids": gold_evidence_ids_from_trace(trace),
                    "gold_role_map": gold_role_map(trace, operation),
                    "expected_result": expected_result_from_trace(qa_id, trace, gold_by_qa)}
            result = evaluate_layers(gold_rows, io.read_jsonl(predictions / "raw_top5.jsonl"),
                       io.read_jsonl(predictions / "atomic_rankings.jsonl"), io.read_jsonl(predictions / "inference_trace.jsonl"),
                       io.read_jsonl(predictions / "structure_candidates.jsonl"), io.read_jsonl(predictions / "e1_plans.jsonl"), tables, chunks, registry,
                       final_answers=final_answers,
                       calculation_gold_specs=gold_specs)
            gold_ok = True
        if generation_ready and os.environ.get("GEMINI_API_KEY"):
            from .verbalization.ablation import AblationVerbalizer
            from .evaluation import SemanticJudge, apply_semantic_judge
            io.stage = "semantic_judge"
            io.audit.append({"operation": "begin_semantic_judge_after_prediction_lock"})
            judge_client = AblationVerbalizer(io.read_jsonl(predictions / "structured_answer_plans.jsonl"),
                io.read_jsonl(predictions / "structure_candidates.jsonl"), io.read_jsonl(predictions / "atomic_rankings.jsonl"))
            judge_metadata = judge_client.prepare()
            io.write_json("semantic_judge_runtime.json", {**judge_metadata, "classification": "EVALUATION_ONLY_CELL20_NOT_PRODUCTION_PROMPT",
                          "guard": "NO_PRODUCTION_GUARD_MERGE", "prediction_manifest_sha256": allowed[predictions / "prediction_manifest.json"]})
            if judge_client.selected_model:
                cache_version = [0]
                def persist_judge_cache(rows):
                    cache_version[0] += 1
                    io.write_jsonl("semantic_judge_cache_" + str(cache_version[0]) + ".jsonl", rows)
                judge = SemanticJudge(predictions, judge_client, persist_judge_cache)
                gold_rows = io.read_jsonl(gold_path)
                result = apply_semantic_judge(result, gold_rows, final_answers, judge)
        io.write_json("layered_evaluation.json", result)
        summary = {"status": "HELDOUT_DETERMINISTIC_EVALUATION_COMPLETE" if dataset == "acb" else "DEV_EVALUATION_COMPLETE",
                   "heldout_deterministic_evaluation_complete": dataset == "acb",
                   "heldout_evaluation_complete": dataset == "acb" and result["final_answer"]["status"] == "HYBRID_DIAGNOSTIC_EVALUATION_COMPLETE",
                   "gold_integrity_pass": gold_ok, "gold_sha256": file_hash(gold_path),
                   "metrics_sha256": file_hash(out / "layered_evaluation.json"),
                   "prediction_manifest_sha256": allowed[predictions / "prediction_manifest.json"],
                   "final_answer_evaluation": result["final_answer"]["status"], "semantic_judge": result["final_answer"]["semantic_judge_status"],
                   "scientific_pipeline_modified_after_heldout_metrics": False,
                   "timestamp": datetime.now(timezone.utc).isoformat()}
        io.write_json("evaluation_manifest.json", summary)
        io.write_json("evaluation_access_log.json", {"events": io.audit, "prediction_lock_verified_before_gold": True})
        print(summary["status"], flush=True)
        return summary
    except Exception as error:
        io.write_json("evaluation_failure.json", {"status": "EVALUATION_INCOMPLETE", "error_type": type(error).__name__, "error": str(error),
                      "prediction_lock_verified_before_gold": True, "gold_modified": False, "pipeline_tuning": False})
        raise
