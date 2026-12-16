"""Append-only offline DEV experiment, with a joint prediction-before-Gold lock."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import sys
import time
import types

OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))

from finagent_v11.engine import Copilot
from finagent_v11.experiments import load_catalog
from finagent_v11.models import QuerySpec
from finagent_v11.narrative import SourceNarrative
from finagent_v11.query import parse_question
from finagent_v11.storage import (DevelopmentAccessGuard, digest, read_json, read_jsonl,
                                 resolve_sources, verify_v1_integrity, write_json, write_jsonl)

CONFIG = OWN / "configs/capability_r2.json"
R1_QUERY_SHA256 = "95ec782e95e4386169beba847c04c8e9a95029a727258c7c070d64e7091c25d4"
R1_QUERY = OWN / "runs/checkpoint_metadata_queryspec_r1/source_snapshot/src/finagent_v11/query.py"
CATALOGS = {dataset: {revision: OWN / f"runs/ingestion_{name}_metadata_{revision}/facts.jsonl"
                     for revision in ("r1", "r2")}
            for dataset, name in (("sawaco_dev", "sawaco"), ("acb_dev2", "acb"))}
EXPECTED_ARMS = {
    "r1_control": {"metadata": "r1", "query": "r1", "retrieval": "lexical"},
    "query_only": {"metadata": "r1", "query": "r2", "retrieval": "lexical"},
    "metadata_only": {"metadata": "r2", "query": "r1", "retrieval": "lexical"},
    "combined_lexical": {"metadata": "r2", "query": "r2", "retrieval": "lexical"},
    "combined_hybrid": {"metadata": "r2", "query": "r2", "retrieval": "hybrid"},
}


def now():
    return datetime.now(timezone.utc).isoformat()


def verify_pins(pins):
    for name, expected in pins.items():
        if digest(name) != expected:
            raise ValueError("dependency/implementation drift: " + str(name))


def validate_policy(policy):
    revision = policy.get("revision")
    arms = EXPECTED_ARMS if revision == "capability_r2" else {
        arm: {**settings, "query": "r3" if settings["query"] == "r2" else settings["query"]}
        for arm, settings in EXPECTED_ARMS.items()} if revision == "capability_r3" else None
    datasets = policy.get("datasets")
    if (not isinstance(datasets, list) or len(datasets) != len(CATALOGS)
            or set(datasets) != set(CATALOGS) or policy.get("arms") != arms or arms is None):
        raise ValueError("unregistered dataset/arm matrix")
    expected = {"qa_count_per_dataset": 50, "primary_budget": 40,
                "primary_arm": "combined_hybrid", "narrative_evidence_budget": 3,
                "raw_dense_top_k": 20, "raw_bm25_top_k": 20, "raw_final_top_k": 5, "rrf_k": 60,
                "network_policy": "OFFLINE_CACHE_ONLY", "new_gemini_calls": 0,
                "human_approved_empty_bm25_guard_exception": True,
                "automatic_release_authorized": False}
    if any(type(policy.get(key)) is not type(value) or policy.get(key) != value
           for key, value in expected.items()):
        raise ValueError("unregistered capability R2 policy parameters")


def validate_prediction_matrix(lock, policy):
    validate_policy(policy)
    expected = {(dataset, arm) for dataset in policy["datasets"]
                for arm in ["frozen_v1_recorded", *policy["arms"]]}
    records = lock.get("predictions")
    if not isinstance(records, list) or any(not isinstance(item, dict) for item in records):
        raise ValueError("invalid global prediction matrix")
    observed = [(item.get("dataset"), item.get("arm")) for item in records]
    if (set(observed) != expected or len(observed) != len(expected)
            or any(type(item.get("qa_count")) is not int or item["qa_count"] != 50 for item in records)):
        raise ValueError("missing, duplicate or incomplete prediction variant")


def reject_forbidden_dependencies(project, contexts, paths):
    """Reject annotation/unseen/evaluation dependencies before their byte reads."""
    project = Path(project).resolve()
    reserved = DevelopmentAccessGuard(project, []).reserved
    golds = {str((project / context["config"]["gold_path"]).resolve()) for context in contexts.values()}
    questions = {(project / context["config"]["questions_path"]).resolve() for context in contexts.values()}
    resolved_paths = {Path(path).resolve() for path in paths}
    for path in resolved_paths:
        output_evaluation = any(
            path.is_relative_to(root) and any(part in {"evaluation", "evaluations"}
                                            for part in path.relative_to(root).parts)
            for root in (OWN / "runs", project / "finagent_final/runs"))
        gold_annotation = path not in questions and path.name.casefold().startswith("qa_gold")
        if str(path) in golds | reserved or gold_annotation or output_evaluation:
            raise ValueError("forbidden Gold/unseen/evaluation inference dependency: " + str(path))
    return resolved_paths


def attempt_artifact_pins(output):
    output = Path(output).resolve()
    if (output / "failure.json").exists():
        raise ValueError("failed attempt cannot become an accepted prediction lock")
    excluded = {"access_log.json", "prediction_lock.json", "failure.json"}
    pins = {}
    for path in sorted(output.rglob("*")):
        relative = path.relative_to(output).as_posix()
        if not path.is_file() or relative in excluded:
            continue
        resolved = path.resolve()
        if not resolved.is_relative_to(output):
            raise ValueError("attempt sidecar escapes append-only boundary")
        pins[relative] = {
            "sha256": digest(path), "size_bytes": path.stat().st_size}
    return pins


def code_pins():
    return {str(path): digest(path) for path in [
        *sorted((OWN / "src").rglob("*.py")), Path(__file__).resolve(), CONFIG,
        OWN / "configs/benchmark_protocol_v2_r1.json"]}


def boundary(output):
    output = Path(output).resolve()
    if output.parent != OWN / "runs" or not output.name.startswith(("capability_r2", "capability_r3")):
        raise ValueError("unregistered append-only experiment boundary")
    return output


def configure_revision(output):
    global CONFIG
    output = boundary(output)
    name = "capability_r3.json" if output.name.startswith("capability_r3") else "capability_r2.json"
    CONFIG = OWN / "configs" / name
    return output


def frozen_paths(project, contexts=None):
    base = project / "finagent_final"
    registry_path = base / "FINAL_RUN_MANIFEST.json"
    manifest_path = base / "FINAL_PIPELINE_MANIFEST.json"
    paths = {registry_path, manifest_path}
    # Run-level reports are integrity metadata, not inference dependencies.
    # Baseline inputs are added explicitly by baseline_input_paths below.
    paths.update(base / path for path in read_json(manifest_path)["package_hashes"])
    for relative in ("runs/dev_regression/prediction_manifest.json",
                     "runs/acb_heldout/predictions/prediction_manifest.json",
                     "runs/generation/generation_manifest.json",
                     "runs/acb_heldout/generation/generation_manifest.json"):
        lock_path = base / relative
        lock = read_json(lock_path)
        for item in lock.get("artifacts", []):
            path = (lock_path.parent / item["path"]).resolve()
            if not path.is_relative_to(base.resolve()):
                raise ValueError("recorded v1 lock drift")
            reject_forbidden_dependencies(project, contexts or {}, {path})
            if digest(path) != item["sha256"]:
                raise ValueError("recorded v1 lock drift")
            paths.add(path)
    return paths


def contexts_and_dependencies(project):
    from finagent_v11.baseline import baseline_input_paths
    contexts = {name: resolve_sources(project, name) for name in CATALOGS}
    paths = frozen_paths(project, contexts) | {CONFIG, R1_QUERY, OWN / "configs/datasets.json",
                                   OWN / "datasets/unseen/fpt_registration.json"}
    for dataset, context in contexts.items():
        paths.update(baseline_input_paths(project, dataset))
        paths.update(Path(path) for path in context["sources"].values())
        query = project / context["config"]["questions_path"]
        if digest(query) != context["config"]["questions_sha256"]:
            raise ValueError("inference questions drift")
        paths.add(query)
        for catalog in CATALOGS[dataset].values():
            paths.update((catalog, catalog.parent / "facts_manifest.json"))
        # Use the accepted, locked frozen run's regenerated C1 as the raw corpus.
        prefix = "runs/dev_regression" if dataset == "sawaco_dev" else "runs/acb_heldout/predictions"
        corpus = project / "finagent_final" / prefix / "upstream/chunks_c1.jsonl"
        if corpus not in paths:
            raise ValueError("C1 is absent from accepted frozen prediction lock")
        context["c1_path"] = corpus
    if digest(R1_QUERY) != R1_QUERY_SHA256:
        raise ValueError("recorded R1 parser source drift")
    paths = reject_forbidden_dependencies(project, contexts, paths)
    return contexts, {str(path): digest(path) for path in sorted(paths)}


class CapabilityGuard(DevelopmentAccessGuard):
    def __init__(self, project, allowed, output, golds):
        super().__init__(project, allowed)
        self.output = Path(output).resolve()
        self.golds = {str(Path(path).resolve()) for path in golds}
        final = self.project / "finagent_final"
        self.runtime_read_roots = [final / ".venv", final / ".runtime_cache/python-linux",
                                   final / ".runtime_cache/sentence_transformers"]
        self.denied = []
        self.network_attempts = 0

    def check(self, path, writing=False):
        if isinstance(path, bytes):
            path = os.fsdecode(path)
        try:
            resolved = Path(path).resolve()
        except (TypeError, ValueError):
            return
        name = str(resolved)
        if writing and not (resolved.is_relative_to(self.output)
                            or resolved.is_relative_to(self.own / ".runtime_cache")):
            self.denied.append({"path": name, "writing": True})
            raise PermissionError("writes restricted to the new attempt and v1.1 runtime cache")
        if name in self.golds:
            if writing or not self.predictions_locked:
                self.gold_reads_before_lock += int(not writing)
                self.denied.append({"path": name, "writing": writing})
                raise PermissionError("Gold unavailable before global prediction lock or for writes")
            self.events.append({"path": name, "access": "read", "predictions_locked": True})
            return
        if any(resolved.is_relative_to(root) for root in self.runtime_read_roots):
            if writing:
                raise PermissionError("original runtime/model cache is read-only")
            return
        if (not writing and resolved.is_relative_to(self.own / "runs")
                and not resolved.is_relative_to(self.output) and name not in self.allowed):
            self.denied.append({"path": name, "writing": False})
            raise PermissionError("unregistered run/prediction/evaluation read")
        super().check(path, writing)

    def install(self):
        super().install()
        def no_network(event, args):
            if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.sendmsg"}:
                self.network_attempts += 1
                raise PermissionError("offline DEV experiment forbids network")
        sys.addaudithook(no_network)


def configure_heavy_runtime(project):
    import tempfile
    cache = OWN / ".runtime_cache/capability_r2"
    for variable, suffix in {
        "HF_HOME": "huggingface", "HF_HUB_CACHE": "huggingface/hub", "TORCH_HOME": "torch",
        "TORCH_EXTENSIONS_DIR": "torch_extensions", "TORCHINDUCTOR_CACHE_DIR": "torchinductor",
        "CUDA_CACHE_PATH": "cuda", "XDG_CACHE_HOME": "xdg", "TMPDIR": "tmp",
    }.items():
        path = cache / suffix
        path.mkdir(parents=True, exist_ok=True)
        os.environ[variable] = str(path)
    os.environ["SENTENCE_TRANSFORMERS_HOME"] = str(project / "finagent_final/.runtime_cache/sentence_transformers")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
                      TOKENIZERS_PARALLELISM="false", PYTHONDONTWRITEBYTECODE="1")
    tempfile.tempdir = str(cache / "tmp")


def r1_parser():
    if digest(R1_QUERY) != R1_QUERY_SHA256:
        raise ValueError("recorded R1 parser source drift")
    module = types.ModuleType("finagent_v11._recorded_r1_query")
    module.__package__ = "finagent_v11"
    module.__file__ = str(R1_QUERY)
    exec(compile(R1_QUERY.read_bytes(), str(R1_QUERY), "exec"), module.__dict__)
    return module.parse_question


def validate_questions(rows):
    if len(rows) != 50 or any(set(row) != {"qa_id", "question"} for row in rows):
        raise ValueError("inference input must be 50 question-only records")
    if len({row["qa_id"] for row in rows}) != 50 or any(
            not isinstance(row["qa_id"], str) or not row["qa_id"] or
            not isinstance(row["question"], str) or not row["question"].strip() for row in rows):
        raise ValueError("invalid inference question identity/text")


def predict(project, output):
    from finagent_v11.baseline import load_frozen_baseline
    from finagent_v11.hybrid import FrozenHybridSession, TypedHybridRetriever
    project, output = Path(project).resolve(), configure_revision(output)
    if output.exists():
        raise FileExistsError("append-only attempt already exists")
    integrity = verify_v1_integrity(project)
    contexts, dependencies = contexts_and_dependencies(project)
    policy = read_json(CONFIG)
    validate_policy(policy)
    implementation = code_pins()
    output.mkdir()
    prereg = {"stage": "PRE_GOLD", "timestamp": now(), "policy": policy,
              "implementation_pins": implementation, "dependency_pins": dependencies,
              "v1_integrity": integrity, "gold_reads": 0, "fpt_content_reads": 0,
              "historical_baseline_not_fresh_inference": True}
    write_json(output / "preregistration.json", prereg)
    configure_heavy_runtime(project)
    guard = CapabilityGuard(project, dependencies, output,
                            [project / context["config"]["gold_path"] for context in contexts.values()])
    guard.install()
    all_items = []
    try:
        old_parse = r1_parser()
        session = FrozenHybridSession(project, allow_empty_token_guard_exception=True)
        for dataset, context in contexts.items():
            print("DATASET", dataset, flush=True)
            directory = output / dataset
            directory.mkdir()
            questions = read_jsonl(project / context["config"]["questions_path"])
            validate_questions(questions)
            registries = read_jsonl(context["sources"]["registry"])
            catalogs = {}
            for revision, path in CATALOGS[dataset].items():
                facts, receipt = load_catalog(path)
                if receipt["source_document_id"] != context["source_document_id"] or any(
                        item["sha256"] != context["source_hashes"][name]
                        for name, item in receipt["sources"].items()):
                    raise ValueError("catalog source identity drift")
                catalogs[revision] = facts
            current_query = "r3" if policy["revision"] == "capability_r3" else "r2"
            specs = {revision: [QuerySpec.from_dict(parser(row["question"]).to_dict()) for row in questions]
                     for revision, parser in (("r1", old_parse), (current_query, parse_question))}
            for revision, items in specs.items():
                write_jsonl(directory / f"queryspec_{revision}.jsonl", [
                    {"qa_id": row["qa_id"], "query_spec": spec.to_dict()} for row, spec in zip(questions, items)])
            baseline = load_frozen_baseline(project, dataset, questions)
            baseline_path = directory / "frozen_v1_recorded.jsonl"
            write_jsonl(baseline_path, baseline["predictions"])
            write_json(directory / "frozen_v1_provenance.json", baseline["provenance"])
            all_items.append({"dataset": dataset, "arm": "frozen_v1_recorded", "path": str(baseline_path),
                              "sha256": digest(baseline_path), "qa_count": 50})
            lexical_narrative = SourceNarrative(registries, evidence_budget=policy["narrative_evidence_budget"])
            for arm, settings in policy["arms"].items():
                started = time.perf_counter()
                catalog = catalogs[settings["metadata"]]
                retriever = None
                narrative = lexical_narrative
                if settings["retrieval"] == "hybrid":
                    session.load_model(local_files_only=True)
                    raw_directory = directory / "raw_live"
                    raw_directory.mkdir()
                    chunks = read_jsonl(context["c1_path"])
                    if len(chunks) != (137 if dataset == "sawaco_dev" else 426):
                        raise ValueError("accepted C1 corpus count drift")
                    session.build_raw(chunks, raw_directory)
                    session.prepare_queries(row["question"] for row in questions)
                    raw = session.predict_raw(questions)
                    for name in ("dense_top20", "bm25_top20", "rrf_rankings", "r2"):
                        write_jsonl(raw_directory / f"{name}.jsonl", raw[name])
                    retriever = TypedHybridRetriever(catalog, session, candidate_budget=policy["primary_budget"])
                    retriever.prepare_operands(operand for spec in specs[settings["query"]] for operand in spec.operands)
                    narrative = SourceNarrative(registries, session=session,
                                                evidence_budget=policy["narrative_evidence_budget"])
                engine = Copilot(catalog, candidate_budget=policy["primary_budget"], retriever=retriever,
                                 narrative=narrative)
                predictions, latencies = [], []
                for row, spec in zip(questions, specs[settings["query"]]):
                    before = time.perf_counter()
                    prediction = engine.answer(row["question"], spec)
                    prediction.update(qa_id=row["qa_id"], question=row["question"],
                                      candidate_revision=policy["revision"], benchmark_arm=arm,
                                      human_review_required=True, automatic_release_authorized=False)
                    latencies.append(time.perf_counter() - before)
                    predictions.append(prediction)
                path = directory / f"{arm}.jsonl"
                write_jsonl(path, predictions)
                runtime = {"elapsed_seconds_including_build": time.perf_counter() - started,
                           "per_question_answer_seconds": latencies, "network_calls": 0,
                           "gemini_calls": 0, "gold_content_reads": 0, "live_bge_executed": retriever is not None,
                           "narrative_source_excerpt_count": sum(row["status"] == "SOURCE_EXCERPT_FOR_REVIEW"
                                                                 for row in predictions),
                           "runtime_packages": {name: importlib.metadata.version(name) for name in (
                               "numpy", "rank-bm25")}, "python_version": sys.version}
                if retriever is not None:
                    runtime["hybrid_provenance"] = session.provenance()
                    runtime["runtime_packages"].update({name: importlib.metadata.version(name) for name in (
                        "torch", "faiss-cpu", "sentence-transformers", "transformers", "accelerate")})
                    del engine, retriever, narrative
                    import gc
                    gc.collect()
                write_json(directory / f"{arm}_runtime.json", runtime)
                all_items.append({"dataset": dataset, "arm": arm, "path": str(path), "sha256": digest(path),
                                  "runtime_path": str(directory / f"{arm}_runtime.json"),
                                  "runtime_sha256": digest(directory / f"{arm}_runtime.json"),
                                  "qa_count": 50, "facts_path": str(CATALOGS[dataset][settings["metadata"]])})
                print(dataset, arm, Counter(row["status"] for row in predictions), flush=True)
        verify_pins(dependencies)
        verify_pins(implementation)
        if guard.gold_reads_before_lock or guard.denied or guard.network_attempts:
            raise ValueError("isolation denied events require review")
        auxiliary_pins = attempt_artifact_pins(output)
        write_json(output / "access_log.json", {"events": guard.events, "gold_content_reads": 0,
                   "fpt_content_reads": 0, "gemini_calls": 0, "network_calls": 0, "denied_events": guard.denied,
                   "limitation": "Closed program flow/Python audit hooks, not an OS hostile-code sandbox"})
        lock = {"PREDICTIONS_LOCKED": True, "timestamp": now(), "predictions": all_items,
                "attempt_artifacts": auxiliary_pins,
                "preregistration_sha256": digest(output / "preregistration.json"),
                "access_log_sha256": digest(output / "access_log.json"), "gold_reads_before_lock": 0,
                "gemini_calls": 0, "fpt_content_reads": 0}
        validate_prediction_matrix(lock, policy)
        write_json(output / "prediction_lock.json", lock)
        return {"status": "ALL_R2_PREDICTIONS_LOCKED", "result_sets": len(all_items), "gold_reads": 0}
    except Exception as error:
        write_json(output / "failure.json", {"status": "PREDICTIONS_INCOMPLETE_NOT_SCORED",
                   "error_type": type(error).__name__, "error": str(error), "timestamp": now(),
                   "gold_reads_before_lock": guard.gold_reads_before_lock, "denied_events": guard.denied,
                   "network_attempts": guard.network_attempts, "completed_prediction_sets": all_items})
        raise


def evaluate(project, output):
    from finagent_v11.common_evaluation import evaluate_common
    from finagent_v11.evaluation_v2 import evaluate_answers, canonical_ids
    project, output = Path(project).resolve(), configure_revision(output)
    if (output / "evaluation").exists():
        raise FileExistsError("evaluation is append-only")
    prereg, lock = read_json(output / "preregistration.json"), read_json(output / "prediction_lock.json")
    if (lock.get("PREDICTIONS_LOCKED") is not True or lock.get("gold_reads_before_lock") != 0
            or digest(output / "preregistration.json") != lock["preregistration_sha256"]
            or digest(output / "access_log.json") != lock["access_log_sha256"]
            or prereg["policy"] != read_json(CONFIG)):
        raise ValueError("global prediction lock/policy drift")
    verify_pins(prereg["implementation_pins"])
    verify_pins(prereg["dependency_pins"])
    validate_prediction_matrix(lock, prereg["policy"])
    if lock.get("attempt_artifacts") != attempt_artifact_pins(output):
        raise ValueError("prediction/queryspec/raw/provenance sidecar drift")
    contexts, dependencies = contexts_and_dependencies(project)
    guard = CapabilityGuard(project, dependencies, output,
                            [project / context["config"]["gold_path"] for context in contexts.values()])
    guard.install()
    pending = []
    for item in lock["predictions"]:
        path = Path(item["path"]).resolve()
        if path.parent != output / item["dataset"] or digest(path) != item["sha256"] or item["qa_count"] != 50:
            raise ValueError("prediction path/hash/count drift")
        if item.get("runtime_path") and digest(item["runtime_path"]) != item["runtime_sha256"]:
            raise ValueError("prediction runtime receipt drift")
        rows = read_jsonl(path)
        questions = read_jsonl(project / contexts[item["dataset"]]["config"]["questions_path"])
        validate_questions(questions)
        if len(rows) != 50 or [row["qa_id"] for row in rows] != [row["qa_id"] for row in questions]:
            raise ValueError("prediction identity/order drift")
        if any(row.get("question") != q["question"] for row, q in zip(rows, questions)):
            raise ValueError("prediction question text drift")
        pending.append((item, rows))
    guard.predictions_locked = True
    golds, registries = {}, {}
    for dataset, context in contexts.items():
        path = project / context["config"]["gold_path"]
        if digest(path) != context["config"]["gold_sha256"]:
            raise ValueError("original Gold drift")
        golds[dataset], registries[dataset] = read_jsonl(path), read_jsonl(context["sources"]["registry"])
    destination = output / "evaluation"
    destination.mkdir()
    strict_protocol = read_json(OWN / prereg["policy"]["strict_numeric_protocol"])
    summaries = []
    for item, rows in pending:
        dataset, arm = item["dataset"], item["arm"]
        common = evaluate_common(rows, golds[dataset], registries[dataset])
        report = {"dataset": dataset, "arm": arm, "common": common,
                  "predictions_sha256": item["sha256"], "gold_sha256": contexts[dataset]["config"]["gold_sha256"]}
        if arm != "frozen_v1_recorded":
            strict = evaluate_answers(rows, golds[dataset], registries[dataset], strict_protocol)
            facts, _ = load_catalog(item["facts_path"])
            source_for_fact = {fact.fact_id: fact.source_unit_id for fact in facts}
            candidate_complete = 0
            for row, target in zip(rows, golds[dataset]):
                candidates = {source_for_fact.get(c.get("fact_id"), c.get("source_unit_id"))
                              for role in row.get("retrieval", {}).values() for c in role.get("candidates", [])}
                candidate_complete += int(set(canonical_ids(target, registries[dataset])).issubset(candidates))
            strict["canonical_candidate_coverage_qa"] = candidate_complete
            report["strict_v2"] = strict
        write_json(destination / f"{dataset}_{arm}.json", report)
        summaries.append({"dataset": dataset, "arm": arm,
                          "common": {key: value for key, value in common.items() if key != "per_question"},
                          **({"strict_v2": {key: value for key, value in report["strict_v2"].items()
                                            if key != "per_question"}} if "strict_v2" in report else {})})
    result = {"status": prereg["policy"]["revision"].upper() + "_DEV_MEASURED_NOT_PRODUCTION_ACCEPTED", "results": summaries,
              "policy": prereg["policy"], "global_lock_verified_before_gold": True,
              "gold_modified": False, "frozen_v1_modified": False, "fpt_content_reads": 0,
              "new_gemini_calls": 0, "semantic_accuracy_proven": False, "service_promoted": False}
    write_json(destination / "summary.json", result)
    write_json(destination / "access_log.json", {"events": guard.events, "gold_reads_before_lock": 0,
               "fpt_content_reads": 0, "network_calls": 0})
    return {"status": result["status"], "result_sets": len(summaries), "output": str(destination)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, default=OWN.parent)
    parser.add_argument("--output", type=Path, default=OWN / "runs/capability_r2")
    parser.add_argument("--stage", choices=("predict", "evaluate"), required=True)
    args = parser.parse_args()
    print(json.dumps((predict if args.stage == "predict" else evaluate)(args.project_root, args.output),
                     ensure_ascii=False, indent=2))
