"""Compiler evaluation-only: 100 manual annotations và bảng ba nhánh.

Không API/generation; không sửa predictions, Gold hoặc review cũ.
Content correctness, input availability và actual citations là ba trục riêng.
"""
import argparse
from collections import Counter
import copy
from datetime import datetime, timezone
import hashlib
from html import escape, unescape
import json
import os
from pathlib import Path
import re
import sys


OWN = Path(__file__).resolve().parents[1]
DATASETS = ("sawaco_dev", "acb_dev2")
ARM = "raw_context_challenger"
OLD_ARMS = ("full_v1_live_recorded", "witness_only")
OLD_ROOT = OWN / "runs/answer_branch_adjudication_20261026_b"
PROTOCOL = OWN / "docs/raw_context_challenger_evaluation_protocol_20261026.md"
VERDICTS = {"CORRECT", "PARTIAL", "INCORRECT", "ABSTAIN", "OPERATIONAL_ERROR", "UNRESOLVED_REVIEW"}
SUPPORT = {"COMPLETE", "PARTIAL", "NONE", "CONTRADICTS", "NOT_APPLICABLE", "UNRESOLVED"}
BASELINE = {"sawaco_dev": {"content_correct": 25, "incorrect_assertions": 0},
            "acb_dev2": {"content_correct": 26, "incorrect_assertions": 3}}
sys.dont_write_bytecode = True


def require(ok, message):
    if not ok:
        raise ValueError("COMPILE_RAW_CONTEXT_REVIEW: " + message)


def local(path):
    value = str(path).replace("\\", "/")
    if os.name == "nt" and re.match(r"^/mnt/[A-Za-z]/", value):
        value = value[5] + ":/" + value[7:]
    elif os.name != "nt" and re.match(r"^[A-Za-z]:/", value):
        value = "/mnt/" + value[0].lower() + value[2:]
    return Path(value).resolve()


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class Reader:
    def __init__(self):
        self.reads = []
        self.stage = "VERIFY_REVIEW_PACKET_LOCK"

    def raw(self, path, role):
        data = Path(path).read_bytes()
        self.reads.append({"path": str(Path(path).resolve()), "sha256": hashlib.sha256(data).hexdigest(),
                           "role": role, "stage": self.stage})
        return data

    def read(self, path, jsonl=False, role="POST_LOCK_EVALUATION_INPUT"):
        data = self.raw(path, role).decode("utf-8-sig")
        return [json.loads(line) for line in data.splitlines() if line.strip()] if jsonl else json.loads(data)

    def verify(self, path, expected):
        require(isinstance(expected, str) and len(expected) == 64
                and hashlib.sha256(self.raw(path, "HASH_ONLY_PIN_CHECK")).hexdigest() == expected,
                "artifact pin drift: " + str(path))


def child(root, relative):
    root = Path(root).resolve()
    path = (root / relative).resolve()
    require(not Path(relative).is_absolute() and path != root and path.is_relative_to(root), "pin path escape")
    return path


def pin_index(lock):
    raw = lock.get("pins", lock.get("artifact_pins"))
    if isinstance(raw, list):
        pairs = [(r["path"], r["sha256"]) for r in raw]
    else:
        require(isinstance(raw, dict) and raw, "artifact pins missing")
        pairs = [(k, v.get("sha256") if isinstance(v, dict) else v) for k, v in raw.items()]
    # Manifest cũ được ghi trên Windows; chỉ resolve separator, không đổi hash.
    result = {str(path).replace("\\", "/"): expected for path, expected in pairs}
    require(len(result) == len(pairs), "duplicate artifact pins")
    return result


def write(path, value, *, jsonl=False, text=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf8", newline="\n") as handle:
        if text:
            handle.write(value)
        elif jsonl:
            for row in value:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        else:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())


def normalized_quote(text):
    # Ranh giới tag thành khoảng trắng để không ghép hai ô thành một số mới.
    return " ".join(unescape(re.sub(r"<[^>]*>", " ", text)).split())


def canonical_ref(ref, registry):
    require(isinstance(ref, dict), "source reference must be object")
    source_id, quote = ref.get("source_unit_id"), ref.get("quote")
    row = registry.get(source_id)
    require(row is not None and isinstance(quote, str) and quote
            and quote in row.get("text", ""), "invalid canonical quote/source ID")
    return row


def input_proof(ref, packet, registry, raw_evidence):
    """Proof phải cùng source identity; trùng số khác bảng không đủ."""
    canonical = canonical_ref(ref, registry)
    source_id, quote = ref["source_unit_id"], ref["quote"]
    chunk_id = ref.get("chunk_id")
    for evidence in raw_evidence:
        if chunk_id and evidence["evidence_id"] != chunk_id:
            continue
        for context in evidence.get("source_context", {}).get("items", []):
            if context.get("source_unit_id") == source_id and quote in context.get("quote", ""):
                require(canonical.get("page") == context.get("page"), "input proof context page differs")
                return {"kind": "EXACT_SOURCE_CONTEXT", "chunk_id": evidence["evidence_id"],
                        "source_unit_id": source_id, "quote": quote}
        blocks = evidence.get("source_context", {}).get("canonical_block_ids", [])
        table_id = (canonical.get("table") or {}).get("table_id")
        block_id = table_id or canonical.get("block_id") or source_id
        proof_quote = normalized_quote(quote)
        if (block_id in blocks and canonical.get("page") == evidence.get("page") and proof_quote
                and proof_quote in normalized_quote(evidence.get("text", ""))):
            return {"kind": "RAW_CANONICAL_BLOCK", "chunk_id": evidence["evidence_id"],
                    "source_unit_id": source_id, "canonical_block_id": block_id, "quote": quote}
    raise ValueError("COMPILE_RAW_CONTEXT_REVIEW: input proof absent or wrong canonical table/block")


def validate_annotations(packets, annotations, registries, raw_by_qa):
    expected = [(p["dataset"], p["qa_id"], ARM) for p in packets]
    actual = [(r.get("dataset"), r.get("qa_id"), r.get("arm")) for r in annotations]
    require(len(expected) == len(set(expected)) == 100 and len(actual) == len(set(actual)) == 100
            and set(actual) == set(expected), "incomplete/duplicate 100 annotation matrix")
    require(Counter(p["dataset"] for p in packets) == Counter({d: 50 for d in DATASETS}), "dataset 50/50 matrix")
    lookup = dict(zip(actual, annotations))
    output = []
    for packet, key in zip(packets, expected):
        annotation = lookup[key]
        require(annotation.get("verdict") in VERDICTS and annotation.get("input_support") in SUPPORT
                and annotation.get("citation_support") in SUPPORT, "invalid verdict/support taxonomy")
        require("human_verdict" in annotation and annotation["human_verdict"] is None
                and isinstance(annotation.get("rationale"), str) and annotation["rationale"].strip()
                and annotation.get("error_stage"), "review rationale/error stage/human authority missing")
        require(not any(k in annotation for k in ("used_evidence_labels", "model_used_evidence",
                    "selected_plan_citations", "citations")), "fake model-used labels/citations forbidden")
        registry = registries[packet["dataset"]]
        refs, inputs, citations = [annotation.get(k, []) for k in
                                  ("source_refs", "input_refs", "actual_answer_citation_refs")]
        require(all(isinstance(x, list) for x in (refs, inputs, citations)), "source/input/citation refs must be lists")
        if annotation["verdict"] in {"CORRECT", "PARTIAL", "INCORRECT"}:
            require(refs, "content verdict requires canonical source_refs")
        for ref in refs:
            canonical_ref(ref, registry)
        proofs = [input_proof(ref, packet, registry, raw_by_qa[packet["dataset"], packet["qa_id"]])
                  for ref in inputs]
        if annotation["verdict"] == "CORRECT" and annotation["input_support"] == "COMPLETE":
            require(proofs, "CORRECT+COMPLETE input requires input_refs proof")
        for ref in citations:
            canonical_ref(ref, registry)
            citation_text = ref.get("citation_text")
            require(isinstance(citation_text, str) and citation_text and citation_text in packet["answer_text"],
                    "citation_text not actually emitted in answer")
        if not citations:
            allowed = {"NONE", "NOT_APPLICABLE"} if annotation["verdict"] in {"ABSTAIN", "OPERATIONAL_ERROR"} else {"NONE"}
            require(annotation["citation_support"] in allowed, "no actual citation: support must be NONE or applicable N/A")
        else:
            require(annotation["citation_support"] != "NOT_APPLICABLE", "actual citation cannot have N/A support")
        row = copy.deepcopy(annotation)
        row["verified_input_proofs"] = proofs
        row["input_proof_is_not_model_usage"] = True
        output.append(row)
    return output


def summarize(annotations):
    reports = []
    for dataset in DATASETS:
        rows = [r for r in annotations if r["dataset"] == dataset]
        counts = Counter(r["verdict"] for r in rows)
        answered = sum(counts[v] for v in ("CORRECT", "PARTIAL", "INCORRECT"))
        reports.append({"dataset": dataset, "arm": ARM, "qa_count": len(rows), "verdict_counts": dict(counts),
            "content_correct": counts["CORRECT"], "correct_with_complete_input": sum(
                r["verdict"] == "CORRECT" and r.get("input_support") == "COMPLETE" for r in rows),
            "correct_with_complete_actual_citation": sum(r["verdict"] == "CORRECT" and
                r.get("citation_support") == "COMPLETE" for r in rows),
            "incorrect_assertions": counts["INCORRECT"], "partial": counts["PARTIAL"],
            "refusals": counts["ABSTAIN"], "operational_errors": counts["OPERATIONAL_ERROR"],
            "unresolved": counts["UNRESOLVED_REVIEW"], "answered_coverage_count": answered,
            "answered_coverage_fraction": answered / len(rows) if rows else None,
            "content_correct_fraction_all_qa": counts["CORRECT"] / len(rows) if rows else None,
            "input_support_counts": dict(Counter(r.get("input_support", "NOT_REVIEWED") for r in rows)),
            "actual_citation_support_counts": dict(Counter(r.get("citation_support", "NOT_REVIEWED") for r in rows)),
            "answers_with_actual_citation_refs": sum(bool(r.get("actual_answer_citation_refs")) for r in rows)})
    return reports


def comparison_gate(reports):
    by_dataset = {r["dataset"]: r for r in reports}
    require(set(by_dataset) == set(DATASETS), "comparison dataset matrix")
    deltas = [{"dataset": d, "content_correct_delta": by_dataset[d]["content_correct"] - BASELINE[d]["content_correct"],
               "incorrect_assertions_delta": by_dataset[d]["incorrect_assertions"] - BASELINE[d]["incorrect_assertions"]}
              for d in DATASETS]
    passes = (all(r["content_correct_delta"] >= 0 and r["incorrect_assertions_delta"] <= 0 for r in deltas)
              and sum(r["content_correct_delta"] for r in deltas) > 0)
    status = ("BLOCKED_UNRESOLVED_REVIEW" if any(r.get("unresolved", 0) for r in reports) else
              "PASS_PROVISIONAL_RESEARCH_ONLY" if passes else "FAIL_TRADEOFF_OR_NO_GAIN")
    return {"content_candidate_gate": status, "reference_arm": "witness_only", "reference": BASELINE,
        "deltas": deltas, "rule": "NO_CONTENT_REGRESSION_IN_EITHER_DATASET_PLUS_TOTAL_GAIN_AND_NO_WRONG_INCREASE_PER_DATASET",
        "production_release_approved": False, "human_review_accepted": False,
        "comparison": "TWO_ARCHITECTURES_NOT_ONE_FACTOR_CAUSAL_ABLATION"}


def summarize_old(annotations):
    """Schema review cũ không có input_refs/actual_answer_citation_refs của raw."""
    reports = []
    for arm in OLD_ARMS:
        for row in summarize([r for r in annotations if r["arm"] == arm]):
            row["arm"] = arm
            for key in ("correct_with_complete_input", "input_support_counts", "answers_with_actual_citation_refs"):
                row.pop(key)
            row["citation_evaluation_basis"] = "OLD_LOCKED_REVIEW_CITATION_SUPPORT_AND_ORIGINAL_PACKETS"
            reports.append(row)
    return reports


def load_review(reader, review):
    lock = reader.read(review / "packet_lock.json")
    require(lock.get("PACKETS_LOCKED") is True and lock.get("qa_count") == 100, "review 100 packet lock missing")
    pins = pin_index(lock)
    require({"packets.jsonl", "source_index.jsonl", "input_manifest.json"}.issubset(pins), "review required pins missing")
    for name, expected in pins.items():
        reader.verify(child(review, name), expected)
    reader.stage = "POST_VERIFIED_REVIEW_PACKET_LOCK_EVALUATION_ONLY"
    manifest = reader.read(review / "input_manifest.json")
    require(manifest.get("qa_count") == 100, "review manifest count")
    packets = reader.read(review / "packets.jsonl", True, "LOCKED_PACKETS_WITH_GOLD_AND_ACTUAL_ANSWERS")
    reader.verify(review / "packets.jsonl", manifest.get("packets_sha256"))
    reader.verify(review / "source_index.jsonl", manifest.get("source_index_sha256"))
    prepared = local(manifest["prepared"])
    reader.verify(prepared / "prepared_lock.json", manifest.get("prepared_lock_sha256"))
    prepared_lock = reader.read(prepared / "prepared_lock.json")
    require(prepared_lock.get("PREPARED_INPUTS_LOCKED") is True and prepared_lock.get("qa_count") == 100,
            "prepared 100 lock invalid")
    for name, expected in pin_index(prepared_lock).items():
        reader.verify(child(prepared, name), expected)
    payload, prereg = reader.read(prepared / "prepared.json"), reader.read(prepared / "preregistration.json")
    raw_by_qa, registries = {}, {}
    for dataset in DATASETS:
        data = payload["datasets"][dataset]
        for qa_id, evidence in data["raw_evidence_by_qa"].items():
            raw_by_qa[dataset, qa_id] = evidence
        stored = prereg["canonical_paths"][dataset]["source_registry.jsonl"]
        path = local(stored)
        reader.verify(path, prereg["input_pins"][str(path)])
        rows = reader.read(path, True, "CANONICAL_REVIEW_TRUTH_SOURCE")
        registries[dataset] = {r["source_unit_id"]: r for r in rows}
        require(len(registries[dataset]) == len(rows), "canonical source duplicate")
    expected_order = [(d, q) for d in DATASETS for q in payload["datasets"][d]["qa_ids"]]
    require([(p["dataset"], p["qa_id"]) for p in packets] == expected_order
            and len(expected_order) == len(set(expected_order)) == 100, "packet/prepared exact matrix/order")
    questions = {(d, q["qa_id"]): q["question"] for d in DATASETS for q in payload["datasets"][d]["plans"]}
    for p in packets:
        require(p["question"] == questions[p["dataset"], p["qa_id"]], "original question drift")
    return packets, registries, raw_by_qa


def load_old_authority(reader, old_root, packets):
    """compiled_v1 pins relative old root; parent lock bắt buộc đúng chain."""
    parent_path = old_root / "review_lock.json"
    parent = reader.read(parent_path)
    parent_pins = pin_index(parent)
    require("packets.jsonl" in parent_pins, "parent packet pin missing")
    reader.verify(old_root / "packets.jsonl", parent_pins["packets.jsonl"])
    authority_path = old_root / "compiled_v1/review_lock.json"
    authority = reader.read(authority_path)
    require(authority.get("parent_review_lock_sha256") == digest(parent_path), "old compiled_v1 parent lock drift")
    pins = pin_index(authority)
    name = "compiled_v1/annotations.jsonl"
    require(name in pins, "old compiled_v1 annotation pin missing")
    # Resolve toàn bộ child pins theo old root, không theo compiled_v1.
    for relative, expected in pins.items():
        reader.verify(child(old_root, relative), expected)
    old_packets = reader.read(old_root / "packets.jsonl", True, "OLD_LOCKED_REFERENCE_PACKETS")
    annotations = reader.read(old_root / name, True, "OLD_COMPILED_V1_AUTHORITY_PRESERVED")
    expected = {(p["dataset"], p["qa_id"], a) for p in packets for a in OLD_ARMS}
    actual = [(r["dataset"], r["qa_id"], r["arm"]) for r in annotations]
    require(len(actual) == len(set(actual)) == 200 and set(actual) == expected, "old two-arm 200 annotation matrix")
    by_packet = {(p["dataset"], p["qa_id"]): p for p in old_packets}
    require(len(by_packet) == len(old_packets) == 100, "old packet matrix duplicate/count")
    for p in packets:
        old = by_packet.get((p["dataset"], p["qa_id"]))
        require(old and old["question"] == p["question"] and set(OLD_ARMS).issubset(old["answers"]),
                "old question/answers differ")
    for dataset in DATASETS:
        rows = [r for r in annotations if r["dataset"] == dataset and r["arm"] == "witness_only"]
        counts = Counter(r["verdict"] for r in rows)
        require(counts["CORRECT"] == BASELINE[dataset]["content_correct"]
                and counts["INCORRECT"] == BASELINE[dataset]["incorrect_assertions"],
                "old witness authority differs from prereg reference; never update expected baseline")
    return by_packet, annotations


def render_html(packets, annotations, old_packets, old_annotations, summary):
    raw = {(r["dataset"], r["qa_id"]): r for r in annotations}
    old = {(r["dataset"], r["qa_id"], r["arm"]): r for r in old_annotations}
    parts = ['<!doctype html><html lang="vi"><meta charset="utf-8"><title>100 QA · ba nhánh</title>',
        '<style>body{font:15px system-ui;margin:24px;color:#172231}table{border-collapse:collapse;width:100%}'
        'th,td{border:1px solid #bdc9d5;padding:12px;vertical-align:top}th{background:#edf3f7}'
        'pre{white-space:pre-wrap;overflow-wrap:anywhere}small{color:#536274}td{width:28%}td:first-child{width:16%}</style>',
        '<h1>100 câu hỏi: nguyên answer → verdict → rationale</h1>',
        '<p>Review do AI hỗ trợ; human pending, không phê duyệt production. Content đúng, input support và actual citation báo riêng.</p>',
        '<pre>' + escape(json.dumps(summary, ensure_ascii=False, indent=2)) + '</pre>',
        '<table><thead><tr><th>Câu hỏi</th><th>Full v1</th><th>Witness-only</th><th>Raw + source context</th></tr></thead><tbody>']
    for p in packets:
        d, q = p["dataset"], p["qa_id"]
        parts.append('<tr><td><b>' + escape(q) + '</b><pre>' + escape(p["question"]) + '</pre></td>')
        for arm in OLD_ARMS:
            a, annotation = old_packets[d, q]["answers"][arm], old[d, q, arm]
            parts.append('<td><pre>' + escape(a.get("answer_text", "")) + '</pre><b>' + escape(annotation["verdict"]) +
                '</b><p>' + escape(annotation.get("rationale", "")) + '</p><small>Actual citation support: ' +
                escape(annotation.get("citation_support", "")) + '</small><details><summary>Nguồn kiểm chứng của reviewer</summary><pre>' +
                escape(json.dumps(annotation.get("source_refs", []), ensure_ascii=False, indent=2)) + '</pre></details></td>')
        a = raw[d, q]
        parts.append('<td><pre>' + escape(p["answer_text"]) + '</pre><b>' + escape(a["verdict"]) + '</b><p>' +
            escape(a["rationale"]) + '</p><small>Input support: ' + escape(a["input_support"]) +
            ' · Actual citation support: ' + escape(a["citation_support"]) + '</small><details><summary>Proof của reviewer</summary><pre>' +
            escape(json.dumps({k: a.get(k, []) for k in ("source_refs", "input_refs", "actual_answer_citation_refs")},
                              ensure_ascii=False, indent=2)) + '</pre></details></td></tr>')
    return ''.join(parts) + '</tbody></table></html>'


def compile_review(review, annotations_path, output, *, old_root=OLD_ROOT):
    review, annotations_path, output, old_root = map(local, (review, annotations_path, output, old_root))
    require(not output.exists(), "append-only compilation already exists")
    require(output.parent == OWN / "runs" and output.name.startswith("raw_context_compiled_"), "output boundary")
    reader = Reader()
    packets, registries, raw_by_qa = load_review(reader, review)
    files = sorted(annotations_path.glob("*.jsonl")) if annotations_path.is_dir() else [annotations_path]
    require(files, "annotation files missing")
    annotations = []
    for path in files:
        annotations.extend(reader.read(path, True, "MANUAL_RAW_REVIEW_ANNOTATIONS"))
    compiled = validate_annotations(packets, annotations, registries, raw_by_qa)
    old_packets, old_annotations = load_old_authority(reader, old_root, packets)
    reports = summarize(compiled)
    old_reports = summarize_old(old_annotations)
    protocol_sha = hashlib.sha256(reader.raw(PROTOCOL, "EVALUATION_PROTOCOL")).hexdigest()
    summary = {"status": "AI_ASSISTED_PROVISIONAL_REVIEW_COMPLETE_HUMAN_PENDING", "qa_count": 100,
        "primary_metric": "CONTENT_CORRECT_ON_ALL_100_INCLUDING_FAILURES_REFUSALS", "raw_reports": reports,
        "old_reports": old_reports, "comparison_gate": comparison_gate(reports),
        "actual_citation_and_input_support_are_distinct_axes": True,
        "production_release_approved": False, "human_review_accepted": False, "new_api_calls": 0,
        "protocol_path": str(PROTOCOL), "protocol_sha256": protocol_sha,
        "limits": ["DEV và prior Gold exposure; không phải held-out generalization.",
                   "Hai kiến trúc và thời điểm chạy khác nhau; không suy causal one-factor effect.",
                   "Answer-only không chứng minh quy trình chọn operand hoặc nguồn nội bộ của LLM."]}
    output.mkdir()
    write(output / "annotations.jsonl", compiled, jsonl=True)
    write(output / "old_annotations_preserved.jsonl", old_annotations, jsonl=True)
    write(output / "summary.json", summary)
    write(output / "query_answer_verdict.html", render_html(packets, compiled, old_packets, old_annotations, summary), text=True)
    write(output / "access_log.json", {"reads": reader.reads, "stage": "POST_REVIEW_PACKET_LOCK_EVALUATION_ONLY",
        "new_api_calls": 0, "new_generation": False, "old_Gold_predictions_mutated": False})
    write(output / "review_lock.json", {"status": summary["status"], "qa_count": 100,
        "created_at": datetime.now(timezone.utc).isoformat(), "source_packet_lock_sha256": digest(review / "packet_lock.json"),
        "artifact_pins": {p.relative_to(output).as_posix(): digest(p) for p in output.rglob("*") if p.is_file()}})
    return summary


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review", required=True)
    parser.add_argument("--annotations", required=True)
    parser.add_argument("--old-review", default=str(OLD_ROOT), help="old root chứa compiled_v1 + parent review_lock")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    print(json.dumps(compile_review(args.review, args.annotations, args.output, old_root=args.old_review), ensure_ascii=True))


if __name__ == "__main__":
    main()
