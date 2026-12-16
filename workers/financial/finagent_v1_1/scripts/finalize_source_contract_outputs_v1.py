"""Wait for the detached resume receipt, then prepare pinned offline outputs.

No generation, API retry, semantic verdict, or human acceptance. This launcher
reads metadata and hashes bytes; only the existing post-lock review tool may
open historical Gold after its independently verified full joint-lock gate.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time


ROOT = Path(__file__).resolve().parents[1]
REVIEW_TOOL = "scripts/review_source_id_decimal_v1.py"
WORKBENCH_TOOL = "scripts/build_source_id_decimal_workbench_v1.py"
REQUIRED_HELPERS = (
    "scripts/compile_citation_answer_review_v1.py",
    "scripts/build_citation_answer_workbench_v1.py",
    "scripts/prepare_citation_answer_workbench_v1.py",
    "scripts/run_context_retrieval_experiment_v1.py",
    "scripts/source_id_contract_v1.py",
)
HASH = re.compile(r"[a-f0-9]{64}")
POLL_SECONDS = 30


def require(ok, message):
    if not ok:
        raise ValueError("SOURCE_CONTRACT_FINALIZER: " + message)


def digest(path):
    value = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def _pairs(items):
    result = {}
    for key, value in items:
        require(key not in result, "duplicate metadata JSON key")
        result[key] = value
    return result


def read_json(path):
    return json.loads(Path(path).read_bytes().decode("utf-8-sig"), object_pairs_hook=_pairs,
                      parse_constant=lambda value: require(False, "nonfinite metadata JSON"))


def write_new(path, value, *, raw=False):
    blob = value if raw else (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf8")
    with Path(path).open("xb") as stream:
        stream.write(blob)
        stream.flush()
        os.fsync(stream.fileno())


def _boundary(path, prefix, *, new=False):
    path = Path(path).resolve()
    require(path.parent == (ROOT / "runs").resolve() and path.name.startswith(prefix), "output/input path boundary")
    if new:
        require(not path.exists(), "append-only output already exists")
    return path


def _within(path, parent):
    path = Path(path).resolve()
    require(path != parent and path.is_relative_to(parent), "metadata path escapes protected input")
    return path


def _code_pins(review_sha, workbench_sha, helpers):
    require(isinstance(helpers, dict) and set(REQUIRED_HELPERS) <= set(helpers), "required helper code pins missing")
    pins = dict(helpers)
    require(REVIEW_TOOL not in pins and WORKBENCH_TOOL not in pins, "tool pin must be supplied by explicit CLI argument")
    pins.update({REVIEW_TOOL: review_sha, WORKBENCH_TOOL: workbench_sha})
    for name, expected in pins.items():
        require(isinstance(name, str) and name.endswith(".py") and "\\" not in name
                and (name.startswith("scripts/") or name.startswith("src/finagent_v11/")), "allowed helper code path required")
        path = _within(ROOT / name, ROOT.resolve())
        require(path.relative_to(ROOT.resolve()).as_posix() == name, "noncanonical helper code path")
        require(isinstance(expected, str) and HASH.fullmatch(expected) and path.is_file()
                and digest(path) == expected, "tool/helper code hash drift: " + name)
    return pins


def _resume_metadata(supervisor, suite, grace):
    resume_path = supervisor / "resume_receipt.json"
    receipt = read_json(resume_path)
    require(isinstance(receipt, dict) and Path(receipt.get("suite", "")).resolve() == suite
            and type(receipt.get("Gold_content_reads")) is int and receipt["Gold_content_reads"] == 0
            and receipt.get("new_budget_or_deadline") is False, "original supervisor metadata required")
    original = receipt.get("original_deadline_epoch")
    require(type(original) in (int, float) and math.isfinite(original) and original > 0, "original journal deadline required")
    journal = _within(receipt.get("latest_state", ""), suite / "transport/states")
    require(journal.is_file() and digest(journal) == receipt.get("latest_state_sha256"), "original journal hash drift")
    state = read_json(journal)
    require(isinstance(state, dict) and isinstance(state.get("state"), dict)
            and state["state"].get("deadline_epoch") == original, "original journal deadline drift")
    terminals = receipt.get("preexisting_terminals")
    require(isinstance(terminals, dict), "preexisting provider terminal hashes required")
    for name, expected in terminals.items():
        require(isinstance(name, str) and re.fullmatch(r"transport/records/[^/\\]+/terminal\.json", name)
                and isinstance(expected, str) and HASH.fullmatch(expected), "invalid preserved terminal metadata")
    return receipt, original + grace, digest(resume_path)


def _exit_gate(receipt, preexisting_count):
    require(isinstance(receipt, dict) and type(receipt.get("returncode")) is int and receipt["returncode"] == 0
            and receipt.get("preexisting_provider_terminals_byte_exact") is True
            and receipt.get("joint_lock_exists") is True
            and type(receipt.get("preexisting_provider_terminal_count")) is int
            and receipt["preexisting_provider_terminal_count"] == preexisting_count
            and type(receipt.get("Gold_content_reads")) is int and receipt["Gold_content_reads"] == 0,
            "successful supervisor exit receipt required")


def _joint_gate(lock):
    require(isinstance(lock, dict) and lock.get("PREDICTIONS_LOCKED") is True
            and lock.get("all300_before_new_Gold_evaluation") is True
            and type(lock.get("qa_count")) is int and lock["qa_count"] == 150
            and type(lock.get("arm_records")) is int and lock["arm_records"] == 300
            and type(lock.get("Gold_content_reads")) is int and lock["Gold_content_reads"] == 0
            and lock.get("selective_rerun") is False, "complete zero-Gold 300 joint lock required")


def _output_artifacts(prepared, workbench):
    paths = {"prepared_packet_lock": prepared / "packet_lock.json",
             "prepared_access_log": prepared / "access_log.json",
             "workbench_manifest": workbench / "manifest.json",
             "workbench_html": workbench / "index.html"}
    require(all(path.is_file() for path in paths.values()), "expected tool output manifests missing")
    return {name: {"path": str(path), "sha256": digest(path)} for name, path in paths.items()}


def finalize_outputs(suite, supervisor_root, old_packet, prepared_output, workbench_output,
                     delivery_output, review_tool_sha256, workbench_tool_sha256, helper_pins,
                     *, grace_seconds=300, now=time.time, sleep=time.sleep, run=subprocess.run):
    """Only root should launch this after the independently reviewed tools freeze."""
    suite = _boundary(suite, "source_id_decimal_suite_")
    supervisor = _boundary(supervisor_root, "source_id_detached_resume_")
    old_packet = _boundary(old_packet, "citation_answer_review_packet_")
    prepared = _boundary(prepared_output, "source_id_decimal_review_packet_", new=True)
    workbench = _boundary(workbench_output, "source_id_decimal_workbench_", new=True)
    delivery = _boundary(delivery_output, "source_contract_delivery_", new=True)
    require(type(grace_seconds) in (int, float) and math.isfinite(grace_seconds)
            and 0 <= grace_seconds <= 600, "fixed monitor grace must be between zero and 600 seconds")
    delivery.mkdir(parents=False)
    result = {"status": "INCOMPLETE_NO_NEW_EVALUATION", "qa_count": None, "arm_records": None,
        "supervisor_root": str(supervisor), "suite": str(suite), "joint_lock_verified": False,
        "tool_invocations": [], "output_artifacts": {}, "new_model_API_calls": 0,
        "semantic_review_performed": False, "human_acceptance": False, "service_promoted": False,
        "generation_deadline_modified": False, "generation_budget_modified": False, "FPT_opened": False,
        "output_packets_decoded_by_finalizer": False}
    stage = "PINNED_FINALIZER_PREREGISTRATION"
    try:
        pins = _code_pins(review_tool_sha256, workbench_tool_sha256, helper_pins)
        write_new(delivery / "finalizer_preregistration.json", {"finalizer_sha256": digest(__file__),
            "suite": str(suite), "supervisor_root": str(supervisor), "old_packet": str(old_packet),
            "prepared_output": str(prepared), "workbench_output": str(workbench), "tool_and_helper_pins": pins,
            "poll_seconds": POLL_SECONDS, "monitor_grace_seconds": grace_seconds,
            "deadline_policy": "ORIGINAL_JOURNAL_DEADLINE_PLUS_FIXED_MONITOR_GRACE_ONLY",
            "generation_budget_modified": False, "semantic_review_performed": False})
        stage = "ORIGINAL_SUPERVISOR_JOURNAL_GATE"
        resume, deadline, resume_sha = _resume_metadata(supervisor, suite, grace_seconds)
        result.update(monitor_deadline_epoch=deadline, resume_receipt_sha256=resume_sha,
                      preexisting_provider_terminal_count=len(resume["preexisting_terminals"]))
        stage = "WAITING_FOR_SUPERVISOR_EXIT"
        exit_path = supervisor / "exit_receipt.json"
        while not exit_path.is_file():
            remaining = deadline - now()
            require(remaining > 0, "monitor deadline reached without supervisor completion")
            sleep(min(POLL_SECONDS, remaining))
        stage = "SUPERVISOR_EXIT_GATE"
        receipt = read_json(exit_path)
        if isinstance(receipt, dict):
            result["supervisor_returncode"] = receipt.get("returncode") if type(receipt.get("returncode")) is int else None
            result["supervisor_preexisting_terminals_byte_exact"] = receipt.get("preexisting_provider_terminals_byte_exact") is True
            result["supervisor_joint_lock_exists"] = receipt.get("joint_lock_exists") is True
        _exit_gate(receipt, len(resume["preexisting_terminals"]))
        result["supervisor_exit_receipt_sha256"] = digest(exit_path)
        for name, expected in resume["preexisting_terminals"].items():
            path = _within(suite / name, suite)
            require(path.is_file() and digest(path) == expected, "preexisting provider terminal byte drift")
        stage = "COMPLETE_JOINT_LOCK_GATE"
        lock = read_json(suite / "prediction_lock.json")
        if isinstance(lock, dict):
            result["observed_qa_count"] = lock.get("qa_count") if type(lock.get("qa_count")) is int else None
            result["observed_arm_records"] = lock.get("arm_records") if type(lock.get("arm_records")) is int else None
        _joint_gate(lock)
        result.update(joint_lock_verified=True, qa_count=150, arm_records=300,
                      joint_lock_sha256=digest(suite / "prediction_lock.json"))
        commands = (("review_prepare", REVIEW_TOOL, ["prepare", "--suite", str(suite), "--old-packet", str(old_packet), "--output", str(prepared)]),
                    ("workbench_build", WORKBENCH_TOOL, ["--suite", str(suite), "--output", str(workbench)]))
        for name, tool, arguments in commands:
            stage = name.upper() + "_CODE_GATE"
            _code_pins(review_tool_sha256, workbench_tool_sha256, helper_pins)
            _joint_gate(read_json(suite / "prediction_lock.json"))
            require(digest(suite / "prediction_lock.json") == result["joint_lock_sha256"], "joint lock changed before tool invocation")
            stage = name.upper()
            completed = run([sys.executable, "-B", "-X", "utf8", str(ROOT / tool), *arguments],
                            cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False, check=False)
            stdout_path, stderr_path = delivery / (name + ".stdout.log"), delivery / (name + ".stderr.log")
            write_new(stdout_path, completed.stdout, raw=True)
            write_new(stderr_path, completed.stderr, raw=True)
            result["tool_invocations"].append({"tool": tool, "returncode": completed.returncode,
                "tool_sha256": pins[tool], "stdout_sha256": digest(stdout_path), "stderr_sha256": digest(stderr_path)})
            require(type(completed.returncode) is int and completed.returncode == 0, "pinned output tool did not finish successfully")
        stage = "OUTPUT_MANIFEST_HASHES_ONLY"
        result["output_artifacts"] = _output_artifacts(prepared, workbench)
        result["status"] = "POSTLOCK_REVIEW_PACKET_AND_WORKBENCH_READY_HUMAN_PENDING"
    except (ValueError, OSError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        result.update(failure_stage=stage, failure_type=type(exc).__name__)
    result.update(prepared_output_exists=prepared.exists(), workbench_output_exists=workbench.exists(),
                  completed_at=datetime.fromtimestamp(now(), timezone.utc).isoformat())
    write_new(delivery / "delivery_receipt.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("suite", "supervisor-root", "old-packet", "prepared-output", "workbench-output", "delivery-output",
                 "review-tool-sha256", "workbench-tool-sha256", "helper-pins"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--grace-seconds", type=float, default=300)
    args = vars(parser.parse_args())
    args["helper_pins"] = read_json(args["helper_pins"])
    result = finalize_outputs(**args)
    print(json.dumps(result, ensure_ascii=True))
    return 0 if result["status"] == "POSTLOCK_REVIEW_PACKET_AND_WORKBENCH_READY_HUMAN_PENDING" else 2


if __name__ == "__main__":
    raise SystemExit(main())
