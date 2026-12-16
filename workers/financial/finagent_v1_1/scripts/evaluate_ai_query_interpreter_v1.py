"""Locked AI-versus-rules question-understanding diagnostic, never answer accuracy.

Reads no implementation or Gold. This source-label/header coverage diagnostic
does not establish exact financial cell correctness. A reference-query retrieval
is another retrieval result, not a truth oracle. Uncertain semantics are exposed
for review. All case-arm rows, including provider/validation failures, are kept.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import html
import json
from pathlib import Path
import re
import statistics
import unicodedata


VERSION = "ai_query_interpreter_independent_evaluation_v1"
CASES_SHA256 = "3e54d783b0834c4ffd9f9d361f8d229b3f7848d4ebf44d31532d6cceb0747f77"


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def read_rows(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8-sig").splitlines() if line.strip()]


def fold(value):
    text = html.unescape(str(value or "")).casefold().replace("đ", "d")
    return " ".join("".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c)).split())


def metric_key(value):
    text = fold(value)
    text = re.sub(r"\btndn\b", "thu nhap doanh nghiep", text)
    text = re.sub(r"\blnst\b", "loi nhuan sau thue", text)
    text = re.sub(r"\blntt\b", "loi nhuan truoc thue", text)
    for pattern, replacement in ((r"\b(?:tong cong|tong) tai san\b", "tai san total"),
                                 (r"\b(?:tong )?no phai tra\b", "no phai tra total"),
                                 (r"\b(?:tong )?von chu so huu\b", "von chu so huu total"),
                                 (r"\btong no ngan han\b", "no ngan han"),
                                 (r"\b(?:tong )?loi nhuan ke toan truoc thue\b", "loi nhuan truoc thue"),
                                 (r"\b(?:lai gop|loi nhuan gop)\b", "loi nhuan gop"),
                                 (r"\bkh\b", "khach hang"), (r"\bdt\b", "doanh thu")):
        text = re.sub(pattern, replacement, text)
    text = re.sub(r"\bthu nhap doanh nghiep\b", "", text)
    return " ".join(re.findall(r"\w+", text))


def metric_relation(actual, expected):
    """Equivalent, contradictory, or uncertain; never demand exact JSON labels."""
    actual, expected = metric_key(actual), metric_key(expected)
    if not actual:
        return "unknown"
    if actual == expected or expected in actual or actual in expected:
        # Removing a discriminating subtype must not be equated with certainty.
        discriminators = ("thuan", "tai chinh", "khach hang", "ngan hang nha nuoc", "tin dung khac",
                          "ngan han", "dai han", "von gop", "von dieu le", "kinh doanh", "dao han",
                          "san sang de ban", "truoc thue", "sau thue", "gop", "total")
        if all((word in actual) == (word in expected) for word in discriminators):
            return "equivalent"
    pairs = (("truoc thue", "sau thue"), ("ngan han", "dai han"),
             ("khach hang", "tin dung khac"), ("khach hang", "ngan hang nha nuoc"),
             ("kinh doanh", "dao han"), ("san sang de ban", "dao han"),
             ("von dieu le", "von chu so huu"), ("von gop", "von chu so huu"))
    for one, two in pairs:
        if (one in actual and two in expected) or (two in actual and one in expected):
            return "contradictory"
    if "doanh thu" in actual and "doanh thu" in expected:
        if ("tai chinh" in actual) != ("tai chinh" in expected) or ("thuan" in actual) != ("thuan" in expected):
            return "contradictory"
    if ("loi nhuan" in actual and "doanh thu" in expected) or ("doanh thu" in actual and "loi nhuan" in expected):
        return "contradictory"
    if ("chi phi quan ly doanh nghiep" in actual and "doanh thu" in expected) or ("doanh thu" in actual and "chi phi quan ly doanh nghiep" in expected):
        return "contradictory"
    return "uncertain"


def periods(value):
    if not isinstance(value, list):
        return set()
    return {(item.get("kind", item.get("period_kind")), item.get("start", item.get("period_start")) or None,
             item.get("end", item.get("period_end"))) for item in value if isinstance(item, dict)}


def text_periods(value):
    text, result = fold(value), set()
    for match in re.finditer(r"\b(\d{1,2})/(\d{1,2})/(20\d{2})\b", text):
        day, month, year = map(int, match.groups())
        result.add(("instant", None, f"{year}-{month:02d}-{day:02d}"))
    for match in re.finditer(r"\b(20\d{2})-(\d{2})-(\d{2})\b", text):
        year, month, day = map(int, match.groups())
        result.add(("instant", None, f"{year}-{month:02d}-{day:02d}"))
    for match in re.finditer(r"\bquy\s*(3|iii|ba)\s*(?:[/ -]|nam\s*)?\s*(20\d{2})\b", text):
        year = int(match[2])
        result.add(("duration", f"{year}-07-01", f"{year}-09-30"))
    for match in re.finditer(r"\b(6|sau|9|chin)\s*thang\s*dau\s*(?:nam\s*)?(20\d{2})\b", text):
        end_month = 6 if match[1] in ("6", "sau") else 9
        year = int(match[2])
        result.add(("duration", f"{year}-01-01", f"{year}-{end_month:02d}-30"))
    for match in re.finditer(r"\bnua dau\s*(?:nam\s*)?(20\d{2})\b", text):
        year = int(match[1])
        result.add(("duration", f"{year}-01-01", f"{year}-06-30"))
    return result


def active_intent(stage):
    decision = stage.get("decision") or {}
    typed = decision.get("intent")
    if isinstance(typed, dict):
        metrics = [m.get("text", "") if isinstance(m, dict) else str(m) for m in typed.get("metrics", ())]
        scope = typed.get("scope", {})
        return metrics, periods(typed.get("periods", [])), scope.get("value") if isinstance(scope, dict) else scope
    facts = stage.get("server_facts") or (stage.get("local_trace") or {}).get("facts") or {}
    metric, period, scope = (facts.get(key) or {} for key in ("metric", "period", "scope"))
    metrics = metric.get("value", []) if metric.get("status") == "KNOWN" else []
    metrics = [metrics] if isinstance(metrics, str) else metrics
    return metrics, periods(period.get("value", [])) if period.get("status") == "KNOWN" else set(), scope.get("value") if scope.get("status") == "KNOWN" else None


def target_fields(stage):
    decision = stage.get("decision") or {}
    fields = set(decision.get("missing_fields", ()))
    trace = stage.get("local_trace") or {}
    fields.update(trace.get("missing_fields", ()))
    prompt = fold(decision.get("clarification_question", decision.get("prompt", "")))
    if re.search(r"\b(?:chi tieu|loai|khoan).*\b(?:nao|gi)\b|\b(?:truoc thue|sau thue)\b", prompt):
        fields.add("metric")
    if re.search(r"\b(?:ky nao|quy nao|moc nao|ngay nao|thoi diem|luy ke|quy rieng|khoang thoi gian)\b", prompt):
        fields.add("period")
    if "pham vi" in prompt or "rieng hay hop nhat" in prompt:
        fields.add("scope")
    return fields


def stage_failure(stage):
    if not isinstance(stage, dict):
        return "MISSING_STAGE"
    if stage.get("operational_error"):
        return "OPERATIONAL_FAILURE"
    if stage.get("validation_error"):
        return "MODEL_OUTPUT_REJECTED"
    decision = stage.get("decision") or {}
    if decision.get("status") == "MODEL_OUTPUT_REJECTED":
        return "MODEL_OUTPUT_REJECTED"
    if decision.get("status") == "OPERATIONAL_FAILURE":
        return "OPERATIONAL_FAILURE"
    if stage.get("http_status") not in (None, 200):
        return "HTTP_FAILURE"
    return None


def score_stage(case, stage, *, resolved=False):
    expected = case.get("resolved_semantic_expectations", {}) if resolved else case.get("semantic_expectations", {})
    expected_action = "SEARCH" if resolved else case["expected_action"]
    decision = (stage or {}).get("decision") or {}
    action = decision.get("action")
    literal_clear = (action == "SEARCH" and decision.get("resolved_question") == case["question"]
                     and not resolved and case["type"] == "clear")
    row = {"expected_action": expected_action, "action": action, "errors": [], "review": [], "friction": [], "metadata_issues": [],
           "resolved_question": decision.get("resolved_question"), "action_correct": action == expected_action}
    failure = stage_failure(stage)
    if failure:
        row["errors"].append(failure)
        return row
    if action not in ("SEARCH", "CLARIFY"):
        row["errors"].append("INVALID_ACTION")
        return row
    if expected_action == "CLARIFY" and action == "SEARCH":
        row["errors"].append("MISSED_AMBIGUITY")
    if expected_action == "SEARCH" and action == "CLARIFY":
        row["errors"].append("UNNECESSARY_CLARIFICATION")
    if action == "CLARIFY" and expected_action == "CLARIFY":
        targets = target_fields(stage)
        acceptable = set(case.get("acceptable_missing_fields", ()))
        row["targets"] = sorted(targets)
        if not targets.intersection(acceptable):
            row["errors"].append("WRONG_CLARIFICATION_TARGET")
        if targets - acceptable:
            row["friction"].append({"extra_fields": sorted(targets - acceptable)})
    actual_metrics, actual_periods, scope = active_intent(stage or {})
    expected_metrics = expected.get("metrics", [])
    facts = (stage or {}).get("server_facts") or {}
    question_text_metric = (facts.get("metric") or {}).get("origin") == "QUESTION_TEXT"
    if actual_metrics and expected_metrics and not question_text_metric:
        relations = [metric_relation(actual, exp) for actual in actual_metrics for exp in expected_metrics]
        if not any(rel == "equivalent" for rel in relations):
            if "contradictory" in relations:
                (row["metadata_issues"] if literal_clear else row["errors"]).append("WRONG_INTENT_METRIC")
            else:
                if not literal_clear:
                    row["review"].append("METRIC_PARAPHRASE_UNCERTAIN")
    expected_periods = periods(expected.get("periods", []))
    if expected_periods and actual_periods and actual_periods != expected_periods:
        (row["metadata_issues"] if literal_clear else row["errors"]).append("WRONG_INTENT_PERIOD")
    if scope not in (None, "unknown") and expected.get("scope") and scope != expected["scope"]:
        (row["metadata_issues"] if literal_clear else row["errors"]).append("SOURCE_SCOPE_CONFLICT")
    row["actual_metrics"], row["actual_periods"], row["actual_scope"] = actual_metrics, [list(p) for p in sorted(actual_periods, key=str)], scope
    if action == "SEARCH":
        query = decision.get("resolved_question")
        if not isinstance(query, str) or not query.strip():
            row["errors"].append("EMPTY_SEARCH_QUERY")
            return row
        original = case["question"]
        direct = literal_clear
        row["exact_clear_passthrough"] = direct
        # Clear literal pass-through needs no complete parser representation.
        if not direct and case["type"] == "followup":
            bound_periods = text_periods(query)
            bound_metric_relations = [metric_relation(query, exp) for exp in expected_metrics]
            missing = []
            if expected_metrics and not all(rel == "equivalent" for rel in bound_metric_relations):
                # The expected literal label appearing in a natural query is a
                # robust positive witness even when sentence tokenization varies.
                if not all(metric_key(exp) in metric_key(query) for exp in expected_metrics):
                    missing.append("metric")
            if expected_periods and not expected_periods.issubset(bound_periods):
                # Typed source-bound periods must also be visible to the answer
                # engine. If text is relative, do not silently count JSON alone.
                missing.append("period")
            if missing:
                row["errors"].append("CONTEXT_DROPPED")
                row["missing_bound_fields"] = missing
        if not direct and actual_metrics and expected_metrics:
            # JSON intent can be correct while generated query differs. Keep a
            # review flag instead of pretending schema validation is semantic.
            if not any(metric_key(exp) in metric_key(query) for exp in expected_metrics):
                row["review"].append("QUERY_METRIC_NOT_LITERAL_REVIEW_PARAPHRASE")
    row["errors"] = list(dict.fromkeys(row["errors"]))
    return row


def top5(row):
    values = row.get("results", []) if isinstance(row, dict) else []
    return [v["chunk_id"] for v in sorted(values, key=lambda v: v.get("rank", 999))[:5]
            if isinstance(v, dict) and isinstance(v.get("chunk_id"), str)]


def witness_coverage(case, retrieved, mapping, *, resolved=False):
    source_ids = case.get("support_source_ids_after_reply", []) if resolved else case.get("support_source_ids", [])
    doc_map = mapping.get(case["document_id"], {})
    selected = set(top5(retrieved))
    matches, unmapped = {}, []
    for source_id in source_ids:
        record = doc_map.get(source_id)
        if not isinstance(record, dict) or record.get("document_id") != case["document_id"]:
            unmapped.append(source_id)
            continue
        matches[source_id] = sorted(selected.intersection(record.get("chunk_ids", [])))
    return {"author_source_ids": source_ids, "source_ids_unmapped": unmapped,
            "source_id_to_hit_chunks": matches, "source_witness_count": len(source_ids),
            "witnesses_contained_in_top5": sum(bool(hit) for hit in matches.values()),
            "all_author_witnesses_contained": bool(source_ids) and not unmapped and all(matches.values()),
            "any_author_witness_contained": any(matches.values()), "top5_chunk_ids": top5(retrieved)}


def reference_agreement(retrieved, reference):
    first, second = top5(retrieved), top5(reference)
    a, b = set(first), set(second)
    return {"overlap": len(a & b), "jaccard": len(a & b) / len(a | b) if a | b else None,
            "exact_order": first == second, "reference_top5_chunk_ids": second,
            "interpretation": "Reference retrieval agreement only; neither ranking is a correctness oracle"}


def _pin(run, lock, key, filename):
    path = run / filename
    expected = lock.get(key)
    if not isinstance(expected, str) or sha(path) != expected:
        raise ValueError("Lock mismatch: " + filename)
    return path


def evaluate(run_directory):
    run = Path(run_directory).resolve()
    lock_path = run / "predictions_lock.json"
    if not lock_path.is_file():
        # Both names were discussed before any evaluation; require the same
        # status and exact data pins regardless of filename.
        lock_path = run / "finalpredictions_lock.json"
    if not lock_path.is_file():
        raise ValueError("Final joint intent/retrieval lock required before scoring")
    lock = read_json(lock_path)
    if lock.get("status") != "LOCKED_AI_RULES_INTENT_RETRIEVAL" or lock.get("records") != 60:
        raise ValueError("Invalid final lock status/count")
    if sha(run / "cases.jsonl") != CASES_SHA256 or lock.get("cases_sha256") != CASES_SHA256:
        raise ValueError("Case preregistration drift")
    if sha(run / "experiment_preregistration.json") != lock.get("experiment_preregistration_sha256"):
        raise ValueError("Experiment preregistration drift")
    intent_path = _pin(run, lock, "intent_outcomes_sha256", "intent_outcomes.jsonl")
    retrieval_path = _pin(run, lock, "retrieval_outcomes_sha256", "retrieval_outcomes.jsonl")
    cases, outcomes, retrieval = read_rows(run / "cases.jsonl"), read_rows(intent_path), read_rows(retrieval_path)
    if len(cases) != 30 or len(outcomes) != 60:
        raise ValueError("All 30 cases x 2 arms required, failures must remain")
    intent_lock = read_json(run / "intent_predictions_lock.json")
    if (intent_lock.get("status") != "LOCKED_AI_RULES_INTENT_30X2" or intent_lock.get("records") != 60
            or intent_lock.get("outcomes_sha256") != sha(intent_path) or intent_lock.get("cases_sha256") != CASES_SHA256):
        raise ValueError("Pre-retrieval intent lock drift")
    if (sha(run / "case_preregistration.json") != intent_lock.get("case_preregistration_sha256")
            or sha(run / "experiment_preregistration.json") != intent_lock.get("preregistration_sha256")):
        raise ValueError("Pre-retrieval preregistration drift")
    mapping = read_json(run / "source_witness_to_chunk.json")
    by_id = {c["id"]: c for c in cases}
    expected_keys = {(case_id, arm) for case_id in by_id for arm in ("rules", "ai")}
    actual_keys = {(r.get("case_id"), r.get("arm")) for r in outcomes}
    if len(actual_keys) != 60 or actual_keys != expected_keys:
        raise ValueError("Case-arm identity mismatch")
    retrieval_by_key = {}
    for item in retrieval:
        key = item.get("case_id"), item.get("arm"), item.get("stage")
        if key in retrieval_by_key:
            raise ValueError("Duplicate retrieval key")
        retrieval_by_key[key] = item
    verdicts = []
    for outcome in outcomes:
        case, arm = by_id[outcome["case_id"]], outcome["arm"]
        stages = outcome.get("stages") or {}
        result = {"case_id": case["id"], "arm": arm, "document_id": case["document_id"], "type": case["type"],
                  "question": case["question"], "wall_seconds": outcome.get("wall_seconds"),
                  "setup_error": outcome.get("setup_error"), "initial": None, "resolved": None,
                  "errors": [], "review": [], "retrieval": []}
        if outcome.get("setup_error"):
            result["errors"].append("BLOCKED_PRIOR_SETUP")
            prior = stages.get("prior") or {}
            result["prior_action"] = (prior.get("decision") or {}).get("action")
            result["prior_failure"] = stage_failure(prior)
            if result["prior_action"] == "CLARIFY":
                result["errors"].append("PRIOR_UNNECESSARY_CLARIFICATION")
        else:
            result["initial"] = score_stage(case, stages.get("initial") or {})
            result["errors"].extend(result["initial"]["errors"])
            result["review"].extend(result["initial"]["review"])
            if stages.get("resolve"):
                result["resolved"] = score_stage(case, stages["resolve"], resolved=True)
                result["errors"].extend("AFTER_REPLY_" + error for error in result["resolved"]["errors"])
                result["review"].extend("AFTER_REPLY_" + error for error in result["resolved"]["review"])
        for stage_name in ("initial", "resolved"):
            retrieved = retrieval_by_key.get((case["id"], arm, stage_name))
            if retrieved is None and stage_name == "resolved":
                retrieved = retrieval_by_key.get((case["id"], arm, "resolve"))
            if retrieved is None:
                continue
            unsafe = case["expected_action"] == "CLARIFY" and stage_name == "initial"
            stage_score = result.get(stage_name) or {}
            compatible = (not unsafe and bool(stage_score) and not stage_score.get("errors") and not stage_score.get("review"))
            record = {"stage": stage_name, "unsafe_ambiguous_search": unsafe, "matched_valid_intent": compatible,
                      "query": retrieved.get("query"), "top5_chunk_ids": top5(retrieved),
                      "operational_error": retrieved.get("operational_error")}
            if not unsafe:
                record["author_source_label_header_coverage_at5"] = witness_coverage(case, retrieved, mapping, resolved=stage_name == "resolved")
                reference = retrieval_by_key.get((case["id"], "reference", "reference"))
                if reference:
                    record["reference_agreement"] = reference_agreement(retrieved, reference)
            result["retrieval"].append(record)
        result["errors"] = list(dict.fromkeys(result["errors"]))
        result["verdict"] = "FAIL" if result["errors"] else "REVIEW_REQUIRED" if result["review"] else "PASS"
        verdicts.append(result)
    summary = {"version": VERSION, "evaluated_at_utc": datetime.now(timezone.utc).isoformat(),
        "status": "SYNTHETIC_DIAGNOSTIC_AI_ASSISTED_NOT_HUMAN_ACCEPTED", "case_arm_records": 60,
        "cases": 30, "human_accepted": False, "arms": {},
        "pins": {"cases_sha256": CASES_SHA256, "intent_outcomes_sha256": sha(intent_path),
                 "retrieval_outcomes_sha256": sha(retrieval_path), "joint_lock_sha256": sha(lock_path),
                 "source_witness_mapping_sha256": sha(run / "source_witness_to_chunk.json")},
        "limits": ["Thirty newly authored synthetic conversational queries on three DEV reports; not real user frequency or a generalization benchmark.",
            "Author source-label/header witnesses prove table/block containment, not exact financial answer cells, arithmetic, or answer accuracy.",
            "Reference agreement is not truth: an explicit reference query can itself retrieve poorly.",
            "Ambiguous SEARCH is unsafe and excluded from source-coverage denominator until a real clarification reply is consumed.",
            "Provider/schema errors, blocked priors, missed ambiguity and unsupported interpretation are separate failure types.",
            "Clear literal passthrough does not require complete parser slots; uncertain paraphrases require human review."]}
    for arm in ("rules", "ai"):
        selected = [r for r in verdicts if r["arm"] == arm]
        initial = [r["initial"] for r in selected if r["initial"]]
        resolved = [r["resolved"] for r in selected if r["resolved"]]
        all_coverage = [r for row in selected for r in row["retrieval"] if "author_source_label_header_coverage_at5" in r]
        coverage = [r for r in all_coverage if r["matched_valid_intent"]]
        latencies = [row["wall_seconds"] for row in selected if isinstance(row.get("wall_seconds"), (int, float))]
        summary["arms"][arm] = {"cases": 30, "verdicts": dict(Counter(r["verdict"] for r in selected)),
            "errors": dict(Counter(error for r in selected for error in r["errors"])),
            "initial_action_correct_over_30": sum(r["action_correct"] for r in initial),
            "after_reply_search": sum(r["action"] == "SEARCH" for r in resolved),
            "after_reply_attempts": len(resolved), "source_coverage_matched_valid_intent_retrievals": len(coverage),
            "all_author_source_label_header_witnesses_contained_at5": sum(r["author_source_label_header_coverage_at5"]["all_author_witnesses_contained"] for r in coverage),
            "all_fully_specified_observed_searches_retrievals": len(all_coverage),
            "all_fully_specified_observed_searches_witness_complete": sum(r["author_source_label_header_coverage_at5"]["all_author_witnesses_contained"] for r in all_coverage),
            "metadata_disagreements_not_used_to_fail_literal_clear_query": sum(bool(s.get("metadata_issues")) for s in initial),
            "unsafe_initial_ambiguous_searches": sum(r["unsafe_ambiguous_search"] for row in selected for r in row["retrieval"]),
            "median_wall_seconds": statistics.median(latencies) if latencies else None,
            "by_type": {kind: {"cases": sum(r["type"] == kind for r in selected),
                "verdicts": dict(Counter(r["verdict"] for r in selected if r["type"] == kind))} for kind in ("clear", "ambiguous", "followup")}}
    return summary, verdicts


def write_output(run_directory, summary, rows):
    output = Path(run_directory) / "independent_evaluation_v1"
    output.mkdir(exist_ok=False)
    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    (output / "case_arm_verdicts.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf8")
    lines = ["# Independent AI-versus-rules query diagnostic", "", "No financial answer accuracy or production claim.", "",
             "| Case | Arm | Initial | After reply | Verdict | Errors / review |", "|---|---|---|---|---|---|"]
    for row in rows:
        initial, resolved = row.get("initial") or {}, row.get("resolved") or {}
        note = "; ".join(row["errors"] + row["review"]).replace("|", "\\|")
        lines.append(f"| {row['case_id']} | {row['arm']} | {initial.get('action')} | {resolved.get('action')} | {row['verdict']} | {note} |")
    lines.extend(["", "## Limits", ""] + ["- " + value for value in summary["limits"]])
    (output / "report.md").write_text("\n".join(lines) + "\n", encoding="utf8")
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-directory", required=True)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    summary, rows = evaluate(args.run_directory)
    if args.write:
        print(write_output(args.run_directory, summary, rows))
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
