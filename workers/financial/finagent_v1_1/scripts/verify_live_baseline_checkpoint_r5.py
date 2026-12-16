"""Read-only seal and offline validation of an interrupted R5 checkpoint.

This validates deterministic continuation inputs. It cannot recreate the lost
process audit log or prove that saved dense scores were freshly encoded.
"""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import importlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import socket
import sys
import sysconfig


DATASETS = ("sawaco_dev", "acb_dev2")
STATUS = "CHECKPOINT_VALIDATED_FOR_RESUMPTION"
FROZEN_PIPELINE_SHA256 = "d498cb78b5a2f8b4739bb29935a1c580a0264ef2995bad944ec15b81fd246b5f"
FROZEN_RUN_SHA256 = "58bf6d7e25688a2c5f4aec3f9c4724b7137f5d7028f5e5274540f8444ab3b0e6"
EXPECTED_PACKAGES = {"numpy": "1.26.4", "torch": "2.5.1+cu124", "faiss-cpu": "1.9.0.post1",
                     "sentence-transformers": "3.2.1", "transformers": "4.46.3", "rank-bm25": "0.2.2"}
UPSTREAM = {"tables_reconstructed.json": "tables", "document_manifest.json": "manifest",
            "chunks_c1.jsonl": "c1_rows", "chunks_c3.jsonl": "c3_rows",
            "source_registry.jsonl": "source_registry", "blocks.jsonl": "blocks",
            "table_cells.jsonl": "table_cells", "c1_provenance.jsonl": "provenance"}
RAW = ("raw_dense_top5.jsonl", "raw_bm25_top5.jsonl", "raw_top5.jsonl",
       "dense_top20.jsonl", "bm25_top20.jsonl", "rrf_rankings.jsonl")
ATOMIC = ("atomic_candidates.jsonl", "structure_candidates.jsonl", "atomic_rankings.jsonl")
INTEGRATED = {"inference_trace.jsonl": "trace", "structured_answer_plans.jsonl": "structured_plans",
              "e1_plans.jsonl": "e1_plans", "cardinality_hints.jsonl": "cardinality_hints",
              "operation_predictions.jsonl": "operation_predictions", "p3_predictions.jsonl": "p3_predictions",
              "c2_predictions.jsonl": "c2_predictions", "constraint_audit.jsonl": "constraint_audit",
              "assignment_audit.jsonl": "assignment_audit", "integration_auxiliary.jsonl": "auxiliary"}
FILES = tuple("upstream/" + name for name in UPSTREAM) + RAW + ATOMIC + tuple(INTEGRATED) + (
    "rendered_prompt_hashes.jsonl", "prediction_runtime.json", "raw_work/raw_mapping.jsonl")
IMPLEMENTATION_EXTRA = ("scripts/run_live_baseline_r5.py", "scripts/evaluate_live_baseline_r5.py",
                        "scripts/run_capability_r2.py", "configs/benchmark_protocol_v2_r1.json")


def require(condition, message):
    if not condition:
        raise ValueError("CHECKPOINT_R5: " + message)


def now():
    return datetime.now(timezone.utc).isoformat()


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def compare(label, expected, actual):
    require(canonical(expected) == canonical(actual), "deterministic mismatch: " + label)


def question_ids(rows):
    require(isinstance(rows, list) and len(rows) == 50
            and all(isinstance(row, dict) and set(row) == {"qa_id", "question"}
                    and all(isinstance(value, str) and value.strip() for value in row.values()) for row in rows),
            "50 inference-only questions required")
    ids = [row["qa_id"] for row in rows]
    require(len(set(ids)) == 50, "question IDs must be unique")
    return ids


def validate_qids(rows, ids, label, *, subset=False):
    require(isinstance(rows, list) and all(isinstance(row, dict) and "qa_id" in row for row in rows),
            "invalid QA rows: " + label)
    actual = [row["qa_id"] for row in rows]
    if subset:
        positions = {value: index for index, value in enumerate(ids)}
        require(all(value in positions for value in actual)
                and all(positions[left] <= positions[right] for left, right in zip(actual, actual[1:])),
                "audit QA subset/order drift: " + label)
    else:
        require(actual == ids, "QA count/order drift: " + label)


def inside(root, relative):
    root = Path(root).resolve()
    path = (root / relative).resolve()
    require(not Path(relative).is_absolute() and path != root and path.is_relative_to(root), "path escapes root")
    return path


def _json(data):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "duplicate JSON key")
            result[key] = value
        return result

    def invalid(value):
        raise ValueError("Nonfinite JSON value: " + value)

    return json.loads(data, object_pairs_hook=pairs, parse_constant=invalid)


class Reader:
    """Observed reads in this verifier only; never a recovered pre-crash log."""

    def __init__(self, project):
        self.project = Path(project).resolve()
        self.events, self.denied, self.seals = [], [], {}
        self.content = {}
        self.pin_paths = set()
        self.active = False
        self.requested = None
        self.hash_callsites = set()
        self.stdlib_root = Path(sysconfig.get_path("stdlib")).resolve()
        self.stdlib_archive = self.stdlib_root.parent / f"python{sys.version_info.major}{sys.version_info.minor}.zip"
        self.runtime_roots = (self.project / "finagent_v1_1/.venv", self.project / "finagent_final/.venv",
                              self.stdlib_root)
        self.bootstrap_active = False
        self.bootstrap_callsite = None
        self.bootstrap_sockets = set()
        self.bootstrap_events = []

    def checked(self, path):
        path = Path(os.fsdecode(path)).resolve()
        parts = [part.casefold() for part in path.parts]
        if any(part.startswith("qa_gold") or "fpt" in part for part in parts) or path.name == ".env":
            raise PermissionError("Gold/FPT/secret reads prohibited")
        return path

    def allow_content(self, path, purpose):
        path = self.checked(path)
        require(not path.is_relative_to(self.project / "finagent_final/runs"), "historical prediction content prohibited")
        require(not any(part.casefold() in {"evaluation", "evaluations"} for part in path.parts),
                "evaluation content prohibited")
        self.content[str(path)] = purpose

    def _event(self, path, access, purpose=None):
        value = {"path": str(path), "access": access, "observed_at": now()}
        if purpose:
            value["purpose"] = purpose
        self.events.append(value)

    def hash(self, path):
        path = self.checked(path)
        previous, self.requested = self.requested, (str(path), "hash_only")
        try:
            with path.open("rb") as handle:
                value = hashlib.file_digest(handle, "sha256").hexdigest()
            if not self.active:
                self._event(path, "hash_only")
            return value
        finally:
            self.requested = previous

    def seal(self, path):
        path = self.checked(path)
        require(path.is_file(), "missing required artifact: " + str(path))
        value = {"sha256": self.hash(path), "size_bytes": path.stat().st_size}
        self.seals[str(path)] = value
        return dict(value)

    def _body(self, path):
        path = self.checked(path)
        require(str(path) in self.content, "unregistered content read: " + str(path))
        previous, self.requested = self.requested, (str(path), "content")
        try:
            data = path.read_bytes()
        finally:
            self.requested = previous
        if not self.active:
            self._event(path, "content", self.content[str(path)])
        if str(path) in self.seals:
            require(hashlib.sha256(data).hexdigest() == self.seals[str(path)]["sha256"],
                    "sealed artifact changed before content read")
        return data

    def json(self, path):
        return _json(self._body(path))

    def jsonl(self, path):
        return [_json(line) for line in self._body(path).decode("utf-8").splitlines() if line.strip()]

    def _hash_caller(self):
        frame = sys._getframe(2)
        while frame:
            if (frame.f_code.co_filename, frame.f_code.co_name) in self.hash_callsites:
                return True
            frame = frame.f_back
        return False

    def _bootstrap_socket(self, event, args):
        if not self.bootstrap_active or self.bootstrap_callsite is None:
            return False
        frame = sys._getframe(2)
        while frame:
            if (frame.f_code.co_filename, frame.f_code.co_name) == self.bootstrap_callsite:
                break
            frame = frame.f_back
        if frame is None:
            return False
        observed = {"event": event, "observed_at": now(),
                    "callsite": {"path": self.bootstrap_callsite[0], "function": "_has_ipv6"}}
        if (event == "socket.__new__" and len(args) == 4
                and tuple(args[1:]) == (socket.AF_INET6, socket.SOCK_STREAM, 0)
                and not self.bootstrap_sockets):
            self.bootstrap_sockets.add(id(args[0]))
            observed.update(family="AF_INET6", type="SOCK_STREAM", protocol=0)
        elif (event == "socket.bind" and len(args) == 2 and id(args[0]) in self.bootstrap_sockets
              and args[1] == ("::1", 0)
              and not any(value["event"] == "socket.bind" for value in self.bootstrap_events)):
            observed["address"] = ["::1", 0]
        else:
            return False
        self.bootstrap_events.append(observed)
        return True

    @contextmanager
    def runtime_bootstrap(self):
        require(self.active and not self.bootstrap_active, "runtime bootstrap must be inside the read-only guard")
        source = self.checked(Path(sysconfig.get_path("purelib")) / "urllib3/util/connection.py")
        require(any(source.is_relative_to(root) for root in self.runtime_roots), "untrusted runtime bootstrap source")
        self.seal(source)
        self.bootstrap_callsite = (str(source), "_has_ipv6")
        self.bootstrap_active = True
        try:
            yield
        finally:
            self.bootstrap_active = False
            self.bootstrap_callsite = None
            self.bootstrap_sockets.clear()

    def audit(self, event, args):
        if not self.active:
            return
        if event == "import" and args and args[0].split(".")[0] in {"torch", "faiss", "sentence_transformers", "transformers"}:
            self.denied.append({"event": event, "reason": "NO_MODEL_OR_ENCODER_IMPORT"})
            raise PermissionError("model and encoder imports prohibited")
        if event.startswith("socket.") and self._bootstrap_socket(event, args):
            return
        if event.startswith("socket.") or event in {"subprocess.Popen", "os.system", "os.posix_spawn"}:
            self.denied.append({"event": event, "reason": "OFFLINE_NO_SUBPROCESS"})
            raise PermissionError("checkpoint validation is offline")
        if event in {"os.remove", "os.rmdir", "os.mkdir", "os.rename", "os.link", "os.symlink", "os.truncate"}:
            self.denied.append({"event": event, "reason": "READ_ONLY"})
            raise PermissionError("checkpoint validation is read-only")
        if event != "open" or not args or isinstance(args[0], int):
            return
        mode, flags = str(args[1] or ""), args[2] if len(args) > 2 else 0
        if any(value in mode for value in "wax+") or flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT):
            self.denied.append({"event": "open", "reason": "READ_ONLY"})
            raise PermissionError("checkpoint validation is read-only")
        try:
            path = self.checked(args[0])
            value = str(path)
            if path == self.stdlib_archive and not path.exists():
                self._event(path, "probe", "interpreter_stdlib_archive_absent")
                raise FileNotFoundError("interpreter standard-library archive absent")
            if self.requested and self.requested[0] == value:
                access = self.requested[1]
            elif value in self.pin_paths and self._hash_caller():
                access = "hash_only"
            elif path.suffix == ".pyc" and path.is_relative_to(self.project):
                raise FileNotFoundError("unsealed bytecode cache suppressed")
            else:
                access = "content"
            if access == "content" and path.is_relative_to(self.project):
                if (value not in self.content and path != self.stdlib_archive
                        and not any(path.is_relative_to(root) for root in self.runtime_roots)):
                    raise PermissionError("unregistered content read")
            purpose = self.content.get(value, "runtime_library") if access == "content" else None
            if access == "content" and path.is_relative_to(self.stdlib_root):
                purpose = "python_stdlib"
            elif access == "content" and path == self.stdlib_archive:
                purpose = "interpreter_stdlib_archive"
            self._event(path, access, purpose)
        except PermissionError:
            self.denied.append({"event": "open", "path": str(args[0]), "reason": "CONTENT_BOUNDARY"})
            raise

    @contextmanager
    def guard(self):
        require(not self.active, "reader guard already active")
        previous = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        sys.addaudithook(self.audit)
        self.active = True
        try:
            yield self
        finally:
            self.active = False
            sys.dont_write_bytecode = previous


def verify_pins(reader, pins):
    require(isinstance(pins, dict) and pins, "missing original pins")
    normalized = {}
    for name, expected in pins.items():
        path = reader.checked(name)
        require(path.is_relative_to(reader.project) and isinstance(expected, str) and len(expected) == 64,
                "invalid original pin")
        require(reader.hash(path) == expected, "original pin drift: " + str(path))
        normalized[str(path)] = expected
    return normalized


def validate_raw_ranking(rows, mapping, label, *, expected_count=None):
    for row in rows:
        results = row.get("results")
        require(isinstance(results, list) and (expected_count is None or len(results) == expected_count),
                "raw ranking count drift: " + label)
        positions = []
        for index, item in enumerate(results):
            position = item.get("position")
            require(type(position) is int and 0 <= position < len(mapping)
                    and item.get("chunk_id") == mapping[position]["chunk_id"], "invalid raw C1 ID/position: " + label)
            if expected_count is not None:
                require(item.get("rank") == index + 1, "raw rank order drift: " + label)
            score = item.get("score", item.get("rrf_score"))
            require(type(score) in (int, float) and math.isfinite(score), "nonfinite raw score")
            positions.append(position)
        require(len(set(positions)) == len(positions), "duplicate raw position: " + label)


def prompt_hashes(rows):
    return [{"qa_id": row["qa_id"],
             "system_prompt_sha256": hashlib.sha256(row["system_prompt"].encode()).hexdigest(),
             "user_prompt_sha256": hashlib.sha256(row["user_prompt"].encode()).hexdigest()} for row in rows]


@contextmanager
def _frozen_backend(project, package_pins, reader):
    own, frozen = project / "finagent_v1_1", project / "finagent_final"
    reference_path = own / "src/finagent_v11/frozen_reference_r5.py"
    reader.hash_callsites.update({(str(reference_path), "_digest"),
                                 (str(frozen / "src/finagent/io/artifacts.py"), "file_hash")})
    for path in tuple(reader.pin_paths):
        source = Path(path)
        if source.suffix == ".py" and (source.is_relative_to(frozen / "src/finagent")
                                      or source in {reference_path, own / "src/finagent_v11/__init__.py"}):
            if "evaluation" not in source.parts:
                reader.allow_content(source, "pinned_deterministic_source")
    tokenizer_cache = own / ".runtime_cache/live_baseline_r5/tiktoken"
    require(tokenizer_cache.is_dir(), "offline tokenizer cache absent")
    cache_files = [path for path in tokenizer_cache.iterdir() if path.is_file()]
    require(cache_files, "offline tokenizer cache empty")
    for path in cache_files:
        reader.seal(path)
        reader.allow_content(path, "offline_tokenizer_cache")
    previous_path = list(sys.path)
    previous_cache = os.environ.get("TIKTOKEN_CACHE_DIR")
    sys.path.insert(0, str(own / "src"))
    os.environ["TIKTOKEN_CACHE_DIR"] = str(tokenizer_cache)
    try:
        with reader.runtime_bootstrap():
            tiktoken = importlib.import_module("tiktoken")
            tiktoken.get_encoding("cl100k_base")
        reference = importlib.import_module("finagent_v11.frozen_reference_r5")
        with reference._frozen_imports(frozen, package_pins):
            chunking = importlib.import_module("finagent.chunking")
            atomic = importlib.import_module("finagent.atomic")
            scoring = importlib.import_module("finagent.retrieval.scoring")
            tokenizer = importlib.import_module("finagent.retrieval.tokenizer")
            from rank_bm25 import BM25Okapi

            require(importlib.metadata.version("rank-bm25") == EXPECTED_PACKAGES["rank-bm25"]
                    and importlib.metadata.version("numpy") == EXPECTED_PACKAGES["numpy"],
                    "BM25 replay package identity differs")
            yield {"upstream": chunking.reconstruct_upstream, "atomic": atomic,
                   "search": scoring.create_search_functions, "tokenize": tokenizer.bm25_tokenize,
                   "bm25": BM25Okapi, "downstream": reference.replay_downstream}
    finally:
        sys.path[:] = previous_path
        if previous_cache is None:
            os.environ.pop("TIKTOKEN_CACHE_DIR", None)
        else:
            os.environ["TIKTOKEN_CACHE_DIR"] = previous_cache


def _validate_raw(questions, saved, chunks, mapping, tools):
    expected_mapping = [{"position": index, "chunk_id": row.get("chunk_id"), "source_type": row.get("source_type"),
                         "page": row.get("page"), "table_id": row.get("table_id") or row.get("block_id"),
                         "row": row.get("row"), "content": row.get("content")} for index, row in enumerate(chunks)]
    compare("raw position mapping from C1", expected_mapping, mapping)
    for name in RAW:
        fields = ({"qa_id", "results"} if name in {"dense_top20.jsonl", "bm25_top20.jsonl", "rrf_rankings.jsonl"}
                  else {"qa_id", "question", "retriever", "search_latency_ms", "results"})
        require(all(set(row) == fields for row in saved[name]), "raw row schema mismatch: " + name)
        count = 20 if name in {"dense_top20.jsonl", "bm25_top20.jsonl"} else (None if name == "rrf_rankings.jsonl" else 5)
        validate_raw_ranking(saved[name], mapping, name, expected_count=count)
    bm25 = tools["bm25"]([tools["tokenize"](row["content"]) for row in chunks])
    funcs = tools["search"](None, bm25, mapping, mapping)
    for index, question in enumerate(questions):
        dense = saved["dense_top20.jsonl"][index]["results"]
        sparse = funcs["bm25_search"](question["question"].strip(), 20)
        with_ids = lambda rows: [{**row, "chunk_id": mapping[row["position"]]["chunk_id"]} for row in rows]
        compare("exact frozen BM25 Top20", with_ids(sparse), saved["bm25_top20.jsonl"][index]["results"])
        require(all(left["score"] >= right["score"] for left, right in zip(dense, dense[1:])), "dense score order drift")
        fused = funcs["rrf"](dense, sparse, rrf_k=60)
        compare("exact frozen raw RRF", with_ids(fused), saved["rrf_rankings.jsonl"][index]["results"])
        for name, ranking, score_name, retriever in (
                ("raw_dense_top5.jsonl", dense, "dense_cosine", "R0_dense"),
                ("raw_bm25_top5.jsonl", sparse, "bm25", "R1_bm25"),
                ("raw_top5.jsonl", fused, "rrf", "R2_hybrid_rrf")):
            expected = []
            for rank, item in enumerate(ranking[:5], start=1):
                result = funcs["make_result"](mapping, item["position"], rank,
                                               item["rrf_score"] if score_name == "rrf" else item["score"], score_name)
                if score_name == "rrf":
                    result.update({key: item.get(key) for key in ("dense_rank", "bm25_rank", "dense_score", "bm25_score")})
                expected.append(result)
            row = saved[name][index]
            require(row.get("retriever") == retriever and row.get("question") == question["question"].strip(),
                    "raw question/retriever identity drift")
            compare("exact frozen " + name, expected, row["results"])


def _validate_runtime(runtime, dataset, prereg, config, revision, package_pins, chunk_count, frozen):
    require(runtime.get("dataset") == dataset and runtime.get("qa_count") == 50
            and runtime.get("fresh_live_embeddings_executed") is True
            and runtime.get("cached_prediction_inputs") is False and runtime.get("gold_content_reads") == 0
            and runtime.get("gemini_calls") == 0 and runtime.get("c1_chunk_count") == chunk_count,
            "original deterministic runtime declarations invalid")
    compare("original runtime packages", EXPECTED_PACKAGES, runtime.get("runtime_packages"))
    compare("preregistered runtime packages", prereg["runtime_packages"], runtime["runtime_packages"])
    compare("model revision", revision, runtime.get("model_revision"))
    compare("scientific decisions", config["scientific_decisions"], runtime.get("scientific_decisions"))
    provenance = runtime.get("wrapper_provenance", {})
    require(provenance.get("classification") == "DEV_PARAMETERIZED_EXACT_V1_COMPOSITION_NOT_PRODUCTION"
            and provenance.get("historical_phase9_5_source_status") == "SOURCE_NOT_RECOVERED"
            and provenance.get("integration_adapter") == "RECONSTRUCTED_GLUE_NOT_HISTORICAL_SOURCE"
            and provenance.get("model_loader_is_frozen_factory") is True and provenance.get("model_loads") == 2
            and provenance.get("scientific_algorithms_changed") is False
            and provenance.get("production_verbalization_called") is False
            and provenance.get("gold_files_opened_by_wrapper") is False
            and provenance.get("caller_access_guard_required") is True
            and provenance.get("gemini_calls") == 0 and provenance.get("automatic_release_authorized") is False
            and provenance.get("frozen_pipeline_manifest_sha256") == FROZEN_PIPELINE_SHA256
            and Path(provenance.get("frozen_package_root", "")).resolve() == frozen
            and provenance.get("model_factory_pin") == package_pins.get("src/finagent/retrieval/models.py")
            and provenance.get("model_revision_pin") == package_pins.get("configs/model_revision.json"),
            "original frozen wrapper identity invalid")
    compare("wrapper frozen package pins", package_pins, provenance.get("frozen_package_pins"))
    scoring = runtime.get("atomic_metrics", {}).get("live_scoring", {})
    require(scoring.get("cached_score_reads") == 0 and scoring.get("normalize_embeddings") is True
            and scoring.get("max_seq_length") == 1024 and scoring.get("batch_size") == 32
            and runtime.get("atomic_candidate_embedding_dtype") == "float32", "original atomic runtime identity invalid")


def verify_checkpoint(project, source_attempt):
    """Return inputs, receipt, pins and observed events; never write any files."""
    project, source = Path(project).resolve(), Path(source_attempt).resolve()
    own, frozen = project / "finagent_v1_1", project / "finagent_final"
    require(source.parent == own / "runs" and source.name.startswith("live_baseline_r5_"), "source attempt boundary")
    require(not (source / "prediction_lock.json").exists() and not (source / "access_log.json").exists()
            and not (source / "failure.json").exists(), "source must be an interrupted, unlocked checkpoint")
    reader, started = Reader(project), now()
    prereg_path = source / "preregistration.json"
    reader.allow_content(prereg_path, "original_preregistration_metadata")
    with reader.guard():
        prereg_seal = reader.seal(prereg_path)
        prereg = reader.json(prereg_path)
        policy = prereg.get("policy", {})
        require(prereg.get("stage") == "PRE_GOLD" and policy.get("revision") == "live_baseline_r5"
                and policy.get("datasets") == list(DATASETS) and policy.get("qa_count_per_dataset") == 50
                and policy.get("full_frozen_components") is True and policy.get("fresh_embeddings_required") is True
                and policy.get("predictions_before_gold") == "JOINT_ALL_100_QA"
                and policy.get("generation") == "EXACT_PRODUCTION_CELL18_NOT_ABLATION"
                and policy.get("automatic_release_authorized") is False
                and prereg.get("gold_content_reads") == 0 and prereg.get("fpt_content_reads") == 0
                and prereg.get("cached_prediction_inputs") is False and prereg.get("secret_value_persisted") is False,
                "original preregistration policy invalid")
        compare("preregistered packages", EXPECTED_PACKAGES, prereg.get("runtime_packages"))
        implementation = verify_pins(reader, prereg.get("implementation_pins"))
        expected_implementation = {str(path.resolve()) for path in (own / "src").rglob("*.py")} | {
            str(own / name) for name in IMPLEMENTATION_EXTRA}
        require(len(implementation) == 35 and set(implementation) == expected_implementation,
                "original 35 implementation pin coverage drift")
        dependencies = verify_pins(reader, prereg.get("dependency_pins"))
        pins = {**dependencies, **implementation, str(prereg_path): prereg_seal["sha256"]}
        reader.pin_paths.update(pins)
        manifest_path = frozen / "FINAL_PIPELINE_MANIFEST.json"
        require(dependencies.get(str(manifest_path)) == FROZEN_PIPELINE_SHA256
                and dependencies.get(str(frozen / "FINAL_RUN_MANIFEST.json")) == FROZEN_RUN_SHA256,
                "accepted frozen manifest registration differs")
        for path in (manifest_path, own / "configs/datasets.json", frozen / "configs/frozen_pipeline.json",
                     frozen / "configs/model_revision.json"):
            require(str(path) in dependencies, "canonical metadata is not originally pinned")
            reader.allow_content(path, "pinned_canonical_metadata")
        manifest = reader.json(manifest_path)
        package_pins = manifest.get("package_hashes")
        require(isinstance(package_pins, dict) and package_pins, "missing frozen package pins")
        require(all(dependencies.get(str(inside(frozen, name))) == expected for name, expected in package_pins.items()),
                "original dependencies do not cover frozen package")
        registration = reader.json(own / "configs/datasets.json")["datasets"]
        config = reader.json(frozen / "configs/frozen_pipeline.json")
        revision = reader.json(frozen / "configs/model_revision.json")
        require(set(prereg.get("dataset_configs", {})) == set(DATASETS), "source dataset registration incomplete")
        checkpoint_files, datasets, inputs = {}, {}, {}
        for dataset in DATASETS:
            directory = source / dataset
            for relative in FILES:
                path = inside(directory, relative)
                seal = reader.seal(path)
                checkpoint_files[dataset + "/" + relative] = seal
                pins[str(path)] = seal["sha256"]
                reader.allow_content(path, "interrupted_checkpoint_deterministic_artifact")
        with _frozen_backend(project, package_pins, reader) as tools:
            for dataset in DATASETS:
                directory = source / dataset
                registered, original = registration[dataset], prereg["dataset_configs"][dataset]
                for field in ("source_root", "role", "gold_path", "gold_sha256", "questions_sha256"):
                    require(original.get(field) == registered.get(field), "canonical dataset identity drift: " + field)
                source_root = inside(project, registered["source_root"])
                paths = {"questions": inside(project, registered["questions_path"]),
                         "structure": source_root / "output/report_structure.json",
                         "manifest": source_root / "phase8/source_registry/document_manifest.json",
                         "tables": source_root / "output/tables_reconstructed.json",
                         "registry": source_root / "phase8/source_registry/source_registry.jsonl"}
                for field in ("questions", "registry", "tables"):
                    require(Path(original[field + "_path"]).resolve() == paths[field]
                            and original[field + "_sha256"] == dependencies.get(str(paths[field])),
                            "preregistered source identity drift: " + field)
                for field in ("questions", "structure", "manifest"):
                    require(str(paths[field]) in dependencies, "canonical source missing original pin")
                    reader.allow_content(paths[field], "canonical_" + field)
                source_manifest = reader.json(paths["manifest"])
                pdf_sha = source_manifest["pdf"]["sha256"]
                document_id = "doc_" + pdf_sha[:24]
                require(source_manifest.get("source_document_id") == document_id
                        and original.get("source_document_id") == document_id, "document/PDF identity drift")
                pdf_pins = [name for name, value in dependencies.items()
                            if Path(name).is_relative_to(source_root) and Path(name).suffix.casefold() == ".pdf" and value == pdf_sha]
                require(len(pdf_pins) == 1, "unique canonical PDF identity missing")
                questions = reader.jsonl(paths["questions"])
                ids = question_ids(questions)
                saved = {name: reader.jsonl(directory / name) if name.endswith(".jsonl")
                         else reader.json(directory / name) for name in FILES}
                for name in RAW + ATOMIC + tuple(INTEGRATED) + ("rendered_prompt_hashes.jsonl",):
                    validate_qids(saved[name], ids, name, subset=name in {"constraint_audit.jsonl", "assignment_audit.jsonl"})
                    for row in saved[name]:
                        if "question" in row:
                            expected_question = questions[ids.index(row["qa_id"])]["question"]
                            require(row["question"] == (expected_question.strip() if name in RAW else expected_question),
                                    "sidecar question text drift: " + name)
                upstream = tools["upstream"](reader.json(paths["structure"]), pdf_sha)
                for name, key in UPSTREAM.items():
                    compare(dataset + "/upstream/" + name, upstream[key], saved["upstream/" + name])
                count = 137 if dataset == "sawaco_dev" else 426
                require(len(upstream["c1_rows"]) == count, "accepted C1 count differs")
                _validate_raw(questions, saved, upstream["c1_rows"], saved["raw_work/raw_mapping.jsonl"], tools)
                original_atomic = tools["atomic"].generate_atomic_candidates(
                    upstream["c1_rows"], upstream["c3_rows"], upstream["tables"], upstream["source_registry"],
                    upstream["provenance"], saved["raw_top5.jsonl"])
                structure = tools["atomic"].structure_candidates(original_atomic["candidate_sets"], upstream["tables"], upstream["source_registry"])
                compare(dataset + "/atomic_candidates", original_atomic["candidate_sets"], saved["atomic_candidates.jsonl"])
                compare(dataset + "/structure_candidates", structure["candidate_sets"], saved["structure_candidates.jsonl"])
                replay = tools["downstream"](questions, saved["structure_candidates.jsonl"],
                                              saved["atomic_rankings.jsonl"], project_root=project)
                for name, key in INTEGRATED.items():
                    compare(dataset + "/" + name, replay["integrated"][key], saved[name])
                compare(dataset + "/rendered_prompt_hashes", prompt_hashes(replay["production_prompts"]), saved["rendered_prompt_hashes.jsonl"])
                runtime = saved["prediction_runtime.json"]
                _validate_runtime(runtime, dataset, prereg, config, revision, package_pins, count, frozen)
                empty = [row["chunk_id"] for row in upstream["c1_rows"] if not tools["tokenize"](row["content"])]
                expected_guard = {"empty_token_doc_ids": empty, "corpus_documents_retained": count,
                                  "input_guard_exception_applied": bool(empty), "documents_filtered": False,
                                  "artificial_tokens_added": False, "historical_exact_input_guard": not bool(empty)}
                compare("original raw input guard", expected_guard, runtime["wrapper_provenance"].get("raw_input_guard"))
                compare("atomic generation metrics", original_atomic["metrics"], runtime["atomic_metrics"]["generation"])
                compare("atomic representation metrics", structure["metrics"], runtime["atomic_metrics"]["representation"])
                require(runtime.get("atomic_candidate_embedding_shape") == [len(structure["instance_rows"]), 1024],
                        "saved atomic embedding shape differs from candidate count")
                inputs[dataset] = {"directory": str(directory), "questions": questions, "qa_ids": ids,
                                   "structured_plans": saved["structured_answer_plans.jsonl"],
                                   "structure_candidates": saved["structure_candidates.jsonl"],
                                   "raw_top5": saved["raw_top5.jsonl"], "atomic_rankings": saved["atomic_rankings.jsonl"],
                                   "production_prompts": replay["production_prompts"], "source_document_id": document_id}
                datasets[dataset] = {"qa_count": 50, "qa_ids": ids, "source_document_id": document_id,
                                     "c1_chunk_count": count, "upstream_exact": True, "atomic_candidates_exact": True,
                                     "bm25_top20_exact": True, "raw_rrf_exact_from_saved_dense": True,
                                     "s2_rrf_exact_from_saved_base_scores": True, "downstream_and_prompts_exact": True,
                                     "original_runtime_timestamp_scope": prereg.get("timestamp"),
                                     "original_runtime_fresh_embedding_declaration": True,
                                     "fresh_embeddings_recomputed_by_verifier": False}
        pins.update({name: value["sha256"] for name, value in reader.seals.items()})
        reader.pin_paths.update(pins)
        verify_pins(reader, pins)
        require(not reader.denied, "verification audit boundary denied an operation")
    receipt = {"schema_version": "checkpoint_resumption_verification_r5_v2", "status": STATUS,
               "source_attempt": str(source), "seal_started_at": started, "sealed_at": now(),
               "checkpoint_hashes_sealed_before_interruption": False,
               "checkpoint_hashes_are_seal_now_only": True, "original_runtime_eventlog_available": False,
               "original_runtime_isolation_evidence": "PINNED_ORIGINAL_GUARD_CALLGRAPH_AND_PERSISTED_DECLARATIONS_ONLY",
               "original_guard_implementation_paths": [str(own / relative) for relative in (
                   "scripts/run_live_baseline_r5.py", "scripts/run_capability_r2.py", "src/finagent_v11/storage.py")],
               "original_fresh_runtime_recertified": False, "fresh_embeddings_executed_in_verifier": False,
               "accuracy_evaluated": False, "original_preregistration_sha256": prereg_seal["sha256"],
               "original_implementation_pin_count": len(implementation), "original_dependency_pin_count": len(dependencies),
               "original_implementation_pins_verified": True, "original_dependency_pins_verified": True,
               "checkpoint_files": checkpoint_files, "datasets": datasets,
               "partial_generation_outputs_consumed": False, "historical_prediction_content_consumed": False,
               "gold_content_reads_in_verifier": 0, "fpt_content_reads_in_verifier": 0,
               "external_network_calls_in_verifier": 0, "socket_audit_events_in_verifier": len(reader.bootstrap_events),
               "runtime_bootstrap": {"scope": "TIKTOKEN_IMPORT_ONLY",
                   "probe_policy": "EXACT_URLLIB3_HAS_IPV6_AF_INET6_STREAM_LOOPBACK_EPHEMERAL_ONLY",
                   "events": reader.bootstrap_events,
                   "socket_allocation_audit_events": sum(value["event"] == "socket.__new__" for value in reader.bootstrap_events),
                   "loopback_bind_audit_events": sum(value["event"] == "socket.bind" for value in reader.bootstrap_events),
                   "external_connect_dns_send_audit_events": 0, "denied_events": []},
               "audit_scope": "THIS_OFFLINE_VERIFIER_ONLY_NOT_RECOVERED_PRECRASH_EVENTS",
               "limitation": "Closed Python flow audit, not an OS hostile-code sandbox. No runtime/accuracy PASS is asserted."}
    return {"status": STATUS, "inputs": inputs, "receipt": receipt, "pins": pins, "events": reader.events,
            "preregistration": prereg, "source_attempt": str(source)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--source-attempt", type=Path, required=True)
    arguments = parser.parse_args()
    result = verify_checkpoint(arguments.project, arguments.source_attempt)
    print(json.dumps(result["receipt"], ensure_ascii=False, indent=2, allow_nan=False))
