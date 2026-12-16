"""Offline two-arm measurement of a bounded source-row representation change.

Predict uses accepted intermediate candidates and held-fixed raw retrieval.
Evaluate is a separate process and opens Gold only after the joint barrier.
"""

import argparse
from collections import defaultdict
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import gc
import hashlib
import importlib
import importlib.metadata
import json
import os
from pathlib import Path
import sys
import tempfile
import time


OWN = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    initial_cache = OWN / ".runtime_cache"
    initial_cache.mkdir(exist_ok=True)
    sys.dont_write_bytecode = True
    sys.pycache_prefix = tempfile.mkdtemp(prefix="row_cli_bootstrap_", dir=initial_cache)
sys.path.insert(0, str(OWN / "src"))
sys.path.insert(0, str(OWN / "scripts"))

from finagent_v11.storage import audit_path, digest, read_json, read_jsonl, write_json, write_jsonl
from finagent_v11.frozen_reference_r5 import verify_frozen_package, _frozen_imports


DATASETS = ("sawaco_dev", "acb_dev2")
ARMS = ("control", "row_description")
BASELINE = OWN / "runs/live_baseline_r5_outcomes_20261021_a"
BASELINE_LOCK_SHA256 = "7065a8a8d9ab6c189e44da673bc5bca666e20afb420ac11514c1b86d674285af"
PROTOCOL = OWN / "docs/source_row_description_protocol_20261021.md"
CLASSIFICATION = "DETERMINISTIC_INTERMEDIATE_COUNTERFACTUAL_NOT_FRESH_END_TO_END"
INPUT_FILES = ("structure_candidates.jsonl", "atomic_rankings.jsonl", "raw_top5.jsonl",
               "upstream/tables_reconstructed.json", "upstream/chunks_c1.jsonl",
               "upstream/source_registry.jsonl", "upstream/document_manifest.json")
LAYER_FILES = {"structured_answer_plans.jsonl": "structured_plans",
               "inference_trace.jsonl": "trace", "e1_plans.jsonl": "e1_plans",
               "operation_predictions.jsonl": "operation_predictions",
               "c2_predictions.jsonl": "c2_predictions"}
POLICY = {"classification": CLASSIFICATION, "datasets": list(DATASETS), "arms": list(ARMS),
          "qa_count_per_dataset": 50, "raw_retrieval": "HELD_FIXED_ACCEPTED_BASELINE",
          "scorer": "EXACT_FROZEN_ATOMIC_BM25_BGE_M3", "atomic": True,
          "max_seq_length": 1024, "batch_size": 32, "precision": "float32",
          "normalize_embeddings": True, "rrf_k": 60, "new_raw_retrieval": False,
          "gemini_calls": 0, "network_calls": 0, "final_answers_generated": False,
          "answer_accuracy": None, "narrative_semantic_accuracy": None,
          "backend_gate": {"acb": "GroundedPlanComplete_OR_EvidenceCompleteSelection_count_increase",
                           "preservation": "NO_PRIOR_COMPLETE_CANONICAL_PLAN_LOSS_EITHER_DATASET",
                           "sawaco": "NO_AGGREGATE_BACKEND_METRIC_DECREASE",
                           "calculation": "NO_OPERATION_OPERAND_ROLE_RESULT_PLAN_DECREASE_EITHER_DATASET"},
          "automatic_release_authorized": False, "production_release_approved": False}


def require(condition, message):
    if not condition:
        raise ValueError("SOURCE_ROW_MEASUREMENT: " + message)


def now():
    return datetime.now(timezone.utc).isoformat()


def reject_annotations(value):
    if isinstance(value, dict):
        for key, item in value.items():
            folded = str(key).casefold()
            require(not folded.startswith("gold") and folded not in {
                "category", "expected_answer", "expected_trace", "routing_label",
                "calculation_trace", "information_required", "top5_support_label"},
                "annotation in inference payload")
            reject_annotations(item)
    elif isinstance(value, list):
        for item in value:
            reject_annotations(item)


def questions_from_raw(rows, count=50):
    reject_annotations(rows)
    require(isinstance(rows, list) and len(rows) == count, "question count drift")
    questions = [{"qa_id": row.get("qa_id"), "question": row.get("question")} for row in rows]
    require(all(all(isinstance(value, str) and value.strip() for value in row.values())
                and set(row) == {"qa_id", "question"} for row in questions), "question schema drift")
    require(len({row["qa_id"] for row in questions}) == count, "duplicate question ID")
    return questions


def flatten_instances(rows):
    """Reproduce frozen representation materialization, retaining candidate order."""
    questions = questions_from_raw(rows, count=len(rows))
    question_rows, instance_rows, by_qa = [], [], defaultdict(list)
    for question_index, (question, record) in enumerate(zip(questions, rows)):
        qa_id = question["qa_id"]
        candidates = record.get("candidates")
        require(isinstance(candidates, list) and record.get("candidate_count") == len(candidates),
                "candidate count drift")
        ids = [candidate.get("candidate_id") for candidate in candidates]
        require(all(isinstance(identifier, str) and identifier for identifier in ids)
                and len(ids) == len(set(ids)), "duplicate/invalid candidate ID")
        question_rows.append({"question_index": question_index, **question})
        by_qa[qa_id] = []
        for candidate in candidates:
            row = {"instance_index": len(instance_rows),
                   "instance_id": f"{qa_id}::{candidate['candidate_id']}", "qa_id": qa_id,
                   "candidate_id": candidate["candidate_id"],
                   "candidate_type": candidate.get("candidate_type"),
                   "candidate_role": candidate.get("candidate_role"),
                   "selector_text": candidate.get("selector_text") or "",
                   "best_owner_rank": candidate.get("best_owner_rank") or 999,
                   **{field: candidate.get(field) for field in ("page", "table_id", "row", "col")}}
            instance_rows.append(row)
            by_qa[qa_id].append(row)
    return {"question_rows": question_rows, "instance_rows": instance_rows,
            "instances_by_qa": dict(by_qa)}


def validate_arm_matrix(items, qa_by_dataset, count=50):
    expected = {(dataset, arm) for dataset in DATASETS for arm in ARMS}
    require(isinstance(items, list) and all(isinstance(item, dict) for item in items), "matrix schema")
    observed = [(item.get("dataset"), item.get("arm")) for item in items]
    require(len(observed) == len(expected) and set(observed) == expected, "incomplete/duplicate arm matrix")
    require(set(qa_by_dataset) == set(DATASETS), "question dataset matrix drift")
    for item in items:
        ids = qa_by_dataset[item["dataset"]]
        require(len(ids) == len(set(ids)) == count and type(item.get("qa_count")) is int
                and item["qa_count"] == count and item.get("qa_ids") == ids, "arm IDs/count/order drift")


def sensitive_path(path, runtime_source=False):
    parts = [part.casefold() for part in Path(path).parts]
    return (any(part.startswith(("qa_gold", ".env")) or "fpt" in part or "hpg" in part
                or part.startswith("acb_top5_audit") for part in parts)
            or (not runtime_source and any(part.startswith("annotations")
                or part in {"evaluation", "evaluations"} for part in parts)))


class PolicyGuard:
    """Python audit boundary, not an OS sandbox; inactive outside its stage."""

    def __init__(self, project, allowed, output, cache_roots=(), read_roots=(), golds=()):
        self.project, self.output = Path(project).resolve(), Path(output).resolve()
        self.allowed = {Path(path).resolve() for path in allowed}
        self.cache_roots = tuple(Path(path).resolve() for path in cache_roots)
        self.read_roots = tuple(Path(path).resolve() for path in read_roots)
        self.golds = {Path(path).resolve() for path in golds}
        self.events, self.denied = [], []
        self.active = False
        self.hash_only = False
        self.gold_content_reads = 0
        self.bootstrap_pycache_prefix = None

    def check(self, path, writing=False):
        if isinstance(path, int):
            return
        requested = Path(os.path.abspath(os.fsdecode(path)))
        target = requested.resolve()
        if (self.bootstrap_pycache_prefix is not None and requested.suffix == ".pyc"
                and requested.is_relative_to(self.bootstrap_pycache_prefix)):
            if not writing and not os.path.lexists(requested):
                self.events.append({"path": str(requested), "access": "bytecode_cache_miss"})
                return
            self.denied.append({"path": str(requested), "writing": writing, "reason": "UNVERIFIED_BYTECODE"})
            raise PermissionError("bootstrap bytecode must remain absent; execute verified source only")
        permitted_gold = target in self.golds and not writing
        evaluation_output = bool(self.golds) and target.is_relative_to(self.output / "evaluation")
        evaluator_code = (target in self.allowed and not writing
            and target.is_relative_to(self.project / "finagent_final/src/finagent/evaluation")
            and (self.hash_only or bool(self.golds)))
        runtime_source = (not writing and target.suffix == ".py"
            and any(target.is_relative_to(root) for root in self.read_roots))
        if sensitive_path(target, runtime_source=runtime_source) and not (permitted_gold or evaluation_output or evaluator_code):
            self.denied.append({"path": str(target), "writing": writing, "reason": "FORBIDDEN_PATH"})
            raise PermissionError("Gold/secret/unseen/audit/evaluation unavailable to prediction")
        if writing:
            permitted = (target not in self.allowed and
                         (target.is_relative_to(self.output)
                          or any(target.is_relative_to(root) for root in self.cache_roots)))
        else:
            permitted = (target in self.allowed or target.is_relative_to(self.output) or permitted_gold
                         or any(target.is_relative_to(root) for root in self.cache_roots + self.read_roots)
                         or not target.is_relative_to(self.project))
        if not permitted:
            self.denied.append({"path": str(target), "writing": writing, "reason": "UNREGISTERED_OR_READONLY"})
            raise PermissionError("unregistered input or write outside append-only output/cache")
        self.gold_content_reads += int(permitted_gold)
        if target.is_relative_to(self.project) and not any(target.is_relative_to(root)
                for root in self.cache_roots + self.read_roots):
            self.events.append({"path": str(target), "access": "write" if writing else "hash_only" if evaluator_code and self.hash_only else "read"})

    def network(self, event, args):
        if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.sendmsg",
                     "subprocess.Popen", "os.system"}:
            self.denied.append({"event": event, "reason": "OFFLINE_STAGE"})
            raise PermissionError("network and child processes disabled")

    def install(self):
        sys.dont_write_bytecode = True
        bootstrap_root = self.output / "bootstrap_pycache"
        bootstrap_root.mkdir(exist_ok=True)
        require(bootstrap_root.resolve().parent == self.output, "bootstrap cache boundary")
        # -B disables writes but still reads existing caches; start with none.
        self.bootstrap_pycache_prefix = Path(tempfile.mkdtemp(prefix="stage_", dir=bootstrap_root)).resolve()
        sys.pycache_prefix = str(self.bootstrap_pycache_prefix)

        def audit(event, args):
            if not self.active:
                return
            self.network(event, args)
            if event == "open" and args and not isinstance(args[0], int):
                mode, flags = str(args[1] or ""), args[2] if len(args) > 2 else 0
                self.check(args[0], any(c in mode for c in "wax+") or bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)))
            elif event in {"os.mkdir", "os.remove", "os.rmdir"}:
                index = 2 if event == "os.mkdir" else 1
                self.check(audit_path(args[0], args[index] if len(args) > index else None), True)
            elif event in {"os.rename", "os.link"}:
                for index in (0, 1):
                    directory = args[index + 2] if len(args) > index + 2 else None
                    self.check(audit_path(args[index], directory), True)
            elif event == "os.symlink":
                self.check(audit_path(args[1], args[2] if len(args) > 2 else None), True)
        sys.addaudithook(audit)
        self.active = True


def artifact_pins(output):
    output = Path(output).resolve()
    excluded = {"prediction_lock.json", "access_log.json", "failure.json"}
    result = {}
    for path in sorted(output.rglob("*")):
        if path.is_file() and path.relative_to(output).as_posix() not in excluded:
            require(path.resolve().is_relative_to(output), "artifact escape")
            result[path.relative_to(output).as_posix()] = {"sha256": digest(path), "size_bytes": path.stat().st_size}
    return result


def verify_artifact_pins(output, pins):
    output = Path(output).resolve()
    require(isinstance(pins, dict) and pins, "empty artifact pins")
    for name, pin in pins.items():
        path = (output / name).resolve()
        require(not Path(name).is_absolute() and path != output and path.is_relative_to(output), "artifact path escape")
        require(path.is_file() and digest(path) == pin.get("sha256")
                and path.stat().st_size == pin.get("size_bytes"), "artifact drift: " + name)
    require(artifact_pins(output) == pins, "unpinned artifact or sidecar drift")


def verify_pins(pins, guard=None):
    require(isinstance(pins, dict) and pins, "empty input/code pins")
    previous = guard.hash_only if guard else None
    if guard:
        guard.hash_only = True
    try:
        for name, expected in pins.items():
            target = Path(name).resolve()
            evaluator_code = target.is_relative_to(OWN.parent / "finagent_final/src/finagent/evaluation")
            require(not sensitive_path(name) or evaluator_code, "forbidden inference dependency")
            require(digest(name) == expected, "input/code drift: " + str(name))
    finally:
        if guard:
            guard.hash_only = previous


@contextmanager
def frozen_modules(root, pins, guard):
    """Package integrity hashes may read evaluator code, never its data inputs."""
    context = _frozen_imports(root, pins)
    guard.hash_only = True
    try:
        context.__enter__()
    finally:
        guard.hash_only = False
    try:
        yield
    finally:
        guard.hash_only = True
        try:
            context.__exit__(*sys.exc_info())
        finally:
            guard.hash_only = False


def boundary(output):
    output = Path(output)
    output = (OWN / output).resolve() if not output.is_absolute() else output.resolve()
    require(output.parent == OWN / "runs" and output.name.startswith("source_row_description_"), "output boundary")
    return output


def implementation_pins():
    paths = {Path(__file__).resolve(), OWN / "scripts/source_row_description.py", PROTOCOL,
             OWN / "scripts/run_live_baseline_r5.py", OWN / "scripts/run_capability_r2.py"}
    paths.update((OWN / "src").rglob("*.py"))
    return {str(path): digest(path) for path in sorted(paths)}


def accepted_inputs(project):
    """Metadata-only discovery, then hash every allowlisted intermediate/source."""
    source_lock = BASELINE / "prediction_lock.json"
    require(digest(source_lock) == BASELINE_LOCK_SHA256, "accepted baseline lock changed")
    lock = read_json(source_lock)
    require(lock.get("PREDICTIONS_LOCKED") is True and lock.get("qa_count") == 100
            and lock.get("gold_reads_before_lock") == 0, "baseline joint lock not accepted")
    prereg_path = BASELINE / "preregistration.json"
    require(digest(prereg_path) == lock.get("preregistration_sha256"), "baseline metadata drift")
    prereg = read_json(prereg_path)
    frozen, frozen_pins = verify_frozen_package(project)
    pins = {str(source_lock): BASELINE_LOCK_SHA256, str(prereg_path): digest(prereg_path),
            str(frozen / "FINAL_PIPELINE_MANIFEST.json"): digest(frozen / "FINAL_PIPELINE_MANIFEST.json")}
    pins.update({str(frozen / name): sha for name, sha in frozen_pins.items()})
    contexts = {}
    for dataset in DATASETS:
        paths = {}
        for name in INPUT_FILES:
            relative = dataset + "/" + name
            pin = lock["attempt_artifacts"].get(relative)
            path = BASELINE / relative
            require(isinstance(pin, dict) and path.stat().st_size == pin.get("size_bytes"), "unsealed input: " + relative)
            require(not sensitive_path(path) and digest(path) == pin["sha256"], "accepted input drift: " + relative)
            pins[str(path)] = pin["sha256"]
            paths[name] = str(path)
        config = prereg["dataset_configs"][dataset]
        contexts[dataset] = {"paths": paths, "gold_path": str((project / config["gold_path"]).resolve()),
                             "gold_sha256": config["gold_sha256"], "source_document_id": config["source_document_id"]}
    return frozen, frozen_pins, pins, contexts


def validate_layers(rows, questions, label):
    require(isinstance(rows, list) and [row.get("qa_id") for row in rows]
            == [row["qa_id"] for row in questions], "layer ID/order drift: " + label)
    by_id = {row["qa_id"]: row["question"] for row in questions}
    require(all("question" not in row or row["question"] == by_id[row["qa_id"]] for row in rows), "question text drift")
    reject_annotations(rows)


def validate_patch(control, patched):
    require(len(control) == len(patched), "patch changed question count")
    for before, after in zip(control, patched):
        require({k: v for k, v in before.items() if k != "candidates"}
                == {k: v for k, v in after.items() if k != "candidates"}, "patch changed set metadata")
        require(len(before["candidates"]) == len(after["candidates"]), "patch changed candidate count")
        for old, new in zip(before["candidates"], after["candidates"]):
            require({k: v for k, v in old.items() if k not in {"row_label", "selector_text"}}
                    == {k: v for k, v in new.items() if k not in {"row_label", "selector_text"}}, "patch changed evidence identity/value/context")


def source_data(context):
    paths = context["paths"]
    tables = read_json(paths["upstream/tables_reconstructed.json"])
    chunks = read_jsonl(paths["upstream/chunks_c1.jsonl"])
    registry = read_jsonl(paths["upstream/source_registry.jsonl"])
    manifest = read_json(paths["upstream/document_manifest.json"])
    doc = context["source_document_id"]
    require(manifest.get("source_document_id") == doc
            and all(row.get("source_document_id") == doc for row in registry), "source document identity drift")
    raw = read_jsonl(paths["raw_top5.jsonl"])
    chunk_map = {row["chunk_id"]: row for row in chunks}
    for row in raw:
        require(len(row["results"]) == 5, "held-fixed raw K drift")
        for result in row["results"]:
            source = chunk_map.get(result["chunk_id"])
            require(source is not None and result.get("content") == source.get("content"), "raw chunk source/content drift")
    return tables, chunks, registry, raw


def stage_guard(project, output, allowed, golds=()):
    frozen = project / "finagent_final"
    return PolicyGuard(project, allowed, output,
        cache_roots=[OWN / ".runtime_cache/live_baseline_r5"],
        read_roots=[Path(sys.prefix), OWN / ".venv", frozen / ".venv", frozen / ".runtime_cache"], golds=golds)


def hardware_preflight(output):
    bootstrap = Path(output) / "bootstrap_pycache"
    bootstrap.mkdir(exist_ok=True)
    sys.dont_write_bytecode = True
    sys.pycache_prefix = tempfile.mkdtemp(prefix="hardware_", dir=bootstrap)
    live = importlib.import_module("run_live_baseline_r5")
    versions = {name: importlib.metadata.version(name) for name in live.EXPECTED_ML_PACKAGES}
    live.verify_runtime_versions(versions)
    # NumPy 1.26.4 probes local CPU capabilities with lscpu at import.
    importlib.import_module("numpy.testing")
    return live, versions, {"classification": "HARDWARE_PREFLIGHT_BEFORE_STRICT_GUARD",
        "numpy_testing_imported": True, "may_run_local_lscpu_probe": True,
        "fresh_pycache_prefix_before_dependency_import": sys.pycache_prefix,
        "model_constructed": False, "scoring_executed": False,
        "limitation": "Local dependency bootstrap precedes the Python audit boundary; not an OS-wide access log"}


def predict_stage(project, output):
    output = boundary(output)
    require(not output.exists(), "attempt must be new; never overwrite or resume a failed attempt")
    output.mkdir()
    guard, items, stage = None, [], "preflight"
    try:
        print("ROW_MEASURE_PREFLIGHT", flush=True)
        frozen, frozen_pins, inputs, contexts = accepted_inputs(project)
        code = implementation_pins()
        live, runtime, hardware = hardware_preflight(output)
        guard = stage_guard(project, output, set(inputs) | set(code))
        guard.install()
        verify_pins(inputs, guard)
        verify_pins(code, guard)
        prereg = {"timestamp": now(), "policy": POLICY, "baseline_lock_sha256": BASELINE_LOCK_SHA256,
                  "input_pins": inputs, "implementation_pins": code, "datasets": contexts,
                  "runtime_versions": runtime, "hardware_preflight": hardware,
                  "metadata_discovery_before_guard": "ACCEPTED_LOCK_FROZEN_MANIFEST_RUNTIME_AND_NUMPY_HARDWARE_PREFLIGHT",
                  "verified_sidecars_before_model_load": True, "gold_content_reads": 0,
                  "baseline_final_predictions_read": False}
        write_json(output / "preregistration.json", prereg)
        live.configure_runtime(project)
        data, ids = {}, {}
        from source_row_description import patch_structure_rows, RULE_VERSION
        for dataset in DATASETS:
            tables, chunks, registry, raw = source_data(contexts[dataset])
            questions = questions_from_raw(raw)
            ids[dataset] = [q["qa_id"] for q in questions]
            control = read_jsonl(contexts[dataset]["paths"]["structure_candidates.jsonl"])
            accepted_ranks = read_jsonl(contexts[dataset]["paths"]["atomic_rankings.jsonl"])
            validate_layers(control, questions, "accepted candidates")
            validate_layers(accepted_ranks, questions, "accepted rankings")
            patched, edits = patch_structure_rows(control, tables)
            validate_patch(control, patched)
            directory = output / dataset
            directory.mkdir()
            write_jsonl(directory / "questions.jsonl", questions)
            write_jsonl(directory / "raw_top5.jsonl", raw)
            write_jsonl(directory / "row_edits.jsonl", edits)
            data[dataset] = (questions, control, patched, edits)
        verify_pins(inputs, guard)
        verify_pins(code, guard)
        stage = "live_atomic_scoring"
        with frozen_modules(frozen, frozen_pins, guard):
            models = importlib.import_module("finagent.retrieval.models")
            scoring = importlib.import_module("finagent.atomic.scoring")
            ranking = importlib.import_module("finagent.atomic.ranking")
            integration = importlib.import_module("finagent.orchestration")
            require(scoring.BATCH_SIZE == 32 and ranking.RRF_K == 60, "frozen scorer/ranking parameters drift")
            print("ROW_MEASURE_MODEL_LOAD atomic=True float32 max_seq_length=1024", flush=True)
            model = models.load_bge_model(frozen / "configs/model_revision.json", atomic=True)
            allocation = getattr(model, "finagent_allocation_metadata", None)
            for dataset in DATASETS:
                questions, control, patched, edits = data[dataset]
                identical, retained = control == patched, None
                for arm, rows in (("control", control), ("row_description", patched)):
                    start = time.perf_counter()
                    directory = output / dataset / arm
                    directory.mkdir()
                    material = flatten_instances(rows)
                    if arm == "row_description" and identical:
                        ranked, integrated, scoring_receipt = deepcopy(retained)
                        scoring_receipt.update(shared_scoring_from="control", model_encode_executed=False)
                        print("ROW_MEASURE_SHARED", dataset, arm, flush=True)
                    else:
                        print("ROW_MEASURE_SCORING", dataset, arm, len(material["instance_rows"]), flush=True)
                        scored = scoring.score_candidates(material["question_rows"], material["instance_rows"],
                                                          material["instances_by_qa"], model)
                        ranked = ranking.rank_all(material["question_rows"], material["instances_by_qa"],
                                                  scored["bm25_scores"], scored["dense_scores"])["S2_HYBRID_RRF"]
                        integrated = integration.reconstruct(questions, rows, ranked)
                        scoring_receipt = {"model_encode_executed": True, "shared_scoring_from": None,
                            "dense_seconds": scored["dense_seconds"], "allocation": allocation,
                            "fresh_atomic_scores": True, "cached_score_reads": 0}
                        del scored
                        if identical:
                            retained = deepcopy((ranked, integrated, scoring_receipt))
                    validate_layers(ranked, questions, "fresh rankings")
                    write_jsonl(directory / "structure_candidates.jsonl", rows)
                    write_jsonl(directory / "atomic_rankings.jsonl", ranked)
                    for filename, key in LAYER_FILES.items():
                        validate_layers(integrated[key], questions, filename)
                        write_jsonl(directory / filename, integrated[key])
                    write_json(directory / "provenance.json", {"classification": CLASSIFICATION,
                        "historical_phase9_5_source_status": "SOURCE_NOT_RECOVERED",
                        "integration_adapter": "RECONSTRUCTED_GLUE_NOT_HISTORICAL_SOURCE",
                        "dataset": dataset, "arm": arm, "rule_version": RULE_VERSION,
                        "row_edits_applied": sum(e["status"] == "APPLIED" for e in edits) if arm != "control" else 0,
                        "representations_identical": identical, "source_fields_unchanged_verified": True,
                        "raw_fixed_sha256": digest(output / dataset / "raw_top5.jsonl"),
                        "exact_frozen_scorer": frozen_pins["src/finagent/atomic/scoring.py"],
                        "exact_frozen_ranker": frozen_pins["src/finagent/atomic/ranking.py"],
                        "exact_frozen_integration": frozen_pins["src/finagent/orchestration/integration.py"],
                        "scoring": scoring_receipt, "elapsed_seconds": time.perf_counter() - start,
                        "gemini_calls": 0, "final_answers_generated": False, "answer_accuracy": None})
                    items.append({"dataset": dataset, "arm": arm, "qa_count": 50, "qa_ids": ids[dataset]})
                    print("ROW_MEASURE_ARM_COMPLETE", dataset, arm, flush=True)
            del model
            gc.collect()
        stage = "joint_lock"
        validate_arm_matrix(items, ids)
        verify_pins(inputs, guard)
        verify_pins(code, guard)
        require(not guard.denied and guard.gold_content_reads == 0, "isolation gate failed")
        pins = artifact_pins(output)
        write_json(output / "access_log.json", {"events": guard.events, "denied_events": guard.denied,
            "gold_content_reads": 0, "gemini_calls": 0, "network_calls": 0,
            "subprocess_calls_during_strict_stage": 0, "hardware_preflight": hardware,
            "fpt_content_reads": 0, "hpg_content_reads": 0,
            "limitation": "Python audit hooks and pinned closed flow, not an OS hostile-code sandbox"})
        write_json(output / "prediction_lock.json", {"PREDICTIONS_LOCKED": True, "timestamp": now(),
            "classification": CLASSIFICATION, "qa_count_per_arm": 100, "backend_result_sets": items,
            "attempt_artifacts": pins, "preregistration_sha256": digest(output / "preregistration.json"),
            "access_log_sha256": digest(output / "access_log.json"), "gold_reads_before_lock": 0,
            "production_release_approved": False})
        print("ROW_MEASURE_JOINT_LOCKED arms=2 questions_per_arm=100 gold_reads=0", flush=True)
        return {"status": "BACKEND_PREDICTIONS_LOCKED", "answer_accuracy": None}
    except Exception as error:
        if guard is not None:
            guard.active = False
        write_json(output / "failure.json", {"timestamp": now(), "status": "INCOMPLETE_NOT_EVALUATED",
            "stage": stage, "error_type": type(error).__name__, "exception_message_persisted": False,
            "completed_sets": items, "gold_content_reads": guard.gold_content_reads if guard else 0,
            "denied_events": guard.denied if guard else []})
        raise
    finally:
        if guard is not None:
            guard.active = False


def pre_gold_barrier(project, output):
    require(not (output / "failure.json").exists() and not (output / "evaluation").exists()
            and not (output / "evaluation_failure.json").exists(), "attempt failed or already evaluated")
    lock, prereg, access = [read_json(output / name) for name in
                           ("prediction_lock.json", "preregistration.json", "access_log.json")]
    require(lock.get("PREDICTIONS_LOCKED") is True and lock.get("gold_reads_before_lock") == 0
            and lock.get("classification") == CLASSIFICATION
            and prereg.get("policy") == POLICY
            and prereg.get("baseline_lock_sha256") == BASELINE_LOCK_SHA256
            and digest(output / "preregistration.json") == lock.get("preregistration_sha256")
            and digest(output / "access_log.json") == lock.get("access_log_sha256")
            and access.get("denied_events") == [] and access.get("gold_content_reads") == 0,
            "invalid joint lock/access/policy")
    verify_pins(prereg["input_pins"])
    verify_pins(prereg["implementation_pins"])
    require(set(implementation_pins()).issubset(prereg["implementation_pins"]), "evaluator/protocol not pre-pinned")
    verify_artifact_pins(output, lock["attempt_artifacts"])
    frozen, frozen_pins = verify_frozen_package(project)
    ids, layers = {}, {}
    for dataset in DATASETS:
        questions = read_jsonl(output / dataset / "questions.jsonl")
        require(questions_from_raw(questions) == questions, "question projection schema drift")
        original = read_jsonl(prereg["datasets"][dataset]["paths"]["raw_top5.jsonl"])
        require(questions_from_raw(original) == questions
                and read_jsonl(output / dataset / "raw_top5.jsonl") == original, "held-fixed raw/question drift")
        source_data(prereg["datasets"][dataset])
        ids[dataset] = [row["qa_id"] for row in questions]
        for arm in ARMS:
            records = {}
            for name in ("structure_candidates.jsonl", "atomic_rankings.jsonl", *LAYER_FILES):
                records[name] = read_jsonl(output / dataset / arm / name)
                validate_layers(records[name], questions, name)
            layers[dataset, arm] = records
        validate_patch(layers[dataset, "control"]["structure_candidates.jsonl"],
                       layers[dataset, "row_description"]["structure_candidates.jsonl"])
    validate_arm_matrix(lock["backend_result_sets"], ids)
    return prereg, layers, frozen, frozen_pins


def qa_metrics(report, canonical, ranking_rows):
    result = {row["qa_id"]: {} for row in ranking_rows}
    for section in ("raw_retrieval", "atomic_ranking", "layered", "calculation"):
        fields = report[section]["overall"]
        for row in report[section]["per_question"]:
            result[row["qa_id"]].update({section + "." + field: row.get(field) for field in fields})
    for row in ranking_rows:
        ids = [candidate["candidate_id"] for candidate in row["ranked_candidates"][:20]]
        result[row["qa_id"]]["atomic_ranking.CompleteCoverage@20"] = set(canonical[row["qa_id"]]).issubset(ids)
    return result


def backend_gate(changes):
    complete = "layered.GroundedPlanComplete"
    evidence = "layered.EvidenceCompleteSelection"
    def counts(rows, arm, metric):
        values = [row[arm].get(metric) for row in rows if row[arm].get(metric) is not None]
        return sum(float(value) for value in values), len(values)
    groups = {dataset: [row for row in changes if row["dataset"] == dataset] for dataset in DATASETS}
    require(all(groups.values()), "backend gate dataset missing")
    acb_gain = any(counts(groups["acb_dev2"], "row_description", metric)[0]
                   > counts(groups["acb_dev2"], "control", metric)[0] for metric in (complete, evidence))
    prior_losses = [row["dataset"] + ":" + row["qa_id"] for row in changes
                    if row["control"].get(complete) is True and row["row_description"].get(complete) is not True]
    decreases, totals = [], []
    for dataset, rows in groups.items():
        metrics = sorted(set().union(*(row["control"].keys() | row["row_description"].keys() for row in rows)))
        for metric in metrics:
            before, denominator = counts(rows, "control", metric)
            after, after_denominator = counts(rows, "row_description", metric)
            require(denominator == after_denominator, "backend gate metric denominator drift")
            totals.append({"dataset": dataset, "metric": metric, "control_sum": before,
                           "row_description_sum": after, "denominator": denominator})
            if after < before:
                decreases.append({"dataset": dataset, "metric": metric})
    sawaco_ok = not any(row["dataset"] == "sawaco_dev" for row in decreases)
    calculation_ok = not any(row["metric"].startswith("calculation.") for row in decreases)
    return {"passed": acb_gain and not prior_losses and sawaco_ok and calculation_ok,
            "acb_completeness_increased": acb_gain, "prior_complete_plan_losses": prior_losses,
            "no_prior_complete_plan_loss": not prior_losses, "sawaco_no_aggregate_decrease": sawaco_ok,
            "calculation_no_decrease": calculation_ok, "aggregate_decreases": decreases, "metric_totals": totals,
            "answer_accuracy": None, "narrative_semantic_accuracy": None,
            "production_acceptance": False}


def evaluate_stage(project, output):
    output = boundary(output)
    guard, stage = None, "pre_gold_barrier"
    try:
        print("ROW_MEASURE_VERIFY_BEFORE_GOLD", flush=True)
        prereg, layers, frozen, frozen_pins = pre_gold_barrier(project, output)
        _, _, hardware = hardware_preflight(output)
        golds = [prereg["datasets"][dataset]["gold_path"] for dataset in DATASETS]
        guard = stage_guard(project, output, set(prereg["input_pins"]) | set(prereg["implementation_pins"]), golds=golds)
        guard.install()
        reports, changes = {}, []
        with frozen_modules(frozen, frozen_pins, guard):
            benchmark = importlib.import_module("finagent.evaluation.benchmark")
            for dataset in DATASETS:
                stage = "evaluate_" + dataset
                context = prereg["datasets"][dataset]
                tables, chunks, registry, raw = source_data(context)
                gold_path = Path(context["gold_path"])
                require(digest(gold_path) == context["gold_sha256"], "accepted Gold hash drift")
                gold = read_jsonl(gold_path)
                require([row.get("id") for row in gold] == [row["qa_id"] for row in raw], "Gold question ID/order drift")
                canonical = benchmark.canonical_gold_ids(gold, registry)
                per_arm = {}
                for arm in ARMS:
                    current = layers[dataset, arm]
                    report = benchmark.evaluate_layers(gold, raw, current["atomic_rankings.jsonl"],
                        current["inference_trace.jsonl"], current["structure_candidates.jsonl"],
                        current["e1_plans.jsonl"], tables.get("tables", tables) if isinstance(tables, dict) else tables,
                        chunks, registry, final_answers=None)
                    metrics = qa_metrics(report, canonical, current["atomic_rankings.jsonl"])
                    report.update(classification=CLASSIFICATION, answer_accuracy=None,
                                  narrative_semantic_accuracy=None, backend_plan_metrics_only=True,
                                  atomic_complete_at20=sum(r["atomic_ranking.CompleteCoverage@20"] for r in metrics.values()) / len(metrics))
                    reports[dataset, arm], per_arm[arm] = report, metrics
                require(reports[dataset, "control"]["raw_retrieval"] == reports[dataset, "row_description"]["raw_retrieval"], "raw metric changed across arms")
                for qa_id in per_arm["control"]:
                    before, after = per_arm["control"][qa_id], per_arm["row_description"][qa_id]
                    gains = [key for key in before if before[key] is not None and after.get(key) is not None and after[key] > before[key]]
                    losses = [key for key in before if before[key] is not None and after.get(key) is not None and after[key] < before[key]]
                    changes.append({"dataset": dataset, "qa_id": qa_id, "control": before,
                                    "row_description": after, "gains": gains, "losses": losses})
                require(digest(gold_path) == context["gold_sha256"], "Gold changed during evaluation")
        verify_pins(prereg["input_pins"], guard)
        verify_pins(prereg["implementation_pins"], guard)
        require(not guard.denied, "evaluation isolation violation")
        destination = output / "evaluation"
        destination.mkdir()
        for (dataset, arm), report in reports.items():
            write_json(destination / (dataset + "_" + arm + ".json"), report)
        write_jsonl(destination / "per_question_changes.jsonl", changes)
        summary = {"status": "DETERMINISTIC_BACKEND_MEASURED_NOT_FRESH_END_TO_END_OR_PRODUCTION",
            "classification": CLASSIFICATION, "answer_accuracy": None, "narrative_semantic_accuracy": None,
            "backend_plan_metrics_only": True, "per_question_gains": sum(bool(row["gains"]) for row in changes),
            "per_question_losses": sum(bool(row["losses"]) for row in changes),
            "production_release_approved": False, "gemini_calls": 0,
            "preregistered_backend_gate": backend_gate(changes),
            "reports": [{"dataset": d, "arm": a, "raw": r["raw_retrieval"]["overall"],
                "atomic": r["atomic_ranking"]["overall"], "atomic_complete_at20": r["atomic_complete_at20"],
                "selected": r["layered"]["overall"], "routing": r["routing"],
                "calculation": r["calculation"]["overall"]} for (d, a), r in reports.items()]}
        write_json(destination / "summary.json", summary)
        write_json(destination / "evaluation_access_log.json", {"events": guard.events,
            "denied_events": guard.denied, "gold_open_events_after_joint_barrier": guard.gold_content_reads,
            "network_calls": 0, "gemini_calls": 0, "subprocess_calls_during_strict_stage": 0,
            "hardware_preflight": hardware})
        gate = summary["preregistered_backend_gate"]
        with (destination / "report.md").open("x", encoding="utf-8", newline="\n") as stream:
            stream.write("# Source Row Description: Đo backend\n\n"
                "Đối chứng trung gian từ candidates của baseline được chấp nhận; raw Top5 được giữ cố định. "
                "Tái sử dụng nguyên trạng các quy tắc BM25/BGE-M3, RRF, routing, selection và calculation đã đóng băng. "
                "Source lịch sử Phase9.5 vẫn là SOURCE_NOT_RECOVERED; integration mang nhãn "
                "RECONSTRUCTED_GLUE_NOT_HISTORICAL_SOURCE.\n\n"
                "Không sinh câu trả lời cuối. answer_accuracy=null và narrative_semantic_accuracy=null. "
                "Đây là các metric kế hoạch backend, không phải phép đo end-to-end mới hay nghiệm thu production.\n\n"
                f"Cổng backend đã đăng ký trước đạt: {gate['passed']}.\n"
                f"Completeness của ACB tăng: {gate['acb_completeness_increased']}.\n"
                f"Bảo toàn các canonical plan vốn complete: {gate['no_prior_complete_plan_loss']}.\n"
                f"SAWACO không giảm metric tổng hợp: {gate['sawaco_no_aggregate_decrease']}.\n"
                f"Calculation không giảm ở cả hai bộ DEV: {gate['calculation_no_decrease']}.\n\n"
                "| Bộ DEV | Nhánh | Raw Complete@5 | Atomic Complete@5 | Atomic Complete@20 | EvidenceCompleteSelection | GroundedPlanComplete | CalculationAccuracy |\n"
                "| --- | --- | --- | --- | --- | --- | --- | --- |\n")
            for row in summary["reports"]:
                values = (row["dataset"], row["arm"], row["raw"]["CompleteCoverage@5"],
                    row["atomic"]["CompleteCoverage@5"], row["atomic_complete_at20"],
                    row["selected"]["EvidenceCompleteSelection"], row["selected"]["GroundedPlanComplete"],
                    row["calculation"]["CalculationAccuracy"])
                stream.write("| " + " | ".join("null" if value is None else str(value) for value in values) + " |\n")
            stream.write("\nChi tiết tăng/giảm theo từng câu nằm trong per_question_changes.jsonl; báo cáo chính xác "
                "của evaluator đóng băng nằm trong JSON của từng bộ DEV/nhánh. Cổng backend đạt không cho phép phát hành production.\n")
        write_json(destination / "report_manifest.json", {"timestamp": now(),
            "classification": CLASSIFICATION, "files": artifact_pins(destination),
            "prediction_lock_sha256": digest(output / "prediction_lock.json")})
        print("ROW_MEASURE_EVALUATED backend_only answer_accuracy=null", flush=True)
        return summary
    except Exception as error:
        if guard is not None:
            guard.active = False
        if output.is_dir() and not (output / "evaluation_failure.json").exists():
            write_json(output / "evaluation_failure.json", {"timestamp": now(), "status": "INCOMPLETE_EVALUATION",
                "stage": stage, "error_type": type(error).__name__, "exception_message_persisted": False})
        raise
    finally:
        if guard is not None:
            guard.active = False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("predict", "evaluate"))
    parser.add_argument("--output", default="runs/source_row_description_20261021_a")
    args = parser.parse_args(argv)
    output = boundary(args.output)
    try:
        result = (predict_stage if args.stage == "predict" else evaluate_stage)(OWN.parent, output)
        print(json.dumps(result, ensure_ascii=True), flush=True)
        return 0
    except Exception as error:
        print(json.dumps({"status": "INCOMPLETE_NOT_ACCEPTED", "error_type": type(error).__name__}), flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
