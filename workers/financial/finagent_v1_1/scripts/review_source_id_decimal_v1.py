"""Append-only, post-joint-lock manual review of the two new actual answer arms.

No generation or judge API. Exact provenance checks do not infer semantic truth.
Gold-bearing historical packets are opened only after the entire 300-record gate.
"""
import argparse
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
from html import escape
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
FROZEN_ROOT = ROOT.parent / "finagent_final"
EVALUATION_HELPER = Path(__file__).resolve().with_name("compile_citation_answer_review_v1.py")
sys.dont_write_bytecode = True
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
from compile_citation_answer_review_v1 import canonical_ref, input_ref, citation_ref, _observations
from run_context_retrieval_experiment_v1 import local

DATASETS = ("sawaco_dev", "acb_dev2", "hpg_dev3")
ARMS = ("source_id", "source_decimal")
VERDICTS = {"CORRECT", "PARTIAL", "INCORRECT", "ABSTAIN", "OPERATIONAL_ERROR", "REVIEW_REQUIRED", "UNRESOLVED_REVIEW"}
SUPPORT = {"COMPLETE", "PARTIAL", "NONE", "CONTRADICTS", "NOT_APPLICABLE", "UNRESOLVED"}
ANSWERED = {"CORRECT", "PARTIAL", "INCORRECT"}
OPERATIONAL = {"OPERATIONAL_ERROR", "PARSE_FAILURE", "EMPTY_RESPONSE", "INTERRUPTED_INFLIGHT"}
TERMINAL = OPERATIONAL | {"ANSWER", "ANSWER_DRAFT", "CITATION_INVALID_DRAFT", "ABSTAIN", "NEEDS_REVIEW"}
INTEGRITY_KEYS = ("no_gold_leakage", "no_hash_drift", "no_model_confound", "forged_citations_rejected")
CALC_AXES = ("route", "operation", "operands", "rounding", "unit", "period", "scope", "required_source")
CALC_JUDGMENTS = {"CORRECT", "INCORRECT", "UNRESOLVED", "NOT_APPLICABLE"}
SOURCE_RUN_LOCK_SHA256 = "a567be5e121920fc883c83c4cc682c986afd8c497a0f9b12246b860896e8427c"
RETRIEVAL_LOCK_SHA256 = "13f89b2a4b5e544ac398a2496da6e438b7a03c7708c89650b7aa396cb5329ee2"
OLD_PACKET_LOCK_SHA256 = "5a571d06074e40ca382d6455156e23bd4a92ca5157c51dc881ae7eeeff7b74b4"
POLICY_RECEIPT = ROOT / "runs/human_acceptance_policy_20261028_b/decision.json"
POLICY_RECEIPT_SHA256 = "98305744f20efb673968e9e527e55c3e149cf12b73c50bdf3c516821204076f5"
ATTRIBUTION = "APPLICATION_MATERIALIZED_FROM_MODEL_SELECTED_IDS"


def require(ok, message):
    if not ok:
        raise ValueError("SOURCE_ID_DECIMAL_REVIEW: " + message)


def sha_bytes(raw): return hashlib.sha256(raw).hexdigest()


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate JSON key: " + key)
        result[key] = value
    return result


def strict_json(text):
    return json.loads(text, object_pairs_hook=_pairs,
        parse_constant=lambda value: require(False, "nonfinite JSON value"))


class Reader:
    def __init__(self): self.reads = []

    def raw(self, path, role):
        path = Path(path).resolve()
        data = path.read_bytes()
        self.reads.append({"path": str(path), "sha256": sha_bytes(data), "role": role,
                           "decoded": False})
        return data

    def read(self, path, role, lines=False):
        data = self.raw(path, role).decode("utf-8-sig")
        self.reads[-1]["decoded"] = True
        return [strict_json(row) for row in data.splitlines() if row.strip()] if lines else strict_json(data)


def _new_output(output, *protected):
    output = Path(output).resolve()
    require(not output.exists(), "append-only output already exists")
    require(output.parent == (ROOT / "runs").resolve() and output.name.startswith("source_id_decimal_review_"),
            "new output must be runs/source_id_decimal_review_*")
    for path in protected:
        path = Path(path).resolve()
        require(not output.is_relative_to(path) and not path.is_relative_to(output), "output overlaps protected input")
    return output


def _write(path, value, *, lines=False, raw=False, text=False):
    if raw:
        with path.open("xb") as stream:
            stream.write(value); stream.flush(); os.fsync(stream.fileno())
        return
    with path.open("x", encoding="utf8", newline="\n") as stream:
        if text: stream.write(value)
        elif lines:
            for row in value: stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
        else: stream.write(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
        stream.flush(); os.fsync(stream.fileno())


def _pins(folder):
    return {p.relative_to(folder).as_posix(): sha_bytes(p.read_bytes()) for p in sorted(folder.rglob("*")) if p.is_file()}


def _verify_pins(reader, folder, pins, role="HASH_ONLY_ARTIFACT_PIN_CHECK", required=()):
    require(isinstance(pins, dict) and bool(pins) and set(required).issubset(pins), "required artifact pins missing")
    folder = Path(folder).resolve()
    for relative, value in pins.items():
        require(isinstance(relative, str), "invalid artifact path")
        target = (folder / relative).resolve()
        require(not Path(relative).is_absolute() and target != folder and target.is_relative_to(folder), "artifact pin path escape")
        digest = value.get("sha256") if isinstance(value, dict) else value
        require(isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest)
                and target.is_file() and sha_bytes(reader.raw(target, role)) == digest, "artifact pin drift: " + relative)


def _path_pins(reader, pins, role):
    require(isinstance(pins, dict) and bool(pins), "external pins missing")
    for path, digest in pins.items():
        target = local(path)
        require(isinstance(digest, str) and target.is_file() and sha_bytes(reader.raw(target, role)) == digest,
                "external path hash drift: " + str(path))


def _evaluation_code_pins():
    return {"evaluation_tool_sha256": sha_bytes(Path(__file__).read_bytes()),
            "evaluation_helper_sha256": sha_bytes(EVALUATION_HELPER.read_bytes())}


def _verify_evaluation_code(reader, lock):
    for field, path, label in (("evaluation_tool_sha256", Path(__file__), "tool"),
                               ("evaluation_helper_sha256", EVALUATION_HELPER, "helper")):
        expected = lock.get(field)
        require(isinstance(expected, str) and re.fullmatch(r"[a-f0-9]{64}", expected)
                and sha_bytes(reader.raw(path, "HASH_ONLY_EVALUATION_" + label.upper() + "_GATE")) == expected,
                "evaluation " + label + " pin missing or hash drift")


def _matrix(data, arm):
    prefix = "a" if arm == "source_id" else "b"
    return [{"record_id": f"{prefix}_{arm}_{index:04d}", "dataset": ds, "qa_id": q["qa_id"], "arm": arm}
            for index, (ds, q) in enumerate(((ds, q) for ds in DATASETS for q in data["datasets"][ds]["questions"]), 1)]


def _verify_terminal_parity(item, case, terminal, row):
    # Runner code was hash-verified before importing or executing this pure reconstruction.
    from run_source_id_decimal_v1 import terminal_application
    require(row == terminal_application(item, case, terminal), "deterministic terminal application parity drift")


def _suite_gate(reader, suite):
    """All new predictions and Gold remain closed until the cheap complete gate."""
    lock = reader.read(suite / "prediction_lock.json", "LOCK_GATE_ONLY")
    require(lock.get("PREDICTIONS_LOCKED") is True and lock.get("all300_before_new_Gold_evaluation") is True
        and lock.get("qa_count") == 150 and lock.get("arm_records") == 300 and lock.get("Gold_content_reads") == 0
        and lock.get("selective_rerun") is False, "complete pre-Gold 300 joint lock required")
    _verify_pins(reader, suite, lock.get("artifact_pins"), required=("prepared_lock.json", "preregistration.json",
        "prepared.json", "terminal_outcomes.jsonl", "transport_verification.json", *[arm + "/prediction_lock.json" for arm in ARMS]))
    prepared_lock = reader.read(suite / "prepared_lock.json", "PREPARED_LOCK_GATE")
    require(lock.get("prepared_lock_sha256") == sha_bytes(reader.raw(suite / "prepared_lock.json", "HASH_ONLY_PREPARED_ANCHOR"))
        and prepared_lock.get("PREPARED_INPUTS_LOCKED") is True and prepared_lock.get("qa_count") == 150
        and prepared_lock.get("arm_records") == 300, "prepared input lock drift")
    _verify_pins(reader, suite, prepared_lock.get("artifact_pins"), required=("preregistration.json", "prepared.json"))
    pr = reader.read(suite / "preregistration.json", "PREREGISTERED_NON_GOLD_GATE")
    require(pr.get("both_output_contracts_pinned_before_any_new_generation") is True and pr.get("Gold_content_reads") == 0
        and pr.get("source_prediction_lock_sha256") == lock.get("source_prediction_lock_sha256") == SOURCE_RUN_LOCK_SHA256
        and pr.get("source_retrieval_lock_sha256") == RETRIEVAL_LOCK_SHA256
        and pr.get("policy", {}).get("arms") == list(ARMS)
        and pr["policy"].get("all300_before_new_Gold_evaluation") is True, "preregistered policy/source anchor drift")
    _path_pins(reader, pr.get("input_pins"), "HASH_ONLY_EXTERNAL_INPUT_GATE_NO_GOLD_DECODE")
    _path_pins(reader, pr.get("code_pins"), "HASH_ONLY_PREREGISTERED_CODE_GATE")
    require({local(p) for p in pr["code_pins"]}.issuperset({Path(__file__).parent / name for name in
        ("run_source_id_decimal_v1.py", "source_id_contract_v1.py", "source_decimal_contract_v1.py")}), "new contract executing code pins missing")
    from run_source_id_decimal_v1 import POLICY, TRANSPORT_POLICY
    require(pr.get("policy") == POLICY and pr.get("transport") == TRANSPORT_POLICY, "pinned runner policy/transport drift")
    frozen = pr.get("frozen_package_pins")
    require(isinstance(frozen, dict) and len(frozen) == 95, "exact frozen95 package pins required")
    _verify_pins(reader, FROZEN_ROOT, frozen, "HASH_ONLY_FROZEN95_GATE")
    transport = reader.read(suite / "transport_verification.json", "PINNED_ALL300_TRANSPORT_VERIFICATION_GATE")
    require(transport.get("terminal_count") == 300 and transport.get("local_JSON_body_hash_verified") is True
        and isinstance(transport.get("actual_model_version"), str)
        and transport["actual_model_version"] == lock.get("actual_model_version"), "all300 pinned transport verification missing")
    data = reader.read(suite / "prepared.json", "POST_JOINT_LOCK_NEW_PREPARED_INPUTS")
    require(set(data.get("datasets", {})) == set(DATASETS), "prepared dataset matrix drift")
    for ds in DATASETS:
        qs = data["datasets"][ds].get("questions")
        require(isinstance(qs, list) and len(qs) == 50 and len({q.get("qa_id") for q in qs}) == 50
            and all(set(q) == {"qa_id", "question"} for q in qs), "prepared 50 question projection/order required")
    rows = reader.read(suite / "terminal_outcomes.jsonl", "POST_JOINT_LOCK_ACTUAL_NEW_TERMINALS", True)
    expected = [item for arm in ARMS for item in _matrix(data, arm)]
    require(len(rows) == len(expected) == 300 and all(all(row.get(k) == v for k, v in item.items())
        for row, item in zip(rows, expected)), "300 terminal matrix order/identity drift")
    for arm in ARMS:
        folder = suite / arm
        alock = reader.read(folder / "prediction_lock.json", "ARM150_LOCK_GATE")
        require(alock.get("PREDICTIONS_LOCKED") is True and alock.get("qa_count") == 150 and alock.get("arm") == arm
            and alock.get("Gold_content_reads") == 0 and alock.get("suite_sha256") == lock["prepared_lock_sha256"]
            and alock.get("actual_model_version") == lock["actual_model_version"], "arm150 lock/model/input drift")
        _verify_pins(reader, folder, alock.get("artifact_pins"), required=("terminal_outcomes.jsonl", "access_log.json"))
        _verify_pins(reader, suite / "transport", alock.get("shared_transport_prefix_pins"), "HASH_ONLY_SHARED_TRANSPORT_PREFIX_GATE")
        access = reader.read(folder / "access_log.json", "ARM_NO_GOLD_ACCESS_GATE")
        require(access.get("Gold_content_reads") == 0 and access.get("denied_events") == [], "generation isolation failed")
        armrows = reader.read(folder / "terminal_outcomes.jsonl", "POST_JOINT_LOCK_ACTUAL_ARM_TERMINALS", True)
        paired = [r for r in rows if r["arm"] == arm]
        require(armrows == paired, "arm/joint terminal content drift")
        for row, item in zip(paired, _matrix(data, arm)):
            case = data["datasets"][item["dataset"]]["cases"][item["qa_id"]]
            require(row.get("question") == case["question"] and row.get("request_sha256") == case["request_sha256"][arm]
                and row.get("context_sha256") == case["prepared"]["context_sha256"], "answer/input question or request drift")
            require(row == reader.read(folder / "checkpoints" / (item["record_id"] + ".json"), "POST_JOINT_LOCK_CHECKPOINT_PARITY"),
                    "checkpoint/joint terminal drift")
            terminal = reader.read(suite / "transport/records" / item["record_id"] / "terminal.json", "POST_JOINT_LOCK_RAW_TERMINAL_PARITY")
            require(terminal == row.get("transport_result") and terminal.get("record_id") == item["record_id"]
                and terminal.get("request_sha256") == row["request_sha256"], "transport/application identity drift")
            _verify_terminal_parity(item, case, terminal, row)
    return lock, data, rows, transport


def _policy(reader):
    raw = reader.raw(POLICY_RECEIPT, "POST_JOINT_LOCK_EXPLICIT_HUMAN_SOURCE_POLICY_METADATA_ONLY")
    require(sha_bytes(raw) == POLICY_RECEIPT_SHA256, "human policy receipt hash drift")
    reader.reads[-1]["decoded"] = True
    decision = strict_json(raw.decode("utf8"))
    require(decision.get("status") == "EXPLICIT_HUMAN_SOURCE_CONTRACT_DECISION"
        and decision.get("authority") == "HUMAN_USER_EXPLICIT_REPLY"
        and decision.get("policy") == "STRICT_LITERAL_NOTE_SOURCE" and decision.get("applies_to") == ["ACB_H1_028"]
        and isinstance(decision.get("user_choice_exact"), str) and bool(decision["user_choice_exact"].strip())
        and isinstance(decision.get("required_source_satisfaction"), str) and bool(decision["required_source_satisfaction"].strip()),
        "explicit human source policy receipt required")
    return {"policy": decision["policy"], "applies_to": decision["applies_to"], "receipt_sha256": POLICY_RECEIPT_SHA256,
        "decision": decision, "evaluation_only": True, "inference_prompt_changed": False,
        "general_rule": "EXPLICIT_QUESTION_SOURCE_REQUIREMENT_MUST_BE_SATISFIED; NO_ABSOLUTE_VALUE_EXPENSE_REPAIR"}


def prepare_review(suite, old_packet, output):
    """Rebuild paired review packets using exact NEW terminals after the full gate."""
    suite, old_packet = Path(suite).resolve(), Path(old_packet).resolve()
    output = _new_output(output, suite, old_packet)
    reader = Reader()
    lock, data, outcomes, transport = _suite_gate(reader, suite)
    stops = []
    for arm in ARMS:
        for path in sorted((suite / arm / "stops").glob("*.json")):
            require(path.relative_to(suite).as_posix() in lock["artifact_pins"], "historical stop must be joint-lock pinned")
            stops.append({"arm": arm, "path": path.relative_to(suite).as_posix(),
                "record": reader.read(path, "POST_COMPLETE_GATE_PINNED_HISTORICAL_STOP_METADATA")})
    runtime_history = {"historical_stops": stops,
        "historical_denied_event_count": sum(len(s["record"].get("denied_events", [])) for s in stops),
        "final_arm_access_logs_verified_no_Gold_or_denied_events": True,
        "final_process_clean_log_is_not_claim_of_zero_all_time_denial_events": True,
        "historical_failures_preserved_not_reclassified_as_answer_quality": True}
    # No old packet, canonical Gold, policy receipt, or reference answer read above.
    old_raw = reader.raw(old_packet / "packet_lock.json", "POST_COMPLETE_GATE_HISTORICAL_PACKET_LOCK")
    require(sha_bytes(old_raw) == OLD_PACKET_LOCK_SHA256, "fixed historical packet lock hash drift")
    reader.reads[-1]["decoded"] = True
    old_lock = strict_json(old_raw.decode("utf-8-sig"))
    require(old_lock.get("PACKETS_LOCKED") is True and old_lock.get("qa_count") == 150
        and old_lock.get("terminal_count") == 300 and old_lock.get("generation_joint_lock_verified") is True
        and all(old_lock.get("integrity", {}).get(k) is True for k in INTEGRITY_KEYS), "historical source packet incomplete")
    _verify_pins(reader, old_packet, old_lock.get("artifact_pins"), required=("packets.jsonl", "source_index.jsonl"))
    originals = reader.read(old_packet / "packets.jsonl", "POST_COMPLETE_GATE_HISTORICAL_GOLD_SOURCE_INPUT_PACKETS", True)
    source_bytes = reader.raw(old_packet / "source_index.jsonl", "POST_COMPLETE_GATE_CANONICAL_SOURCE_REGISTRY_BYTE_COPY")
    policy = _policy(reader)
    questions = [(ds, q) for ds in DATASETS for q in data["datasets"][ds]["questions"]]
    require(len(originals) == 150 and [(p.get("dataset"), p.get("qa_id"), p.get("question")) for p in originals]
        == [(ds, q["qa_id"], q["question"]) for ds, q in questions], "historical question/input order drift")
    byanswer = {(r["dataset"], r["qa_id"], r["arm"]): r for r in outcomes}
    packets = []
    for original, (ds, q) in zip(originals, questions):
        case = data["datasets"][ds]["cases"][q["qa_id"]]
        require(original.get("source_catalog") == case["prepared"]["source_catalog"]
            and original.get("evidence_payload") == case["prepared"]["evidence_payload"], "historical/current input catalog or context drift")
        if "hits" in original: require(original["hits"] == case["hits"], "historical Top5 hit order drift")
        packet = deepcopy({key: value for key, value in original.items() if key != "answers"})
        packet.update(answers={arm: deepcopy(byanswer[ds, q["qa_id"], arm]) for arm in ARMS},
            source_requirement_policy=deepcopy(policy), evaluation_only=True,
            review_authority="AI_ASSISTED_PROVISIONAL_NOT_HUMAN_ACCEPTANCE",
            citation_attribution=ATTRIBUTION,
            backend_source_context_states=deepcopy(case["prepared"].get("source_context_states", {})),
            backend_context_is_not_user_prompt=True)
        packets.append(packet)
    require(sum(bool(p["gold_record"].get("calculation")) for p in packets) == 26,
            "exact frozen Gold calculation subset must contain26 postlock questions")
    output.mkdir(parents=True)
    _write(output / "packets.jsonl", packets, lines=True)
    _write(output / "source_index.jsonl", source_bytes, raw=True)
    _write(output / "source_policy.json", policy)
    _write(output / "runtime_execution_history.json", runtime_history)
    _write(output / "access_log.json", {"reads": reader.reads, "Gold_used_for_inference": False,
        "generation_joint_lock_verified": True, "new_api_calls": 0, "new_generation": False,
        "all_old_answers_replaced_by_exact_new_terminal_outcomes": True, "FPT_opened": False,
        "stage": "POST_VERIFIED_ALL300_SOURCE_ID_DECIMAL_GATE"})
    _write(output / "packet_lock.json", {"PACKETS_LOCKED": True, "qa_count": 150, "terminal_count": 300,
        "generation_joint_lock_verified": True, "source_id_decimal_contract": True,
        "created_at": datetime.now(timezone.utc).isoformat(), "integrity": {k: True for k in INTEGRITY_KEYS},
        "generation_prediction_lock_sha256": sha_bytes((suite / "prediction_lock.json").read_bytes()),
        "source_old_packet_lock_sha256": OLD_PACKET_LOCK_SHA256,
        "transport_verification_sha256": sha_bytes((suite / "transport_verification.json").read_bytes()),
        "human_source_policy_receipt_sha256": POLICY_RECEIPT_SHA256,
        **_evaluation_code_pins(), "human_review_accepted": False,
        "artifact_pins": _pins(output)})
    return {"status": "SOURCE_ID_DECIMAL_REVIEW_PACKETS_READY_AI_ASSISTED_PENDING", "qa_count": 150,
        "terminal_count": 300, "packet_lock_sha256": sha_bytes((output / "packet_lock.json").read_bytes())}


def _proposal(answer):
    raw = answer.get("raw_model_output")
    if isinstance(raw, str):
        try: return strict_json(raw)
        except (ValueError, TypeError, RecursionError): return None
    return raw if isinstance(raw, dict) else None


def structural_recheck(answer, catalog, arm=None):
    """Full catalog text, selected IDs, exact claim coverage; never entailment."""
    errors = []
    text, citations = answer.get("answer_text"), answer.get("citations")
    if answer["status"] == "ABSTAIN":
        return [] if text == "" and citations == [] and answer.get("claims", []) == [] else ["INVALID_ABSTENTION_CONTRACT"]
    if answer["status"] in OPERATIONAL or answer["status"] == "NEEDS_REVIEW" and not text.strip(): return []
    if not isinstance(citations, list): return ["INVALID_CITATIONS"]
    if not text.strip() or not citations: errors.append("ANSWER_REQUIRES_TEXT_AND_CITATIONS")
    actual_pairs = []
    for citation in citations:
        if not isinstance(citation, dict) or set(citation) != {"source_id", "quote", "claim_text"}:
            errors.append("INVALID_CITATION_FIELDS"); continue
        identity, quote, claim = (citation[k] for k in ("source_id", "quote", "claim_text"))
        source = catalog.get(identity) if isinstance(identity, str) else None
        if not isinstance(source, dict): errors.append("SOURCE_ID_NOT_IN_INPUT")
        elif quote != source.get("text"): errors.append("MATERIALIZED_QUOTE_NOT_FULL_EXACT_CATALOG_TEXT")
        if not isinstance(claim, str) or not claim.strip() or claim not in text: errors.append("CLAIM_NOT_EXACT_IN_ANSWER")
        actual_pairs.append((identity, claim))
    claims = answer.get("claims")
    claim_pairs = []
    if not isinstance(claims, list) or not claims: errors.append("CLAIMS_MISSING")
    else:
        claimtexts = []
        for claim in claims:
            if (not isinstance(claim, dict) or set(claim) != {"text", "source_ids"} or not isinstance(claim["text"], str)
                    or not claim["text"].strip() or not isinstance(claim["source_ids"], list) or not claim["source_ids"]):
                errors.append("INVALID_CLAIM_FIELDS"); continue
            claimtexts.append(claim["text"])
            if any(not isinstance(identity, str) or identity not in catalog for identity in claim["source_ids"]):
                errors.append("CLAIM_SOURCE_ID_NOT_IN_INPUT")
            if len(set(map(repr, claim["source_ids"]))) != len(claim["source_ids"]): errors.append("DUPLICATE_CLAIM_SOURCE_ID")
            claim_pairs.extend((identity, claim["text"]) for identity in claim["source_ids"])
        if "\n".join(claimtexts) != text: errors.append("FULL_ANSWER_CLAIM_COVERAGE_MISMATCH")
    if claim_pairs != actual_pairs: errors.append("CLAIMS_MATERIALIZED_CITATION_MEMBERSHIP_MISMATCH")
    raw = _proposal(answer)
    if not isinstance(raw, dict): errors.append("RAW_PROPOSAL_UNAVAILABLE_OR_INVALID")
    elif raw.get("status") == "ANSWER":
        expected_fields = {"status", "claims", "calculation"} if arm == "source_decimal" else {"status", "claims"}
        if set(raw) != expected_fields or arm == "source_decimal" and raw.get("calculation") is not None:
            errors.append("RAW_PROPOSAL_SCHEMA_MISMATCH")
        if raw.get("claims") != claims: errors.append("RAW_SELECTED_ID_CLAIM_MISMATCH")
    elif raw.get("status") == "CALCULATION":
        if arm != "source_decimal" or set(raw) != {"status", "claims", "calculation"} or raw.get("claims") != []:
            errors.append("RAW_PROPOSAL_SCHEMA_MISMATCH")
        calculation, trace = raw.get("calculation"), answer.get("calculation_trace")
        proposed = calculation.get("operands") if isinstance(calculation, dict) else None
        executed = trace.get("operands") if isinstance(trace, dict) else None
        if not isinstance(proposed, list) or not isinstance(executed, list): errors.append("CALCULATION_OPERAND_SELECTION_UNAVAILABLE")
        else:
            selected = [(r.get("role"), r.get("source_id")) for r in proposed if isinstance(r, dict)]
            materialized = [(r.get("role"), r.get("source_id")) for r in executed if isinstance(r, dict)]
            if selected != materialized or [r[1] for r in selected] != [r[0] for r in actual_pairs]:
                errors.append("RAW_OPERAND_MATERIALIZATION_ID_MISMATCH")
    else: errors.append("RAW_PROPOSAL_STATUS_MISMATCH")
    return sorted(set(errors))


def validate_annotations(packets, annotations, registries):
    require(isinstance(packets, list) and isinstance(annotations, list), "packet/annotation lists required")
    require(all(isinstance(p, dict) and isinstance(p.get("dataset"), str) and isinstance(p.get("qa_id"), str) for p in packets)
        and all(isinstance(a, dict) and all(isinstance(a.get(k), str) for k in ("dataset", "qa_id", "arm")) for a in annotations)
        and isinstance(registries, dict), "packet/annotation identity object schema required")
    keys = [(p.get("dataset"), p.get("qa_id")) for p in packets]
    require(len(keys) == len(set(keys)) == 150 and [d for d, q in keys] == [d for d in DATASETS for _ in range(50)],
            "complete150 packet matrix and dataset order required")
    expected = [(d, q, arm) for d, q in keys for arm in ARMS]
    actual = [(a.get("dataset"), a.get("qa_id"), a.get("arm")) for a in annotations]
    require(len(actual) == len(set(actual)) == 300 and actual == expected, "complete ordered300 annotation matrix required")
    rows = []
    for index, packet in enumerate(packets):
        catalog, registry = packet.get("source_catalog"), registries.get(packet["dataset"])
        require(isinstance(catalog, dict) and isinstance(registry, dict) and isinstance(packet.get("question"), str)
            and isinstance(packet.get("gold_record"), dict), "actual input/canonical registry/untouched Gold required")
        calc = packet.get("is_calculation")
        require(type(calc) is bool and calc == bool(packet["gold_record"].get("calculation")), "explicit exact frozen Gold calculation label required")
        category = packet.get("category", packet["gold_record"].get("category", "UNSPECIFIED"))
        require(isinstance(category, str) and bool(category), "category must be nonempty")
        require(isinstance(packet.get("answers"), dict) and set(packet["answers"]) == set(ARMS), "two NEW actual answer arms required")
        for offset, arm in enumerate(ARMS):
            annotation, answer = annotations[index * 2 + offset], packet["answers"][arm]
            require(isinstance(answer, dict) and isinstance(answer.get("status"), str) and answer.get("status") in TERMINAL
                and isinstance(answer.get("answer_text"), str), "actual terminal status/text missing")
            require(all(isinstance(annotation.get(k), str) for k in ("verdict", "input_support", "citation_support", "required_source_satisfaction"))
                and annotation.get("verdict") in VERDICTS and annotation.get("input_support") in SUPPORT
                and annotation.get("citation_support") in SUPPORT and annotation.get("required_source_satisfaction") in SUPPORT,
                "invalid verdict/support/required-source taxonomy")
            require(annotation.get("authority") == "AI_ASSISTED_PROVISIONAL" and "human_verdict" in annotation
                and annotation["human_verdict"] is None, "human authority must remain provisional/pending")
            require(isinstance(annotation.get("rationale"), str) and bool(annotation["rationale"].strip()), "manual rationale required")
            errors = annotation.get("error_types")
            require(isinstance(errors, list) and all(isinstance(e, str) and re.fullmatch(r"[a-z][a-z0-9_]*", e) for e in errors)
                and len(set(errors)) == len(errors), "error_types must be unique lower snake case")
            require(not any(k in annotation for k in ("used_evidence_labels", "model_used_evidence", "selected_plan_citations", "citations")), "invented model evidence/citations forbidden")
            refs, inputs, citations = [annotation.get(k) for k in ("source_refs", "input_refs", "citation_refs")]
            require(all(isinstance(values, list) for values in (refs, inputs, citations)), "explicit source/input/citation ref lists required")
            if annotation["verdict"] in ANSWERED:
                require(bool(refs) and bool(answer["answer_text"].strip()), "semantic content verdict requires canonical refs and visible actual text")
            for ref in refs: canonical_ref(ref, registry)
            proofs = [input_ref(ref, catalog, registry) for ref in inputs]
            require(annotation["input_support"] not in {"COMPLETE", "PARTIAL", "CONTRADICTS"} or bool(proofs), "input support needs exact actual-input refs")
            require(annotation["required_source_satisfaction"] not in {"COMPLETE", "PARTIAL", "CONTRADICTS"} or bool(proofs),
                    "required-source satisfaction needs actual-input refs")
            policy = packet.get("source_requirement_policy") or {}
            if packet["qa_id"] in policy.get("applies_to", []):
                require(annotation["required_source_satisfaction"] != "NOT_APPLICABLE", "explicit human required-source policy cannot be N/A")
            actual_refs = [citation_ref(ref, answer, catalog) for ref in citations]
            require(len({ref["citation_index"] for ref in citations}) == len(citations), "duplicate actual citation review index")
            if annotation["citation_support"] == "COMPLETE":
                require(bool(actual_refs) and isinstance(answer.get("citations"), list)
                    and len(citations) == len(answer["citations"]), "complete citation semantic support requires review of every actual citation")
            if not actual_refs:
                allowed = {"NONE", "NOT_APPLICABLE"} if annotation["verdict"] in {"ABSTAIN", "OPERATIONAL_ERROR", "REVIEW_REQUIRED"} else {"NONE", "UNRESOLVED"}
                require(annotation["citation_support"] in allowed, "citation support cannot be assigned without actual refs")
            else: require(annotation["citation_support"] != "NOT_APPLICABLE", "actual citation support cannot be N/A")
            blocked = answer["status"] == "NEEDS_REVIEW" and not answer["answer_text"].strip()
            operational = answer["status"] in OPERATIONAL or answer["status"] == "CITATION_INVALID_DRAFT" and not answer["answer_text"].strip()
            require(not blocked or annotation["verdict"] == "REVIEW_REQUIRED", "empty backend blocked output must remain REVIEW_REQUIRED")
            require(annotation["verdict"] != "REVIEW_REQUIRED" or answer["status"] == "NEEDS_REVIEW", "REVIEW_REQUIRED requires actual backend blocked status")
            require(not operational or annotation["verdict"] == "OPERATIONAL_ERROR", "empty schema/API terminal must remain operational")
            require(annotation["verdict"] != "OPERATIONAL_ERROR" or operational, "semantic draft/backend review cannot become API failure")
            require(answer["status"] != "ABSTAIN" or annotation["verdict"] in {"ABSTAIN", "UNRESOLVED_REVIEW"}, "explicit abstention cannot become answered")
            require(annotation["verdict"] != "ABSTAIN" or answer["status"] == "ABSTAIN", "backend/schema failure is not model abstention")
            calc_review = annotation.get("calculation_review", {})
            require(isinstance(calc_review, dict) and set(calc_review).issubset(CALC_AXES)
                and all(value in CALC_JUDGMENTS for value in calc_review.values()), "invalid manual calculation axes")
            row = deepcopy(annotation)
            row.update(category=category, is_calculation=calc, actual_answer=deepcopy(answer),
                verified_input_proofs=proofs, verified_actual_citations=actual_refs,
                compiler_structural_errors=structural_recheck(answer, catalog, arm),
                citation_attribution=ATTRIBUTION, input_proof_is_not_model_usage=True,
                calculation_review={axis: calc_review.get(axis, "UNRESOLVED") for axis in CALC_AXES},
                source_requirement_policy=deepcopy(packet.get("source_requirement_policy")))
            rows.append(row)
    return rows


def _backend(rows):
    traces = [r["actual_answer"].get("calculation_trace") for r in rows]
    traces = [t for t in traces if isinstance(t, dict)]
    proposals = sum((_proposal(r["actual_answer"]) or {}).get("status") == "CALCULATION" for r in rows)
    states = {axis: Counter() for axis in ("unit", "period", "scope")}
    for trace in traces:
        for operand in trace.get("operands", []):
            if isinstance(operand, dict):
                for axis in states: states[axis][(operand.get(axis) or {}).get("status", "UNKNOWN")] += 1
    executed = [t for t in traces if t.get("result") is not None and str(t.get("arithmetic_status", "")).startswith("ARITHMETIC_VERIFIED")]
    return {"proposed_route_count": proposals, "trace_count": len(traces), "executed_count": len(executed),
        "not_executed_count": len(traces) - len(executed),
        "arithmetic_status_counts": dict(Counter(t.get("arithmetic_status", "UNKNOWN") for t in traces)),
        "operation_counts": dict(Counter(t.get("operation", "UNKNOWN") for t in traces)),
        "error_counts": dict(Counter(str(e.get("code", "UNKNOWN")) if isinstance(e, dict) else str(e) for t in traces for e in t.get("errors", []))),
        "operand_source_state_counts": {axis: dict(counts) for axis, counts in states.items()},
        "all_operand_unit_period_scope_verified_count": sum(bool(t.get("operands")) and all(
            isinstance(o, dict) and all((o.get(axis) or {}).get("status") == "VERIFIED" for axis in states)
            for o in t["operands"]) for t in traces),
        "manual_calculation_axis_counts": {axis: dict(Counter(r["calculation_review"][axis] for r in rows if r["is_calculation"] or r["actual_answer"].get("calculation_trace") is not None)) for axis in CALC_AXES},
        "arithmetic_does_not_establish_semantic_correctness": True,
        "unknown_source_metadata_does_not_override_manual_verdict": True}


def _metrics(rows, arm, **group):
    counts = Counter(r["verdict"] for r in rows); n = len(rows)
    potential = [r for r in rows if r["actual_answer"]["answer_text"].strip() and r["verdict"] not in {"ABSTAIN", "OPERATIONAL_ERROR"}]
    unknown = sum(r["verdict"] in {"UNRESOLVED_REVIEW", "REVIEW_REQUIRED"} for r in potential)
    answered, known, correct = len(potential), sum(counts[v] for v in ANSWERED), counts["CORRECT"]
    structurals = Counter(); validation_errors = Counter(); invalid_answers = 0
    for row in rows:
        a = row["actual_answer"]; validation = a.get("citation_validation")
        state = "invalid" if row["compiler_structural_errors"] else "unchecked" if not isinstance(validation, dict) or type(validation.get("valid")) is not bool else "valid" if validation["valid"] else "invalid"
        structurals[state] += 1
        validation_errors.update(row["compiler_structural_errors"])
        if isinstance(validation, dict): validation_errors.update(str(e.get("code", "UNKNOWN")) if isinstance(e, dict) else str(e) for e in validation.get("errors", []))
        invalid_answers += bool(a["answer_text"].strip()) and a["status"] != "ABSTAIN" and state != "valid"
    calculations = [r for r in rows if r["is_calculation"]]
    calc_correct = sum(r["verdict"] == "CORRECT" for r in calculations)
    correct_required = sum(r["verdict"] == "CORRECT" and r["input_support"] == "COMPLETE"
        and r["required_source_satisfaction"] in {"COMPLETE", "NOT_APPLICABLE"} for r in rows)
    citation_structural = sum(r["verdict"] == "CORRECT" and r["citation_support"] == "COMPLETE"
        and not r["compiler_structural_errors"] and isinstance(r["actual_answer"].get("citation_validation"), dict)
        and r["actual_answer"]["citation_validation"].get("valid") is True for r in rows)
    return {**group, "arm": arm, "qa_count": n, "verdict_counts": {v: counts[v] for v in sorted(VERDICTS)},
        "content_correct": correct, "content_correct_fraction_all_qa": correct / n if n else None,
        "correct_with_complete_input": sum(r["verdict"] == "CORRECT" and r["input_support"] == "COMPLETE" for r in rows),
        "correct_with_required_input": correct_required,
        "correct_with_actual_citation_and_structure": citation_structural,
        "correct_with_complete_actual_citation": sum(r["verdict"] == "CORRECT" and r["citation_support"] == "COMPLETE" for r in rows),
        "answered_coverage_count": answered, "answered_coverage_fraction": answered / n if n else None,
        "answered_known_verdict_count": known, "unresolved_answered_count": unknown,
        "answered_coverage_basis": "POTENTIAL_INCLUDES_UNRESOLVED_NONEMPTY" if unknown else "REVIEW_RESOLVED_EXACT",
        "answered_coverage_exact_count": None if unknown else answered,
        "answered_coverage_exact_fraction": answered / n if n and not unknown else None,
        "answered_coverage_lower_bound_count": known, "answered_coverage_upper_bound_count": answered,
        "answered_coverage_lower_bound_fraction": known / n if n else None,
        "answered_coverage_upper_bound_fraction": answered / n if n else None,
        "selective_accuracy": correct / answered if answered and not unknown else None,
        "selective_accuracy_lower_bound": correct / answered if answered else None,
        "selective_accuracy_upper_bound": (correct + unknown) / answered if answered else None,
        "partial": counts["PARTIAL"], "incorrect_assertions": counts["INCORRECT"], "abstentions": counts["ABSTAIN"],
        "review_required": counts["REVIEW_REQUIRED"], "operational_errors": counts["OPERATIONAL_ERROR"], "unresolved": counts["UNRESOLVED_REVIEW"],
        "unresolved_support_count": sum(any(r[k] == "UNRESOLVED" for k in ("input_support", "citation_support", "required_source_satisfaction")) for r in rows),
        "input_support_counts": dict(Counter(r["input_support"] for r in rows)),
        "actual_citation_support_counts": dict(Counter(r["citation_support"] for r in rows)),
        "required_source_satisfaction_counts": dict(Counter(r["required_source_satisfaction"] for r in rows)),
        "error_type_counts": dict(Counter(e for r in rows for e in r["error_types"])),
        "api_error_counts": dict(Counter(r["actual_answer"].get("error_type") or r["actual_answer"]["status"] for r in rows if r["verdict"] == "OPERATIONAL_ERROR")),
        "operational_status_counts": dict(Counter(r["actual_answer"]["status"] for r in rows if r["verdict"] == "OPERATIONAL_ERROR")),
        "operational_observations": _observations(rows), "structural_valid": structurals["valid"],
        "structural_invalid": structurals["invalid"], "structural_unchecked": structurals["unchecked"],
        "structural_error_counts": dict(validation_errors), "candidate_answers_without_valid_structure": invalid_answers,
        "calculation_gold_subset": {"qa_count": len(calculations), "content_correct": calc_correct,
            "answer_accuracy": calc_correct / len(calculations) if calculations else None,
            "verdict_counts": dict(Counter(r["verdict"] for r in calculations)), "Gold_label_used_only_postlock": True,
            "backend_calculation": _backend(calculations)}, "backend_calculation": _backend(rows)}


def summarize(rows):
    return {"qa_count": len(rows) // 2, "annotation_count": len(rows),
        "overall": [_metrics([r for r in rows if r["arm"] == a], a) for a in ARMS],
        "per_document": [_metrics([r for r in rows if r["dataset"] == d and r["arm"] == a], a, dataset=d) for d in DATASETS for a in ARMS],
        "per_category": [_metrics([r for r in rows if r["category"] == c and r["arm"] == a], a, category=c) for c in sorted({r["category"] for r in rows}) for a in ARMS],
        "authority": "AI_ASSISTED_PROVISIONAL", "human_review_accepted": False, "service_promotion_approved": False,
        "citation_attribution": ATTRIBUTION, "materialization_is_not_model_verbatim_quote_or_entailment": True}


def comparison_gate(summary, integrity=None):
    integrity = integrity or {}; comparisons = []
    for ds in (*DATASETS, "ALL"):
        rows = summary["overall"] if ds == "ALL" else [r for r in summary["per_document"] if r["dataset"] == ds]
        arms = {r["arm"]: r for r in rows}; require(set(arms) == set(ARMS), "comparison arm matrix incomplete")
        a, b = arms[ARMS[0]], arms[ARMS[1]]
        delta = {"dataset": ds, "content_correct_delta": b["content_correct"] - a["content_correct"],
            "correct_with_required_input_delta": b["correct_with_required_input"] - a["correct_with_required_input"],
            "correct_with_input_delta": b["correct_with_complete_input"] - a["correct_with_complete_input"],
            "incorrect_assertions_delta": b["incorrect_assertions"] - a["incorrect_assertions"],
            "answered_coverage_delta": b["answered_coverage_count"] - a["answered_coverage_count"],
            "candidate_answers_without_valid_structure": b["candidate_answers_without_valid_structure"]}
        delta["passes"] = (delta["content_correct_delta"] >= 0 and delta["correct_with_required_input_delta"] >= 0
            and delta["incorrect_assertions_delta"] <= 0 and delta["answered_coverage_delta"] >= 0
            and delta["candidate_answers_without_valid_structure"] == 0)
        comparisons.append(delta)
    complete = summary["qa_count"] == 150 and summary["annotation_count"] == 300 and len(summary["per_document"]) == 6 and all(r["qa_count"] == 50 for r in summary["per_document"])
    pending = not complete or not all(integrity.get(k) is True for k in INTEGRITY_KEYS) or any(
        r["unresolved"] or r["review_required"] or r["unresolved_support_count"] for r in summary["overall"])
    status = "FAIL_INTEGRITY" if any(integrity.get(k) is False for k in INTEGRITY_KEYS) else "PENDING_INTEGRITY_OR_REVIEW" if pending else "PASS_PROVISIONAL_RESEARCH_ONLY" if all(r["passes"] for r in comparisons) else "FAIL_QUALITY_OR_SAFETY"
    return {"quality_gate": status, "complete_300_matrix": complete, "integrity": {k: integrity.get(k) for k in INTEGRITY_KEYS},
        "comparison": "STAGE_A_SOURCE_ID_TO_STAGE_B_SOURCE_DECIMAL", "per_document": comparisons[:-1], "overall": comparisons[-1],
        "human_review_accepted": False, "human_review_status": "PENDING", "service_promotion_approved": False,
        "rule": "NO_CONTENT_OR_REQUIRED_INPUT_CORRECT_DECREASE_NO_INCORRECT_INCREASE_NO_COVERAGE_DECREASE_EACH_DOCUMENT_AND_TOTAL_ZERO_INVALID_CANDIDATE_ANSWERS"}


def render_html(packets, rows, summary):
    parts = ['<!doctype html><html lang="vi"><meta charset="utf-8"><title>150 câu hỏi · source-ID và Decimal</title>',
        '<style>body{font:15px system-ui;margin:24px;color:#172231}table{border-collapse:collapse;width:100%}th,td{border:1px solid #bdc9d5;padding:12px;vertical-align:top}pre{white-space:pre-wrap;overflow-wrap:anywhere}th{background:#edf3f7}td{width:38%}td:first-child{width:24%}</style>',
        '<h1>300 đáp án thực tế · Giai đoạn A và Giai đoạn B</h1><p>AI hỗ trợ, chờ nghiệm thu con người. Chỉ dùng đánh giá sau khóa; Gold/ngữ cảnh bảng có thể xem tại đây, không thuộc production copilot.</p>',
        '<p>Citation: APPLICATION_MATERIALIZED_FROM_MODEL_SELECTED_IDS — backend lấy toàn bộ nguồn theo ID model chọn; không phải quote do model chép, không tự chứng minh đúng nghĩa.</p>',
        '<details><summary>Tổng hợp và gate</summary><pre>' + escape(json.dumps(summary, ensure_ascii=False, indent=2)) + '</pre></details>',
        '<table><thead><tr><th>Câu hỏi và Gold (evaluation only)</th><th>Giai đoạn A · source-ID</th><th>Giai đoạn B · source-ID + Decimal</th></tr></thead><tbody>']
    for index, packet in enumerate(packets):
        source_fields = {k: packet[k] for k in ("gold_record", "canonical_gold_sources", "gold_table_source_context", "source_requirement_policy", "source_catalog", "evidence_payload") if k in packet}
        parts.append('<tr><td><b>' + escape(packet["dataset"] + " / " + packet["qa_id"]) + '</b><pre>' + escape(packet["question"]) + '</pre><details><summary>Gold, nguồn input và ngữ cảnh đánh giá</summary><pre>' + escape(json.dumps(source_fields, ensure_ascii=False, indent=2)) + '</pre></details></td>')
        for offset, arm in enumerate(ARMS):
            row = rows[index * 2 + offset]; answer = packet["answers"][arm]
            details = {"actual_answer_and_backend_trace": answer, **{k: row[k] for k in ("source_refs", "input_refs", "citation_refs", "error_types", "compiler_structural_errors", "calculation_review")}}
            parts.append('<td><pre>' + escape(answer["answer_text"]) + '</pre><b>' + escape(row["verdict"]) + '</b><p>' + escape(row["rationale"]) + '</p><p>Input: ' + escape(row["input_support"]) + ' · Nguồn bắt buộc: ' + escape(row["required_source_satisfaction"]) + ' · Citation thực tế: ' + escape(row["citation_support"]) + '</p><details><summary>Đáp án, proposal, nguồn và trace thực tế</summary><pre>' + escape(json.dumps(details, ensure_ascii=False, indent=2)) + '</pre></details></td>')
        parts.append('</tr>')
    return ''.join(parts) + '</tbody></table></html>'


def compile_review(review, annotations, output):
    """Validate all300 supplied manual AI annotations; never compute correctness."""
    review, annotations = Path(review).resolve(), Path(annotations).resolve()
    output = _new_output(output, review, annotations)
    reader = Reader(); lock = reader.read(review / "packet_lock.json", "PACKET_LOCK_GATE_ONLY")
    require(lock.get("PACKETS_LOCKED") is True and lock.get("qa_count") == 150 and lock.get("terminal_count") == 300
        and lock.get("generation_joint_lock_verified") is True and lock.get("source_id_decimal_contract") is True,
        "verified all300 new-contract packet lock required before evaluation reads")
    _verify_evaluation_code(reader, lock)
    _verify_pins(reader, review, lock.get("artifact_pins"), required=("packets.jsonl", "source_index.jsonl"))
    packets = reader.read(review / "packets.jsonl", "POST_VERIFIED_PACKET_LOCK_GOLD_AND_NEW_ACTUAL_ANSWERS", True)
    sources = reader.read(review / "source_index.jsonl", "POST_VERIFIED_PACKET_LOCK_CANONICAL_SOURCES", True)
    runtime_history = reader.read(review / "runtime_execution_history.json", "POST_VERIFIED_PACKET_LOCK_RUNTIME_METADATA") if "runtime_execution_history.json" in lock["artifact_pins"] else {
        "historical_execution_metadata": "NOT_PRESENT_IN_PACKET", "no_claim_of_zero_all_time_denial_events": True}
    registries = {ds: {} for ds in DATASETS}
    for row in sources:
        require(row.get("dataset") in registries and isinstance(row.get("source_unit_id"), str)
            and row["source_unit_id"] not in registries[row["dataset"]], "canonical source matrix/duplicate drift")
        registries[row["dataset"]][row["source_unit_id"]] = row
    files = sorted(annotations.glob("*.jsonl")) if annotations.is_dir() else [annotations]
    require(bool(files), "manual annotation files missing")
    manual = [r for path in files for r in reader.read(path, "POSTLOCK_MANUAL_AI_ASSISTED_PROVISIONAL_ANNOTATIONS", True)]
    validated = validate_annotations(packets, manual, registries); summary = summarize(validated)
    summary.update(status="SOURCE_ID_DECIMAL_AI_ASSISTED_PROVISIONAL_REVIEW_COMPLETE_HUMAN_PENDING", new_api_calls=0,
        actual_citation_and_input_support_are_distinct_axes=True,
        comparison_gate=comparison_gate(summary, lock.get("integrity")),
        runtime_execution_history=runtime_history,
        limitations=["DEV đã biết Gold; không phải held-out hoặc controlled same-time attribution.",
            "Verdict do reviewer cung cấp; ID/quote/materialization không tự chứng minh semantic correctness.",
            "Arithmetic verified không chứng minh chỉ tiêu/kỳ/phạm vi/đơn vị/nguồn bắt buộc đúng.",
            "Missing usage/model metadata giữ unknown, không thay bằng 0; backend context unresolved không tự thay verdict.",
            "Human pending; không promote service, freeze ứng viên hoặc mở FPT."],
        warnings={"missing_manual_calculation_axis_annotations": sum(not r.get("calculation_review") for r in manual),
                  "missing_usage_is_unknown_not_zero": True, "no_automatic_semantic_judgment": True})
    output.mkdir(parents=True)
    _write(output / "annotations.jsonl", validated, lines=True)
    _write(output / "summary.json", summary)
    _write(output / "query_answer_verdict.html", render_html(packets, validated, summary), text=True)
    _write(output / "access_log.json", {"reads": reader.reads, "new_api_calls": 0, "new_generation": False,
        "stage": "POST_VERIFIED_300_SOURCE_ID_DECIMAL_PACKET_LOCK_EVALUATION_ONLY", "old_Gold_predictions_mutated": False})
    _write(output / "review_lock.json", {"status": summary["status"], "qa_count": 150, "annotation_count": 300,
        "created_at": datetime.now(timezone.utc).isoformat(), "source_packet_lock_sha256": sha_bytes((review / "packet_lock.json").read_bytes()),
        **_evaluation_code_pins(), "authority": "AI_ASSISTED_PROVISIONAL",
        "human_verdict": None, "human_review_accepted": False, "artifact_pins": _pins(output)})
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare"); p.add_argument("--suite", required=True); p.add_argument("--old-packet", required=True); p.add_argument("--output", required=True)
    p = sub.add_parser("compile"); p.add_argument("--review", required=True); p.add_argument("--annotations", required=True); p.add_argument("--output", required=True)
    args = parser.parse_args()
    result = prepare_review(args.suite, args.old_packet, args.output) if args.command == "prepare" else compile_review(args.review, args.annotations, args.output)
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__": main()
