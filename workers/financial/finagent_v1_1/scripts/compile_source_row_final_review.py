"""Compile post-lock, model-assisted source reviews without changing predictions."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unicodedata


OWN = Path(__file__).resolve().parents[1]
DATASETS = ("sawaco_dev", "acb_dev2")
ARMS = ("control", "row_description")
CLASSIFICATION = "MODEL_ASSISTED_PROVISIONAL"
BACKEND_LOCK = "c198fb559634dac365ef8caf92e9e1f077369876b253105c53b647d985b0825c"
VERDICTS = {"CORRECT_SUPPORTED", "PARTIAL", "INCORRECT", "ABSTAINED", "API_FAILURE",
            "PARSE_FAILURE", "EMPTY", "NEEDS_HUMAN_REVIEW"}
AXES = ("content_correct", "source_supported", "period_correct", "unit_correct",
        "scope_basis_sign_correct", "calculation_supported", "wrong_assertion")
ANNOTATION_FIELDS = {"review_id", "verdict", *AXES, "reason_codes", "rationale",
                     "source_witnesses", "review_classification", "human_verdict"}


def require(condition, message):
    if not condition:
        raise ValueError("BLOCKED_FINAL_REVIEW: " + message)


def digest(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def read_jsonl(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def write_json(path, value):
    with Path(path).open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, allow_nan=False, indent=2)
        handle.write("\n")


def write_jsonl(path, rows):
    with Path(path).open("x", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")


def local_path(value):
    value = str(value).replace("\\", "/")
    if os.name == "nt" and re.match(r"^/mnt/[a-zA-Z]/", value):
        value = value[5] + ":/" + value[7:]
    elif os.name != "nt" and re.match(r"^[a-zA-Z]:/", value):
        value = "/mnt/" + value[0].lower() + value[2:]
    return Path(value).resolve()


def subset_pins(root, pins):
    """Verify the sealed subset; evaluation is an explicitly later addendum."""
    root = Path(root).resolve()
    require(isinstance(pins, dict) and pins, "empty artifact pins")
    for name, pin in pins.items():
        require(isinstance(name, str) and not Path(name).is_absolute() and "\\" not in name,
                "noncanonical relative artifact path")
        target = (root / name).resolve()
        require(target != root and target.is_relative_to(root), "artifact escapes its sealed root")
        require(isinstance(pin, dict) and target.is_file(), "missing pinned artifact: " + name)
        require(target.stat().st_size == pin.get("size_bytes") and digest(target) == pin.get("sha256"),
                "artifact drift: " + name)


def verify_inputs(generation):
    generation = Path(generation).resolve()
    lock_path = generation / "prediction_lock.json"
    lock = read_json(lock_path)
    lock_sha = digest(lock_path)
    require(lock.get("PREDICTIONS_LOCKED") is True and lock.get("qa_count") == 200
            and lock.get("terminal_outcomes") == 200 and lock.get("gold_reads_before_lock") == 0
            and lock.get("backend_lock_sha256") == BACKEND_LOCK, "joint lock not accepted")
    require(not (generation / "failure.json").exists() and not (generation / "preflight.json").exists(),
            "failed or preflight attempt")
    prereg_path, access_path = generation / "preregistration.json", generation / "access_log.json"
    require(digest(prereg_path) == lock.get("preregistration_sha256")
            and digest(access_path) == lock.get("access_log_sha256"), "generation metadata drift")
    prereg, access = read_json(prereg_path), read_json(access_path)
    require(access.get("gold_content_reads") == 0 and access.get("denied_events") == [],
            "generation isolation failed")
    subset_pins(generation, lock.get("attempt_artifacts"))
    external_pins = {}
    for kind in ("input_pins", "implementation_pins"):
        pins = prereg.get(kind)
        require(isinstance(pins, dict) and pins, "missing " + kind)
        for name, sha in pins.items():
            target = local_path(name)
            require(digest(target) == sha, "registered dependency drift")
            external_pins[str(target)] = sha
    evaluation = generation / "evaluation"
    manifest_path = evaluation / "report_manifest.json"
    manifest = read_json(manifest_path)
    require(manifest.get("prediction_lock_sha256") == lock_sha, "evaluation refers to another lock")
    subset_pins(evaluation, manifest.get("files"))
    required = {"blinded_review_packets.jsonl", "review_mapping.jsonl", "summary.json",
                "evaluation_access_log.json", "report.md"}
    require(required.issubset(manifest["files"]), "evaluation review files not sealed")
    summary = read_json(evaluation / "summary.json")
    require(summary.get("prediction_lock_sha256") == lock_sha and summary.get("qa_outcomes") == 200,
            "evaluation outcome count or lock mismatch")
    pins = {str(lock_path): lock_sha, str(prereg_path): digest(prereg_path),
            str(access_path): digest(access_path), str(manifest_path): digest(manifest_path), **external_pins}
    pins.update({str(generation / name): pin["sha256"] for name, pin in lock["attempt_artifacts"].items()})
    pins.update({str(evaluation / name): pin["sha256"] for name, pin in manifest["files"].items()})
    return {"lock": lock, "preregistration": prereg, "evaluation": evaluation, "input_pins": pins}


def load_terminal_classifier(prereg):
    # Execute the already pinned evaluator helper and frozen detector, never a new rubric proxy.
    cache = OWN / ".runtime_cache"
    cache.mkdir(exist_ok=True)
    sys.dont_write_bytecode = True
    sys.pycache_prefix = tempfile.mkdtemp(prefix="final_review_", dir=cache)
    sys.path.insert(0, str(OWN / "scripts"))
    sys.path.insert(0, str(OWN / "src"))
    paths = {}
    for kind in ("input_pins", "implementation_pins"):
        for name, sha in prereg[kind].items():
            path = local_path(name)
            require(path not in paths or paths[path] == sha, "conflicting outcome classification pins")
            paths[path] = sha
    evaluator_path = OWN / "scripts/evaluate_source_row_verbalization.py"
    detector_path = OWN.parent / "finagent_final/src/finagent/evaluation/answer.py"
    modules = []
    for name, path in (("final_review_outcome_source", evaluator_path), ("final_review_frozen_detector", detector_path)):
        require(path in paths and digest(path) == paths[path], "outcome classification source not pinned")
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        modules.append(module)
    evaluator, frozen = modules
    return lambda answer: evaluator.outcome(answer, frozen.is_abstention)


def unique(rows, key, label):
    require(isinstance(rows, list) and all(isinstance(row, dict) and isinstance(row.get(key), str)
            and row[key] for row in rows), "invalid " + label)
    result = {row[key]: row for row in rows}
    require(len(result) == len(rows), "duplicate " + label)
    return result


def normalize_quote(text):
    return " ".join(unicodedata.normalize("NFKC", str(text or "")).split())


def source_texts(witness):
    values = []
    for record in (witness.get("candidate") or {}, witness.get("allowed_evidence") or {},
                   witness.get("source_record") or {}):
        for key in ("text", "raw_text", "content", "selector_text", "markdown", "value"):
            if record.get(key) is not None:
                values.append(normalize_quote(record[key]))
    return values


def validate_annotation(annotation, packet, terminal):
    require(set(annotation) == ANNOTATION_FIELDS, "annotation field/schema mismatch")
    require(annotation["review_id"] == packet["review_id"] and annotation["verdict"] in VERDICTS,
            "annotation identity/verdict invalid")
    require(annotation["review_classification"] == CLASSIFICATION and annotation["human_verdict"] is None,
            "assistant annotation cannot impersonate human review")
    for axis in AXES:
        require(annotation[axis] is None or type(annotation[axis]) is bool, "axis must be boolean or null")
    codes = annotation["reason_codes"]
    require(isinstance(codes, list) and all(isinstance(code, str) and code for code in codes)
            and len(set(codes)) == len(codes), "reason codes invalid")
    require(isinstance(annotation["rationale"], str) and bool(annotation["rationale"].strip()),
            "missing review rationale")
    verdict = annotation["verdict"]
    if terminal != "ANSWERED":
        require(verdict == terminal, "review verdict disagrees with frozen terminal outcome")
        llm_abstention = terminal == "ABSTAINED" and packet["answer"].get("generation_mode") != "deterministic_abstention"
        if llm_abstention and annotation["wrong_assertion"] is True:
            require("MIXED_ABSTENTION_WITH_ASSERTION" in codes,
                    "mixed refusal/assertion requires explicit review reason")
        else:
            require(annotation["wrong_assertion"] in (None, False),
                    "operational or deterministic failure cannot make a reviewed assertion")
    else:
        require(verdict not in {"ABSTAINED", "API_FAILURE", "PARSE_FAILURE", "EMPTY"},
                "answered outcome relabeled as operational failure/refusal")
    if "MIXED_ABSTENTION_WITH_ASSERTION" in codes:
        require(terminal == "ABSTAINED" and packet["answer"].get("generation_mode") != "deterministic_abstention"
                and annotation["wrong_assertion"] is True, "mixed-abstention reason used without mixed wrong assertion")
    witnesses = annotation["source_witnesses"]
    require(isinstance(witnesses, list), "source witnesses must be list")
    by_label = {w["label"]: w for w in packet["source_witnesses"]}
    for witness in witnesses:
        require(isinstance(witness, dict) and set(witness) == {"evidence_label", "evidence_id", "page", "quote"},
                "source witness schema invalid")
        label = witness["evidence_label"]
        require(isinstance(label, str) and label in by_label, "unknown witness label")
        source = by_label[label]
        candidate, allowed, record = (source.get(name) or {} for name in ("candidate", "allowed_evidence", "source_record"))
        ids = {str(value) for value in (source.get("source_unit_id"), candidate.get("candidate_id"),
                candidate.get("source_unit_id"), allowed.get("evidence_id"), record.get("source_unit_id")) if value is not None}
        require(isinstance(witness["evidence_id"], str) and witness["evidence_id"] in ids,
                "witness source ID not present")
        pages = [obj.get(key) for obj in (candidate, allowed, record)
                 for key in ("page", "page_number") if obj.get(key) is not None]
        require(witness["page"] is not None and any(str(witness["page"]) == str(page) for page in pages),
                "witness page does not resolve")
        quote = witness["quote"]
        require(quote is None or isinstance(quote, str), "quote must be string or null")
        if quote is not None:
            normalized = normalize_quote(quote)
            require(normalized and any(normalized in text for text in source_texts(source)),
                    "quote does not resolve in supplied source")
        if verdict == "CORRECT_SUPPORTED":
            require(source.get("used_by_model") is True, "correct support requires actually used citation")
    if verdict == "CORRECT_SUPPORTED":
        require(all(annotation[axis] is True for axis in AXES[:5]) and annotation["wrong_assertion"] is False,
                "correct-supported requires every correctness axis and no wrong assertion")
        require(terminal == "ANSWERED" and witnesses and not packet.get("unknown_used_labels"),
                "correct-supported has missing/unknown citation")
        if packet["gold_reference"].get("calculation") is not None:
            require(annotation["calculation_supported"] is True, "calculation support missing")
        if packet["gold_reference"].get("category") == "narrative":
            require(any(w["quote"] and normalize_quote(w["quote"]) for w in witnesses),
                    "narrative correctness needs source quote")
    if "ALTERNATE_SUPPORTED" in codes:
        require(verdict == "CORRECT_SUPPORTED" and witnesses, "alternate-source claim requires supported source review")


def compile_records(packets, mappings, annotations, classify):
    pack = unique(packets, "review_id", "review packet")
    mapping = unique(mappings, "review_id", "review mapping")
    reviews = unique(annotations, "review_id", "annotation")
    require(len(pack) == 200 and set(pack) == set(mapping) == set(reviews),
            "exact 200-record review join required; no missing/unknown annotation")
    groups, joined = {}, []
    for review_id, packet in pack.items():
        address, annotation = mapping[review_id], reviews[review_id]
        dataset, arm, qa_id = (address.get(key) for key in ("dataset", "arm", "qa_id"))
        require(dataset in DATASETS and arm in ARMS and isinstance(qa_id, str), "unknown review set")
        require(packet["exact_structured_plan_context"].get("qa_id") == qa_id
                and packet["answer"].get("qa_id") == qa_id and packet["gold_reference"].get("id") == qa_id,
                "packet/mapping/source QA identity mismatch")
        terminal = classify(packet["answer"])
        validate_annotation(annotation, packet, terminal)
        row = {"review_id": review_id, "dataset": dataset, "arm": arm, "qa_id": qa_id,
               "terminal_outcome": terminal, "category": packet["gold_reference"].get("category"),
               "deterministic_abstention": packet["answer"].get("generation_mode") == "deterministic_abstention",
               "is_calculation": packet["gold_reference"].get("calculation") is not None,
               "question": packet["question"], "answer_text": packet["answer"].get("answer_text"),
               "annotation": annotation, "human_review_status": "PENDING_HUMAN_REVIEW"}
        group = groups.setdefault((dataset, arm), {})
        require(qa_id not in group, "duplicate QA in arm")
        group[qa_id] = row
        joined.append(row)
    require(set(groups) == {(dataset, arm) for dataset in DATASETS for arm in ARMS}
            and all(len(rows) == 50 for rows in groups.values()), "four exact 50-QA arms required")
    summaries, paired = [], []
    for dataset in DATASETS:
        control, treatment = (groups[dataset, arm] for arm in ARMS)
        require(set(control) == set(treatment), "paired QA sets differ")
        for arm, rows in (("control", control), ("row_description", treatment)):
            values = list(rows.values())
            correct = sum(row["annotation"]["verdict"] == "CORRECT_SUPPORTED" for row in values)
            answered = sum(row["terminal_outcome"] == "ANSWERED" for row in values)
            subsets = {}
            for label, selected in (("narrative", [r for r in values if r["category"] == "narrative"]),
                                    ("calculation", [r for r in values if r["is_calculation"]])):
                subsets[label] = {"qa_count": len(selected), "correct_supported": sum(
                    row["annotation"]["verdict"] == "CORRECT_SUPPORTED" for row in selected),
                    "pending_review": sum(row["annotation"]["verdict"] == "NEEDS_HUMAN_REVIEW" for row in selected)}
            summaries.append({"dataset": dataset, "arm": arm, "qa_count": 50,
                "review_classification": CLASSIFICATION, "correct_supported": correct,
                "provisional_correct_supported_rate": correct / 50,
                "answered": answered, "answer_coverage": answered / 50,
                "provisional_selective_correct_supported_rate": correct / answered if answered else None,
                "terminal_outcomes": dict(Counter(row["terminal_outcome"] for row in values)),
                "verdict_counts": dict(Counter(row["annotation"]["verdict"] for row in values)),
                "wrong_assertions": sum(row["annotation"]["wrong_assertion"] is True for row in values),
                "wrong_assertion_unknown": sum(row["annotation"]["wrong_assertion"] is None
                    and (row["terminal_outcome"] == "ANSWERED" or (row["terminal_outcome"] == "ABSTAINED"
                         and not row["deterministic_abstention"])) for row in values),
                "alternate_source_correct_supported": sum("ALTERNATE_SUPPORTED" in row["annotation"]["reason_codes"] for row in values),
                "subsets": subsets, "human_accepted_accuracy": None})
        for qa_id in sorted(control):
            before, after = control[qa_id], treatment[qa_id]
            require(before["question"] == after["question"] and before["category"] == after["category"]
                    and before["is_calculation"] == after["is_calculation"], "paired question/reference drift")
            old, new = (row["annotation"]["verdict"] == "CORRECT_SUPPORTED" for row in (before, after))
            paired.append({"dataset": dataset, "qa_id": qa_id,
                "control_review_id": before["review_id"], "row_description_review_id": after["review_id"],
                "control_verdict": before["annotation"]["verdict"], "row_description_verdict": after["annotation"]["verdict"],
                "correct_supported_change": int(new) - int(old),
                "control_wrong_assertion": before["annotation"]["wrong_assertion"],
                "row_description_wrong_assertion": after["annotation"]["wrong_assertion"],
                "review_classification": CLASSIFICATION})
    by_set = {(row["dataset"], row["arm"]): row for row in summaries}
    incomplete = any(row["verdict_counts"].get("NEEDS_HUMAN_REVIEW", 0) or row["wrong_assertion_unknown"] for row in summaries)
    acb_gain = by_set["acb_dev2", "row_description"]["correct_supported"] > by_set["acb_dev2", "control"]["correct_supported"]
    saw_preserved = by_set["sawaco_dev", "row_description"]["correct_supported"] >= by_set["sawaco_dev", "control"]["correct_supported"]
    wrong_preserved = all(by_set[d, "row_description"]["wrong_assertions"] <= by_set[d, "control"]["wrong_assertions"] for d in DATASETS)
    gate = "PROVISIONAL_REVIEW_INCOMPLETE" if incomplete else "PROVISIONAL_CRITERIA_MET" if acb_gain and saw_preserved and wrong_preserved else "PROVISIONAL_CRITERIA_NOT_MET"
    summary = {"status": "MODEL_ASSISTED_REVIEW_COMPILED_HUMAN_PENDING", "qa_outcomes": 200,
        "review_classification": CLASSIFICATION, "result_sets": summaries,
        "paired_changes": {d: {"gains": sum(row["dataset"] == d and row["correct_supported_change"] == 1 for row in paired),
                                "losses": sum(row["dataset"] == d and row["correct_supported_change"] == -1 for row in paired)} for d in DATASETS},
        "comparison_gate": {"status": gate, "acb_correct_supported_increase": acb_gain,
            "sawaco_correct_supported_no_decrease": saw_preserved, "wrong_assertions_no_increase": wrong_preserved,
            "is_production_gate": False}, "human_accepted_accuracy": None,
        "human_review_status": "PENDING_HUMAN_REVIEW", "fpt_content_reads": 0,
        "production_release_approved": False, "service_promoted": False,
        "gemini_calls_in_review_compiler": 0,
        "limitations": ["Đây là review của trợ lý, không phải human-accepted semantic accuracy.",
            "SAWACO/ACB đã dùng làm DEV; không chứng minh khả năng tổng quát held-out.",
            "Khác biệt generation giữa hai lần gọi có thể gây paired gains/losses; không quy mọi thay đổi cho metadata."]}
    return joined, summary, paired


def run(generation, annotation_paths, output):
    generation, output = Path(generation).resolve(), Path(output).resolve()
    require(generation.parent == OWN / "runs" and generation.name.startswith("source_row_verbalization_"),
            "generation boundary")
    require(output.parent == OWN / "runs" and output.name.startswith("source_row_final_review_"), "review output boundary")
    require(not output.exists(), "fresh append-only review directory required")
    verified = verify_inputs(generation)
    annotations, annotation_pins = [], {}
    for path in annotation_paths:
        path = Path(path).resolve()
        require(path.is_relative_to(OWN / "runs") and path != output and not path.is_relative_to(generation),
                "annotation must be external review addendum")
        annotation_pins[str(path)] = digest(path)
        annotations.extend(read_jsonl(path))
    review_root = verified["evaluation"]
    packets = read_jsonl(review_root / "blinded_review_packets.jsonl")
    mapping = read_jsonl(review_root / "review_mapping.jsonl")
    joined, summary, paired = compile_records(packets, mapping, annotations,
                                              load_terminal_classifier(verified["preregistration"]))
    inputs = {**verified["input_pins"], **annotation_pins}
    require(all(digest(path) == sha for path, sha in inputs.items()), "input changed while compiling")
    output.mkdir()
    write_jsonl(output / "joined_review.jsonl", joined)
    write_json(output / "summary.json", summary)
    write_jsonl(output / "paired_changes.jsonl", paired)
    lines = ["# Review Đáp Án Cuối: Kết Quả Tạm Thời", "",
        "Phân loại: MODEL_ASSISTED_PROVISIONAL. Human review còn chờ; chưa promote production.",
        "Không gọi model, không tính semantic correctness từ numeric matching hay backend plan.", "",
        "| Tập | Nhánh | Đúng có nguồn (tạm thời) | Trả lời | Từ chối | Lỗi API/JSON/Empty | Sai khẳng định |",
        "| --- | --- | --- | --- | --- | --- | --- |"]
    for row in summary["result_sets"]:
        counts = row["terminal_outcomes"]
        errors = sum(counts.get(key, 0) for key in ("API_FAILURE", "PARSE_FAILURE", "EMPTY"))
        lines.append(f"| {row['dataset']} | {row['arm']} | {row['correct_supported']}/50 | {row['answered']}/50 | "
                     f"{counts.get('ABSTAINED', 0)}/50 | {errors}/50 | {row['wrong_assertions']} |")
    lines += ["", "Gate so sánh chỉ provisional: `" + summary["comparison_gate"]["status"] + "`.",
        "Số chưa rõ sai-khẳng-định và NEEDS_HUMAN_REVIEW được báo riêng trong summary; không mặc định là đúng/sai.",
        "Narrative, calculation, nguồn thay thế và paired gains/losses nằm trong summary/paired_changes; mọi annotation có source witness.",
        "Các verdict này cần human duyệt trước quyết định sử dụng. FPT chưa mở, v1/Gold/predictions không bị sửa.", "", *summary["limitations"]]
    with (output / "report.md").open("x", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")
    files = {path.name: {"sha256": digest(path), "size_bytes": path.stat().st_size}
             for path in sorted(output.iterdir()) if path.is_file()}
    write_json(output / "manifest.json", {"timestamp": datetime.now(timezone.utc).isoformat(),
        "classification": CLASSIFICATION, "generation_lock_sha256": digest(generation / "prediction_lock.json"),
        "source_backend_lock_sha256": BACKEND_LOCK, "input_pins": inputs,
        "implementation_pins": {str(Path(__file__).resolve()): digest(__file__)},
        "files": files, "self_reference": False, "hash_design": "manifest pins other outputs; no self hash",
        "verification_design": "GENERATION_SEALED_SUBSET_PLUS_EVALUATION_MANIFEST_AFTER_LOCK",
        "original_predictions_modified": False, "gold_modified": False,
        "fpt_content_reads": 0, "production_release_approved": False})
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--generation", required=True, type=Path)
    parser.add_argument("--annotations", required=True, nargs="+", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        result = run(args.generation, args.annotations, args.output)
    except Exception as error:
        print(json.dumps({"status": "BLOCKED_FINAL_REVIEW", "error_type": type(error).__name__,
                          "reason": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps({"status": result["status"], "qa_outcomes": result["qa_outcomes"],
                      "comparison_gate": result["comparison_gate"]["status"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
