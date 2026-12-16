"""Post-evaluation integrity addendum, never inference or rubric modification."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys


OWN = Path(__file__).resolve().parents[1]
CLASSIFICATION = "POST_EVALUATION_INTEGRITY_ADDENDUM"
DATASETS = ("sawaco_dev", "acb_dev2")
ARMS = ("frozen_v1_recorded", "r3_recorded", "intent_only", "metadata_only", "linker_only", "combined")
_HASH = re.compile(r"[0-9a-f]{64}")


def require(condition, reason):
    if not condition:
        raise ValueError("R4_CHECKPOINT_INTEGRITY: " + reason)


def relative_path(base, name):
    require(isinstance(name, str) and bool(name), "invalid relative artifact path")
    path = (base / name).resolve()
    require(not Path(name).is_absolute() and path != base and path.is_relative_to(base),
            "artifact path escapes its boundary")
    return path


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate JSON field")
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError("R4_CHECKPOINT_INTEGRITY: nonfinite JSON constant")


def decode_json(raw):
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object,
                      parse_constant=_reject_constant)


class VerificationAccessGuard:
    """Closed-flow Python audit, explicitly not an OS hostile-code sandbox."""

    def __init__(self, own, output):
        self.own, self.project, self.output = own, own.parent, output
        self.active = False
        self.allowed_read = {}
        self.allowed_write = set()
        self.forbidden = set()
        self.events, self.denied = [], []
        self.network_attempts = 0

    def forbid(self, path):
        self.forbidden.add(Path(path).resolve())

    def safe(self, path):
        path = Path(path).resolve()
        require(path.is_relative_to(self.project), "unregistered external source")
        require(path not in self.forbidden and not any(
            part.casefold().startswith("qa_gold") for part in path.parts), "Gold/unseen read forbidden")
        return path

    @contextmanager
    def reading(self, path, purpose):
        path = self.safe(path)
        previous = self.allowed_read.get(path)
        self.allowed_read[path] = purpose
        try:
            yield path
        finally:
            if previous is None:
                self.allowed_read.pop(path, None)
            else:
                self.allowed_read[path] = previous

    @contextmanager
    def writing(self, path):
        path = Path(path).resolve()
        require(path.parent == self.output and path.name.startswith("checkpoint_integrity_verification_"),
                "receipt path outside addendum boundary")
        self.allowed_write.add(path)
        try:
            yield path
        finally:
            self.allowed_write.discard(path)

    def audit(self, event, args):
        if not self.active:
            return
        if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.sendmsg"}:
            self.network_attempts += 1
            self.denied.append({"event": event})
            raise PermissionError("post-evaluation verifier forbids network")
        if event != "open" or not args or isinstance(args[0], int):
            return
        path = Path(os.fsdecode(args[0])).resolve()
        mode, flags = args[1], args[2] if len(args) > 2 else 0
        writing = any(character in str(mode or "") for character in "wax+") or bool(
            flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT))
        try:
            self.safe(path)
            allowed = path in self.allowed_write if writing else path in self.allowed_read
            require(allowed, "unregistered verifier file access")
        except ValueError as error:
            self.denied.append({"event": event, "path": str(path), "writing": writing})
            raise PermissionError("post-evaluation verifier denied unregistered or forbidden file") from error
        self.events.append({"path": str(path), "access": "write" if writing else "read",
                            "purpose": "ADDENDUM_RECEIPT" if writing else self.allowed_read[path]})

    @contextmanager
    def installed(self):
        sys.addaudithook(self.audit)
        self.active = True
        try:
            yield self
        finally:
            self.active = False


def digest(path, guard):
    with guard.reading(path, "HASH_ONLY_NO_CONTENT_PARSE") as checked:
        require(checked.is_file(), "missing pinned file")
        with checked.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()


def json_file(path, guard, snapshots):
    with guard.reading(path, "INTEGRITY_METADATA_JSON") as checked:
        raw = checked.read_bytes()
    snapshots[checked] = hashlib.sha256(raw).hexdigest()
    value = decode_json(raw)
    require(isinstance(value, dict), "integrity metadata must be an object")
    return value


def jsonl_file(path, guard, purpose):
    with guard.reading(path, purpose) as checked:
        raw = checked.read_bytes()
    rows = [decode_json(line) for line in raw.splitlines() if line.strip()]
    require(all(isinstance(row, dict) for row in rows), "JSONL record must be an object")
    return rows


def pins(value, guard, *, implementation=False):
    require(isinstance(value, dict) and bool(value), "missing pin map")
    result = {}
    for name, expected in value.items():
        require(isinstance(name, str) and Path(name).is_absolute()
                and isinstance(expected, str) and _HASH.fullmatch(expected), "invalid pin format")
        path = guard.safe(name)
        require(path not in result, "duplicate canonical pin path")
        require(not implementation or path.is_relative_to(guard.own), "implementation outside own project")
        code_metadata_root = guard.own.parent / "finagent_final/src/finagent/evaluation"
        frozen_code_metadata = path.parent == code_metadata_root and path.name in {"README.md", "source_lineage.json"}
        require(not ("evaluation" in path.parts and path.suffix != ".py" and not frozen_code_metadata),
                "evaluation content cannot be an inference dependency")
        require(digest(path, guard) == expected, "source/dependency hash drift")
        result[path] = expected
    return result


def artifact_records(base, records, guard):
    require(isinstance(records, dict) and bool(records), "missing artifact pin records")
    result = {}
    for name, record in records.items():
        require(isinstance(record, dict) and isinstance(record.get("sha256"), str)
                and _HASH.fullmatch(record["sha256"])
                and type(record.get("size_bytes")) is int and record["size_bytes"] >= 0,
                "invalid artifact hash/size pin")
        path = relative_path(base, name)
        require(path not in result, "duplicate canonical artifact path")
        require(digest(path, guard) == record["sha256"]
                and path.stat().st_size == record["size_bytes"], "artifact hash/size drift")
        result[path] = record["sha256"]
    return result


def question_rows(rows):
    require(len(rows) == 50 and all(set(row) == {"qa_id", "question"} for row in rows),
            "questions must be fifty inference-only records")
    identifiers = [row["qa_id"] for row in rows]
    require(all(isinstance(key, str) and key for key in identifiers) and len(set(identifiers)) == 50,
            "questions require fifty unique IDs")
    require(all(isinstance(row["question"], str) and row["question"].strip()
                and len(row["question"]) <= 4000 for row in rows), "invalid question text")


def optional_checkpoint(output, prereg, guard, snapshots):
    checkpoint = output / "checkpoint"
    if not checkpoint.exists():
        return {"present": False, "classification": "PRE_CHECKPOINT_VERIFICATION"}
    require(checkpoint.is_dir(), "invalid checkpoint directory")
    status_path = checkpoint / "status.json"
    status = json_file(status_path, guard, snapshots)
    require(status.get("candidate_revision") == "capability_r4"
            and status.get("production_release_approved") is False
            and status.get("service_promoted") is False, "invalid measured DEV checkpoint status")
    require(digest(guard.own / "STATUS.json", guard) == snapshots[status_path.resolve()],
            "root STATUS is not byte-identical to checkpoint status")
    summary = output / "evaluation/summary.json"
    require(status.get("benchmark_summary_sha256") == digest(summary, guard), "checkpoint summary drift")
    package = json_file(checkpoint / "implementation_manifest.json", guard, snapshots)
    expected = {Path(name).resolve().relative_to(guard.own).as_posix(): value
                for name, value in prereg["implementation_pins"].items()}
    require(package.get("package_pins") == expected, "checkpoint package pins mismatch")
    for name, expected_hash in expected.items():
        require(digest(relative_path(checkpoint / "source_snapshot", name), guard) == expected_hash,
                "checkpoint snapshot byte drift")
    return {"present": True, "status_sha256": snapshots[status_path.resolve()],
            "source_snapshot_pin_count": len(expected), "root_status_byte_exact": True}


def verify_checkpoint(output, *, own_root=OWN, receipt_path=None):
    own = Path(own_root).resolve()
    output = Path(output).resolve()
    require(output.parent == own / "runs" and output.name.startswith("capability_r4"),
            "verifier is restricted to an R4 output directory")
    require(not (output / "failure.json").exists(), "failed attempt cannot be verified")
    require((output / "evaluation").is_dir() and (output / "prediction_lock.json").is_file(),
            "post-evaluation lock required; never run before prediction lock")
    timestamp = datetime.now(timezone.utc)
    receipt_path = Path(receipt_path).resolve() if receipt_path else output / (
        "checkpoint_integrity_verification_" + timestamp.strftime("%Y%m%dT%H%M%S%fZ") + ".json")
    require(receipt_path.parent == output and receipt_path.name.startswith("checkpoint_integrity_verification_")
            and receipt_path.suffix == ".json" and not receipt_path.exists(), "receipt is append-only")
    guard, snapshots = VerificationAccessGuard(own, output), {}
    with guard.installed():
        prereg = json_file(output / "preregistration.json", guard, snapshots)
        lock = json_file(output / "prediction_lock.json", guard, snapshots)
        report = json_file(output / "report_manifest.json", guard, snapshots)
        access = json_file(output / "access_log.json", guard, snapshots)
        require(lock.get("PREDICTIONS_LOCKED") is True and lock.get("gold_reads_before_lock") == 0
                and type(lock.get("gold_reads_before_lock")) is int, "invalid joint lock")
        require(access.get("gold_content_reads") == 0 and type(access.get("gold_content_reads")) is int
                and access.get("fpt_content_reads") == 0 and access.get("denied_events") == [],
                "prediction isolation receipt is not clean")
        prereg_hash, lock_hash = snapshots[(output / "preregistration.json").resolve()], snapshots[(output / "prediction_lock.json").resolve()]
        require(lock.get("preregistration_sha256") == prereg_hash == report.get("preregistration_sha256"),
                "preregistration/lock/report manifest mismatch")
        require(lock.get("access_log_sha256") == snapshots[(output / "access_log.json").resolve()],
                "access log/lock mismatch")
        require(report.get("prediction_lock_sha256") == lock_hash, "report/prediction lock mismatch")
        policy = prereg.get("policy")
        require(isinstance(policy, dict) and policy.get("revision") == "capability_r4"
                and policy.get("qa_count_per_dataset") == 50
                and policy.get("primary_arm") == "combined"
                and set(policy.get("datasets", [])) == set(DATASETS)
                and policy.get("automatic_release_authorized") is False, "invalid registered policy")
        configuration_path = own / "configs/datasets.json"
        configuration = json_file(configuration_path, guard, snapshots)
        configs = configuration.get("datasets")
        require(isinstance(configs, dict) and set(DATASETS).issubset(configs), "missing frozen dataset registration")
        for dataset in DATASETS:
            guard.forbid(relative_path(own.parent, configs[dataset]["gold_path"]))
        unseen = own / "datasets/unseen/fpt_registration.json"
        if unseen.exists():
            reserved = json_file(unseen, guard, snapshots).get("input_pdf")
            require(isinstance(reserved, str) and bool(reserved), "missing reserved unseen path")
            if os.name == "posix" and len(reserved) > 2 and reserved[1:3] == ":\\":
                reserved = "/mnt/" + reserved[0].lower() + "/" + reserved[3:].replace("\\", "/")
            guard.forbid(reserved)
        implementation = pins(prereg.get("implementation_pins"), guard, implementation=True)
        dependencies = pins(prereg.get("dependency_pins"), guard)
        require(configuration_path in dependencies, "dataset registration must be a pinned dependency")
        require(dependencies[configuration_path] == snapshots[configuration_path.resolve()],
                "frozen dataset registration drift")
        policy_path = own / "configs/capability_r4.json"
        require(policy_path in implementation or policy_path in dependencies, "R4 policy file is not pinned")
        require(json_file(policy_path, guard, snapshots) == policy, "registered/current R4 policy mismatch")
        sidecars = artifact_records(output, lock.get("attempt_artifacts"), guard)
        artifacts = artifact_records(output, report.get("artifacts"), guard)
        required_reports = {output / "report.md", output / "evaluation/summary.json",
                            output / "evaluation/runtime_summary.json", output / "evaluation/access_log.json",
                            output / "evaluation/human_semantic_review.jsonl"}
        required_reports.update(output / "evaluation" / f"{dataset}_{arm}.json"
                                for dataset in DATASETS for arm in ARMS)
        require(required_reports.issubset(artifacts), "missing measured report artifacts")
        records = lock.get("predictions")
        require(isinstance(records, list) and len(records) == 12
                and all(isinstance(row, dict) for row in records), "incomplete joint prediction matrix")
        expected_matrix = {(dataset, arm) for dataset in DATASETS for arm in ARMS}
        observed = [(row.get("dataset"), row.get("arm")) for row in records]
        require(len(set(observed)) == 12 and set(observed) == expected_matrix,
                "missing or duplicate result sets")
        questions = {}
        for dataset in DATASETS:
            config = configs[dataset]
            path = relative_path(own.parent, config["questions_path"])
            require(path in dependencies and dependencies[path] == config["questions_sha256"],
                    "inference-only question pin mismatch")
            questions[dataset] = jsonl_file(path, guard, "FROZEN_INFERENCE_ONLY_QUESTIONS")
            question_rows(questions[dataset])
        for row in records:
            require(type(row.get("qa_count")) is int and row["qa_count"] == 50,
                    "incomplete prediction set")
            expected_path = output / row["dataset"] / (row["arm"] + ".jsonl")
            require(isinstance(row.get("path"), str) and Path(row["path"]).resolve() == expected_path,
                    "prediction path outside canonical result set")
            require(expected_path in sidecars and row.get("sha256") == sidecars[expected_path],
                    "prediction/sidecar pin mismatch")
            predictions = jsonl_file(expected_path, guard, "PREDICTION_QUESTION_ID_ORDER_ONLY")
            targets = questions[row["dataset"]]
            require(len(predictions) == 50 and all(
                prediction.get("qa_id") == target["qa_id"] and prediction.get("question") == target["question"]
                for prediction, target in zip(predictions, targets)), "prediction question/ID/order mismatch")
        checkpoint = optional_checkpoint(output, prereg, guard, snapshots)
        for path, expected in snapshots.items():
            require(digest(path, guard) == expected, "integrity metadata changed during verification")
        require(not guard.denied and guard.network_attempts == 0, "verification audit denied access")
        receipt = {
            "classification": CLASSIFICATION, "status": "PASS_POST_EVALUATION_INTEGRITY",
            "timestamp": timestamp.isoformat(), "output": str(output),
            "preregistration_sha256": prereg_hash, "prediction_lock_sha256": lock_hash,
            "report_manifest_sha256": snapshots[(output / "report_manifest.json").resolve()],
            "matrix_result_sets": 12, "qa_count_per_result_set": 50,
            "question_id_text_order_exact": True, "implementation_pin_count": len(implementation),
            "dependency_pin_count": len(dependencies), "attempt_artifact_pin_count": len(sidecars),
            "report_artifact_pin_count": len(artifacts), "checkpoint": checkpoint,
            "gold_content_reads": 0, "gold_hash_reads": 0, "fpt_content_reads": 0,
            "network_calls": 0, "forbidden_or_denied_events": [],
            "access_log": guard.events,
            "report_artifacts_hash_only_not_semantic_review": True,
            "prediction_content_checked_only_for_question_identity_order": True,
            "semantic_accuracy": None, "production_release_approved": False,
            "self_reference_design": "Append-only addendum is not inserted into preregistration, prediction lock or report manifest.",
            "limitation": "Closed Python verifier flow and audit hooks, not an OS hostile-code sandbox.",
        }
        with guard.writing(receipt_path):
            with receipt_path.open("x", encoding="utf-8", newline="\n") as stream:
                json.dump(receipt, stream, ensure_ascii=False, indent=2, allow_nan=False)
                stream.write("\n")
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=OWN / "runs/capability_r4")
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    result = verify_checkpoint(args.output, receipt_path=args.receipt)
    print(json.dumps({key: result[key] for key in (
        "status", "matrix_result_sets", "qa_count_per_result_set", "gold_content_reads", "network_calls")}, indent=2))
