"""Audited boundaries, immutable prediction locking and evaluation access gates."""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys


class IntegrityFailure(RuntimeError):
    pass


def file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def load_jsonl_bytes(data):
    def unique(pairs):
        record = {}
        for key, value in pairs:
            if key in record:
                raise IntegrityFailure("Duplicate JSON key")
            record[key] = value
        return record
    lines = data.decode("utf-8").splitlines()
    if not lines or not all(line.strip() for line in lines):
        raise IntegrityFailure("Empty/blank JSONL records")
    return [json.loads(line, object_pairs_hook=unique) for line in lines]


def validate_questions(rows):
    if not rows or any(set(row) != {"qa_id", "question"} or not isinstance(row["qa_id"], str)
                       or not row["qa_id"] or not isinstance(row["question"], str) or not row["question"].strip() for row in rows):
        raise IntegrityFailure("Inference question schema contains Gold or invalid fields")
    if len({row["qa_id"] for row in rows}) != len(rows):
        raise IntegrityFailure("Duplicate question IDs")
    return rows


PREDICTION_CORE_FILES = ("raw_top5.jsonl", "atomic_rankings.jsonl", "inference_trace.jsonl", "structured_answer_plans.jsonl")


def prediction_identity(directory):
    identity = None
    for name in PREDICTION_CORE_FILES:
        path = Path(directory) / name
        try:
            rows = load_jsonl_bytes(path.read_bytes())
        except (OSError, IntegrityFailure, json.JSONDecodeError) as error:
            raise IntegrityFailure("incomplete prediction file: " + name) from error
        if len(rows) != 50 or any(not isinstance(row, dict) or not isinstance(row.get("qa_id"), str)
                                 or not row["qa_id"] or not isinstance(row.get("question"), str) for row in rows):
            raise IntegrityFailure("incomplete prediction records: " + name)
        current = [(row["qa_id"], row["question"]) for row in rows]
        if len({qa_id for qa_id, question in current}) != 50 or (identity is not None and current != identity):
            raise IntegrityFailure("Prediction ID/question/order mismatch: " + name)
        identity = current
    return identity


def verify_prediction_lock(directory):
    root = Path(directory).resolve()
    path = root / "prediction_manifest.json"
    manifest = json.loads(path.read_bytes())
    if manifest.get("PREDICTIONS_LOCKED") is not True or manifest.get("status") != "PREDICTIONS_LOCKED":
        raise IntegrityFailure("Gold is blocked until PREDICTIONS_LOCKED=true")
    artifacts = manifest.get("artifacts", [])
    if type(manifest.get("qa_count")) is not int or manifest["qa_count"] != 50:
        raise IntegrityFailure("incomplete prediction manifest QA count")
    required = set(PREDICTION_CORE_FILES)
    if not required.issubset({item.get("path") for item in artifacts}):
        raise IntegrityFailure("Missing required prediction artifact")
    names = set()
    for item in artifacts:
        name = item["path"]
        original = root / name
        target = original.resolve()
        if name in names or not target.is_relative_to(root) or Path(name).is_absolute() or ".." in Path(name).parts:
            raise IntegrityFailure("Unsafe prediction manifest path")
        names.add(name)
        if original.is_symlink() or target.stat().st_size != item["size_bytes"] or file_hash(target) != item["sha256"]:
            raise IntegrityFailure("Prediction lock drift: " + name)
    identity = prediction_identity(root)
    if manifest.get("qa_ids") != [qa_id for qa_id, question in identity]:
        raise IntegrityFailure("Prediction manifest ID order mismatch")
    return manifest


def heldout_gold_content(path):
    parts = [part.lower() for part in Path(path).parts]
    if "heldout_acb_2025_h1" not in parts:
        return False
    name = Path(path).name.lower()
    if name in {"questions_inference.jsonl", "gold_freeze_manifest.json", "gold_locked_hashes.json"}:
        return False
    return "qa" in parts or name.startswith("gold") or "evaluation" in parts


def mutation_event_path(event, args, position):
    value = args[position]
    if isinstance(value, int):
        if sys.platform.startswith("linux"):
            return Path(os.readlink("/proc/self/fd/" + str(value))).resolve()
        raise IntegrityFailure("Cannot resolve mutation file descriptor on this platform")
    path = Path(os.fsdecode(value))
    directory_fd_index = {
        "os.remove": 1, "os.rmdir": 1, "os.mkdir": 2, "os.chmod": 2, "os.utime": 3,
        "os.rename": 2 + position, "os.link": 2 + position, "os.symlink": 2,
    }.get(event)
    if not path.is_absolute() and directory_fd_index is not None and len(args) > directory_fd_index:
        fd = args[directory_fd_index]
        if isinstance(fd, int) and fd != -1:
            if not sys.platform.startswith("linux"):
                raise IntegrityFailure("Relative dir_fd mutation cannot be verified")
            parent = Path(os.readlink("/proc/self/fd/" + str(fd))).resolve()
            path = parent / path
    return path.resolve()


class ArtifactIO:
    def __init__(self, project_root, package_root, output_dir, allowed_inputs, stage):
        self.project_root = Path(project_root).resolve()
        self.package_root = Path(package_root).resolve()
        self.output = Path(output_dir).resolve()
        self.stage = stage
        self.allowed_inputs = {Path(path).resolve(): expected for path, expected in allowed_inputs.items()}
        self.audit = []
        self.produced = set()
        self.evaluation_gold_path = None
        self.evaluation_lock = None
        self.guard_enabled = False
        self.locked = False
        if not self.output.is_relative_to(self.package_root / "runs"):
            raise IntegrityFailure("Outputs must belong to final runs")
        self.output.mkdir(parents=True, exist_ok=True)

    def read_bytes(self, path):
        path = Path(path).resolve()
        if heldout_gold_content(path):
            if self.evaluation_gold_path != path or self.evaluation_lock is None:
                raise IntegrityFailure("Held-out Gold content read before locked predictions")
            verify_prediction_lock(self.evaluation_lock)
        if path not in self.allowed_inputs and path not in self.produced:
            raise IntegrityFailure("Unregistered source read: " + str(path))
        data = path.read_bytes()
        actual = hashlib.sha256(data).hexdigest()
        expected = self.allowed_inputs.get(path)
        if expected is not None and actual != expected:
            raise IntegrityFailure("Frozen input hash drift: " + str(path))
        self.audit.append({"operation": "read_pinned_input", "path": str(path), "sha256": actual})
        return data

    def read_json(self, path):
        return json.loads(self.read_bytes(path))

    def read_jsonl(self, path):
        return load_jsonl_bytes(self.read_bytes(path))

    def write_bytes(self, name, data):
        path = (self.output / name).resolve()
        if self.locked or not path.is_relative_to(self.output) or path in self.allowed_inputs:
            raise IntegrityFailure("Immutable/unsafe output write")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        self.produced.add(path)
        return {"path": path.relative_to(self.output).as_posix(), "sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data)}

    def write_json(self, name, value):
        return self.write_bytes(name, (json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8"))

    def write_jsonl(self, name, rows):
        data = b"".join((json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8") for row in rows)
        return self.write_bytes(name, data)

    def allow_dev_expected(self, paths):
        if self.stage != "dev_regression":
            raise IntegrityFailure("Expected historical outputs are DEV regression only")
        self.allowed_inputs.update({Path(path).resolve(): expected for path, expected in paths.items()})
        self.audit.append({"operation": "begin_dev_regression_comparison_after_prediction_materialization"})

    def allow_heldout_evaluation(self, prediction_dir, gold_path, expected_sha256):
        manifest = verify_prediction_lock(prediction_dir)
        if self.stage != "heldout_evaluation" or manifest.get("dataset_id") != "ACB_2025_H1_HELDOUT":
            raise IntegrityFailure("Invalid held-out evaluation state")
        self.evaluation_lock = Path(prediction_dir).resolve()
        self.evaluation_gold_path = Path(gold_path).resolve()
        self.allowed_inputs[self.evaluation_gold_path] = expected_sha256

    def audit_event(self, event, args):
        if self.stage not in {"production_verbalization", "semantic_judge"}:
            if event == "import" and str(args[0]).startswith(("google.genai", "google.generativeai", "vertexai")):
                raise IntegrityFailure("Gemini unavailable during deterministic inference")
            if event == "socket.getaddrinfo" and any(value in str(args[0]).lower() for value in ("generativelanguage", "gemini", "aiplatform")):
                raise IntegrityFailure("Gemini network prohibited during deterministic inference")
        if event in {"os.remove", "os.rmdir", "os.mkdir", "os.chmod", "os.utime", "os.truncate", "os.rename", "os.link", "os.symlink"}:
            positions = [0, 1] if event in {"os.rename", "os.link"} else [1] if event == "os.symlink" else [0]
            for position in positions:
                path = mutation_event_path(event, args, position)
                if path.is_relative_to(self.project_root):
                    safe = path.is_relative_to(self.package_root / ".runtime_cache") or (not self.locked and path.is_relative_to(self.output))
                    if not safe or path in self.allowed_inputs:
                        raise IntegrityFailure("Frozen project mutation blocked: " + str(path))
            return
        if event != "open" or isinstance(args[0], int):
            return
        value, mode, flags = args
        path = Path(os.fsdecode(value)).resolve()
        writing = (isinstance(mode, str) and any(char in mode for char in "wax+")) or (
            isinstance(flags, int) and bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC)))
        if writing:
            if path.is_relative_to(self.project_root):
                safe = path.is_relative_to(self.package_root / ".runtime_cache") or (not self.locked and path.is_relative_to(self.output))
                if not safe or path in self.allowed_inputs:
                    raise IntegrityFailure("Frozen project writes blocked: " + str(path))
                if path.is_relative_to(self.output):
                    self.produced.add(path)
            return
        if heldout_gold_content(path) and self.evaluation_gold_path != path:
            self.audit.append({"operation": "denied_gold_read", "path": str(path)})
            raise IntegrityFailure("Held-out Gold read blocked")
        if path.is_relative_to(self.project_root):
            safe = (path in self.allowed_inputs or path in self.produced or path.is_relative_to(self.package_root / ".runtime_cache")
                    or path.is_relative_to(self.package_root / "src") or path.is_relative_to(self.package_root / ".venv"))
            safe = safe or path.is_relative_to(self.package_root / "configs")
            if not safe:
                raise IntegrityFailure("Unregistered project content read: " + str(path))
            self.audit.append({"operation": "open_read", "path": str(path)})

    def install_guard(self):
        if self.guard_enabled:
            raise IntegrityFailure("Guard already installed")
        self.guard_enabled = True
        sys.addaudithook(self.audit_event)

    def lock_predictions(self, dataset_id, input_hashes, metadata):
        reserved = {"status", "PREDICTIONS_LOCKED", "dataset_id", "artifacts", "input_hashes", "qa_count", "qa_ids", "timestamp"}
        if reserved.intersection(metadata):
            raise IntegrityFailure("Cannot override prediction lock fields")
        paths = sorted(path for path in self.produced if path.name != "prediction_manifest.json")
        artifacts = [{"path": path.relative_to(self.output).as_posix(), "sha256": file_hash(path), "size_bytes": path.stat().st_size} for path in paths]
        required = set(PREDICTION_CORE_FILES)
        if not required.issubset({item["path"] for item in artifacts}):
            raise IntegrityFailure("Cannot lock incomplete predictions")
        identity = prediction_identity(self.output)
        value = {"status": "PREDICTIONS_LOCKED", "PREDICTIONS_LOCKED": True, "dataset_id": dataset_id,
                 "artifacts": artifacts, "input_hashes": input_hashes, "qa_count": 50,
                 "qa_ids": [qa_id for qa_id, question in identity],
                 "timestamp": datetime.now(timezone.utc).isoformat(), **metadata}
        self.write_json("prediction_manifest.json", value)
        self.locked = True
        return value
