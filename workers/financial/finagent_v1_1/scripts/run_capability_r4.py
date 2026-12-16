"""R4: preregistered source-grounded proposal ablation, with joint Gold isolation."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import importlib.util
import importlib.metadata
import os
from pathlib import Path
import sys
import time

OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
# The verified ML environment has no HTTP client. Append, never prepend, the
# existing v1.1 environment for pure transport dependencies; do not install into v1.
if importlib.util.find_spec("httpx") is None:
    transport_site = OWN / ".venv/lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
    if not transport_site.is_dir():
        raise RuntimeError("read-only transport dependencies unavailable")
    sys.path.append(str(transport_site))

import run_capability_r2 as previous
from finagent_v11.engine import Copilot, validate_roles
from finagent_v11.experiments import load_catalog
from finagent_v11.grounded_answer import GroundedAnswerContract
from finagent_v11.intent_r4 import intent_request, parse_intent_r4
from finagent_v11.linked_engine_r4 import empty_prediction, render_linked
from finagent_v11.metric_linking import build_catalog, build_link_request, validate_link_response
from finagent_v11.models import QuerySpec
from finagent_v11.narrative import SourceNarrative
from finagent_v11.storage import DevelopmentAccessGuard, digest, read_json, read_jsonl, verify_v1_integrity, write_json, write_jsonl
from finagent_v11.structured_cloud_r4 import StructuredCloudR4

CONFIG = OWN / "configs/capability_r4.json"
ARMS = {"intent_only": {"metadata": "r1", "binding": "exact"},
        "metadata_only": {"metadata": "r2", "binding": "exact"},
        "linker_only": {"metadata": "r1", "binding": "model_source_id"},
        "combined": {"metadata": "r2", "binding": "model_source_id"}}
CONTROLS = ["frozen_v1_recorded", "r3_recorded"]


def now():
    return datetime.now(timezone.utc).isoformat()


def boundary(output):
    output = Path(output).resolve()
    if output.parent != OWN / "runs" or not output.name.startswith("capability_r4"):
        raise ValueError("R4 output must be a new own runs/capability_r4* directory")
    return output


def load_secret():
    from dotenv import dotenv_values
    secret = os.environ.get("GEMINI_API_KEY") or dotenv_values(OWN.parent / "finagent_final/.env").get("GEMINI_API_KEY")
    if not isinstance(secret, str) or not secret.strip():
        raise ValueError("GEMINI_API_KEY missing; never print or persist its value")
    return secret


class R4Guard(previous.CapabilityGuard):
    def install(self):
        # The file boundary is unchanged; only this registered cloud endpoint is enabled.
        DevelopmentAccessGuard.install(self)
        self.network_events = []
        def network(event, args):
            if event == "socket.getaddrinfo":
                host = args[0].decode() if isinstance(args[0], bytes) else args[0]
                if host != "generativelanguage.googleapis.com":
                    raise PermissionError("R4 network host is not registered")
                self.network_events.append({"event": event, "host": host})
            elif event == "socket.connect":
                self.network_attempts += 1
                address = args[1]
                if not isinstance(address, tuple) or len(address) < 2 or address[1] != 443:
                    raise PermissionError("R4 network port is not registered")
                self.network_events.append({"event": event, "port": 443})
            elif event in {"socket.sendto", "socket.sendmsg"}:
                raise PermissionError("R4 datagram network is forbidden")
        sys.addaudithook(network)


def source_dependencies(project):
    previous.CONFIG = OWN / "configs/capability_r3.json"
    contexts, pins = previous.contexts_and_dependencies(project)
    r3 = OWN / "runs/capability_r3"
    if (r3 / "failure.json").exists():
        raise ValueError("failed R3 attempt cannot be used as accepted control")
    lock = read_json(r3 / "prediction_lock.json")
    if lock.get("PREDICTIONS_LOCKED") is not True or lock.get("gold_reads_before_lock") != 0:
        raise ValueError("R3 control was not locked")
    for relative, expected in (("preregistration.json", lock["preregistration_sha256"]),
                               ("access_log.json", lock["access_log_sha256"])):
        if digest(r3 / relative) != expected:
            raise ValueError("R3 control lock drift")
    # Read only the two recorded primary predictions, never R3 evaluation/Gold.
    controls = {}
    for dataset in contexts:
        item = next(row for row in lock["predictions"] if row["dataset"] == dataset and row["arm"] == "combined_hybrid")
        path = Path(item["path"]).resolve()
        expected_path = (r3 / dataset / "combined_hybrid.jsonl").resolve()
        if path != expected_path:
            raise ValueError("R3 control path escapes its accepted canonical boundary")
        previous.reject_forbidden_dependencies(project, contexts, {path})
        if digest(path) != item["sha256"]:
            raise ValueError("R3 control prediction drift")
        controls[dataset] = path
        pins[str(path)] = item["sha256"]
        runtime_path = (r3 / dataset / "combined_hybrid_runtime.json").resolve()
        if str(runtime_path) != item.get("runtime_path") or digest(runtime_path) != item.get("runtime_sha256"):
            raise ValueError("R3 ML runtime provenance drift")
        pins[str(runtime_path)] = item["runtime_sha256"]
    for path in (CONFIG, r3 / "prediction_lock.json", r3 / "preregistration.json", r3 / "access_log.json"):
        pins[str(path)] = digest(path)
    return contexts, pins, controls


def implementation_pins():
    files = [*sorted((OWN / "src").rglob("*.py")), Path(__file__),
             OWN / "scripts/run_capability_r2.py", OWN / "scripts/evaluate_capability_r4.py",
             OWN / "scripts/checkpoint_capability_r4.py",
             CONFIG, OWN / "configs/benchmark_protocol_v2_r1.json"]
    return {str(path.resolve()): digest(path) for path in files}


def validate_policy(policy):
    if (policy.get("revision") != "capability_r4" or policy.get("arms") != ARMS
            or policy.get("recorded_controls") != CONTROLS
            or policy.get("datasets") != ["sawaco_dev", "acb_dev2"]
            or policy.get("primary_budget") != 40 or policy.get("rrf_k") != 60
            or policy.get("model") != "gemini-3.5-flash-lite"
            or policy.get("qa_count_per_dataset") != 50
            or policy.get("automatic_release_authorized") is not False):
        raise ValueError("unregistered R4 policy")
    required = {"primary_arm": "combined", "temperature": 0, "max_network_calls": 600,
                "max_attempts": 2, "request_wall_seconds": 90, "request_timeout_seconds": 45,
                "min_interval_seconds": 3.0, "narrative_evidence_budget": 3,
                "raw_dense_top_k": 20, "raw_bm25_top_k": 20, "raw_final_top_k": 5,
                "human_approved_empty_bm25_guard_exception": True,
                "retrieval": "R3_TYPED_HYBRID_LIVE_UNCHANGED",
                "shared_intent": "question_only_structured_intent_r4",
                "predictions_before_gold": "JOINT_ALL_12_RESULT_SETS",
                "strict_numeric_protocol": "configs/benchmark_protocol_v2_r1.json",
                "status_projection": "evaluation_r4.numeric_protocol_view_STATUS_ONLY_RUBRIC_V2_UNCHANGED",
                "fpt_content_reads": 0, "hpg_gold_or_predictions": False,
                "semantic_accuracy": "PENDING_INDEPENDENT_REVIEW_NOT_SELF_JUDGE",
                "historical_numeric_atom_diagnostic": True}
    required.update(wire_schema_policy="LINKER_PROVIDER_SIZE_CONSTRAINT_PROJECTION_FULL_LOCAL_VALIDATION",
                    max_user_prompt_characters=300000)
    if any(type(policy.get(key)) is not type(value) or policy[key] != value for key, value in required.items()):
        raise ValueError("unregistered R4 behavioral parameter")


def safe_error(stage, error):
    # Do not serialize arbitrary network exception strings that may contain credentials.
    return {"stage": stage, "error_type": type(error).__name__, "answer_text": "",
            "status": "ERROR", "reasons": [stage + ":proposal_or_validation_failed"],
            "citations": [], "bindings": {}, "human_review_required": True,
            "automatic_release_authorized": False, "semantic_answer_verified": False}


def transport(secret, output, policy):
    return StructuredCloudR4(secret, model=policy["model"], receipt_directory=output / "cloud",
                             max_network_calls=policy["max_network_calls"],
                             min_interval_seconds=policy["min_interval_seconds"],
                             max_attempts=policy["max_attempts"],
                             timeout_seconds=policy["request_timeout_seconds"],
                             max_wall_seconds=policy["request_wall_seconds"])


def probe(project, output):
    output = boundary(output)
    if output.exists():
        raise FileExistsError("probe is append-only")
    policy = read_json(CONFIG)
    secret = load_secret()
    output.mkdir()
    cloud = transport(secret, output, {**policy, "max_network_calls": 6})
    question = "Tổng tài sản riêng tại 30/6/2025 là bao nhiêu Triệu VND?"
    try:
        payload = cloud.propose(**intent_request(question))
        spec = parse_intent_r4(payload, question)
        from finagent_v11.models import Fact, OperandSpec
        fact = Fact("synthetic-f1", "synthetic-doc", "synthetic-cell", "synthetic-table", "synthetic-block", 1, 1, 1,
                    "123", "123", "Total assets", metric_path=("Assets", "Total assets"),
                    column_path=("30/6/2025",), period_end="2025-06-30", period_kind="instant",
                    unit="Million VND", scope="separate", basis="as_reported", table_title="Balance sheet",
                    grounding={"page": 1, "box": {"xmin": .1, "xmax": .2, "ymin": .1, "ymax": .2}})
        link_spec = QuerySpec("lookup", (OperandSpec("value", "Total assets", "2025-06-30", unit="Million VND", scope="separate", period_kind="instant"),),
                              question="What are total assets separately at 30/6/2025 in Million VND?")
        by_id, candidates = {fact.fact_id: fact}, {"value": [fact.fact_id]}
        link_request = build_link_request(link_spec, candidates, by_id)
        link_answer = cloud.propose(stage="metric_link", system_prompt=link_request["system_prompt"],
                                     user_prompt=json.dumps(link_request["payload"], ensure_ascii=False),
                                     response_schema=link_request["response_schema"])
        linked = validate_link_response(link_answer, link_spec, candidates, by_id)
        if linked["status"] != "MODEL_PROPOSED_BINDINGS":
            raise ValueError("synthetic link proposal not selected")
        block = {"source_document_id": "synthetic-doc", "source_unit_id": "synthetic-text", "source_type": "text",
                 "block_id": "synthetic-block", "page": 1, "grounding": fact.grounding,
                 "text": "Công ty áp dụng phương pháp bình quân gia quyền để tính giá hàng tồn kho."}
        narrative = GroundedAnswerContract("Công ty tính giá hàng tồn kho theo phương pháp nào?", [block], source_document_id="synthetic-doc")
        nr = narrative.build_request()
        na = cloud.propose(stage="narrative", system_prompt=nr["system_prompt"], user_prompt=nr["user_prompt"], response_schema=nr["response_schema"])
        if narrative.validate(na)["status"] != "MODEL_GROUNDED_DRAFT_REQUIRES_REVIEW":
            raise ValueError("synthetic grounded narrative proposal absent")
        result = {"status": "SYNTHETIC_PROBE_ONLY_NOT_BENCHMARK", "schema_valid": True,
                  "stages_passed": ["intent", "metric_link", "narrative"],
                  "task": spec.task, "cloud_calls": cloud.calls, "model": cloud.model,
                  "gold_content_reads": 0, "document_content_reads": 0}
        write_json(output / "result.json", result)
        return result
    except Exception as error:
        write_json(output / "failure.json", safe_error("synthetic_probe", error))
        raise


def predict(project, output):
    from finagent_v11.baseline import load_frozen_baseline
    from finagent_v11.hybrid import FrozenHybridSession, TypedHybridRetriever
    project, output = Path(project).resolve(), boundary(output)
    if output.exists():
        raise FileExistsError("R4 is append-only; existing attempts are never overwritten")
    secret = load_secret()
    policy = read_json(CONFIG)
    validate_policy(policy)
    integrity = verify_v1_integrity(project)
    contexts, dependencies, controls = source_dependencies(project)
    implementation = implementation_pins()
    output.mkdir()
    prereg = {"stage": "PRE_GOLD", "timestamp": now(), "policy": policy,
              "implementation_pins": implementation, "dependency_pins": dependencies,
              "v1_integrity": integrity, "gold_reads": 0, "fpt_content_reads": 0,
              "historical_controls_are_saved_predictions": True,
              "factorial_interpretation": "2x2_METADATA_R1_R2_AND_BINDING_EXACT_MODEL_WITH_SHARED_R4_INTENT",
              "no_claim_metadata_only_is_metadata_only_vs_R3": True,
              "semantic_review_not_replaced_by_model_self_judging": True}
    prereg["runtime_packages"] = {name: importlib.metadata.version(name) for name in (
        "numpy", "rank-bm25", "torch", "faiss-cpu", "sentence-transformers", "transformers",
        "httpx", "httpcore", "anyio", "certifi", "idna", "h11", "python-dotenv")}
    prereg["python_version"] = sys.version
    for dataset in contexts:
        recorded_packages = read_json(controls[dataset].parent / "combined_hybrid_runtime.json")["runtime_packages"]
        for name in ("numpy", "rank-bm25", "torch", "faiss-cpu", "sentence-transformers", "transformers"):
            if prereg["runtime_packages"][name] != recorded_packages[name]:
                raise ValueError("R4 core ML runtime differs from recorded R3: " + name)
    write_json(output / "preregistration.json", prereg)
    previous.configure_heavy_runtime(project)
    guard = R4Guard(project, dependencies, output,
                    [project / context["config"]["gold_path"] for context in contexts.values()])
    guard.install()
    cloud = transport(secret, output, policy)
    del secret
    items = []
    try:
        session = FrozenHybridSession(project, allow_empty_token_guard_exception=True)
        for dataset, context in contexts.items():
            print("R4_DATASET", dataset, flush=True)
            directory = output / dataset
            directory.mkdir()
            questions = read_jsonl(project / context["config"]["questions_path"])
            previous.validate_questions(questions)
            registries = read_jsonl(context["sources"]["registry"])
            registry_by_id = {row["source_unit_id"]: row for row in registries}
            catalogs, catalog_receipts = {}, {}
            for revision, path in previous.CATALOGS[dataset].items():
                facts, receipt = load_catalog(path)
                if receipt["source_document_id"] != context["source_document_id"] or any(
                        row["sha256"] != context["source_hashes"][name] for name, row in receipt["sources"].items()):
                    raise ValueError("fact catalog source drift")
                catalogs[revision], catalog_receipts[revision] = facts, receipt
                write_json(directory / f"metric_catalog_{revision}.json", build_catalog(facts))
            baseline = load_frozen_baseline(project, dataset, questions)
            for arm, predictions in (("frozen_v1_recorded", baseline["predictions"]),
                                     ("r3_recorded", read_jsonl(controls[dataset]))):
                if ([row["qa_id"] for row in predictions] != [row["qa_id"] for row in questions]
                        or any(row["question"] != q["question"] for row, q in zip(predictions, questions))):
                    raise ValueError("recorded control question drift")
                path = directory / f"{arm}.jsonl"
                write_jsonl(path, predictions)
                items.append({"dataset": dataset, "arm": arm, "path": str(path), "sha256": digest(path),
                              "qa_count": 50, **({"facts_path": str(previous.CATALOGS[dataset]["r2"])} if arm == "r3_recorded" else {})})
            write_json(directory / "frozen_v1_provenance.json", baseline["provenance"])
            specs, intent_failures, intent_rows = [], {}, []
            for index, row in enumerate(questions):
                before, calls = time.perf_counter(), cloud.calls
                try:
                    text = cloud.propose(**intent_request(row["question"]))
                    spec = parse_intent_r4(text, row["question"])
                    specs.append(spec)
                    intent_rows.append({"qa_id": row["qa_id"], "query_spec": spec.to_dict(),
                                        "latency_seconds": time.perf_counter() - before,
                                        "network_calls": cloud.calls - calls})
                except (ValueError, TimeoutError) as error:
                    specs.append(None)
                    intent_failures[index] = safe_error("intent", error)
                    intent_rows.append({"qa_id": row["qa_id"], **intent_failures[index],
                                        "latency_seconds": time.perf_counter() - before,
                                        "network_calls": cloud.calls - calls})
                print("R4_INTENT", dataset, index + 1, "OK" if specs[-1] else "ERROR", flush=True)
            write_jsonl(directory / "queryspec_r4.jsonl", intent_rows)
            if cloud.circuit_open:
                raise ValueError("provider circuit opened; incomplete experiment is not scored")
            session.load_model(local_files_only=True)
            raw_directory = directory / "raw_live"
            raw_directory.mkdir()
            chunks = read_jsonl(context["c1_path"])
            if len(chunks) != (137 if dataset == "sawaco_dev" else 426):
                raise ValueError("C1 count drift")
            session.build_raw(chunks, raw_directory)
            session.prepare_queries(row["question"] for row in questions)
            raw = session.predict_raw(questions)
            for name in ("dense_top20", "bm25_top20", "rrf_rankings", "r2"):
                write_jsonl(raw_directory / f"{name}.jsonl", raw[name])
            narrative = SourceNarrative(registries, session=session, evidence_budget=policy["narrative_evidence_budget"])
            narrative_predictions = {}
            for index, (row, spec) in enumerate(zip(questions, specs)):
                if spec is None or spec.task != "narrative" or spec.clarification_reasons:
                    continue
                base = empty_prediction(spec)
                try:
                    excerpt = narrative.answer(row["question"])
                    source_blocks = [registry_by_id[c["source_unit_id"]] for c in excerpt["citations"]]
                    contract = GroundedAnswerContract(row["question"], source_blocks,
                                                     source_document_id=context["source_document_id"],
                                                     evidence_budget=policy["narrative_evidence_budget"])
                    request = contract.build_request()
                    answer = cloud.propose(stage="narrative", system_prompt=request["system_prompt"],
                                           user_prompt=request["user_prompt"], response_schema=request["response_schema"])
                    base.update(contract.validate(answer))
                    base["retrieval"] = excerpt.get("retrieval", {})
                except (ValueError, TimeoutError) as error:
                    base.update(safe_error("narrative", error))
                narrative_predictions[index] = base
            write_jsonl(directory / "narrative_shared.jsonl", [
                {"qa_id": questions[index]["qa_id"], **prediction} for index, prediction in narrative_predictions.items()])
            for revision in ("r1", "r2"):
                before_build = time.perf_counter()
                facts = catalogs[revision]
                retriever = TypedHybridRetriever(facts, session, candidate_budget=policy["primary_budget"])
                retriever.prepare_operands(operand for spec in specs if spec is not None for operand in spec.operands)
                engine = Copilot(facts, candidate_budget=policy["primary_budget"], retriever=retriever)
                build_seconds = time.perf_counter() - before_build
                arms = {arm: settings for arm, settings in ARMS.items() if settings["metadata"] == revision}
                predictions = {arm: [] for arm in arms}
                latencies = {arm: [] for arm in arms}
                for index, (row, spec) in enumerate(zip(questions, specs)):
                    for arm, settings in arms.items():
                        started, calls = time.perf_counter(), cloud.calls
                        if spec is None:
                            prediction = dict(intent_failures[index])
                        elif index in narrative_predictions:
                            import copy
                            prediction = copy.deepcopy(narrative_predictions[index])
                        elif spec.clarification_reasons or not validate_roles(spec):
                            prediction = empty_prediction(spec)
                            prediction.update(status="NEEDS_CLARIFICATION", reasons=list(spec.clarification_reasons) or ["invalid_roles"])
                        elif settings["binding"] == "exact":
                            prediction = engine.answer(row["question"], spec)
                        else:
                            prediction = empty_prediction(spec)
                            retrieval = {operand.role: retriever.retrieve(operand) for operand in spec.operands}
                            prediction["retrieval"] = retrieval
                            try:
                                if not any(result["candidates"] for result in retrieval.values()):
                                    prediction["reasons"] = ["no_eligible_candidates"]
                                else:
                                    request = build_link_request(spec, retrieval, retriever.by_id)
                                    answer = cloud.propose(stage="metric_link", system_prompt=request["system_prompt"],
                                                           user_prompt=json.dumps(request["payload"], ensure_ascii=False),
                                                           response_schema=request["response_schema"])
                                    proposal = validate_link_response(answer, spec, retrieval, retriever.by_id)
                                    prediction = render_linked(spec, proposal, retrieval, by_id=retriever.by_id)
                                    prediction["link_request_sha256"] = request["request_sha256"]
                            except (ValueError, TimeoutError) as error:
                                if cloud.circuit_open:
                                    raise ValueError("provider contract/auth/quota circuit opened") from error
                                prediction.update(safe_error("metric_link", error))
                        prediction.update(qa_id=row["qa_id"], question=row["question"],
                                          candidate_revision="capability_r4", benchmark_arm=arm,
                                          human_review_required=True, automatic_release_authorized=False,
                                          new_network_calls_this_branch=cloud.calls - calls)
                        latencies[arm].append(time.perf_counter() - started)
                        predictions[arm].append(prediction)
                        write_json(directory / f"{arm}_question_{index + 1:03d}.json", prediction)
                    print("R4_PREDICT", dataset, revision, index + 1,
                          {arm: predictions[arm][-1]["status"] for arm in arms}, flush=True)
                for arm in arms:
                    path = directory / f"{arm}.jsonl"
                    write_jsonl(path, predictions[arm])
                    runtime = {"typed_build_seconds": build_seconds, "answer_seconds": latencies[arm],
                               "shared_intent_and_narrative_are_separate": True,
                               "semantic_answer_accuracy": None, "gold_content_reads": 0,
                               "status_counts": dict(Counter(row["status"] for row in predictions[arm]))}
                    write_json(directory / f"{arm}_runtime.json", runtime)
                    items.append({"dataset": dataset, "arm": arm, "path": str(path), "sha256": digest(path),
                                  "qa_count": 50, "facts_path": str(previous.CATALOGS[dataset][revision])})
                del engine, retriever
                import gc
                gc.collect()
            write_json(directory / "hybrid_provenance.json", session.provenance())
            if cloud.circuit_open:
                raise ValueError("provider circuit opened; do not score partial cloud experiment")
        previous.verify_pins(dependencies)
        previous.verify_pins(implementation)
        if guard.gold_reads_before_lock or guard.denied:
            raise ValueError("isolation violation; no accepted lock")
        successful = [read_json(path) for path in (output / "cloud").glob("call_*.json")
                      if read_json(path).get("status") == "COMPLETE_PENDING_VALIDATION"]
        if any(not isinstance(call.get("actual_model_version"), str)
               or not call["actual_model_version"].strip() for call in successful):
            raise ValueError("successful call missing actual returned model identity")
        actual_models = {call["actual_model_version"] for call in successful}
        if len(actual_models) != 1:
            raise ValueError("actual returned model identity absent or changed")
        artifacts = previous.attempt_artifact_pins(output)
        write_json(output / "access_log.json", {"events": guard.events, "gold_content_reads": 0,
                   "fpt_content_reads": 0, "gemini_calls": cloud.calls, "network_calls": cloud.calls,
                   "request_cache_hits": cloud.cache_hits, "denied_events": guard.denied,
                   "network_events": guard.network_events, "actual_model_versions": sorted(actual_models),
                   "limitation": "Closed Python program flow/audit hooks, not an OS hostile-code sandbox"})
        expected = {(dataset, arm) for dataset in contexts for arm in [*CONTROLS, *ARMS]}
        if {(item["dataset"], item["arm"]) for item in items} != expected or len(items) != 12:
            raise ValueError("incomplete R4 prediction matrix")
        lock = {"PREDICTIONS_LOCKED": True, "timestamp": now(), "predictions": items,
                "attempt_artifacts": artifacts, "preregistration_sha256": digest(output / "preregistration.json"),
                "access_log_sha256": digest(output / "access_log.json"), "gold_reads_before_lock": 0,
                "fpt_content_reads": 0, "gemini_calls": cloud.calls}
        write_json(output / "prediction_lock.json", lock)
        return {"status": "ALL_R4_PREDICTIONS_LOCKED", "result_sets": 12, "cloud_calls": cloud.calls,
                "gold_content_reads": 0, "fpt_content_reads": 0}
    except Exception as error:
        write_json(output / "failure.json", {"status": "INCOMPLETE_NOT_SCORED", "error_type": type(error).__name__,
                   "timestamp": now(), "completed_sets": items, "gold_reads_before_lock": guard.gold_reads_before_lock,
                   "denied_events": guard.denied, "gemini_calls": cloud.calls})
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, default=OWN.parent)
    parser.add_argument("--output", type=Path, default=OWN / "runs/capability_r4")
    parser.add_argument("--stage", choices=("probe", "predict"), required=True)
    args = parser.parse_args()
    print(json.dumps((probe if args.stage == "probe" else predict)(args.project_root, args.output), ensure_ascii=False, indent=2))
