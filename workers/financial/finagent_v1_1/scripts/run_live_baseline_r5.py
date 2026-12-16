"""Fresh full notebook-derived baseline; no Gold until the joint 100-QA lock."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time


OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
sys.path.insert(0, str(OWN / "scripts"))

from finagent_v11.baseline import FROZEN_RUN_REGISTRY_SHA256, project_saved_record
from finagent_v11.frozen_reference_r5 import FrozenReferenceR5, verify_frozen_package
from finagent_v11.storage import (DevelopmentAccessGuard, digest, read_json, read_jsonl,
                                 resolve_sources, write_json, write_jsonl)
from run_capability_r2 import CapabilityGuard


DATASETS = ("sawaco_dev", "acb_dev2")
EXPECTED_ML_PACKAGES = {"numpy": "1.26.4", "torch": "2.5.1+cu124", "faiss-cpu": "1.9.0.post1",
                        "sentence-transformers": "3.2.1", "transformers": "4.46.3", "rank-bm25": "0.2.2"}
POLICY = {"revision": "live_baseline_r5", "datasets": list(DATASETS), "qa_count_per_dataset": 50,
          "strict_numeric_protocol": "configs/benchmark_protocol_v2_r1.json",
          "automatic_release_authorized": False, "full_frozen_components": True,
          "fresh_embeddings_required": True, "generation": "EXACT_PRODUCTION_CELL18_NOT_ABLATION",
          "guard": "DIAGNOSTIC_ONLY", "predictions_before_gold": "JOINT_ALL_100_QA",
          "historical_phase9_5_source_status": "SOURCE_NOT_RECOVERED",
          "integration_adapter": "RECONSTRUCTED_GLUE_NOT_HISTORICAL_SOURCE"}
PARITY_NAMES = ("inference_trace.jsonl", "structured_answer_plans.jsonl", "e1_plans.jsonl",
                "raw_top5.jsonl", "atomic_rankings.jsonl", "structure_candidates.jsonl",
                "dense_top20.jsonl", "bm25_top20.jsonl", "rendered_prompt_hashes.jsonl",
                "upstream/chunks_c1.jsonl", "upstream/tables_reconstructed.json")


def require(condition, message):
    if not condition:
        raise ValueError("LIVE_BASELINE_R5: " + message)


def now():
    return datetime.now(timezone.utc).isoformat()


def boundary(output):
    output = Path(output).resolve()
    require(output.parent == OWN / "runs" and output.name.startswith("live_baseline_r5_"),
            "new output must be own runs/live_baseline_r5_*")
    return output


def question_ids(rows):
    require(len(rows) == 50 and all(isinstance(row, dict) and set(row) == {"qa_id", "question"}
            and isinstance(row["qa_id"], str) and row["qa_id"] and isinstance(row["question"], str)
            and row["question"].strip() for row in rows), "50 inference-only questions required")
    ids = [row["qa_id"] for row in rows]
    require(len(set(ids)) == 50, "question IDs must be unique")
    return ids


def validate_matrix(items):
    require(isinstance(items, list) and len(items) == 2
            and {item.get("dataset") for item in items} == set(DATASETS), "joint dataset matrix incomplete")
    for item in items:
        ids = item.get("qa_ids")
        require(type(item.get("qa_count")) is int and item["qa_count"] == 50
                and isinstance(ids, list) and len(ids) == len(set(ids)) == 50,
                "joint prediction set incomplete")


def verify_runtime_versions(actual):
    require(all(actual.get(name) == version for name, version in EXPECTED_ML_PACKAGES.items()),
            "ML runtime differs from accepted baseline; do not silently change dependencies")


class LiveBaselineGuard(CapabilityGuard):
    def __init__(self, project, allowed, output, golds):
        super().__init__(project, allowed, output, golds)
        self.generation_enabled = False
        self.hash_only = False
        self.network_events = []

    def check(self, path, writing=False):
        if isinstance(path, int):
            return
        target = Path(os.fsdecode(path)).resolve()
        parts = [part.casefold() for part in target.parts]
        forbidden = (any(part.startswith("qa_gold") or "fpt" in part for part in parts)
                     or target.name == ".env")
        old_predictions = target.is_relative_to(self.project / "finagent_final/runs")
        if forbidden or (old_predictions and not self.hash_only):
            self.gold_reads_before_lock += int(not writing and any(part.startswith("qa_gold") for part in parts))
            self.denied.append({"path": str(target), "writing": writing})
            raise PermissionError("Gold/unseen/secret/old predictions unavailable to live inference")
        if self.hash_only and not writing and str(target) in self.allowed:
            self.events.append({"path": str(target), "access": "hash_only", "not_inference_content": True})
            return
        return super().check(target, writing)

    def network(self, event, args):
        if event not in {"socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.sendmsg"}:
            return
        if not self.generation_enabled:
            self.denied.append({"event": event, "reason": "DETERMINISTIC_STAGE_OFFLINE"})
            raise PermissionError("network disabled during deterministic inference")
        if event == "socket.getaddrinfo":
            host = args[0].decode() if isinstance(args[0], bytes) else args[0]
            require_host = host == "generativelanguage.googleapis.com"
            if not require_host:
                self.denied.append({"event": event, "reason": "UNREGISTERED_HOST"})
                raise PermissionError("unregistered production host")
            self.network_events.append({"event": event, "host": host})
        elif event == "socket.connect":
            address = args[1]
            if not isinstance(address, tuple) or len(address) < 2 or address[1] != 443:
                self.denied.append({"event": event, "reason": "UNREGISTERED_PORT"})
                raise PermissionError("unregistered production port")
            self.network_attempts += 1
            self.network_events.append({"event": event, "port": 443})
        else:
            self.denied.append({"event": event, "reason": "DATAGRAM_PROHIBITED"})
            raise PermissionError("datagram networking prohibited")

    def install(self):
        DevelopmentAccessGuard.install(self)
        sys.addaudithook(self.network)


def inside(root, relative):
    path = (root / relative).resolve()
    require(not Path(relative).is_absolute() and path != root and path.is_relative_to(root),
            "pinned path escapes root")
    return path


def source_dependencies(project):
    frozen, package_pins = verify_frozen_package(project)
    require(digest(frozen / "FINAL_RUN_MANIFEST.json") == FROZEN_RUN_REGISTRY_SHA256,
            "accepted run registry drift")
    registry = read_json(frozen / "FINAL_RUN_MANIFEST.json")
    require(registry["source_package_manifest_sha256"] == digest(frozen / "FINAL_PIPELINE_MANIFEST.json"),
            "frozen run registry/package mismatch")
    registered = {item["path"]: item for item in registry["artifacts"]}
    dependencies = {str(frozen / name): expected for name, expected in package_pins.items()}
    dependencies[str(frozen / "FINAL_PIPELINE_MANIFEST.json")] = digest(frozen / "FINAL_PIPELINE_MANIFEST.json")
    dependencies[str(frozen / "FINAL_RUN_MANIFEST.json")] = FROZEN_RUN_REGISTRY_SHA256
    own_registry = OWN / "configs/datasets.json"
    dependencies[str(own_registry)] = digest(own_registry)
    dev_pins = read_json(frozen / "configs/dev_frozen_hashes.json")["files"]
    acb = read_json(frozen / "configs/heldout_input_contract.json")
    contexts, parity = {}, {}
    for dataset in DATASETS:
        context = resolve_sources(project, dataset)
        config = dict(context["config"])
        expected_gold = ("5171381d776afa937a651f2ed5d09fe05f89cdfa7f23b9e2ab172cd2f7f12752"
                         if dataset == "sawaco_dev" else acb["gold_sha256"])
        require(config["gold_sha256"] == expected_gold, "accepted Gold identity metadata changed")
        expected_sources = dev_pins if dataset == "sawaco_dev" else acb["inputs"]
        source_root = project / config["source_root"]
        sources = dict(context["sources"], structure=source_root / "output/report_structure.json")
        for name, path in sources.items():
            expected = context["manifest"]["pdf"]["sha256"] if name == "pdf" else expected_sources[path.relative_to(project).as_posix()]
            require(digest(path) == expected, "canonical source drift: " + name)
            dependencies[str(path)] = expected
        questions = project / config["questions_path"]
        expected_questions = dev_pins[config["questions_path"]] if dataset == "sawaco_dev" else acb["inputs"][config["questions_path"]]
        require(config["questions_sha256"] == expected_questions and digest(questions) == expected_questions,
                "question registration drift")
        dependencies[str(questions)] = expected_questions
        prefix = "runs/dev_regression" if dataset == "sawaco_dev" else "runs/acb_heldout/predictions"
        manifest_name = prefix + "/prediction_manifest.json"
        item = registered[manifest_name]
        require(digest(frozen / manifest_name) == item["sha256"], "recorded prediction manifest drift")
        dependencies[str(frozen / manifest_name)] = item["sha256"]
        old_manifest = read_json(frozen / manifest_name)
        require(old_manifest.get("PREDICTIONS_LOCKED") is True and old_manifest.get("gold_reads_before_lock") == 0,
                "recorded reference not isolated")
        old_pins = {item["path"]: item for item in old_manifest["artifacts"]}
        parity[dataset] = {name: {"path": str(frozen / prefix / name), "sha256": old_pins[name]["sha256"]}
                           for name in PARITY_NAMES}
        for pin in parity[dataset].values():
            dependencies[pin["path"]] = pin["sha256"]
        context.update(sources=sources, config=config, questions_path=questions,
                       recorded_chunks_path=frozen / prefix / "upstream/chunks_c1.jsonl")
        contexts[dataset] = context
    for name, expected in dependencies.items():
        require(digest(name) == expected, "registered dependency drift")
    return contexts, dependencies, parity


def configure_runtime(project):
    cache = OWN / ".runtime_cache/live_baseline_r5"
    for variable, suffix in {"HF_HOME": "huggingface", "HF_HUB_CACHE": "huggingface/hub",
            "TORCH_HOME": "torch", "TORCH_EXTENSIONS_DIR": "torch_extensions", "TORCHINDUCTOR_CACHE_DIR": "torchinductor",
            "CUDA_CACHE_PATH": "cuda", "XDG_CACHE_HOME": "xdg", "TMPDIR": "tmp", "TMP": "tmp", "TEMP": "tmp",
            "TIKTOKEN_CACHE_DIR": "tiktoken"}.items():
        path = cache / suffix
        path.mkdir(parents=True, exist_ok=True)
        os.environ[variable] = str(path)
    original = project / "finagent_final/.runtime_cache/tiktoken"
    for path in original.iterdir():
        target = cache / "tiktoken" / path.name
        if path.is_file() and not target.exists():
            shutil.copyfile(path, target)
        if path.is_file():
            require(digest(target) == digest(path), "tokenizer cache copy drift")
    os.environ["SENTENCE_TRANSFORMERS_HOME"] = str(project / "finagent_final/.runtime_cache/sentence_transformers")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
                      TOKENIZERS_PARALLELISM="false", PYTHONDONTWRITEBYTECODE="1")
    tempfile.tempdir = str(cache / "tmp")


def implementation_pins():
    names = ["scripts/run_live_baseline_r5.py", "scripts/evaluate_live_baseline_r5.py",
             "scripts/run_capability_r2.py", "src/finagent_v11/frozen_reference_r5.py",
             "src/finagent_v11/frozen_generation_r5.py", "src/finagent_v11/baseline.py",
             "src/finagent_v11/storage.py", "src/finagent_v11/facts.py", "src/finagent_v11/models.py",
             "src/finagent_v11/common_evaluation.py", "src/finagent_v11/evaluation_v2.py",
             "configs/benchmark_protocol_v2_r1.json"]
    paths = {OWN / name for name in names} | set((OWN / "src").rglob("*.py"))
    return {str(path): digest(path) for path in sorted(paths)}


def verify_pins(pins, guard=None):
    if guard is not None:
        guard.hash_only = True
    try:
        for name, expected in pins.items():
            require(digest(name) == expected, "implementation/dependency changed during run")
    finally:
        if guard is not None:
            guard.hash_only = False


def persist_bundle(directory, bundle):
    upstream = directory / "upstream"
    upstream.mkdir()
    write_json(upstream / "tables_reconstructed.json", bundle["upstream"]["tables"])
    write_json(upstream / "document_manifest.json", bundle["upstream"]["manifest"])
    for name, key in (("chunks_c1", "c1_rows"), ("chunks_c3", "c3_rows"), ("source_registry", "source_registry"),
                      ("blocks", "blocks"), ("table_cells", "table_cells"), ("c1_provenance", "provenance")):
        write_jsonl(upstream / (name + ".jsonl"), bundle["upstream"][key])
    for name, key in (("raw_dense_top5", "r0"), ("raw_bm25_top5", "r1"), ("raw_top5", "r2"),
                      ("dense_top20", "dense_top20"), ("bm25_top20", "bm25_top20"), ("rrf_rankings", "rrf_rankings")):
        write_jsonl(directory / (name + ".jsonl"), bundle["raw"][key])
    for name, key in (("atomic_candidates", "atomic_sets"), ("structure_candidates", "candidates"), ("atomic_rankings", "rankings")):
        write_jsonl(directory / (name + ".jsonl"), bundle["atomic"][key])
    for name, key in (("inference_trace", "trace"), ("structured_answer_plans", "structured_plans"), ("e1_plans", "e1_plans"),
                      ("cardinality_hints", "cardinality_hints"), ("operation_predictions", "operation_predictions"),
                      ("p3_predictions", "p3_predictions"), ("c2_predictions", "c2_predictions"),
                      ("constraint_audit", "constraint_audit"), ("assignment_audit", "assignment_audit"),
                      ("integration_auxiliary", "auxiliary")):
        write_jsonl(directory / (name + ".jsonl"), bundle["integrated"][key])
    write_jsonl(directory / "rendered_prompt_hashes.jsonl", [{"qa_id": row["qa_id"],
        "system_prompt_sha256": hashlib.sha256(row["system_prompt"].encode()).hexdigest(),
        "user_prompt_sha256": hashlib.sha256(row["user_prompt"].encode()).hexdigest()}
        for row in bundle["production_prompts"]])


def load_secret():
    from dotenv import dotenv_values
    secret = os.environ.get("GEMINI_API_KEY") or dotenv_values(OWN.parent / "finagent_final/.env").get("GEMINI_API_KEY")
    require(isinstance(secret, str) and bool(secret.strip()), "GEMINI_API_KEY is absent")
    return secret


def run(output, *, preflight=False):
    output, project = boundary(output), OWN.parent
    require(not output.exists(), "append-only attempt already exists")
    contexts, dependencies, parity = source_dependencies(project)
    implementation = implementation_pins()
    packages = {name: importlib.metadata.version(name) for name in EXPECTED_ML_PACKAGES}
    verify_runtime_versions(packages)
    secret = load_secret()
    output.mkdir()
    configs = {dataset: {**context["config"], "questions_path": str(context["questions_path"]),
              "registry_path": str(context["sources"]["registry"]), "registry_sha256": dependencies[str(context["sources"]["registry"])],
              "tables_path": str(context["sources"]["tables"]), "tables_sha256": dependencies[str(context["sources"]["tables"])],
              "chunks_path": str(context["recorded_chunks_path"]), "chunks_sha256": dependencies[str(context["recorded_chunks_path"])],
              "source_document_id": context["source_document_id"]} for dataset, context in contexts.items()}
    prereg = {"timestamp": now(), "stage": "PRE_GOLD", "policy": POLICY, "dataset_configs": configs,
              "implementation_pins": implementation, "dependency_pins": dependencies,
              "recorded_parity_inputs": parity, "runtime_packages": packages, "python_version": sys.version,
              "secret_present": True, "secret_value_persisted": False,
              "gold_content_reads": 0, "fpt_content_reads": 0, "cached_prediction_inputs": False}
    write_json(output / "preregistration.json", prereg)
    if preflight:
        write_json(output / "preflight.json", {"status": "PREFLIGHT_ONLY_NOT_INFERENCE", "model_calls": 0,
                                               "network_calls": 0, "input_hashes_passed": True})
        return {"status": "PREFLIGHT_ONLY_NOT_INFERENCE", "output": str(output)}
    configure_runtime(project)
    guard = LiveBaselineGuard(project, dependencies, output,
                              [project / context["config"]["gold_path"] for context in contexts.values()])
    guard.install()
    started = time.perf_counter()
    try:
        from finagent_v11.frozen_generation_r5 import generate_frozen_plans
        reference = FrozenReferenceR5(project)
        identities = {}
        for dataset, context in contexts.items():
            print("LIVE_BASELINE_DETERMINISTIC", dataset, flush=True)
            directory = output / dataset
            directory.mkdir()
            questions = read_jsonl(context["questions_path"])
            ids = question_ids(questions)
            dataset_started = time.perf_counter()
            bundle = reference.run_document(read_json(context["sources"]["structure"]),
                context["manifest"]["pdf"]["sha256"], questions, directory / "raw_work")
            require(len(bundle["upstream"]["c1_rows"]) == (137 if dataset == "sawaco_dev" else 426),
                    "accepted DEV corpus count drift")
            persist_bundle(directory, bundle)
            runtime = {"dataset": dataset, "qa_count": 50, "elapsed_seconds": time.perf_counter() - dataset_started,
                       "fresh_live_embeddings_executed": True, "cached_prediction_inputs": False,
                       "gold_content_reads": 0, "gemini_calls": 0, "scientific_decisions": read_json(project / "finagent_final/configs/frozen_pipeline.json")["scientific_decisions"],
                       "runtime_packages": packages, "model_revision": read_json(project / "finagent_final/configs/model_revision.json"),
                       "c1_chunk_count": len(bundle["upstream"]["c1_rows"]), "atomic_metrics": bundle["atomic"]["metrics"],
                       "wrapper_provenance": bundle["provenance"],
                       "atomic_candidate_embedding_shape": list(bundle["atomic"]["candidate_embeddings"].shape),
                       "atomic_candidate_embedding_dtype": str(bundle["atomic"]["candidate_embeddings"].dtype)}
            write_json(directory / "prediction_runtime.json", runtime)
            identities[dataset] = ids
            del bundle
        print("LIVE_BASELINE_ALL_100_DETERMINISTIC_MATERIALIZED", flush=True)
        guard.generation_enabled = True
        items = []
        generation_receipts = {}
        for dataset, context in contexts.items():
            directory = output / dataset
            plans = read_jsonl(directory / "structured_answer_plans.jsonl")
            generated = generate_frozen_plans(plans, directory / "generation", project_root=project, api_key=secret)
            answers = generated["answers"]
            generation_receipts[dataset] = {key: generated["manifest"][key] for key in (
                "status", "gemini_generation_complete", "gemini_network_calls", "actual_model_versions")}
            require([row["qa_id"] for row in answers] == identities[dataset], "generation count/order incomplete")
            candidates = {row["qa_id"]: row for row in read_jsonl(directory / "structure_candidates.jsonl")}
            raw = {row["qa_id"]: row for row in read_jsonl(directory / "raw_top5.jsonl")}
            atomic = {row["qa_id"]: row for row in read_jsonl(directory / "atomic_rankings.jsonl")}
            normalized = []
            for plan, answer in zip(plans, answers):
                identifier = plan["qa_id"]
                value = project_saved_record(plan, answer, candidates[identifier],
                                             {"raw_top5.jsonl": raw[identifier], "atomic_rankings.jsonl": atomic[identifier]})
                value["reused_projection_adapter_classification"] = value["projection_classification"]
                value["projection_classification"] = "FRESH_FULL_FROZEN_V1_LIVE_BASELINE_NOT_RECORDED_PREDICTION"
                normalized.append(value)
            write_jsonl(directory / "predictions.jsonl", normalized)
            items.append({"dataset": dataset, "arm": "full_v1_live", "qa_count": 50, "qa_ids": identities[dataset],
                          "path": str(directory / "predictions.jsonl"), "sha256": digest(directory / "predictions.jsonl"),
                          "runtime_path": str(directory / "prediction_runtime.json"),
                          "runtime_sha256": digest(directory / "prediction_runtime.json")})
        del secret
        guard.generation_enabled = False
        validate_matrix(items)
        verify_pins({**dependencies, **implementation}, guard)
        require(guard.gold_reads_before_lock == 0 and not guard.denied, "joint isolation gate failed")
        artifacts = {path.relative_to(output).as_posix(): {"sha256": digest(path), "size_bytes": path.stat().st_size}
                     for path in sorted(output.rglob("*")) if path.is_file()}
        write_json(output / "access_log.json", {"events": guard.events, "denied": guard.denied,
                   "denied_events": guard.denied,
                   "network_events": guard.network_events, "gold_content_reads": 0, "gold_reads_before_lock": 0,
                   "network_calls": sum(item["gemini_network_calls"] for item in generation_receipts.values()),
                   "actual_model_versions": sorted({version for item in generation_receipts.values()
                                                     for version in item["actual_model_versions"]}),
                   "generation_receipts": generation_receipts,
                   "fpt_content_reads": 0, "old_predictions_used_for_inference": False,
                   "limitation": "Closed Python flow audit, not an OS hostile-code sandbox."})
        write_json(output / "prediction_lock.json", {"status": "PREDICTIONS_LOCKED", "PREDICTIONS_LOCKED": True,
                   "timestamp": now(), "qa_count": 100, "gold_reads_before_lock": 0, "predictions": items,
                   "preregistration_sha256": digest(output / "preregistration.json"),
                   "access_log_sha256": digest(output / "access_log.json"), "attempt_artifacts": artifacts,
                   "elapsed_seconds": time.perf_counter() - started, "fresh_live_baseline": True,
                   "gemini_generation_complete": all(item["gemini_generation_complete"]
                                                       for item in generation_receipts.values()),
                   "production_release_approved": False})
        guard.predictions_locked = True
        print("LIVE_BASELINE_PREDICTIONS_LOCKED qa_count=100 gold_reads=0", flush=True)
        return {"status": "PREDICTIONS_LOCKED_NOT_EVALUATED", "qa_count": 100, "output": str(output)}
    except Exception as error:
        guard.generation_enabled = False
        write_json(output / "failure.json", {"status": "INCOMPLETE_NOT_SCORED", "error_type": type(error).__name__,
                   "gold_reads_before_lock": guard.gold_reads_before_lock, "denied": guard.denied,
                   "elapsed_seconds": time.perf_counter() - started, "secret_value_persisted": False})
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--preflight", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run(args.output, preflight=args.preflight), ensure_ascii=False, indent=2))
