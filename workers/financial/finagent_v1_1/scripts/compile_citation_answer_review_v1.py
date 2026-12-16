"""Post-lock evaluation only; no generation, judge API, numeric repair or Gold inference.

The validator verifies provenance of reviewer annotations, not semantic truth.
All judgments retain AI_ASSISTED_PROVISIONAL authority and human pending status.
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


DATASETS = ("sawaco_dev", "acb_dev2", "hpg_dev3")
ARMS = ("plain", "citation_only")
VERDICTS = {"CORRECT", "PARTIAL", "INCORRECT", "ABSTAIN", "OPERATIONAL_ERROR", "UNRESOLVED_REVIEW"}
SUPPORT = {"COMPLETE", "PARTIAL", "NONE", "CONTRADICTS", "NOT_APPLICABLE", "UNRESOLVED"}
ANSWERED = {"CORRECT", "PARTIAL", "INCORRECT"}
OPERATIONAL_STATUSES = {"OPERATIONAL_ERROR", "PARSE_FAILURE", "EMPTY_RESPONSE", "INTERRUPTED_INFLIGHT"}
TERMINAL_STATUSES = OPERATIONAL_STATUSES | {"ANSWER", "ANSWER_DRAFT", "CITATION_INVALID_DRAFT", "ABSTAIN"}
INTEGRITY_KEYS = ("no_gold_leakage", "no_hash_drift", "no_model_confound", "forged_citations_rejected")


def require(condition, message):
    if not condition:
        raise ValueError("CITATION_REVIEW_V1: " + message)


def canonical_ref(ref, registry):
    require(isinstance(ref, dict), "source reference must be an object")
    source_id, quote = ref.get("source_unit_id"), ref.get("quote")
    require(isinstance(source_id, str), "canonical source ID must be string")
    source = registry.get(source_id)
    require(isinstance(source, dict) and isinstance(quote, str) and bool(quote.strip())
            and quote in source.get("text", ""), "canonical source/quote is not exact")
    return source


def input_ref(ref, catalog, registry):
    canonical_ref(ref, registry)
    source_id, canonical_id, quote = ref.get("source_id"), ref["source_unit_id"], ref["quote"]
    require(isinstance(source_id, str), "input source ID must be string")
    source = catalog.get(source_id)
    require(isinstance(source, dict) and quote in source.get("text", ""), "quote absent from actual input catalog")
    # Prefer the authoritative membership list when present; direct ID is fallback
    # only for callers with a single canonical source representation.
    identities = source.get("canonical_source_unit_ids")
    if identities is None:
        identities = [source.get("source_unit_id", source_id)]
    require(isinstance(identities, list) and canonical_id in identities, "input canonical source identity differs")
    return {"source_id": source_id, "source_unit_id": canonical_id, "quote": quote,
            "kind": "EXACT_CANONICAL_AND_ACTUAL_INPUT"}


def citation_ref(ref, answer, catalog):
    require(isinstance(ref, dict), "citation reference must be an object")
    index = ref.get("citation_index")
    emitted = answer.get("citations", [])
    require(type(index) is int and isinstance(emitted, list) and 0 <= index < len(emitted),
            "citation index was not actually emitted")
    actual = emitted[index]
    require(isinstance(actual, dict) and ref.get("source_id") == actual.get("source_id")
            and ref.get("quote") == actual.get("quote"), "citation reference differs from actual emitted citation")
    if "claim_text" in ref:
        require(ref["claim_text"] == actual.get("claim_text"), "citation claim differs from actual emitted claim")
    require(isinstance(actual.get("source_id"), str), "actual citation source ID must be string")
    source = catalog.get(actual.get("source_id"))
    quote, claim = actual.get("quote"), actual.get("claim_text")
    require(isinstance(source, dict) and isinstance(quote, str) and bool(quote.strip())
            and quote in source.get("text", ""), "actual citation source/quote is structurally invalid")
    require(isinstance(claim, str) and bool(claim.strip()) and claim in answer.get("answer_text", ""),
            "actual citation claim is not exact in answer")
    return deepcopy(actual)


def structural_recheck(answer, catalog):
    """Independent exact checks; original validator receipt is preserved verbatim."""
    errors = []
    citations = answer.get("citations", [])
    text = answer.get("answer_text", "")
    if answer["status"] == "ABSTAIN":
        if text != "" or citations != []:
            errors.append("COMPILER_INVALID_ABSTENTION_CONTRACT")
        return errors
    if answer["status"] in OPERATIONAL_STATUSES:
        return errors
    if not isinstance(citations, list):
        errors.append("COMPILER_INVALID_CITATIONS")
        return errors
    if not text.strip() or not citations or len(citations) > 20:
        errors.append("COMPILER_ANSWER_REQUIRES_TEXT_AND_CITATIONS")
    seen = set()
    for actual in citations if isinstance(citations, list) else []:
        if not isinstance(actual, dict) or set(actual) != {"source_id", "quote", "claim_text"}:
            errors.append("COMPILER_INVALID_CITATION_FIELDS")
            continue
        source_id, quote, claim = actual["source_id"], actual["quote"], actual["claim_text"]
        if not isinstance(source_id, str) or source_id not in catalog:
            errors.append("COMPILER_SOURCE_ID_NOT_IN_INPUT")
            continue
        if not isinstance(quote, str) or not quote.strip() or quote not in catalog[source_id].get("text", ""):
            errors.append("COMPILER_QUOTE_NOT_EXACT_IN_INPUT")
            continue
        if not isinstance(claim, str) or not claim.strip() or claim not in text:
            errors.append("COMPILER_CLAIM_NOT_EXACT_IN_ANSWER")
            continue
        key = source_id, quote, claim
        if key in seen:
            errors.append("COMPILER_DUPLICATE_CITATION")
        seen.add(key)
    return errors


def validate_annotations(packets, annotations, registries):
    """Validate exactly 150 packet pairs / 300 annotations, returning deep copies.

    No semantic verdict is computed here. A valid source quote is provenance,
    never an automatic correctness judgment or evidence of model internal usage.
    """
    require(isinstance(packets, list) and isinstance(annotations, list), "packets and annotations must be lists")
    keys = [(p.get("dataset"), p.get("qa_id")) for p in packets]
    expected = [(d, q, arm) for d, q in keys for arm in ARMS]
    actual = [(a.get("dataset"), a.get("qa_id"), a.get("arm")) for a in annotations]
    require(len(keys) == len(set(keys)) == 150 and Counter(d for d, _ in keys) == Counter({d: 50 for d in DATASETS}),
            "incomplete/duplicate 150 packet matrix or dataset 50/50/50 mismatch")
    require(len(actual) == len(set(actual)) == 300 and set(actual) == set(expected),
            "incomplete/duplicate 300 annotation matrix")
    by_key = dict(zip(actual, annotations))
    output = []
    for packet in packets:
        dataset, qa_id = packet["dataset"], packet["qa_id"]
        registry = registries.get(dataset)
        catalog = packet.get("source_catalog")
        require(isinstance(registry, dict) and isinstance(catalog, dict), "canonical registry/input catalog missing")
        require(isinstance(packet.get("question"), str) and isinstance(packet.get("gold_record"), dict),
                "question and untouched gold_record required")
        calculation = packet.get("is_calculation", packet["gold_record"].get("is_calculation"))
        require(type(calculation) is bool, "explicit is_calculation boolean required; no Gold inference")
        category = packet.get("category", packet["gold_record"].get("category", "UNSPECIFIED"))
        require(isinstance(category, str) and bool(category), "category must be a string")
        require(isinstance(packet.get("answers"), dict) and set(packet["answers"]) == set(ARMS), "two actual answer arms required")
        for arm in ARMS:
            annotation = by_key[dataset, qa_id, arm]
            answer = packet["answers"][arm]
            require(isinstance(answer, dict) and answer.get("status") in TERMINAL_STATUSES
                    and isinstance(answer.get("answer_text"), str), "actual answer status/text missing")
            require(annotation.get("verdict") in VERDICTS and annotation.get("input_support") in SUPPORT
                    and annotation.get("citation_support") in SUPPORT, "invalid verdict/support taxonomy")
            require("human_verdict" in annotation and annotation["human_verdict"] is None
                    and annotation.get("authority") == "AI_ASSISTED_PROVISIONAL", "human authority must remain provisional and pending")
            require(isinstance(annotation.get("rationale"), str) and bool(annotation["rationale"].strip()), "review rationale required")
            errors = annotation.get("error_types")
            require(isinstance(errors, list) and all(isinstance(e, str) and re.fullmatch(r"[a-z][a-z0-9_]*", e) for e in errors)
                    and len(errors) == len(set(errors)), "error_types must be unique lower snake case labels")
            require(not any(k in annotation for k in ("used_evidence_labels", "model_used_evidence", "selected_plan_citations", "citations")),
                    "invented model evidence usage/citations forbidden")
            refs, inputs, citations = [annotation.get(k) for k in ("source_refs", "input_refs", "citation_refs")]
            require(all(isinstance(values, list) for values in (refs, inputs, citations)), "source/input/citation refs must be explicit lists")
            if annotation["verdict"] in ANSWERED:
                require(bool(refs), "content verdict requires canonical source_refs")
                require(bool(answer["answer_text"].strip()), "content verdict requires nonempty actual answer")
            for ref in refs:
                canonical_ref(ref, registry)
            proofs = [input_ref(ref, catalog, registry) for ref in inputs]
            if annotation["input_support"] in {"COMPLETE", "PARTIAL", "CONTRADICTS"}:
                require(bool(proofs), "positive/contradictory input support requires exact input_refs")
            actual_refs = [citation_ref(ref, answer, catalog) for ref in citations]
            require(len({ref["citation_index"] for ref in citations}) == len(citations), "duplicate citation review indexes")
            emitted = answer.get("citations", [])
            if arm == "plain":
                require(emitted == [] and not citations, "plain output has no actual citations")
                require(annotation["citation_support"] in {"NONE", "NOT_APPLICABLE"}, "plain has known absence of actual citations")
            if not actual_refs:
                allowed = {"NONE", "NOT_APPLICABLE"} if annotation["verdict"] in {"ABSTAIN", "OPERATIONAL_ERROR"} else {"NONE", "UNRESOLVED"}
                require(annotation["citation_support"] in allowed, "citation support cannot be assigned without actual citation refs")
            else:
                require(annotation["citation_support"] != "NOT_APPLICABLE", "actual citations cannot have N/A support")
            operational = answer["status"] in OPERATIONAL_STATUSES or (answer["status"] == "CITATION_INVALID_DRAFT" and not answer["answer_text"].strip())
            require(not operational or annotation["verdict"] == "OPERATIONAL_ERROR", "operational failure cannot become semantic verdict")
            require(annotation["verdict"] != "OPERATIONAL_ERROR" or operational,
                    "valid terminal answer cannot be relabeled API/parse failure")
            require(answer["status"] != "ABSTAIN" or annotation["verdict"] in {"ABSTAIN", "UNRESOLVED_REVIEW"},
                    "explicit model abstention cannot become an answered verdict")
            row = deepcopy(annotation)
            row.update(category=category, is_calculation=calculation, actual_answer=deepcopy(answer),
                       verified_input_proofs=proofs, verified_actual_citations=actual_refs,
                       compiler_structural_errors=structural_recheck(answer, catalog) if arm == "citation_only" else [],
                       input_proof_is_not_model_usage=True)
            output.append(row)
    return output


def _observations(rows):
    transport = [r["actual_answer"].get("transport_result") or {} for r in rows]
    versions = Counter(t.get("actual_model_version") for t in transport if t.get("actual_model_version"))
    def observed(values):
        present = [v for v in values if type(v) in {int, float} and v >= 0]
        return {"observed_records": len(present), "observed_total": sum(present) if present else None,
                "missing_records": len(values) - len(present)}
    usage = {}
    for key in ("promptTokenCount", "candidatesTokenCount", "totalTokenCount", "thoughtsTokenCount", "cachedContentTokenCount"):
        usage[key] = observed([(t.get("usage_metadata") or {}).get(key) for t in transport])
    return {"requested_model_preregistered": "gemini-3.5-flash-lite",
        "actual_model_version_counts": dict(versions), "missing_actual_model_version_count": len(transport) - sum(versions.values()),
        "usage_metadata_missing_count": sum(not isinstance(t.get("usage_metadata"), dict) for t in transport),
        "usage_tokens": usage, "input_token_estimates": observed([t.get("input_token_estimate") for t in transport]),
        "attempts": observed([t.get("attempts_total") for t in transport]),
        "latency_seconds": observed([t.get("latency_seconds") for t in transport]),
        "monetary_cost": None, "missing_observations_are_not_zero": True}


def _metrics(rows, arm, **group):
    counts = Counter(r["verdict"] for r in rows)
    answered_rows = [r for r in rows if r["actual_answer"]["answer_text"].strip()
                     and r["verdict"] not in {"ABSTAIN", "OPERATIONAL_ERROR"}]
    answered = len(answered_rows)
    unresolved_answered = sum(r["verdict"] == "UNRESOLVED_REVIEW" for r in answered_rows)
    known_answered = sum(counts[v] for v in ANSWERED)
    correct = counts["CORRECT"]
    calculations = [r for r in rows if r["is_calculation"]]
    validation_counts, validation_errors, api_errors = Counter(), Counter(), Counter()
    for row in rows:
        answer = row["actual_answer"]
        validation = answer.get("citation_validation")
        if arm == "citation_only":
            state = "invalid" if row["compiler_structural_errors"] else "unchecked" if not isinstance(validation, dict) or type(validation.get("valid")) is not bool else "valid" if validation["valid"] else "invalid"
            validation_counts[state] += 1
            validation_errors.update(row["compiler_structural_errors"])
            if isinstance(validation, dict):
                for error in validation.get("errors", []):
                    validation_errors[error.get("code", "UNSPECIFIED") if isinstance(error, dict) else str(error)] += 1
        if row["verdict"] == "OPERATIONAL_ERROR":
            api_errors[answer.get("error_type") or answer["status"]] += 1
    calc_correct = sum(r["verdict"] == "CORRECT" for r in calculations)
    invalid_answers = sum(r["actual_answer"]["status"] != "ABSTAIN" and r["actual_answer"].get("answer_text", "").strip() != ""
                          and not (not r["compiler_structural_errors"] and isinstance(r["actual_answer"].get("citation_validation"), dict)
                                   and r["actual_answer"]["citation_validation"].get("valid") is True)
                          for r in rows) if arm == "citation_only" else 0
    return {**group, "arm": arm, "qa_count": len(rows), "verdict_counts": {v: counts[v] for v in sorted(VERDICTS)},
        "content_correct": correct, "content_correct_fraction_all_qa": correct / len(rows) if rows else None,
        "correct_with_complete_input": sum(r["verdict"] == "CORRECT" and r["input_support"] == "COMPLETE" for r in rows),
        "correct_with_complete_actual_citation": sum(r["verdict"] == "CORRECT" and r["citation_support"] == "COMPLETE" for r in rows),
        "answered_coverage_count": answered, "answered_coverage_fraction": answered / len(rows) if rows else None,
        "answered_coverage_basis": "POTENTIAL_INCLUDES_UNRESOLVED_NONEMPTY" if unresolved_answered else "REVIEW_RESOLVED_EXACT",
        "answered_coverage_exact_count": None if unresolved_answered else answered,
        "answered_coverage_exact_fraction": answered / len(rows) if rows and not unresolved_answered else None,
        "answered_coverage_lower_bound_count": known_answered, "answered_coverage_upper_bound_count": answered,
        "answered_coverage_lower_bound_fraction": known_answered / len(rows) if rows else None,
        "answered_coverage_upper_bound_fraction": answered / len(rows) if rows else None,
        "answered_known_verdict_count": known_answered, "unresolved_answered_count": unresolved_answered,
        "selective_accuracy": correct / answered if answered and not unresolved_answered else None,
        "selective_accuracy_lower_bound": correct / answered if answered else None,
        "selective_accuracy_upper_bound": (correct + unresolved_answered) / answered if answered else None,
        "partial": counts["PARTIAL"], "incorrect_assertions": counts["INCORRECT"], "abstentions": counts["ABSTAIN"],
        "operational_errors": counts["OPERATIONAL_ERROR"], "unresolved": counts["UNRESOLVED_REVIEW"],
        "unresolved_support_count": sum(r["input_support"] == "UNRESOLVED" or r["citation_support"] == "UNRESOLVED" for r in rows),
        "input_support_counts": dict(Counter(r["input_support"] for r in rows)),
        "actual_citation_support_counts": dict(Counter(r["citation_support"] for r in rows)),
        "error_type_counts": dict(Counter(e for r in rows for e in r["error_types"])),
        "api_error_counts": dict(api_errors), "operational_status_counts": dict(Counter(r["actual_answer"]["status"] for r in rows if r["verdict"] == "OPERATIONAL_ERROR")),
        "operational_observations": _observations(rows), "structural_valid": validation_counts["valid"],
        "structural_invalid": validation_counts["invalid"], "structural_unchecked": validation_counts["unchecked"],
        "structural_error_counts": dict(validation_errors), "candidate_answers_without_valid_structure": invalid_answers,
        "calculation_gold_subset": {"qa_count": len(calculations), "content_correct": calc_correct,
            "answer_accuracy": calc_correct / len(calculations) if calculations else None,
            "verdict_counts": dict(Counter(r["verdict"] for r in calculations)), "operand_trace_accuracy_measured": False}}


def summarize(annotations):
    """Report all questions, each document, each category; no semantic re-judgment."""
    return {"qa_count": len(annotations) // 2, "annotation_count": len(annotations),
        "overall": [_metrics([r for r in annotations if r["arm"] == arm], arm) for arm in ARMS],
        "per_document": [_metrics([r for r in annotations if r["dataset"] == dataset and r["arm"] == arm], arm, dataset=dataset)
                         for dataset in DATASETS for arm in ARMS],
        "per_category": [_metrics([r for r in annotations if r["category"] == category and r["arm"] == arm], arm, category=category)
                         for category in sorted({r["category"] for r in annotations}) for arm in ARMS],
        "authority": "AI_ASSISTED_PROVISIONAL", "human_review_accepted": False, "service_promotion_approved": False}


def comparison_gate(summary, integrity=None):
    integrity = integrity or {}
    comparisons = []
    for dataset in (*DATASETS, "ALL"):
        rows = summary["overall"] if dataset == "ALL" else [r for r in summary["per_document"] if r["dataset"] == dataset]
        arms = {r["arm"]: r for r in rows}
        require(set(arms) == set(ARMS), "comparison arm matrix incomplete")
        baseline, candidate = arms["plain"], arms["citation_only"]
        delta = {"dataset": dataset,
            "correct_with_input_delta": candidate["correct_with_complete_input"] - baseline["correct_with_complete_input"],
            "incorrect_assertions_delta": candidate["incorrect_assertions"] - baseline["incorrect_assertions"],
            "answered_coverage_delta": candidate["answered_coverage_count"] - baseline["answered_coverage_count"],
            "candidate_answers_without_valid_structure": candidate["candidate_answers_without_valid_structure"]}
        delta["passes"] = (delta["correct_with_input_delta"] >= 0 and delta["incorrect_assertions_delta"] <= 0
                           and delta["answered_coverage_delta"] >= 0 and delta["candidate_answers_without_valid_structure"] == 0)
        comparisons.append(delta)
    complete = (summary["qa_count"] == 150 and summary["annotation_count"] == 300
                and all(r["qa_count"] == 50 for r in summary["per_document"]))
    pending = not complete or not all(integrity.get(k) is True for k in INTEGRITY_KEYS) or any(r["unresolved"] or r["unresolved_support_count"] for r in summary["overall"])
    status = ("FAIL_INTEGRITY" if any(integrity.get(k) is False for k in INTEGRITY_KEYS) else
              "PENDING_INTEGRITY_OR_REVIEW" if pending else "PASS_PROVISIONAL_RESEARCH_ONLY" if all(r["passes"] for r in comparisons) else "FAIL_QUALITY_OR_SAFETY")
    return {"quality_gate": status, "complete_300_matrix": complete, "integrity": {k: integrity.get(k) for k in INTEGRITY_KEYS},
            "per_document": comparisons[:-1], "overall": comparisons[-1], "human_review_accepted": False,
            "human_review_status": "PENDING", "service_promotion_approved": False,
            "rule": "NO_CORRECT_WITH_INPUT_DECREASE_NO_INCORRECT_INCREASE_NO_COVERAGE_DECREASE_ALL_DOCUMENTS_AND_TOTAL_VALID_CANDIDATE_ANSWER_STRUCTURE"}


class Reader:
    def __init__(self):
        self.reads = []

    def raw(self, path, role):
        data = Path(path).read_bytes()
        self.reads.append({"path": str(Path(path).resolve()), "sha256": hashlib.sha256(data).hexdigest(), "role": role})
        return data

    def read(self, path, role, jsonl=False):
        text = self.raw(path, role).decode("utf-8-sig")
        return [json.loads(line) for line in text.splitlines() if line.strip()] if jsonl else json.loads(text)


def _write(path, value, *, jsonl=False, text=False):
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


def render_html(packets, annotations, summary):
    by_key = {(r["dataset"], r["qa_id"], r["arm"]): r for r in annotations}
    parts = ['<!doctype html><html lang="vi"><meta charset="utf-8"><title>150 QA · plain và citation-only</title>',
        '<style>body{font:15px system-ui;margin:24px;color:#172231}table{border-collapse:collapse;width:100%}th,td{border:1px solid #bdc9d5;padding:12px;vertical-align:top}pre{white-space:pre-wrap;overflow-wrap:anywhere}th{background:#edf3f7}td{width:38%}td:first-child{width:24%}</style>',
        '<h1>150 câu hỏi · đáp án, verdict và nguồn kiểm chứng</h1><p>AI hỗ trợ, human review pending. Không phê duyệt nối service. Input proof không phải citation hay bằng chứng model đã sử dụng nguồn.</p>',
        '<details><summary>Tổng hợp và gate</summary><pre>' + escape(json.dumps(summary, ensure_ascii=False, indent=2)) + '</pre></details>',
        '<table><thead><tr><th>Câu hỏi</th><th>Plain</th><th>Citation-only</th></tr></thead><tbody>']
    for packet in packets:
        parts.append('<tr><td><b>' + escape(packet["dataset"] + " / " + packet["qa_id"]) + '</b><pre>' + escape(packet["question"]) + '</pre></td>')
        for arm in ARMS:
            row = by_key[packet["dataset"], packet["qa_id"], arm]
            answer = packet["answers"][arm]
            parts.append('<td><pre>' + escape(answer["answer_text"]) + '</pre><b>' + escape(row["verdict"]) + '</b><p>' + escape(row["rationale"]) + '</p><p>Input: ' + escape(row["input_support"]) + ' · Citation thực tế: ' + escape(row["citation_support"]) + '</p><details><summary>Status, citation thực tế và nguồn reviewer</summary><pre>' + escape(json.dumps({"actual_answer": answer, **{k: row[k] for k in ("source_refs", "input_refs", "citation_refs", "error_types")}}, ensure_ascii=False, indent=2)) + '</pre></details></td>')
        parts.append('</tr>')
    return ''.join(parts) + '</tbody></table></html>'


def compile_review(review, annotations_path, output):
    """Read only a verified post-joint-lock packet; write a new exclusive output."""
    review, annotations_path, output = map(lambda p: Path(p).resolve(), (review, annotations_path, output))
    require(not output.exists(), "append-only output already exists")
    reader = Reader()
    lock = reader.read(review / "packet_lock.json", "LOCK_GATE_ONLY")
    require(lock.get("PACKETS_LOCKED") is True and lock.get("qa_count") == 150 and lock.get("terminal_count") == 300
            and lock.get("generation_joint_lock_verified") is True, "verified 300 joint packet lock required before evaluation reads")
    pins = lock.get("artifact_pins", lock.get("pins"))
    require(isinstance(pins, dict) and {"packets.jsonl", "source_index.jsonl"}.issubset(pins), "packet artifact pins missing")
    for name, value in pins.items():
        path = (review / name).resolve()
        require(not Path(name).is_absolute() and path != review and path.is_relative_to(review), "packet pin path escape")
        expected = value.get("sha256") if isinstance(value, dict) else value
        require(isinstance(expected, str) and len(expected) == 64
                and hashlib.sha256(reader.raw(path, "HASH_ONLY_PACKET_PIN_CHECK")).hexdigest() == expected,
                "packet artifact pin drift: " + name)
    packets = reader.read(review / "packets.jsonl", "POST_JOINT_LOCK_PACKETS_GOLD_AND_ACTUAL_ANSWERS", True)
    sources = reader.read(review / "source_index.jsonl", "POST_JOINT_LOCK_CANONICAL_SOURCE_REGISTRY", True)
    registries = {d: {} for d in DATASETS}
    for row in sources:
        require(row.get("dataset") in registries and row.get("source_unit_id") not in registries[row["dataset"]], "source index duplicate or dataset mismatch")
        registries[row["dataset"]][row["source_unit_id"]] = row
    files = sorted(annotations_path.glob("*.jsonl")) if annotations_path.is_dir() else [annotations_path]
    require(bool(files), "annotation files missing")
    annotations = [row for path in files for row in reader.read(path, "POST_JOINT_LOCK_AI_ASSISTED_REVIEW_ANNOTATIONS", True)]
    validated = validate_annotations(packets, annotations, registries)
    summary = summarize(validated)
    summary.update(status="AI_ASSISTED_PROVISIONAL_REVIEW_COMPLETE_HUMAN_PENDING", new_api_calls=0,
        actual_citation_and_input_support_are_distinct_axes=True,
        limitations=["DEV và Gold được mở sau joint lock; không phải held-out generalization.",
                     "Source/quote hợp lệ không tự chứng minh semantic correctness; verdict do reviewer cung cấp.",
                     "Calculation answer accuracy không đo Decimal/backend hoặc operand trace accuracy.",
                     "Không suy missing usage bằng 0, không giả giá tiền hoặc tự chọn kết quả chạy lại."],
        comparison_gate=comparison_gate(summary, lock.get("integrity")))
    output.mkdir(parents=True)
    _write(output / "annotations.jsonl", validated, jsonl=True)
    _write(output / "summary.json", summary)
    _write(output / "query_answer_verdict.html", render_html(packets, validated, summary), text=True)
    _write(output / "access_log.json", {"reads": reader.reads, "new_api_calls": 0, "new_generation": False,
        "stage": "POST_VERIFIED_300_JOINT_PACKET_LOCK_EVALUATION_ONLY", "old_Gold_predictions_mutated": False})
    _write(output / "review_lock.json", {"status": summary["status"], "qa_count": 150, "annotation_count": 300,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source_packet_lock_sha256": hashlib.sha256((review / "packet_lock.json").read_bytes()).hexdigest(),
        "artifact_pins": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in output.iterdir() if p.is_file()}})
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review", required=True)
    parser.add_argument("--annotations", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    print(json.dumps(compile_review(args.review, args.annotations, args.output), ensure_ascii=True))


if __name__ == "__main__":
    main()
