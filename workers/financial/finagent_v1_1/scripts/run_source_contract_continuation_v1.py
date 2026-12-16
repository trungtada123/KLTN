"""Separate pre-Gold operational continuation for 112 never-posted requests.

The original incomplete run is immutable. Retained 187 outputs and the observed
b38 Timeout are not retried or used to construct requests. Composite verification
and orphan closure belong to a separate post-generation tool.
"""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import importlib
import json
import math
import os
from pathlib import Path
import re
import ssl
import sys
import time
import types


ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT.parent
sys.dont_write_bytecode = True
DATASETS = ("sawaco_dev", "acb_dev2", "hpg_dev3")
PENDING_IDS = tuple(f"b_source_decimal_{i:04d}" for i in range(39, 151))
RETAINED_IDS = tuple([f"a_source_id_{i:04d}" for i in range(1, 151)] +
                     [f"b_source_decimal_{i:04d}" for i in range(1, 38)])
ORPHAN_ID = "b_source_decimal_0038"
EXPECTED_PARENT_PREPARED_SHA256 = "2a01593a15921887ebceb9180b19ffdfb3aba6d1e305d01dfdf9f7713cb46d0b"
EXPECTED_PARENT_A_LOCK_SHA256 = "b74e44db0664d0f366b9da39397f40a852cc88d6c7ad12086e603af736680ffc"
BASE_TRANSPORT_POLICY = {"model": "gemini-3.5-flash-lite", "max_calls": 601,
    "external_discovery_call_reservation": 0, "max_wall_seconds": 5400,
    "min_interval_seconds": 6.5, "requests_per_60_seconds": 10,
    "input_tokens_per_60_seconds": 180000, "max_attempts": 2, "request_timeout_seconds": 120}
CLASSIFICATION = "ASSISTANT_OPERATIONS_PRE_GOLD_CONTINUATION_NOT_ALGORITHM_OR_GOLD_TUNING"
OPS_MODULES = ("run_source_contract_continuation_v1.py", "verify_source_contract_composite_v1.py",
               "review_source_contract_composite_v1.py", "build_source_contract_composite_workbench_v1.py")
LEGACY_SCHEMA_HASHES = {
    "response_schema": "59f557a64f3e7586050503ade6165f4984a62c52d8c9c7a7de2b871fe99a4005",
    "plain_response_schema": "fe128512f9993f6d423958054ca31c2e441886673a662994af6a373961a5b207",
}
HASH = re.compile(r"[a-f0-9]{64}")


def require(ok, message):
    if not ok: raise ValueError("SOURCE_CONTRACT_CONTINUATION: " + message)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def canonical_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
        separators=(",", ":"), allow_nan=False).encode("utf8")).hexdigest()


def read(path, lines=False):
    text = Path(path).read_text(encoding="utf-8-sig")
    return [json.loads(line) for line in text.splitlines() if line.strip()] if lines else json.loads(text)


def write(path, value, lines=False):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf8", newline="\n") as stream:
        if lines:
            for row in value: stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
        else: stream.write(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
        stream.flush(); os.fsync(stream.fileno())


def persist_checkpoint(path, row):
    path = Path(path)
    if path.exists():
        saved = read(path)
        require(canonical_hash(saved) == canonical_hash(row), "durable continuation checkpoint differs from terminal")
        return saved
    write(path, row)
    return row


def local(value):
    value = str(value).replace("\\", "/")
    if os.name == "nt" and re.match(r"^/mnt/[A-Za-z]/", value): value = value[5] + ":/" + value[7:]
    elif os.name != "nt" and re.match(r"^[A-Za-z]:/", value): value = "/mnt/" + value[0].lower() + value[2:]
    path = Path(value)
    return path.resolve() if path.is_absolute() else (PROJECT / path).resolve()


def boundary(value):
    path = local(value)
    require(path.parent == (ROOT / "runs").resolve() and path.name.startswith("source_contract_continuation_"), "continuation output boundary")
    return path


def artifact_pins(folder):
    return {path.relative_to(folder).as_posix(): sha(path) for path in sorted(folder.rglob("*")) if path.is_file()}


def verify_paths(pins):
    require(isinstance(pins, dict) and pins, "path pins required")
    for path, expected in pins.items():
        require(isinstance(expected, str) and HASH.fullmatch(expected) and sha(local(path)) == expected, "path hash drift")


def verify_ops(pins):
    require(isinstance(pins, dict) and {local(path) for path in pins} == {ROOT / "scripts" / name for name in OPS_MODULES},
            "all four operations modules must be pinned before API")
    verify_paths(pins)
    require(next(value for path, value in pins.items() if local(path).name == Path(__file__).name) == sha(__file__),
            "executing operations generator differs from registered code")


def verify_parent(parent, seal_path, seal_sha):
    parent, seal_path = local(parent), local(seal_path)
    require(sha(seal_path) == seal_sha, "parent seal hash drift")
    seal = read(seal_path)
    require(local(seal.get("parent_suite", "")) == parent and seal.get("processes_closed") is True
        and seal.get("status") == "INCOMPLETE_NO_NEW_EVALUATION"
        and seal.get("classification") == "ORIGINAL_INCOMPLETE_PARENT_ALL_ARTIFACTS_SEAL", "closed incomplete parent seal required")
    pins = seal.get("artifact_pins")
    require(isinstance(pins, dict) and pins and set(pins) == set(artifact_pins(parent)), "complete parent file set drift")
    for name, expected in pins.items():
        path = (parent / name).resolve()
        require(not Path(name).is_absolute() and path != parent and path.is_relative_to(parent)
            and not (parent / name).is_symlink() and sha(path) == expected, "sealed parent artifact drift")
    require(seal.get("parent_prepared_lock_sha256") == EXPECTED_PARENT_PREPARED_SHA256
        == sha(parent / "prepared_lock.json"), "fixed parent prepared lock drift")
    require(seal.get("parent_preregistration_sha256") == sha(parent / "preregistration.json")
        and seal.get("parent_source_id_arm_lock_sha256") == EXPECTED_PARENT_A_LOCK_SHA256
        == sha(parent / "source_id/prediction_lock.json"), "parent source anchors drift")
    require(seal.get("completed_record_ids") == list(RETAINED_IDS)
        and seal.get("orphan_record_ids") == [ORPHAN_ID]
        and seal.get("never_posted_record_ids") == list(PENDING_IDS), "retained/orphan/never-posted matrix drift")
    checkpoints = {path.stem for arm in ("source_id", "source_decimal")
                   for path in (parent / arm / "checkpoints").glob("*.json")}
    terminals = {path.parent.name for path in (parent / "transport/records").glob("*/terminal.json")}
    require(checkpoints == terminals == set(RETAINED_IDS), "exact 187 retained filenames required")
    require(not (parent / "prediction_lock.json").exists() and not (parent / "source_decimal/prediction_lock.json").exists(), "parent must remain incomplete")
    require((parent / "transport/records" / ORPHAN_ID / "attempt_01_started.json").is_file()
        and (parent / "transport/records" / ORPHAN_ID / "attempt_01_response.json").is_file(), "observed orphan request/response required")
    for identity in PENDING_IDS:
        folder = parent / "transport/records" / identity
        require(not list(folder.glob("attempt_*_started.json")) and not (folder / "terminal.json").exists(), "pending record already posted")
    latest = (parent / seal["parent_last_state_path"]).resolve()
    require(latest.is_relative_to(parent / "transport/states"), "parent journal path escape")
    state = read(latest)["state"]
    require(type(state.get("calls_total")) is int and state["calls_total"] == seal.get("parent_calls_total") == 242
        and len(list((parent / "transport/records").glob("*/attempt_*_started.json"))) == 242,
        "parent durable call count must remain 242")
    require(state.get("created_epoch") == seal.get("parent_created_epoch")
        and state.get("deadline_epoch") == seal.get("parent_original_deadline_epoch")
        and state["deadline_epoch"] == state["created_epoch"] + 5400
        and state.get("fatal_provider_status") is None, "parent operational metadata drift/fatal provider state")
    require(isinstance(state.get("actual_model_version"), str) and state["actual_model_version"].strip(), "parent actual model required")
    return seal, state


def _runner():
    for folder in (ROOT, ROOT / "scripts", ROOT / "src"):
        if str(folder) not in sys.path: sys.path.insert(0, str(folder))
    return importlib.import_module("run_source_id_decimal_v1")


def _safe_inference(value, path=()):
    if isinstance(value, dict):
        for key, child in value.items():
            if not path and key in LEGACY_SCHEMA_HASHES:
                require(isinstance(child, dict) and canonical_hash(child) == LEGACY_SCHEMA_HASHES[key], "legacy schema declaration drift")
                continue
            name = str(key).casefold()
            require("gold" not in name and name not in {"answer_text", "answer_components", "trap_note", "category", "verdict", "adjudication"}, "annotation in pending inference input")
            _safe_inference(child, (*path, key))
    elif isinstance(value, list):
        for index, child in enumerate(value): _safe_inference(child, (*path, index))


def _generation_inputs(old_pr):
    return {path: value for path, value in old_pr["input_pins"].items()
            if "runs" not in [part.casefold() for part in local(path).parts]
            and not local(path).name.casefold().startswith("qa_gold")
            and not any("fpt" in part.casefold() for part in local(path).parts)}


def prepare(parent, parent_seal, output, parent_seal_sha256, preloader_sha256, ops_code_pins, *, now=time.time, runner=None):
    output, parent = boundary(output), local(parent)
    require(not output.exists(), "append-only continuation output exists")
    verify_ops(ops_code_pins)
    seal, state = verify_parent(parent, parent_seal, parent_seal_sha256)
    old_pr = read(parent / "preregistration.json")
    require(old_pr.get("transport") == BASE_TRANSPORT_POLICY and len(old_pr.get("code_pins", {})) == 149
        and len(old_pr.get("frozen_package_pins", {})) == 95, "unchanged 149 code/95 frozen transport pins required")
    verify_paths(old_pr["code_pins"])
    preloader = ROOT / "scripts/resume_source_contracts_preloaded_v1.py"
    require(HASH.fullmatch(preloader_sha256) and sha(preloader) == preloader_sha256, "exact preloader code pin required")
    runner = runner or _runner()
    loaded, original, data = runner.load(parent)
    require(local(loaded) == parent and original == old_pr, "old runner load provenance drift")
    records, index = [], 0
    require(set(data["datasets"]) == set(DATASETS), "parent dataset matrix drift")
    for ds in DATASETS:
        source = data["datasets"][ds]
        require(len(source["questions"]) == 50, "parent 50-question matrix required")
        for question in source["questions"]:
            index += 1
            require(set(question) == {"qa_id", "question"}, "stripped inference question required")
            identity = f"b_source_decimal_{index:04d}"
            if identity not in PENDING_IDS: continue
            old = source["cases"][question["qa_id"]]
            case = {"question": old["question"], "prepared": deepcopy(old["prepared"]),
                **{key: {"source_decimal": deepcopy(old[key]["source_decimal"])}
                   for key in ("request_bodies", "request_sha256", "input_token_estimates")}}
            require(question["question"] == case["question"] and canonical_hash(case["request_bodies"]["source_decimal"])
                    == case["request_sha256"]["source_decimal"], "unchanged pending request body/hash required")
            _safe_inference(case["prepared"]); _safe_inference(case["request_bodies"])
            records.append({"record_id": identity, "dataset": ds, "qa_id": question["qa_id"], "arm": "source_decimal", "case": case})
    require([r["record_id"] for r in records] == list(PENDING_IDS), "only never-posted 112 may be prepared")
    registration = float(now())
    require(math.isfinite(registration) and registration > 0, "finite registration epoch required")
    transport = {**BASE_TRANSPORT_POLICY, "max_calls": 359}
    inputs = _generation_inputs(old_pr)
    pr = {"classification": CLASSIFICATION, "parent_suite": str(parent), "parent_seal_path": str(local(parent_seal)),
        "parent_seal_sha256": parent_seal_sha256, "parent_prepared_lock_sha256": seal["parent_prepared_lock_sha256"],
        "parent_a_lock_sha256": seal["parent_source_id_arm_lock_sha256"], "parent_calls": 242, "global_max_calls": 601,
        "segment_max_calls": 359, "retained_record_ids": list(RETAINED_IDS), "orphan_record_id": ORPHAN_ID,
        "pending_record_ids": list(PENDING_IDS), "registration_epoch": registration, "outer_deadline_epoch": registration + 7200,
        "transport": transport, "min_new_start_epoch": state["last_start_epoch"] + 60,
        "parent_actual_model_version": state["actual_model_version"], "parent_cooldown_until_epoch": state.get("cooldown_until_epoch", 0),
        "code_pins": deepcopy(old_pr["code_pins"]), "frozen_package_pins": deepcopy(old_pr["frozen_package_pins"]),
        "ops_code_pins": deepcopy(ops_code_pins),
        "additional_code_pins": {str(Path(__file__).resolve()): sha(__file__), str(preloader): preloader_sha256},
        "input_pins": inputs, "dataset_configs": deepcopy(old_pr["dataset_configs"]),
        "Gold_content_reads": 0, "new_API_calls_before_prepare_lock": 0, "old_answers_decoded_for_requests": False,
        "original_runtime_pass": False, "original_parent_mutated": False, "no_selective_retry": True,
        "orphan_closure_owned_by_separate_postgeneration_tool": True, "new_window_is_assistant_operations_not_claimed_explicit_budget_approval": True}
    verify_parent(parent, parent_seal, parent_seal_sha256)
    output.mkdir()
    write(output / "prepared.json", {"records": records})
    write(output / "preregistration.json", pr)
    write(output / "prepare_access_log.json", {"old_answers_decoded": False, "Gold_content_reads": 0,
        "new_API_calls": 0, "parent_artifact_hash_audit_before_after": True, "pending_records": 112})
    write(output / "prepared_lock.json", {"PREPARED_INPUTS_LOCKED": True, "pending_records": 112,
        "parent_seal_sha256": parent_seal_sha256, "artifact_pins": artifact_pins(output)})
    return {"status": "CONTINUATION112_PREPARED_NO_API_NO_GOLD", "pending_records": 112,
            "new_API_calls": 0, "prepared_lock_sha256": sha(output / "prepared_lock.json")}


def load(output):
    output = boundary(output); lock = read(output / "prepared_lock.json")
    require(lock.get("PREPARED_INPUTS_LOCKED") is True and lock.get("pending_records") == 112, "pending prepare lock required")
    for name, expected in lock["artifact_pins"].items():
        path = (output / name).resolve()
        require(path.is_relative_to(output) and path != output and sha(path) == expected, "prepared artifact drift")
    pr = read(output / "preregistration.json")
    require(pr.get("classification") == CLASSIFICATION and pr.get("pending_record_ids") == list(PENDING_IDS)
        and pr.get("retained_record_ids") == list(RETAINED_IDS) and pr.get("orphan_record_id") == ORPHAN_ID
        and pr.get("parent_calls") == 242 and pr.get("global_max_calls") == 601
        and pr.get("transport") == {**BASE_TRANSPORT_POLICY, "max_calls": 359}
        and pr.get("outer_deadline_epoch") == pr.get("registration_epoch") + 7200, "continuation policy/identity drift")
    verify_paths(pr["code_pins"]); verify_paths(pr["additional_code_pins"]); verify_ops(pr["ops_code_pins"])
    if pr["input_pins"]: verify_paths(pr["input_pins"])
    for name, expected in pr["frozen_package_pins"].items():
        require(sha(PROJECT / "finagent_final" / name) == expected, "frozen95 drift")
    seal, state = verify_parent(pr["parent_suite"], pr["parent_seal_path"], pr["parent_seal_sha256"])
    old_pr = read(local(pr["parent_suite"]) / "preregistration.json")
    require(pr["code_pins"] == old_pr["code_pins"] and pr["frozen_package_pins"] == old_pr["frozen_package_pins"]
        and pr["input_pins"] == _generation_inputs(old_pr) and pr["dataset_configs"] == old_pr["dataset_configs"]
        and pr["parent_actual_model_version"] == state["actual_model_version"]
        and pr["min_new_start_epoch"] == state["last_start_epoch"] + 60
        and pr["parent_cooldown_until_epoch"] == state.get("cooldown_until_epoch", 0)
        and pr["parent_prepared_lock_sha256"] == seal["parent_prepared_lock_sha256"]
        and pr["parent_a_lock_sha256"] == seal["parent_source_id_arm_lock_sha256"],
        "unchanged parent inference/code/model anchors required")
    records = read(output / "prepared.json")["records"]
    require([r["record_id"] for r in records] == list(PENDING_IDS), "prepared112 order drift")
    return output, pr, records


def generation_allowlist(output, pr):
    parent = local(pr["parent_suite"])
    paths = list(pr["code_pins"]) + list(pr["additional_code_pins"]) + list(pr["input_pins"])
    paths += [str(PROJECT / "finagent_final" / name) for name in pr["frozen_package_pins"]]
    require(not any(local(path).is_relative_to(parent) for path in paths), "parent predictions cannot be generation-allowed")
    return paths


def _preload(pr):
    path = ROOT / "scripts/resume_source_contracts_preloaded_v1.py"
    require(sha(path) == pr["additional_code_pins"][str(path)], "preloader drift")
    loader = types.ModuleType("continuation_exact_preloader"); loader.__file__ = str(path)
    exec(compile(path.read_bytes(), str(path), "exec"), loader.__dict__)
    loader.preload_contracts(pr)


def live(output, *, now=time.time, sleep=time.sleep, session=None, api_key=None, runner=None, preload=None):
    output, pr, records = load(output)
    require(not (output / "continuation_lock.json").exists(), "continuation already locked; no requery")
    require(now() < pr["outer_deadline_epoch"], "continuation outer deadline exhausted")
    runner = runner or _runner()
    (preload or _preload)(pr)
    for folder in (ROOT, ROOT / "scripts", ROOT / "src"):
        if str(folder) not in sys.path: sys.path.insert(0, str(folder))
    from citation_transport_v1 import PersistentGeminiTransport as SharedPersistentGeminiTransport
    from run_citation_answer_v1 import GenerationGuard
    import requests
    ssl.create_default_context()
    if api_key is None:
        from dotenv import dotenv_values
        api_key = os.environ.get("GEMINI_API_KEY") or dotenv_values(PROJECT / "finagent_final/.env").get("GEMINI_API_KEY")
    require(isinstance(api_key, str) and api_key.strip(), "API secret missing")
    session = session or requests.Session(); session.trust_env = False
    guard = GenerationGuard(output, generation_allowlist(output, pr), [row["gold_path"] for row in pr["dataset_configs"].values()])
    guard.install(); rows = []; transport = None
    try:
        while now() < max(pr["min_new_start_epoch"], pr["parent_cooldown_until_epoch"]):
            require(now() < pr["outer_deadline_epoch"], "continuation admission deadline exhausted")
            sleep(min(30, max(pr["min_new_start_epoch"], pr["parent_cooldown_until_epoch"]) - now()))
        transport = SharedPersistentGeminiTransport(api_key, output / "transport", pr["transport"], guard=guard,
            session=session, clock=now, sleep=sleep)
        require(transport.state["deadline_epoch"] <= pr["outer_deadline_epoch"], "actual segment journal deadline exceeds registered outer deadline")
        origin = {"created_epoch": transport.state["created_epoch"], "deadline_epoch": transport.state["deadline_epoch"],
            "journal_created_epoch": transport.state["created_epoch"], "journal_deadline_epoch": transport.state["deadline_epoch"],
            "registration_epoch": pr["registration_epoch"], "outer_deadline_epoch": pr["outer_deadline_epoch"],
            "first_state_sha256": sha(output / "transport/states/state_000001.json"),
            "transport_policy_sha256": transport.policy_hash, "policy_sha256": transport.policy_hash}
        origin_path = output / "segment_execution_origin.json"
        if origin_path.exists(): require(read(origin_path) == origin, "persisted segment deadline drift")
        else: write(origin_path, origin)
        require(transport.state["actual_model_version"] in (None, pr["parent_actual_model_version"]), "parent/continuation model confound")
        for record in records:
            item = {key: record[key] for key in ("record_id", "dataset", "qa_id", "arm")}; case = record["case"]
            terminal = transport.load_or_run(case["request_bodies"]["source_decimal"], item["record_id"], case["input_token_estimates"]["source_decimal"])
            require(transport.state["actual_model_version"] in (None, pr["parent_actual_model_version"]),
                    "parent/continuation model confound after durable terminal")
            row = runner.terminal_application(item, case, terminal)
            checkpoint = output / "checkpoints" / (item["record_id"] + ".json")
            rows.append(persist_checkpoint(checkpoint, row))
        require(guard.gold_reads == 0 and guard.denied == [], "continuation generation guard denied events")
        require(242 + transport.state["calls_total"] <= 601, "global call cap exceeded")
    except BaseException as exc:
        guard.active = False
        write(output / "stops" / ("stop_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + ".json"),
            {"status": "CONTINUATION_INCOMPLETE_NO_NEW_EVALUATION", "error_type": type(exc).__name__,
             "Gold_content_reads": guard.gold_reads, "denied_events": guard.denied, "old_outputs_retried": False})
        verify_parent(pr["parent_suite"], pr["parent_seal_path"], pr["parent_seal_sha256"])
        raise
    finally:
        guard.active = False; session.close()
    verify_parent(pr["parent_suite"], pr["parent_seal_path"], pr["parent_seal_sha256"])
    verify_paths(pr["code_pins"]); verify_paths(pr["additional_code_pins"]); verify_ops(pr["ops_code_pins"])
    if pr["input_pins"]: verify_paths(pr["input_pins"])
    write(output / "terminal_outcomes.jsonl", rows, True)
    write(output / "access_log.json", {"Gold_content_reads": guard.gold_reads, "denied_events": guard.denied,
        "events": guard.events, "FPT_opened": False, "scope": "PYTHON_ALLOWLIST_NOT_OS_SANDBOX"})
    write(output / "continuation_lock.json", {"CONTINUATION_LOCKED": True, "pending_records": 112,
        "record_count": 112, "all_failures_retained": True, "selective_rerun": False,
        "classification": CLASSIFICATION, "parent_seal_sha256": pr["parent_seal_sha256"],
        "prepared_lock_sha256": sha(output / "prepared_lock.json"), "record_ids": list(PENDING_IDS),
        "parent_calls": 242, "new_calls": transport.state["calls_total"], "global_calls_total": 242 + transport.state["calls_total"],
        "actual_model_version": transport.state["actual_model_version"], "Gold_content_reads": 0,
        "parent_byte_hash_audit_before_after": True, "original_runtime_pass": False,
        "composite_gate_required": True, "semantic_answer_verified": False, "artifact_pins": artifact_pins(output)})
    return {"status": "CONTINUATION112_LOCKED_NOT_COMPOSITE_OR_QUALITY_PASS", "pending_records": 112,
            "global_calls_total": 242 + transport.state["calls_total"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__); sub = parser.add_subparsers(dest="command", required=True)
    prepare_parser = sub.add_parser("prepare")
    for name in ("parent", "parent-seal", "output", "parent-seal-sha256", "preloader-sha256", "ops-code-pins"):
        prepare_parser.add_argument("--" + name, required=True)
    live_parser = sub.add_parser("live"); live_parser.add_argument("--output", required=True)
    args = vars(parser.parse_args()); command = args.pop("command")
    if command == "prepare": args["ops_code_pins"] = read(args["ops_code_pins"])
    result = prepare(**args) if command == "prepare" else live(**args)
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__": main()
