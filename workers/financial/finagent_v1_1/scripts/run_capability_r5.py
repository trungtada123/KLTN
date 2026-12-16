"""R5 controlled DEV ablation: live shared retrieval, no Gold before all 12 locks."""

import argparse
from collections import Counter
import copy
from datetime import datetime, timezone
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import sys
import time


OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
sys.path.insert(0, str(OWN / "scripts"))

import run_capability_r4 as r4
import run_capability_r2 as previous
import run_live_baseline_r5 as live_baseline
from finagent_v11.engine import validate_roles
from finagent_v11.grounded_answer import GroundedAnswerContract
from finagent_v11.intent_r4 import intent_request, parse_intent_r4
from finagent_v11.intent_r5 import intent_request_r5, parse_intent_r5_with_provenance
from finagent_v11.linked_engine_r4 import empty_prediction, render_linked
from finagent_v11.metric_linking import build_catalog, build_link_request, validate_link_response
from finagent_v11.metric_linking_r5 import build_link_request_r5, validate_link_response_r5
from finagent_v11.narrative import SourceNarrative
from finagent_v11.storage import digest, load_facts, read_json, read_jsonl, verify_v1_integrity, write_json, write_jsonl


CONFIG = OWN / "configs/capability_r5.json"
DATASETS = ("sawaco_dev", "acb_dev2")
ARMS = {
    "r4_control": {"metadata": "r2", "intent": "r4", "binding": "quote_r4"},
    "metadata_only": {"metadata": "r5", "intent": "r4", "binding": "quote_r4"},
    "witness_only": {"metadata": "r2", "intent": "r4", "binding": "index_r5"},
    "query_only": {"metadata": "r2", "intent": "r5", "binding": "quote_r4"},
    "combined": {"metadata": "r5", "intent": "r5", "binding": "index_r5"},
}
CONTROLS = ["full_v1_live_recorded"]
R5_SOURCE_RUN = OWN / "runs/source_metadata_r5_20261015_d"
R5_SOURCE_PINS = {
    "preregistration.json": "a325ca7ad919aae397d8a0e81b094b9e7f34d73ee8160250389facccbe5dbda3",
    "summary.json": "52a6ee353187d58bf80f73770678dd481ca42c1ad60803119e5f869bbcd4b2ae",
    "access_log.json": "60cbb921774b8aa3d8c11f20efc0e60050da5e9e426cbb1d2affd64ba801c819",
}
R2_CATALOGS = {dataset: OWN / f"runs/ingestion_{name}_metadata_r2/facts.jsonl"
               for dataset, name in (("sawaco_dev", "sawaco"), ("acb_dev2", "acb"))}
R5_ARTIFACTS = {"facts.jsonl", "metadata_derivations.jsonl", "source_hierarchy.json",
                "unresolved_numeric_cells.jsonl"}


def require(condition, message):
    if not condition:
        raise ValueError("R5: " + message)


def now():
    return datetime.now(timezone.utc).isoformat()


def boundary(output):
    output = Path(output).resolve()
    require(output.parent == OWN / "runs" and output.name.startswith("capability_r5"),
            "output must be a new own runs/capability_r5* directory")
    return output


def validate_policy(policy):
    required = {
        "revision": "capability_r5", "datasets": list(DATASETS), "qa_count_per_dataset": 50,
        "primary_arm": "combined", "primary_budget": 40, "arms": ARMS, "recorded_controls": CONTROLS,
        "baseline_reference_classification": "RECORDED_FRESH_RUN_REFERENCE",
        "retrieval": "R3_TYPED_HYBRID_LIVE_UNCHANGED",
        "intent_policy": "INDEPENDENT_QUESTION_ONLY_R4_AND_R5_IN_SAME_RUN",
        "model": "gemini-3.5-flash-lite", "temperature": 0,
        "wire_schema_policy": "LINKER_PROVIDER_SIZE_CONSTRAINT_PROJECTION_FULL_LOCAL_VALIDATION",
        "max_user_prompt_characters": 300000, "max_network_calls": 1200,
        "network_budget_classification": "NEW_MATRIX_BUDGET_ONLY_NOT_FROZEN_ALGORITHM_CHANGE",
        "max_attempts": 2, "request_wall_seconds": 90, "request_timeout_seconds": 45,
        "min_interval_seconds": 3.0, "narrative_evidence_budget": 3,
        "raw_dense_top_k": 20, "raw_bm25_top_k": 20, "raw_final_top_k": 5, "rrf_k": 60,
        "strict_numeric_protocol": "configs/benchmark_protocol_v2_r1.json",
        "human_approved_empty_bm25_guard_exception": True,
        "predictions_before_gold": "JOINT_ALL_12_RESULT_SETS",
        "status_projection": "evaluation_r4.numeric_protocol_view_STATUS_ONLY_RUBRIC_V2_UNCHANGED",
        "automatic_release_authorized": False, "fpt_content_reads": 0,
        "hpg_gold_or_predictions": False, "hpg_source_bytes_read": 0,
        "semantic_accuracy": "PENDING_INDEPENDENT_REVIEW_NOT_SELF_JUDGE",
        "historical_numeric_atom_diagnostic": True,
    }
    require(set(policy) == set(required) and all(type(policy[key]) is type(value) and policy[key] == value
            for key, value in required.items()), "unregistered policy or behavioral parameter")


def validate_matrix(items):
    expected = {(dataset, arm) for dataset in DATASETS for arm in [*ARMS, *CONTROLS]}
    require(isinstance(items, list) and len(items) == 12
            and {(item.get("dataset"), item.get("arm")) for item in items} == expected
            and all(type(item.get("qa_count")) is int and item["qa_count"] == 50 for item in items),
            "prediction matrix incomplete or duplicated")


def _inside(root, relative):
    path = (root / relative).resolve()
    require(not Path(relative).is_absolute() and path != root and path.is_relative_to(root),
            "artifact boundary escape")
    require(not any(part.casefold().startswith("qa_gold") or "fpt" in part.casefold()
                    or part.casefold() in {"evaluation", "evaluations"} for part in path.relative_to(root).parts),
            "forbidden annotation/evaluation artifact")
    return path


def _verify_artifacts(root, artifacts):
    require(isinstance(artifacts, dict) and artifacts, "missing artifact hash registry")
    pins = {}
    for relative, item in artifacts.items():
        path = _inside(root, relative)
        expected = item["sha256"] if isinstance(item, dict) else item
        require(digest(path) == expected, "artifact hash drift: " + str(relative))
        if isinstance(item, dict) and "size_bytes" in item:
            require(path.stat().st_size == item["size_bytes"], "artifact size drift")
        pins[str(path)] = expected
    return pins


def verify_baseline_reference(project, baseline):
    baseline = Path(baseline).resolve()
    require(baseline.parent == OWN / "runs" and baseline.name.startswith("live_baseline_r5_"),
            "fresh baseline canonical boundary required")
    require(not (baseline / "failure.json").exists(), "failed baseline cannot be a control")
    lock = read_json(baseline / "prediction_lock.json")
    require(lock.get("PREDICTIONS_LOCKED") is True and lock.get("gold_reads_before_lock") == 0
            and lock.get("fresh_live_baseline") is True and lock.get("gemini_generation_complete") is True,
            "baseline is not complete, fresh and jointly isolated")
    live_baseline.validate_matrix(lock.get("predictions"))
    pins = {str(baseline / "prediction_lock.json"): digest(baseline / "prediction_lock.json")}
    for name in ("preregistration", "access_log"):
        path = baseline / f"{name}.json"
        require(digest(path) == lock[f"{name}_sha256"], "baseline lock metadata drift")
        pins[str(path)] = lock[f"{name}_sha256"]
    access = read_json(baseline / "access_log.json")
    require(access.get("gold_content_reads") == 0 and access.get("fpt_content_reads") == 0
            and access.get("old_predictions_used_for_inference") is False,
            "baseline isolation receipt invalid")
    predictions = {}
    for item in lock["predictions"]:
        dataset = item["dataset"]
        path = (baseline / dataset / "predictions.jsonl").resolve()
        runtime = (baseline / dataset / "prediction_runtime.json").resolve()
        require(item.get("arm") == "full_v1_live" and Path(item["path"]).resolve() == path
                and Path(item["runtime_path"]).resolve() == runtime,
                "baseline canonical prediction/runtime path changed")
        require(digest(path) == item["sha256"] and digest(runtime) == item["runtime_sha256"],
                "baseline prediction/runtime drift")
        predictions[dataset] = dict(item)
        pins[str(path)], pins[str(runtime)] = item["sha256"], item["runtime_sha256"]
    pins.update(_verify_artifacts(baseline, lock.get("attempt_artifacts")))
    return {"path": str(baseline), "classification": "RECORDED_FRESH_RUN_REFERENCE",
            "used_as_input_to_new_predictions": False,
            "prediction_lock_sha256": pins[str(baseline / "prediction_lock.json")],
            "preregistration_sha256": lock["preregistration_sha256"],
            "access_log_sha256": lock["access_log_sha256"], "predictions": predictions, "pins": pins}


def verify_source_metadata(project, contexts):
    root = Path(R5_SOURCE_RUN).resolve()
    pins = {}
    for name, expected in R5_SOURCE_PINS.items():
        path = root / name
        require(digest(path) == expected, "accepted source-only R5 freeze drift: " + name)
        pins[str(path)] = expected
    prereg, summary = read_json(root / "preregistration.json"), read_json(root / "summary.json")
    require(prereg.get("stage") == "R5_SOURCE_ONLY_CATALOG_BUILD"
            and prereg.get("questions_allowed") is False and prereg.get("predictions_allowed") is False
            and prereg.get("network_allowed") is False and prereg.get("not_accuracy_experiment") is True,
            "R5 source-only preregistration invalid")
    require(all(summary.get(key) == 0 for key in ("question_reads", "gold_content_reads", "prediction_reads",
                                                 "gemini_calls", "fpt_content_reads")),
            "R5 source-only isolation receipt invalid")
    input_pins = prereg.get("input_pins")
    require(isinstance(input_pins, dict) and len(input_pins) == 21, "source-only 21-pin registry required")
    hpg = prereg["datasets"]["hpg_dev3"]
    hpg_names = {str(Path(name).resolve()) for name in [hpg["receipt_path"], *hpg["sources"].values()]}
    require(len(hpg_names) == 5 and hpg_names <= set(input_pins), "HPG skipped-pin metadata malformed")
    pin_checks = []
    for name, item in input_pins.items():
        require(isinstance(item, dict) and isinstance(item.get("sha256"), str)
                and len(item["sha256"]) == 64 and type(item.get("size_bytes")) is int
                and item["size_bytes"] >= 0 and type(item.get("hash_only")) is bool,
                "malformed source-only pin metadata")
        if name in hpg_names:
            pin_checks.append({"path": name, "status": "SKIPPED_NOT_IN_EXPERIMENT", "bytes_read": 0})
            continue
        path = Path(name).resolve()
        previous.reject_forbidden_dependencies(project, contexts, [path])
        require(path.is_relative_to(Path(project).resolve()), "unregistered non-HPG source path")
        require(digest(path) == item["sha256"] and path.stat().st_size == item["size_bytes"],
                "R5 source-only input drift")
        pins[str(path)] = item["sha256"]
        pin_checks.append({"path": str(path), "status": "PASS_REHASHED", "hash_only": item["hash_only"]})
    catalog_paths = {}
    for dataset in DATASETS:
        entry = prereg["datasets"][dataset]
        context = contexts[dataset]
        require(entry["source_document_id"] == context["source_document_id"], "R5 source identity drift")
        require(all(Path(entry["sources"][name]).resolve() == Path(path).resolve()
                    for name, path in context["sources"].items() if name in {"tables", "registry", "manifest", "pdf"}),
                "R5 source canonical path drift")
        receipt_path = root / dataset / "facts_manifest.json"
        receipt = read_json(receipt_path)
        require(receipt == summary["datasets"][dataset] and receipt["dataset"] == dataset
                and receipt["source_document_id"] == context["source_document_id"]
                and receipt.get("source_only") is True and receipt["validation"].get("passed") is True,
                "R5 summary/catalog receipt mismatch")
        require(set(receipt["artifact_hashes"]) == R5_ARTIFACTS, "unexpected R5 catalog artifact matrix")
        pins[str(receipt_path)] = digest(receipt_path)
        pins.update(_verify_artifacts(receipt_path.parent, receipt["artifact_hashes"]))
        catalog_paths[dataset] = receipt_path.parent / "facts.jsonl"
    require(sum(item["status"] == "PASS_REHASHED" for item in pin_checks) == 16,
            "R5 used-input pin matrix incomplete")
    return {"root": str(root), "pin_metadata_entries_verified": 21, "input_pins_rehashed": 16,
            "hpg_input_pins_skipped": 5, "hpg_source_bytes_read": 0, "pin_checks": pin_checks,
            "catalogs": {dataset: str(path) for dataset, path in catalog_paths.items()}, "pins": pins}


def load_r5_catalog(path, context):
    path = Path(path).resolve()
    receipt = read_json(path.parent / "facts_manifest.json")
    require(digest(path) == receipt["artifact_hashes"]["facts.jsonl"], "R5 facts drift")
    facts = load_facts(path)
    require(len(facts) == receipt["diagnostics"]["fact_count"]
            and len({fact.fact_id for fact in facts}) == len(facts)
            and all(fact.source_document_id == context["source_document_id"] for fact in facts),
            "R5 fact count/identity drift")
    return facts, receipt


def source_dependencies(project, baseline):
    contexts, pins, _ = live_baseline.source_dependencies(project)
    for context in contexts.values():
        context["c1_path"] = context["recorded_chunks_path"]
    source = verify_source_metadata(project, contexts)
    reference = verify_baseline_reference(project, baseline)
    pins.update(source["pins"])
    pins.update(reference["pins"])
    for dataset, path in R2_CATALOGS.items():
        for item in (path, path.parent / "facts_manifest.json"):
            pins[str(item)] = digest(item)
    pins[str(CONFIG)] = digest(CONFIG)
    previous.reject_forbidden_dependencies(project, contexts, pins)
    return contexts, pins, source, reference


def implementation_pins():
    scripts = ["run_capability_r5.py", "run_capability_r4.py", "run_capability_r2.py", "run_live_baseline_r5.py",
               "evaluate_capability_r5.py", "evaluate_capability_r4.py", "evaluate_live_baseline_r5.py"]
    files = [*sorted((OWN / "src").rglob("*.py")), *[OWN / "scripts" / name for name in scripts],
             CONFIG, OWN / "configs/benchmark_protocol_v2_r1.json"]
    return {str(path.resolve()): digest(path) for path in files}


class R5Guard(r4.R4Guard):
    def __init__(self, project, allowed, output, golds, baseline):
        super().__init__(project, allowed, output, golds)
        self.baseline = Path(baseline).resolve()
        self.reference_projection_enabled = False
        self.hash_only = False

    def check(self, path, writing=False):
        if isinstance(path, int):
            return
        try:
            target = Path(os.fsdecode(path)).resolve()
        except (TypeError, ValueError):
            return
        relative = target.relative_to(self.project) if target.is_relative_to(self.project) else Path(target.name)
        parts = [part.casefold() for part in relative.parts]
        forbidden = any(part.startswith("qa_gold") or "fpt" in part
                        or part.startswith("hpg_") or part == "ingestion_hpg_v1" for part in parts)
        if forbidden:
            self.gold_reads_before_lock += int(not writing and any(part.startswith("qa_gold") for part in parts))
            self.denied.append({"path": str(target), "writing": writing})
            raise PermissionError("R5 Gold/FPT/HPG content prohibited")
        if self.hash_only and not writing and str(target) in self.allowed:
            self.events.append({"path": str(target), "access": "hash_only", "not_inference_content": True})
            return
        old_runs = self.project / "finagent_final/runs"
        c1_corpora = {self.project / "finagent_final/runs/dev_regression/upstream/chunks_c1.jsonl",
                      self.project / "finagent_final/runs/acb_heldout/predictions/upstream/chunks_c1.jsonl"}
        if target.is_relative_to(old_runs) and (writing or target not in c1_corpora or str(target) not in self.allowed):
            self.denied.append({"path": str(target), "writing": writing})
            raise PermissionError("old frozen run artifacts are integrity-only, not R5 inference content")
        if target.is_relative_to(self.baseline) and not self.reference_projection_enabled:
            self.denied.append({"path": str(target), "writing": writing})
            raise PermissionError("fresh baseline reference is not an inference input")
        return super().check(target, writing)


def transport(secret, output, policy):
    validate_policy(policy)
    cloud = r4.transport(secret, output, {**policy, "max_network_calls": 600})
    # Preregistered experiment budget only; every per-request transport rule is inherited.
    cloud.max_calls = policy["max_network_calls"]
    write_json(Path(output) / "cloud/matrix_budget.json", {
        "classification": policy["network_budget_classification"], "max_network_attempts": 1200,
        "base_transport_constructor_budget": 600, "per_request_attempts": 2,
        "request_timeout_seconds": 45, "request_wall_seconds": 90, "min_interval_seconds": 3.0,
        "model": policy["model"], "temperature": 0, "per_request_algorithm_unchanged": True})
    return cloud


def _fatal_cloud(cloud):
    if cloud.circuit_open or cloud.calls >= cloud.max_calls:
        raise RuntimeError("R5 provider circuit or matrix network budget exhausted; incomplete run cannot be scored")


def _verify_pins(pins, guard):
    guard.hash_only = True
    try:
        previous.verify_pins(pins)
    finally:
        guard.hash_only = False


def _dataset_configs(contexts):
    result = {}
    for dataset, context in contexts.items():
        config = dict(context["config"])
        config.update(source_document_id=context["source_document_id"],
                      registry_path=str(context["sources"]["registry"]),
                      registry_sha256=context["source_hashes"]["registry"],
                      tables_path=str(context["sources"]["tables"]),
                      chunks_path=str(context["c1_path"]))
        result[dataset] = config
    return result


def _preregister(project, output, baseline, runtime=None):
    project, output = Path(project).resolve(), boundary(output)
    require(not output.exists(), "append-only run already exists")
    policy = read_json(CONFIG)
    validate_policy(policy)
    integrity = verify_v1_integrity(project)
    contexts, dependencies, source, reference = source_dependencies(project, baseline)
    implementation = implementation_pins()
    output.mkdir()
    prereg = {"stage": "PRE_GOLD", "timestamp": now(), "policy": policy,
              "implementation_pins": implementation, "dependency_pins": dependencies,
              "v1_integrity": integrity, "gold_reads": 0, "fpt_content_reads": 0, "hpg_source_bytes_read": 0,
              "dataset_configs": _dataset_configs(contexts),
              "catalogs": {dataset: {"r2": str(R2_CATALOGS[dataset]), "r5": source["catalogs"][dataset]}
                           for dataset in DATASETS},
              "source_metadata_verification": source, "baseline_reference": reference,
              "ablation_interpretation": "FIVE_ARMS_ONE_FACTOR_CHANGES_PLUS_COMBINED_NOT_FULL_FACTORIAL",
              "component_effect_reference": "FRESH_R4_CONTROL_WITHIN_NEW_TYPED_FACT_PIPELINE",
              "full_v1_comparison_interpretation": "SEPARATE_ARCHITECTURE_REFERENCE_NOT_ISOLATED_PATCHES_ON_FULL_V1",
              "baseline_reference_not_input_to_new_predictions": True,
              "semantic_review_not_replaced_by_model_self_judging": True}
    if runtime is not None:
        prereg.update(runtime_packages=runtime, python_version=sys.version)
    write_json(output / "preregistration.json", prereg)
    return contexts, policy, dependencies, implementation, source, reference, prereg


def preflight(project, output, baseline):
    _, _, _, _, _, _, prereg = _preregister(project, output, baseline)
    result = {"status": "R5_PREFLIGHT_ONLY_NOT_INFERENCE", "datasets": list(DATASETS),
              "result_sets_planned": 12, "source_input_pins_rehashed": 16,
              "hpg_input_pins_skipped": 5, "gold_content_reads": 0, "model_calls": 0,
              "preregistration_sha256": digest(Path(output) / "preregistration.json")}
    write_json(Path(output) / "preflight.json", result)
    return result


def probe(project, output):
    """Provider schema compatibility only, using four entirely synthetic requests."""
    from finagent_v11.models import Fact
    output = boundary(output)
    require(not output.exists(), "synthetic probe output already exists")
    policy = read_json(CONFIG)
    validate_policy(policy)
    secret = r4.load_secret()
    output.mkdir()
    cloud = r4.transport(secret, output, {**policy, "max_network_calls": 8})
    del secret
    write_json(output / "probe_budget.json", {"classification": "SYNTHETIC_CONTRACT_PROBE_ONLY",
               "max_network_attempts": 8, "max_attempts_per_request": 2,
               "documents_read": 0, "gold_content_reads": 0})
    question = "Tổng tài sản riêng tại ngày 30/6/2025 là bao nhiêu Triệu VND?"
    try:
        r4_spec = parse_intent_r4(cloud.propose(**intent_request(question)), question)
        r5_spec, sidecar = parse_intent_r5_with_provenance(cloud.propose(**intent_request_r5(question)), question)
        require(r4_spec.task == r5_spec.task == "lookup" and not r5_spec.clarification_reasons,
                "synthetic intent cannot produce a resolved lookup")
        fact = Fact("synthetic-r5-fact", "synthetic-r5-doc", "synthetic-r5-cell", "synthetic-r5-table",
                    "synthetic-r5-block", 1, 1, 1, "123", "123", "Tổng tài sản",
                    metric_path=("Tài sản", "Tổng tài sản"), column_path=("30/6/2025",),
                    period_end="2025-06-30", period_kind="instant", unit="Triệu VND",
                    scope="separate", basis="as_reported", table_title="Bảng cân đối kế toán riêng",
                    grounding={"page": 1, "box": {"xmin": .1, "ymin": .1, "xmax": .2, "ymax": .2}})
        candidates, by_id = {"value": [fact.fact_id]}, {fact.fact_id: fact}
        request = build_link_request_r5(r5_spec, candidates, by_id)
        payload = cloud.propose(stage="metric_link", system_prompt=request["system_prompt"],
                                user_prompt=json.dumps(request["payload"], ensure_ascii=False),
                                response_schema=request["response_schema"])
        linked = validate_link_response_r5(payload, r5_spec, candidates, by_id,
                                           expected_catalog_sha256=request["catalog_sha256"])
        require(linked["status"] == "MODEL_PROPOSED_BINDINGS", "synthetic index link did not select candidate")
        quote = "Công ty áp dụng phương pháp bình quân gia quyền."
        block = {"source_document_id": "synthetic-r5-doc", "source_unit_id": "synthetic-r5-text",
                 "source_type": "text", "block_id": "synthetic-r5-text", "page": 1,
                 "grounding": fact.grounding, "text": quote}
        contract = GroundedAnswerContract("Công ty áp dụng phương pháp tính giá nào?", [block],
                                         source_document_id="synthetic-r5-doc")
        narrative_request = contract.build_request()
        payload = cloud.propose(stage="narrative", system_prompt=narrative_request["system_prompt"],
                                user_prompt=narrative_request["user_prompt"], response_schema=narrative_request["response_schema"])
        require(contract.validate(payload)["status"] == "MODEL_GROUNDED_DRAFT_REQUIRES_REVIEW",
                "synthetic narrative contract did not validate")
        result = {"status": "SYNTHETIC_R5_PROBE_ONLY_NOT_BENCHMARK", "schema_valid": True,
                  "stages_passed": ["intent_r4", "intent_r5", "index_link_r5", "grounded_narrative"],
                  "cloud_calls": cloud.calls, "max_network_attempts": 8, "model": cloud.model,
                  "r5_question_constraint_provenance": sidecar,
                  "gold_content_reads": 0, "document_content_reads": 0}
        write_json(output / "result.json", result)
        return result
    except Exception as error:
        write_json(output / "failure.json", r4.safe_error("synthetic_probe", error))
        raise


def _intent_specs(questions, cloud, directory):
    specs, failures = {}, {}
    for revision, request_builder, parser in (("r4", intent_request, parse_intent_r4),
                                              ("r5", intent_request_r5, parse_intent_r5_with_provenance)):
        specs[revision], failures[revision], rows = [], {}, []
        for index, row in enumerate(questions):
            before, calls = time.perf_counter(), cloud.calls
            try:
                payload = cloud.propose(**request_builder(row["question"]))
                parsed = parser(payload, row["question"])
                spec, sidecar = parsed if revision == "r5" else (parsed, None)
                specs[revision].append(spec)
                record = {"qa_id": row["qa_id"], "query_spec": spec.to_dict()}
                if sidecar is not None:
                    record["question_constraint_provenance"] = sidecar
            except (ValueError, TimeoutError) as error:
                _fatal_cloud(cloud)
                specs[revision].append(None)
                failures[revision][index] = r4.safe_error("intent", error)
                record = {"qa_id": row["qa_id"], **failures[revision][index]}
            record.update(latency_seconds=time.perf_counter() - before, network_calls=cloud.calls - calls)
            rows.append(record)
            print("R5_INTENT", directory.name, revision, index + 1, "OK" if specs[revision][-1] else "ERROR", flush=True)
        write_jsonl(directory / f"queryspec_{revision}.jsonl", rows)
    return specs, failures


def _narratives(questions, specs, registries, session, cloud, context, budget):
    by_id = {row["source_unit_id"]: row for row in registries}
    narrative = SourceNarrative(registries, session=session, evidence_budget=budget)
    predictions = {}
    for index, row in enumerate(questions):
        selected = [specs[revision][index] for revision in ("r4", "r5")
                    if specs[revision][index] is not None and specs[revision][index].task == "narrative"
                    and not specs[revision][index].clarification_reasons]
        if not selected:
            continue
        base = empty_prediction(selected[0])
        try:
            excerpt = narrative.answer(row["question"])
            blocks = [by_id[citation["source_unit_id"]] for citation in excerpt["citations"]]
            contract = GroundedAnswerContract(row["question"], blocks,
                                             source_document_id=context["source_document_id"], evidence_budget=budget)
            request = contract.build_request()
            payload = cloud.propose(stage="narrative", system_prompt=request["system_prompt"],
                                    user_prompt=request["user_prompt"], response_schema=request["response_schema"])
            base.update(contract.validate(payload))
            base["retrieval"] = excerpt.get("retrieval", {})
        except (ValueError, TimeoutError) as error:
            _fatal_cloud(cloud)
            base.update(r4.safe_error("narrative", error))
        predictions[index] = base
    return predictions


def _linked_prediction(spec, retrieval, by_id, binding, cloud):
    prediction = empty_prediction(spec)
    prediction["retrieval"] = retrieval
    if not any(result["candidates"] for result in retrieval.values()):
        prediction["reasons"] = ["no_eligible_candidates"]
        return prediction
    try:
        request = (build_link_request_r5 if binding == "index_r5" else build_link_request)(spec, retrieval, by_id)
        payload = cloud.propose(stage="metric_link", system_prompt=request["system_prompt"],
                                user_prompt=json.dumps(request["payload"], ensure_ascii=False),
                                response_schema=request["response_schema"])
        proposal = (validate_link_response_r5(payload, spec, retrieval, by_id,
                                            expected_catalog_sha256=request["catalog_sha256"])
                    if binding == "index_r5" else validate_link_response(payload, spec, retrieval, by_id))
        prediction = render_linked(spec, proposal, retrieval, by_id=by_id)
        prediction["link_request_sha256"] = request["request_sha256"]
        if binding == "index_r5":
            prediction["link_catalog_sha256"] = request["catalog_sha256"]
    except (ValueError, TimeoutError) as error:
        _fatal_cloud(cloud)
        prediction.update(r4.safe_error("metric_link", error))
    return prediction


def _project_controls(reference, contexts, output, guard, items):
    guard.reference_projection_enabled = True
    for dataset in DATASETS:
        item = reference["predictions"][dataset]
        rows = read_jsonl(item["path"])
        questions = read_jsonl(contexts[dataset]["questions_path"])
        require(len(rows) == 50 and [row["qa_id"] for row in rows] == item["qa_ids"]
                and all(row["qa_id"] == question["qa_id"] and row["question"] == question["question"]
                        for row, question in zip(rows, questions)), "baseline reference question/order drift")
        path = output / dataset / "full_v1_live_recorded.jsonl"
        shutil.copyfile(item["path"], path)
        require(digest(path) == item["sha256"], "baseline control byte-copy drift")
        write_json(path.parent / "full_v1_live_recorded_provenance.json", {
            "classification": "RECORDED_FRESH_RUN_REFERENCE", "source_path": item["path"],
            "source_sha256": item["sha256"], "byte_exact_copy": True,
            "fresh_embeddings_in_this_arm": False, "used_as_input_to_new_predictions": False})
        items.append({"dataset": dataset, "arm": "full_v1_live_recorded", "path": str(path),
                      "sha256": digest(path), "qa_count": 50, "classification": "RECORDED_FRESH_RUN_REFERENCE"})
    guard.reference_projection_enabled = False


def predict(project, output, baseline):
    from finagent_v11.hybrid import FrozenHybridSession, TypedHybridRetriever
    runtime = {name: importlib.metadata.version(name) for name in (
        "numpy", "rank-bm25", "torch", "faiss-cpu", "sentence-transformers", "transformers",
        "httpx", "httpcore", "anyio", "certifi", "idna", "h11", "python-dotenv")}
    live_baseline.verify_runtime_versions(runtime)
    secret = r4.load_secret()
    contexts, policy, dependencies, implementation, source, reference, prereg = _preregister(project, output, baseline, runtime)
    project, output = Path(project).resolve(), boundary(output)
    previous.configure_heavy_runtime(project)
    guard = R5Guard(project, dependencies, output,
                    [project / context["config"]["gold_path"] for context in contexts.values()], baseline)
    guard.install()
    cloud = transport(secret, output, policy)
    del secret
    items = []
    try:
        session = FrozenHybridSession(project, allow_empty_token_guard_exception=True)
        for dataset, context in contexts.items():
            print("R5_DATASET", dataset, flush=True)
            directory = output / dataset
            directory.mkdir()
            questions = read_jsonl(context["questions_path"])
            previous.validate_questions(questions)
            registries = read_jsonl(context["sources"]["registry"])
            r2_facts, r2_receipt = r4.load_catalog(R2_CATALOGS[dataset])
            require(r2_receipt["source_document_id"] == context["source_document_id"]
                    and all(row["sha256"] == context["source_hashes"][name]
                            for name, row in r2_receipt["sources"].items()), "R2 catalog source drift")
            r5_facts, _ = load_r5_catalog(source["catalogs"][dataset], context)
            catalogs = {"r2": r2_facts, "r5": r5_facts}
            for revision, facts in catalogs.items():
                write_json(directory / f"metric_catalog_{revision}.json", build_catalog(facts))
            specs, failures = _intent_specs(questions, cloud, directory)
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
            narratives = _narratives(questions, specs, registries, session, cloud, context,
                                     policy["narrative_evidence_budget"])
            write_jsonl(directory / "narrative_shared.jsonl", [
                {"qa_id": questions[index]["qa_id"], **prediction} for index, prediction in narratives.items()])
            for revision in ("r2", "r5"):
                started = time.perf_counter()
                facts = catalogs[revision]
                retriever = TypedHybridRetriever(facts, session, candidate_budget=policy["primary_budget"])
                retriever.prepare_operands(operand for variant in specs.values() for spec in variant
                                           if spec is not None for operand in spec.operands)
                build_seconds = time.perf_counter() - started
                arms = {name: settings for name, settings in ARMS.items() if settings["metadata"] == revision}
                predictions, latencies = {arm: [] for arm in arms}, {arm: [] for arm in arms}
                for index, row in enumerate(questions):
                    for arm, settings in arms.items():
                        before, calls = time.perf_counter(), cloud.calls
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
                            retrieval = {operand.role: retriever.retrieve(operand) for operand in spec.operands}
                            prediction = _linked_prediction(spec, retrieval, retriever.by_id, settings["binding"], cloud)
                        prediction.update(qa_id=row["qa_id"], question=row["question"],
                                          candidate_revision="capability_r5", benchmark_arm=arm,
                                          human_review_required=True, automatic_release_authorized=False,
                                          new_network_calls_this_branch=cloud.calls - calls)
                        latencies[arm].append(time.perf_counter() - before)
                        predictions[arm].append(prediction)
                        write_json(directory / f"{arm}_question_{index + 1:03d}.json", prediction)
                    print("R5_PREDICT", dataset, revision, index + 1,
                          {arm: predictions[arm][-1]["status"] for arm in arms}, flush=True)
                for arm in arms:
                    path, runtime_path = directory / f"{arm}.jsonl", directory / f"{arm}_runtime.json"
                    write_jsonl(path, predictions[arm])
                    write_json(runtime_path, {"typed_build_seconds": build_seconds, "answer_seconds": latencies[arm],
                                             "shared_intents_and_narrative_are_separate": True,
                                             "semantic_answer_accuracy": None, "gold_content_reads": 0,
                                             "status_counts": dict(Counter(row["status"] for row in predictions[arm]))})
                    items.append({"dataset": dataset, "arm": arm, "path": str(path), "sha256": digest(path),
                                  "qa_count": 50, "facts_path": str(R2_CATALOGS[dataset] if revision == "r2" else source["catalogs"][dataset]),
                                  "runtime_path": str(runtime_path), "runtime_sha256": digest(runtime_path)})
                del retriever
                import gc
                gc.collect()
            write_json(directory / "hybrid_provenance.json", session.provenance())
        require(len(items) == 10, "all new predictions required before projecting recorded baseline")
        _project_controls(reference, contexts, output, guard, items)
        validate_matrix(items)
        _verify_pins(dependencies, guard)
        _verify_pins(implementation, guard)
        require(guard.gold_reads_before_lock == 0 and not guard.denied, "joint Gold isolation failed")
        successful = [read_json(path) for path in (output / "cloud").glob("call_*.json")
                      if read_json(path).get("status") == "COMPLETE_PENDING_VALIDATION"]
        require(all(isinstance(item.get("actual_model_version"), str) and item["actual_model_version"].strip()
                    for item in successful), "actual model identity absent")
        actual_models = {item["actual_model_version"] for item in successful}
        require(len(actual_models) == 1, "actual model identity absent or changed")
        artifacts = previous.attempt_artifact_pins(output)
        write_json(output / "access_log.json", {"events": guard.events, "gold_content_reads": 0,
                   "fpt_content_reads": 0, "hpg_source_bytes_read": 0, "gemini_calls": cloud.calls,
                   "network_calls": cloud.calls, "request_cache_hits": cloud.cache_hits,
                   "denied_events": guard.denied, "network_events": guard.network_events,
                   "actual_model_versions": sorted(actual_models),
                   "recorded_baseline_used_as_input_to_new_predictions": False,
                   "recorded_reference_projected_after_all_new_predictions": True,
                   "limitation": "Closed Python flow/audit hooks, not an OS hostile-code sandbox"})
        write_json(output / "prediction_lock.json", {"PREDICTIONS_LOCKED": True, "timestamp": now(),
                   "predictions": items, "attempt_artifacts": artifacts,
                   "preregistration_sha256": digest(output / "preregistration.json"),
                   "access_log_sha256": digest(output / "access_log.json"),
                   "gold_reads_before_lock": 0, "fpt_content_reads": 0, "hpg_source_bytes_read": 0,
                   "gemini_calls": cloud.calls, "production_release_approved": False})
        return {"status": "ALL_R5_PREDICTIONS_LOCKED", "result_sets": 12,
                "cloud_calls": cloud.calls, "gold_content_reads": 0, "fpt_content_reads": 0}
    except Exception as error:
        write_json(output / "failure.json", {"status": "INCOMPLETE_NOT_SCORED", "timestamp": now(),
                   "error_type": type(error).__name__, "completed_sets": items,
                   "gold_reads_before_lock": guard.gold_reads_before_lock,
                   "denied_events": guard.denied, "gemini_calls": cloud.calls})
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, default=OWN.parent)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--stage", choices=("preflight", "probe", "predict"), required=True)
    args = parser.parse_args()
    if args.stage == "probe":
        result = probe(args.project_root, args.output)
    else:
        require(args.baseline is not None, "--baseline locked fresh run is required")
        function = preflight if args.stage == "preflight" else predict
        result = function(args.project_root, args.output, args.baseline)
    print(json.dumps(result, ensure_ascii=False, indent=2))
