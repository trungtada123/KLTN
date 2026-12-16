"""R6 question-only contrast using unchanged verified retrieval and binding."""

import argparse
from collections import Counter
import copy
import importlib.metadata
import json
import os
from pathlib import Path
import sys
import time


OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "scripts"))
sys.path.insert(0, str(OWN / "src"))

import run_capability_r5 as r5
import run_capability_r4 as r4
import run_live_baseline_r5 as live
import run_capability_r2 as previous
from run_capability_r5_quota_schedule import QuotaScheduleCloud
from finagent_v11.engine import validate_roles
from finagent_v11.intent_r4 import intent_request, parse_intent_r4
from finagent_v11.linked_engine_r4 import empty_prediction
from finagent_v11.storage import digest, read_json, read_jsonl, verify_v1_integrity, write_json, write_jsonl


CONFIG = OWN / "configs/capability_r6.json"
DATASETS = ("sawaco_dev", "acb_dev2")
ARMS = {"r4_control": {"metadata": "r2", "intent": "r4", "binding": "quote_r4"},
        "query_r6": {"metadata": "r2", "intent": "r6", "binding": "quote_r4"}}
R2_PINS = {
    "runs/ingestion_sawaco_metadata_r2/facts_manifest.json": "b4eea9a0b37320699c9cb23569671da0ec5dbb2de909971afd36cb117f0abe13",
    "runs/ingestion_sawaco_metadata_r2/facts.jsonl": "70b0ff5c0ea8f6b40d15ffe316394d8c97ba06fb7f9df202bfeabcb38cf39e80",
    "runs/ingestion_acb_metadata_r2/facts_manifest.json": "75e95b9466b6f559c7c1a75add878f749b92fd1bcfaf76bb66e6496969132258",
    "runs/ingestion_acb_metadata_r2/facts.jsonl": "9c98a0fed2707a148142907fd2512b5a623ea39bd3c513576644f791b236e92f",
}
POLICY = {
    "revision": "capability_r6", "datasets": list(DATASETS), "qa_count_per_dataset": 50,
    "primary_arm": "query_r6", "primary_budget": 40, "arms": ARMS, "recorded_controls": [],
    "scientific_change": "QUESTION_ONLY_INTENT_R6", "retrieval": "R3_TYPED_HYBRID_LIVE_UNCHANGED",
    "intent_policy": "INDEPENDENT_QUESTION_ONLY_R4_AND_R6_IN_SAME_RUN", "model": "gemini-3.5-flash-lite",
    "temperature": 0, "wire_schema_policy": "R6_INTENT_AND_LINKER_SIZE_CONSTRAINT_PROJECTION_FULL_LOCAL_VALIDATION",
    "max_user_prompt_characters": 300000, "max_network_calls": 600, "max_attempts": 2,
    "request_wall_seconds": 90, "request_timeout_seconds": 45, "min_interval_seconds": 3.0,
    "narrative_evidence_budget": 3, "raw_dense_top_k": 20, "raw_bm25_top_k": 20,
    "raw_final_top_k": 5, "rrf_k": 60, "strict_numeric_protocol": "configs/benchmark_protocol_v2_r1.json",
    "human_approved_empty_bm25_guard_exception": True, "predictions_before_gold": "JOINT_ALL_4_RESULT_SETS",
    "status_projection": "evaluation_r4.numeric_protocol_view_STATUS_ONLY_RUBRIC_V2_UNCHANGED",
    "automatic_release_authorized": False, "fpt_content_reads": 0, "hpg_gold_or_predictions": False,
    "hpg_source_bytes_read": 0, "semantic_accuracy": "PENDING_INDEPENDENT_REVIEW_NOT_SELF_JUDGE",
    "historical_numeric_atom_diagnostic": True,
}


def require(condition, message):
    if not condition:
        raise ValueError("BLOCKED_CAPABILITY_R6: " + message)


def boundary(output):
    path = Path(output).resolve()
    require(path.parent == OWN / "runs" and path.name.startswith("capability_r6_"), "new R6 own-run boundary required")
    return path


def validate_policy(policy):
    require(isinstance(policy, dict) and set(policy) == set(POLICY)
            and all(type(policy[key]) is type(value) and policy[key] == value for key, value in POLICY.items()),
            "unregistered experiment policy")


def validate_matrix(items):
    require(isinstance(items, list) and len(items) == 4
            and all(isinstance(item, dict) and type(item.get("qa_count")) is int and item["qa_count"] == 50 for item in items)
            and {(item.get("dataset"), item.get("arm")) for item in items} == {(d, a) for d in DATASETS for a in ARMS},
            "complete four-set joint lock required")


def safe_error(stage, error, *, origin=None):
    result = r4.safe_error(stage, error)
    from intent_r6 import IntentValidationFailure
    if origin == "provider":
        result.update(reason_code="PROVIDER_PROPOSAL_FAILURE", validation_stage="provider")
    elif isinstance(error, IntentValidationFailure):
        result.update(reason_code=error.reason_code.value, validation_stage=error.validation_stage.value)
    else:
        result.update(reason_code="TRANSPORT_FAILURE" if isinstance(error, TimeoutError)
                      else "UNCLASSIFIED_VALIDATION_FAILURE", validation_stage=stage)
    return result


class R6Guard(r4.R4Guard):
    def __init__(self, project, allowed, output, golds):
        super().__init__(project, allowed, output, golds)
        self.hash_only = False

    def check(self, path, writing=False):
        if isinstance(path, int):
            return
        try:
            target = Path(os.fsdecode(path)).resolve()
        except (ValueError, TypeError):
            return
        parts = [p.casefold() for p in target.parts]
        if any(p.startswith("qa_gold") or "fpt" in p or p.startswith("hpg_") or p == "ingestion_hpg_v1" for p in parts):
            self.gold_reads_before_lock += int(not writing and any(p.startswith("qa_gold") for p in parts))
            self.denied.append({"path": str(target), "writing": writing})
            raise PermissionError("R6 Gold/FPT/HPG content prohibited")
        if self.hash_only and not writing and str(target) in self.allowed:
            self.events.append({"path": str(target), "access": "hash_only", "not_inference_content": True})
            return
        old_runs = (self.project / "finagent_final/runs", self.own / "runs")
        if (not writing and not target.is_relative_to(self.output)
                and any(target.is_relative_to(root) for root in old_runs)
                and target.name not in {"facts.jsonl", "facts_manifest.json", "chunks_c1.jsonl"}):
            self.denied.append({"path": str(target), "writing": False})
            raise PermissionError("old predictions/evaluation are never R6 inference inputs")
        return super().check(target, writing)


def source_dependencies(project):
    contexts, pins, parity = live.source_dependencies(project)
    for refs in parity.values():
        for item in refs.values():
            if not item["path"].endswith("/upstream/chunks_c1.jsonl"):
                pins.pop(item["path"], None)
    for context in contexts.values():
        context["c1_path"] = context["recorded_chunks_path"]
        require(str(context["c1_path"]) in pins, "accepted C1 corpus pin missing")
    for relative, expected in R2_PINS.items():
        path = OWN / relative
        require(digest(path) == expected, "accepted R2 catalog drift")
        pins[str(path)] = expected
    previous.reject_forbidden_dependencies(Path(project), contexts, pins)
    return contexts, pins


def implementation_pins():
    names = ("run_capability_r6.py", "intent_r6.py", "evaluate_capability_r6.py",
             "run_capability_r5.py", "run_capability_r4.py", "run_capability_r2.py",
             "run_live_baseline_r5.py", "run_capability_r5_quota_schedule.py", "r5_outcome_reference_addendum.py",
             "evaluate_capability_r4.py", "evaluate_live_baseline_r5.py")
    paths = {*sorted((OWN / "src").rglob("*.py")), *(OWN / "scripts" / n for n in names),
             CONFIG, OWN / "configs/benchmark_protocol_v2_r1.json",
             OWN / "docs/capability_r6_protocol_20261021.md"}
    return {str(path.resolve()): digest(path) for path in sorted(paths)}


def preregister(project, output, runtime=None):
    project, output = Path(project).resolve(), boundary(output)
    require(not output.exists(), "attempt is append-only")
    policy = read_json(CONFIG)
    validate_policy(policy)
    integrity = verify_v1_integrity(project)
    contexts, dependencies = source_dependencies(project)
    implementation = implementation_pins()
    prereg = {"stage": "PRE_GOLD", "timestamp": r5.now(), "policy": policy,
              "scientific_change": "QUESTION_ONLY_INTENT_R6", "implementation_pins": implementation,
              "dependency_pins": dependencies, "dataset_configs": r5._dataset_configs(contexts),
              "catalogs": {d: {"r2": str(r5.R2_CATALOGS[d])} for d in DATASETS},
              "gold_reads": 0, "fpt_content_reads": 0, "hpg_source_bytes_read": 0, "v1_integrity": integrity,
              "comparison": "TWO_FRESH_ARMS_ONE_FACTOR_QUESTION_PARSER_ONLY",
              "dataset_role": "PREVIOUSLY_OBSERVED_DEV_NOT_NEW_HELDOUT",
              "pre_gold_scope": "BEFORE_GOLD_READS_OF_THIS_ATTEMPT_ONLY",
              "r6_schema_contract": {"application_validator": "FULL_LOCAL_SCHEMA_UNCHANGED_BY_WIRE_PROJECTION",
                  "provider_schema": "SIZE_LIMIT_KEYS_REMOVED_USING_EXISTING_LINKER_WIRE_SCHEMA_HELPER",
                  "inherited_cloud_receipt_application_schema_field": "WIRE_REQUEST_SCHEMA_ONLY_FOR_R6",
                  "full_schema_hash_authority": "R6_CONTRACT_AND_QUESTION_CONSTRAINT_PROVENANCE"},
              "old_predictions_used_for_inference": False, "recorded_controls": [],
              "original_run_verification": "HASH_ONLY_IMMUTABILITY_CHECKS_NOT_INFERENCE_INPUTS",
              "all_terminal_outcomes_retained": True, "selective_retry_or_repair": False,
              "transport": {"class": "QuotaScheduleCloud", "rolling_attempts": 15, "window_seconds": 60,
                            "global_cooldown": "MAX_PROVIDER_RETRY_INFO_RETRY_AFTER",
                            "token_policy": "ACTUAL_USAGE_TELEMETRY_ONLY_NO_ESTIMATES"},
              "runtime_packages": runtime or {}, "python_version": sys.version,
              "automatic_release_authorized": False}
    output.mkdir()
    write_json(output / "preregistration.json", prereg)
    return contexts, prereg


def preflight(project, output):
    _, prereg = preregister(project, output)
    result = {"status": "R6_PREFLIGHT_ONLY_NOT_INFERENCE", "result_sets_planned": 4,
              "gold_content_reads": 0, "model_calls": 0, "fpt_content_reads": 0,
              "preregistration_sha256": digest(Path(output) / "preregistration.json")}
    write_json(Path(output) / "preflight.json", result)
    return result


def intent_specs(questions, cloud, directory):
    from intent_r6 import intent_request_r6, parse_intent_r6_with_provenance
    specs, failures = {}, {}
    for revision, builder, parser in (("r4", intent_request, parse_intent_r4),
                                       ("r6", intent_request_r6, parse_intent_r6_with_provenance)):
        specs[revision], failures[revision], rows = [], {}, []
        for index, row in enumerate(questions):
            start, calls = time.perf_counter(), cloud.calls
            origin = "request"
            try:
                request = builder(row["question"])
                origin = "provider"
                payload = cloud.propose(**request)
                origin = "validation"
                parsed = parser(payload, row["question"])
                spec, sidecar = parsed if revision == "r6" else (parsed, None)
                specs[revision].append(spec)
                record = {"qa_id": row["qa_id"], "query_spec": spec.to_dict()}
                if sidecar is not None:
                    record["question_constraint_provenance"] = sidecar
            except (ValueError, TimeoutError) as error:
                r5._fatal_cloud(cloud)
                specs[revision].append(None)
                failures[revision][index] = safe_error("intent", error, origin=origin)
                record = {"qa_id": row["qa_id"], **failures[revision][index]}
            record.update(latency_seconds=time.perf_counter() - start, network_calls=cloud.calls - calls)
            rows.append(record)
            write_json(directory / f"intent_{revision}_{index + 1:03d}.json", record)
            print("R6_INTENT", directory.name, revision, index + 1, "OK" if specs[revision][-1] else "ERROR", flush=True)
        write_jsonl(directory / f"queryspec_{revision}.jsonl", rows)
    return specs, failures


def predict(project, output):
    from finagent_v11.hybrid import FrozenHybridSession, TypedHybridRetriever
    runtime = {name: importlib.metadata.version(name) for name in (
        "numpy", "rank-bm25", "torch", "faiss-cpu", "sentence-transformers", "transformers",
        "httpx", "httpcore", "anyio", "certifi", "idna", "h11", "python-dotenv")}
    live.verify_runtime_versions(runtime)
    secret = r4.load_secret()
    contexts, prereg = preregister(project, output, runtime)
    project, output = Path(project).resolve(), boundary(output)
    policy, dependencies, implementation = prereg["policy"], prereg["dependency_pins"], prereg["implementation_pins"]
    previous.configure_heavy_runtime(project)
    guard = R6Guard(project, dependencies, output, [project / c["config"]["gold_path"] for c in contexts.values()])
    guard.install()
    cloud = QuotaScheduleCloud(secret, model=policy["model"], receipt_directory=output / "cloud",
                               max_network_calls=policy["max_network_calls"], min_interval_seconds=3.0,
                               max_attempts=2, timeout_seconds=45, max_wall_seconds=90)
    del secret
    items = []
    try:
        session = FrozenHybridSession(project, allow_empty_token_guard_exception=True)
        for dataset, context in contexts.items():
            print("R6_DATASET", dataset, flush=True)
            directory = output / dataset
            directory.mkdir()
            questions = read_jsonl(context["questions_path"])
            previous.validate_questions(questions)
            registries = read_jsonl(context["sources"]["registry"])
            facts, receipt = r4.load_catalog(r5.R2_CATALOGS[dataset])
            require(receipt["source_document_id"] == context["source_document_id"]
                    and all(p["sha256"] == context["source_hashes"][name] for name, p in receipt["sources"].items()),
                    "R2 canonical source identity drift")
            specs, failures = intent_specs(questions, cloud, directory)
            session.load_model(local_files_only=True)
            raw_directory = directory / "raw_live"
            raw_directory.mkdir()
            chunks = read_jsonl(context["c1_path"])
            require(len(chunks) == (137 if dataset == "sawaco_dev" else 426), "C1 integrity count drift")
            session.build_raw(chunks, raw_directory)
            session.prepare_queries(row["question"] for row in questions)
            raw = session.predict_raw(questions)
            for name in ("dense_top20", "bm25_top20", "rrf_rankings", "r2"):
                write_jsonl(raw_directory / f"{name}.jsonl", raw[name])
            narratives = r5._narratives(questions, {"r4": specs["r4"], "r5": specs["r6"]},
                                        registries, session, cloud, context, policy["narrative_evidence_budget"])
            write_jsonl(directory / "narrative_shared.jsonl", [
                {"qa_id": questions[i]["qa_id"], **p} for i, p in narratives.items()])
            start = time.perf_counter()
            retriever = TypedHybridRetriever(facts, session, candidate_budget=40)
            retriever.prepare_operands(o for variant in specs.values() for spec in variant if spec is not None for o in spec.operands)
            build_seconds = time.perf_counter() - start
            predictions, latencies = {a: [] for a in ARMS}, {a: [] for a in ARMS}
            for index, row in enumerate(questions):
                for arm, settings in ARMS.items():
                    start, calls = time.perf_counter(), cloud.calls
                    spec = specs[settings["intent"]][index]
                    if spec is None:
                        prediction = dict(failures[settings["intent"]][index])
                    elif spec.task == "narrative" and not spec.clarification_reasons and index in narratives:
                        prediction = copy.deepcopy(narratives[index])
                        prediction["query_spec"] = spec.to_dict()
                    elif spec.clarification_reasons or not validate_roles(spec):
                        prediction = empty_prediction(spec)
                        prediction.update(status="NEEDS_CLARIFICATION", reasons=list(spec.clarification_reasons) or ["invalid_roles"])
                    else:
                        retrieval = {o.role: retriever.retrieve(o) for o in spec.operands}
                        prediction = r5._linked_prediction(spec, retrieval, retriever.by_id, "quote_r4", cloud)
                    prediction.update(qa_id=row["qa_id"], question=row["question"], candidate_revision="capability_r6",
                                      benchmark_arm=arm, human_review_required=True, automatic_release_authorized=False,
                                      new_network_calls_this_branch=cloud.calls - calls)
                    predictions[arm].append(prediction)
                    latencies[arm].append(time.perf_counter() - start)
                    write_json(directory / f"{arm}_question_{index + 1:03d}.json", prediction)
                print("R6_PREDICT", dataset, index + 1, {a: predictions[a][-1]["status"] for a in ARMS}, flush=True)
            for arm in ARMS:
                path, rt = directory / f"{arm}.jsonl", directory / f"{arm}_runtime.json"
                write_jsonl(path, predictions[arm])
                write_json(rt, {"typed_build_seconds": build_seconds, "answer_seconds": latencies[arm],
                                "shared_intents_and_narrative_are_separate": True, "semantic_answer_accuracy": None,
                                "gold_content_reads": 0, "status_counts": dict(Counter(p["status"] for p in predictions[arm]))})
                items.append({"dataset": dataset, "arm": arm, "path": str(path), "sha256": digest(path), "qa_count": 50,
                              "facts_path": str(r5.R2_CATALOGS[dataset]), "runtime_path": str(rt), "runtime_sha256": digest(rt)})
            write_json(directory / "hybrid_provenance.json", session.provenance())
            del retriever
            import gc
            gc.collect()
        validate_matrix(items)
        for pins in (dependencies, implementation):
            guard.hash_only = True
            try:
                previous.verify_pins(pins)
            finally:
                guard.hash_only = False
        require(guard.gold_reads_before_lock == 0 and not guard.denied, "joint isolation failed")
        models = {read_json(p).get("actual_model_version") for p in (output / "cloud").glob("call_*.json")
                  if read_json(p).get("status") == "COMPLETE_PENDING_VALIDATION"}
        require(len(models) == 1 and all(isinstance(m, str) and m.strip() for m in models), "actual provider model absent/drifted")
        artifacts = previous.attempt_artifact_pins(output)
        write_json(output / "access_log.json", {"events": guard.events, "gold_content_reads": 0,
                   "fpt_content_reads": 0, "hpg_source_bytes_read": 0, "network_calls": cloud.calls,
                   "gemini_calls": cloud.calls, "denied_events": guard.denied, "network_events": guard.network_events,
                   "request_cache_hits": cloud.cache_hits, "actual_model_versions": sorted(models),
                   "old_predictions_used_for_inference": False,
                   "limitation": "Closed Python flow/audit hooks, not an OS hostile-code sandbox"})
        write_json(output / "prediction_lock.json", {"PREDICTIONS_LOCKED": True, "timestamp": r5.now(),
                   "predictions": items, "attempt_artifacts": artifacts,
                   "preregistration_sha256": digest(output / "preregistration.json"),
                   "access_log_sha256": digest(output / "access_log.json"), "gold_reads_before_lock": 0,
                   "fpt_content_reads": 0, "hpg_source_bytes_read": 0, "gemini_calls": cloud.calls,
                   "production_release_approved": False})
        return {"status": "ALL_R6_PREDICTIONS_LOCKED", "result_sets": 4, "questions": 100, "cloud_calls": cloud.calls}
    except Exception as error:
        write_json(output / "failure.json", {"status": "INCOMPLETE_NOT_SCORED", "timestamp": r5.now(),
                   "error_type": type(error).__name__, "completed_sets": items,
                   "gold_reads_before_lock": guard.gold_reads_before_lock, "denied_events": guard.denied,
                   "gemini_calls": cloud.calls})
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, default=OWN.parent)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--stage", choices=("preflight", "predict", "evaluate"), required=True)
    args = parser.parse_args(argv)
    if args.stage == "evaluate":
        from evaluate_capability_r6 import evaluate
        return evaluate(args.project_root, args.output)
    return (preflight if args.stage == "preflight" else predict)(args.project_root, args.output)


if __name__ == "__main__":
    print(json.dumps(main(), ensure_ascii=False, indent=2))
