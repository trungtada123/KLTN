"""Replay exact frozen downstream components, not a fresh retrieval benchmark."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys


OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))

from finagent_v11.baseline import FROZEN_PIPELINE_SHA256, FROZEN_RUN_REGISTRY_SHA256
from finagent_v11.storage import write_json


DATASETS = {
    "sawaco_dev": ("runs/dev_regression", "SAWACO_DEV",
                   "phase9_9_reconstruction_audit/blocker_resolution/queries_dev_gold_stripped.jsonl"),
    "acb_dev2": ("runs/acb_heldout/predictions", "ACB_2025_H1_HELDOUT",
                 "heldout_acb_2025_h1/QA/questions_inference.jsonl"),
}
ARTIFACTS = {
    "trace": "inference_trace.jsonl", "structured_plans": "structured_answer_plans.jsonl",
    "s2_rankings": "atomic_rankings.jsonl", "e1_plans": "e1_plans.jsonl",
    "cardinality_hints": "cardinality_hints.jsonl",
    "operation_predictions": "operation_predictions.jsonl", "p3_predictions": "p3_predictions.jsonl",
    "c2_predictions": "c2_predictions.jsonl", "constraint_audit": "constraint_audit.jsonl",
    "assignment_audit": "assignment_audit.jsonl", "auxiliary": "integration_auxiliary.jsonl",
}


def require(condition, message):
    if not condition:
        raise ValueError("NOTEBOOK_REUSE_R5: " + message)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def sha(value):
    return hashlib.sha256(value).hexdigest()


def _object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate JSON key")
        result[key] = value
    return result


def _constant(value):
    raise ValueError("nonfinite JSON constant: " + value)


def decode(raw):
    return json.loads(raw, object_pairs_hook=_object, parse_constant=_constant)


class ReplayGuard:
    """Audit a closed verifier flow; this is not an OS hostile-code sandbox."""

    def __init__(self, project, output):
        self.project, self.output = project.resolve(), output.resolve()
        self.own = self.project / "finagent_v1_1"
        self.frozen = self.project / "finagent_final"
        self.runtime_roots = {Path(sys.prefix).resolve(), Path(sys.base_prefix).resolve()}
        self.allowed = set()
        self.events, self.denied = [], []
        self.active = False

    def audit(self, event, args):
        if not self.active:
            return
        if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.sendmsg"}:
            self.denied.append({"event": event})
            raise PermissionError("component replay forbids network")
        if event != "open" or not args or isinstance(args[0], int):
            return
        path = Path(os.fsdecode(args[0])).resolve()
        mode, flags = args[1], args[2] if len(args) > 2 else 0
        writing = any(c in str(mode or "") for c in "wax+") or bool(
            flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT))
        forbidden = any(part.casefold().startswith("qa_gold") or "fpt" in part.casefold()
                        or part.casefold() == ".env" for part in path.parts)
        source_code = any(path.is_relative_to(root) for root in (
            self.own / "src", self.own / "scripts", self.frozen / "src",
            self.frozen / "configs", self.frozen / "scripts"))
        runtime_code = any(path.is_relative_to(root) for root in self.runtime_roots)
        allowed = (path.is_relative_to(self.output) if writing else
                   path in self.allowed or source_code or runtime_code
                   or not path.is_relative_to(self.project))
        if forbidden or not allowed:
            self.denied.append({"event": event, "path": str(path), "writing": writing})
            raise PermissionError("unregistered/Gold/unseen/secret access in component replay")
        if path.is_relative_to(self.project):
            self.events.append({"path": str(path), "access": "write" if writing else "read"})


def ordered_questions(rows):
    require(len(rows) == 50 and all(isinstance(row, dict) and set(row) == {"qa_id", "question"}
                                  and isinstance(row["qa_id"], str) and row["qa_id"]
                                  and isinstance(row["question"], str) and row["question"] for row in rows),
            "expected 50 inference-only questions")
    require(len({row["qa_id"] for row in rows}) == 50, "duplicate question ID")
    return [row["qa_id"] for row in rows]


def registered_path(root, relative):
    require(isinstance(relative, str) and not Path(relative).is_absolute(), "nonrelative dependency")
    path = (root / relative).resolve()
    require(path != root and path.is_relative_to(root), "dependency escapes root")
    return path


def verify(output, project=OWN.parent):
    project, output = Path(project).resolve(), Path(output).resolve()
    own, frozen = project / "finagent_v1_1", project / "finagent_final"
    require(output.parent == own / "runs" and output.name.startswith("notebook_reuse_r5_"),
            "output must be a new notebook_reuse_r5_* run")
    output.mkdir(exist_ok=False)
    guard = ReplayGuard(project, output)
    sys.addaudithook(guard.audit)
    guard.active = True
    input_pins = {}

    def read(path, expected=None, size=None):
        path = Path(path).resolve()
        guard.allowed.add(path)
        raw = path.read_bytes()
        actual = sha(raw)
        require(expected is None or actual == expected, "dependency hash drift: " + str(path))
        require(size is None or len(raw) == size, "dependency size drift: " + str(path))
        input_pins[str(path)] = {"sha256": actual, "size_bytes": len(raw)}
        return raw

    def rows(path, expected=None, size=None):
        return [decode(line) for line in read(path, expected, size).splitlines() if line.strip()]

    try:
        registry = decode(read(frozen / "FINAL_RUN_MANIFEST.json", FROZEN_RUN_REGISTRY_SHA256))
        package = decode(read(frozen / "FINAL_PIPELINE_MANIFEST.json", FROZEN_PIPELINE_SHA256))
        require(registry["source_package_manifest_sha256"] == FROZEN_PIPELINE_SHA256,
                "run registry/package mismatch")
        registry_pins = {item["path"]: item for item in registry["artifacts"]}
        require(len(registry_pins) == len(registry["artifacts"]), "duplicate run registry pin")
        for name, expected in package["package_hashes"].items():
            read(registered_path(frozen, name), expected)
        for relative in ("scripts/verify_notebook_reuse_r5.py", "src/finagent_v11/frozen_reference_r5.py",
                         "src/finagent_v11/baseline.py", "src/finagent_v11/storage.py"):
            read(registered_path(own, relative))
        from finagent_v11.frozen_reference_r5 import replay_downstream

        results = {}
        for dataset, (relative, dataset_id, question_path) in DATASETS.items():
            manifest_name = relative + "/prediction_manifest.json"
            item = registry_pins[manifest_name]
            manifest = decode(read(registered_path(frozen, manifest_name), item["sha256"], item["size_bytes"]))
            require(manifest.get("PREDICTIONS_LOCKED") is True
                    and manifest.get("gold_reads_before_lock") == 0
                    and manifest.get("dataset_id") == dataset_id
                    and manifest.get("package_manifest_sha256") == FROZEN_PIPELINE_SHA256,
                    "recorded prediction lock/identity invalid")
            questions = rows(registered_path(project, question_path), manifest["input_hashes"][question_path])
            ids = ordered_questions(questions)
            require(ids == manifest["qa_ids"], "frozen question order mismatch")
            artifact_pins = {item["path"]: item for item in manifest["artifacts"]}
            require(len(artifact_pins) == len(manifest["artifacts"]), "duplicate prediction artifact pin")

            def artifact(name):
                item = artifact_pins[name]
                return rows(registered_path(frozen, relative + "/" + name), item["sha256"], item["size_bytes"])

            structure = artifact("structure_candidates.jsonl")
            rankings = artifact("atomic_rankings.jsonl")
            require([row["qa_id"] for row in structure] == ids
                    and [row["qa_id"] for row in rankings] == ids, "intermediate ID/order drift")
            replayed = replay_downstream(questions, structure, rankings, project_root=project)
            comparisons = {}
            for key, name in ARTIFACTS.items():
                expected, actual = artifact(name), replayed["integrated"][key]
                same = canonical(actual) == canonical(expected)
                comparisons[key] = {"passed": same, "records": len(actual),
                                    "actual_canonical_sha256": sha(canonical(actual)),
                                    "expected_canonical_sha256": sha(canonical(expected))}
                require(same, dataset + ": exact component replay mismatch: " + key)
            prompts = [{"qa_id": row["qa_id"], "system_prompt_sha256": sha(row["system_prompt"].encode()),
                        "user_prompt_sha256": sha(row["user_prompt"].encode())}
                       for row in replayed["production_prompts"]]
            expected_prompts = artifact("rendered_prompt_hashes.jsonl")
            same = canonical(prompts) == canonical(expected_prompts)
            comparisons["production_prompt_hashes"] = {"passed": same, "records": len(prompts),
                                                       "actual_canonical_sha256": sha(canonical(prompts)),
                                                       "expected_canonical_sha256": sha(canonical(expected_prompts))}
            require(same, dataset + ": production prompt mismatch")
            results[dataset] = {"qa_count": 50, "comparisons": comparisons,
                                "provenance": replayed["provenance"]}
        for name, pin in list(input_pins.items()):
            require(sha(Path(name).read_bytes()) == pin["sha256"], "dependency changed during replay")
        require(not guard.denied, "audit denied events")
        result = {"status": "PASS_FROZEN_COMPONENT_REPLAY", "phase": "V1_1_R5_REUSE_BRIDGE",
                  "timestamp": datetime.now(timezone.utc).isoformat(), "datasets": results,
                  "classification": "RECORDED_INTERMEDIATE_REPLAY_NOT_FRESH_INFERENCE",
                  "qa_count": 100, "frozen_pipeline_sha256": FROZEN_PIPELINE_SHA256,
                  "frozen_run_registry_sha256": FROZEN_RUN_REGISTRY_SHA256,
                  "historical_phase9_5_source_status": "SOURCE_NOT_RECOVERED",
                  "integration_adapter": "RECONSTRUCTED_GLUE_NOT_HISTORICAL_SOURCE",
                  "fresh_embeddings_executed": False, "gemini_calls": 0,
                  "gold_content_reads": 0, "fpt_content_reads": 0,
                  "accuracy_measured": False, "production_release_approved": False,
                  "input_pins": input_pins,
                  "limitation": "Replay xác minh tái sử dụng downstream/prompt; không thay thế live full-pipeline regression hay semantic evaluation."}
        write_json(output / "component_parity.json", result)
        report = ("# Kiểm Chứng Tái Sử Dụng Notebook R5\n\n"
                  "`PASS_FROZEN_COMPONENT_REPLAY`\n\n"
                  "Đã gọi lại exact frozen S2/C2/E1/Decimal/integration và production prompt trên "
                  "100 câu DEV, dùng atomic intermediate đã khóa làm đầu vào. "
                  "Cả 12 nhóm artifact mỗi tập khớp canonical JSON/hash.\n\n"
                  "Đây là **recorded-intermediate replay**, không phải fresh retrieval, "
                  "không chạy embeddings hay Gemini và không đo accuracy mới. "
                  "Gold reads = 0; FPT reads = 0. V1, Gold và run cũ không được ghi.\n\n"
                  "Cầu nối mới dùng exact components; không gọi reconstructed Phase9.5 là "
                  "historical source. Những cải tiến R5 phải đo riêng trước khi promote.\n")
        with (output / "report.md").open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(report)
        write_json(output / "access_log.json", {"events": guard.events, "denied": guard.denied,
                                               "gold_content_reads": 0, "network_calls": 0,
                                               "fpt_content_reads": 0})
        return result
    except Exception as error:
        write_json(output / "failure.json", {"status": "BLOCKED_FROZEN_COMPONENT_REPLAY",
                                             "error_type": type(error).__name__, "error": str(error),
                                             "denied": guard.denied, "events": guard.events,
                                             "accuracy_measured": False})
        raise
    finally:
        guard.active = False


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = verify(args.output)
    print(json.dumps({key: result[key] for key in (
        "status", "qa_count", "classification", "gold_content_reads", "gemini_calls", "accuracy_measured")}, indent=2))
