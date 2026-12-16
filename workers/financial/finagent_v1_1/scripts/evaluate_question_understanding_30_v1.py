"""Read-only scoring of the pinned, synthetic question-understanding diagnostic.

This evaluator never imports the interpreter. It assesses intent, clarification
and API flow, not financial answers. Its bounded text checks are disclosed; a
case not deterministically decidable is marked for review rather than awarded
an invented semantic verdict. Original inputs and predictions are never edited.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import html
import json
from pathlib import Path
import re
import unicodedata


VERSION = "question_understanding_30_independent_evaluator_v1"
CASES_SHA256 = "0871e9dc64449336176f1ffd98c4072ff13b597c1aa56ed71bf581453d865875"
PREREGISTRATION_SHA256 = "cb38bfbb898b9ce5ea318ac8e73b4e397d665e00ec0046c6a8379d6fd76b5ebf"


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def load_jsonl(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8-sig").splitlines() if line.strip()]


def fold(text):
    raw = html.unescape(str(text or "")).casefold().replace("đ", "d")
    return re.sub(r"\s+", " ", "".join(c for c in unicodedata.normalize("NFD", raw)
                     if not unicodedata.combining(c))).strip()


def metric_codes(value):
    text = fold(" ".join(str(x) for x in value) if isinstance(value, (list, tuple)) else value)
    result = set()
    for name, pattern in (("before_tax", r"\b(?:truoc thue|lntt)\b"),
                          ("after_tax", r"\b(?:sau thue|lnst)\b"),
                          ("gross", r"\b(?:lai gop|loi nhuan gop)\b")):
        if re.search(pattern, text):
            result.add(name)
    return result


def text_periods(text):
    """Independent comparison recognizer, including natural test paraphrases.

    Its output is evidence for comparison, never a replacement retrieval query.
    The original clear-question invariant does not depend on this recognizer.
    """
    text = fold(text)
    numbers = {"1": 1, "2": 2, "3": 3, "4": 4, "i": 1, "ii": 2, "iii": 3, "iv": 4,
               "mot": 1, "hai": 2, "ba": 3, "bon": 4}
    periods = set()
    for match in re.finditer(r"\bquy\s+(iii|ii|iv|i|[1-4]|mot|hai|ba|bon)\s*(?:[/\-]|nam\s*)?\s*(20\d{2})\b", text):
        quarter, year = numbers[match[1]], int(match[2])
        start_month, end_month = quarter * 3 - 2, quarter * 3
        end_day = 31 if end_month in (3, 12) else 30
        periods.add(("duration", f"{year}-{start_month:02d}-01", f"{year}-{end_month:02d}-{end_day}"))
    for match in re.finditer(r"\b(sau|chin|ba|6|9|3|12|muoi hai)\s+thang\s+dau\s*(?:nam\s*)?(20\d{2})\b", text):
        month = {"sau": 6, "chin": 9, "ba": 3, "muoi hai": 12}.get(match[1])
        month = month if month is not None else int(match[1])
        year = int(match[2])
        day = 31 if month in (3, 12) else 30
        periods.add(("duration", f"{year}-01-01", f"{year}-{month:02d}-{day}"))
    for match in re.finditer(r"\bnua\s+dau\s*(?:nam\s*)?(20\d{2})\b", text):
        year = int(match[1])
        periods.add(("duration", f"{year}-01-01", f"{year}-06-30"))
    return periods


def period_tuples(value):
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return set()
    return {(item.get("kind", item.get("period_kind")), item.get("start", item.get("period_start")),
             item.get("end", item.get("period_end"))) for item in value if isinstance(item, dict)}


def known(facts, key):
    value = facts.get(key, {}) if isinstance(facts, dict) else {}
    return value if isinstance(value, dict) and value.get("status") == "KNOWN" else None


def _active_additions(resolved, original):
    """Exclude untouched explicit text from rewrite contradiction inspection."""
    if resolved == original:
        return ""
    return resolved[len(original):] if resolved.startswith(original) else resolved


def _targets(trace, decision):
    targets = set(trace.get("missing_fields", ())) if isinstance(trace, dict) else set()
    questions = trace.get("questions", ()) if isinstance(trace, dict) else ()
    targets.update(q.get("field") for q in questions if isinstance(q, dict) and q.get("field"))
    # The rich trace is only a reproducibility sidecar; the user-visible prompt
    # must also ask about the field. A hidden missing_fields value is not enough.
    prompt = fold(decision.get("prompt", ""))
    visible = set()
    if re.search(r"\b(?:loai loi nhuan|loi nhuan.*(?:truoc thue|sau thue)|chi tieu nao)\b", prompt):
        visible.add("metric")
    if re.search(r"\b(?:ky nao|quy nao|khoang thoi gian|quy rieng|luy ke|ky do|dang so voi ky)\b", prompt):
        visible.add("period")
    if re.search(r"\b(?:pham vi|doi tai lieu|bao cao hop nhat|bao cao rieng)\b", prompt):
        visible.add("scope")
    return targets, visible


def score_case(case, outcome):
    """Return independent error flags and a transparent deterministic verdict."""
    result = {"case_id": case["id"], "document_id": case["document_id"], "type": case["type"],
              "question": case["question"], "expected_action": case["expected_action"],
              "actual_action": None, "errors": [], "friction": [], "review_reasons": [],
              "checks": {}, "semantic_expectations": case.get("semantic_expectations", {}),
              "verdict": "PASS", "automatic_review": True, "human_accepted": False}
    decision = outcome.get("decision") or {}
    trace = outcome.get("local_trace") or {}
    facts = outcome.get("server_facts")
    facts = facts if isinstance(facts, dict) else trace.get("facts", {})
    result["actual_action"] = decision.get("action")
    result["resolved_question"] = decision.get("resolved_question")
    result["prompt"] = decision.get("prompt")
    expected = case.get("semantic_expectations", {})
    errors, review = result["errors"], result["review_reasons"]
    prior = outcome.get("prior") or {}
    prior_decision = prior.get("decision") or {}
    if case.get("prior_question") and (prior_decision.get("action") != case.get("expected_prior_action", "SEARCH")):
        result["verdict"] = "BLOCKED_SETUP"
        errors.append("PRIOR_NOT_SEARCH")
        if prior_decision.get("action") == "CLARIFY":
            errors.append("PRIOR_UNNECESSARY_CLARIFICATION")
        else:
            result["review_reasons"].append("Prior session unavailable; no valid intent history was fabricated")
        result["checks"]["setup_error"] = outcome.get("setup_error", "PRIOR_NOT_SEARCH")
        return result
    if outcome.get("operational_error") or not isinstance(outcome.get("http_status"), int) or outcome["http_status"] != 200:
        errors.append("OPERATIONAL_FAILURE")
        result["verdict"] = "OPERATIONAL_FAILURE"
        result["checks"]["http_status"] = outcome.get("http_status")
        return result
    parity = outcome.get("parity") or {}
    if parity.get("action") is False or parity.get("facts") is False:
        errors.append("TRACE_API_PARITY_FAILURE")
        review.append("Local trace and actual API decision/facts do not match")
    action = decision.get("action")
    if action not in ("SEARCH", "CLARIFY"):
        errors.append("INVALID_ACTION")
    elif case["expected_action"] == "CLARIFY" and action == "SEARCH":
        errors.append("MISSED_AMBIGUITY")
    elif case["expected_action"] == "SEARCH" and action == "CLARIFY":
        errors.append("UNNECESSARY_CLARIFICATION")
    result["checks"]["action_correct"] = action == case["expected_action"]
    if action == "CLARIFY":
        targets, visible = _targets(trace, decision)
        acceptable = set(case.get("acceptable_missing_fields", ()))
        result["checks"]["clarification_targets"] = sorted(targets)
        result["checks"]["visible_prompt_targets"] = sorted(visible)
        result["checks"]["acceptable_targets"] = sorted(acceptable)
        if acceptable and not targets.intersection(acceptable):
            errors.append("WRONG_CLARIFICATION_TARGET")
        elif acceptable and not visible.intersection(acceptable):
            review.append("Prompt wording needs manual confirmation that it asks the intended missing field")
        extra = targets - acceptable
        if extra:
            result["friction"].append({"kind": "EXTRA_CLARIFICATION_FIELDS", "fields": sorted(extra)})
    # Known slots can contradict intent. UNKNOWN slots do not imply failure.
    metric = known(facts, "metric")
    actual_metric = metric_codes(metric.get("value")) if metric else set()
    expected_metric = expected.get("metric")
    if expected_metric and actual_metric and actual_metric != {expected_metric}:
        errors.append("WRONG_INTENT_METRIC")
    period = known(facts, "period")
    actual_periods = period_tuples(period.get("value")) if period else set()
    expected_periods = period_tuples(expected.get("periods", []))
    explicit_text = case["question"] + " " + case.get("prior_question", "")
    explicit_periods = text_periods(explicit_text)
    explicit_scope_separate = bool(re.search(r"\b(?:rieng|cong ty me)\b", fold(explicit_text)))
    if expected_periods and actual_periods and actual_periods != expected_periods:
        errors.append("WRONG_INTENT_PERIOD" if expected_periods.intersection(explicit_periods)
                      else "SOURCE_CONTRACT_PERIOD_CONFLICT")
    scope = known(facts, "scope")
    if expected.get("scope") and scope and scope.get("value") != expected["scope"]:
        errors.append("WRONG_INTENT_SCOPE" if explicit_scope_separate else "SOURCE_CONTRACT_SCOPE_CONFLICT")
    result["checks"]["known_metric_codes"] = sorted(actual_metric)
    result["checks"]["known_periods"] = [list(v) for v in sorted(actual_periods, key=str)]
    result["checks"]["known_scope"] = scope.get("value") if scope else None
    if action == "SEARCH":
        resolved = decision.get("resolved_question")
        if not isinstance(resolved, str) or not resolved.strip():
            errors.append("EMPTY_RESOLVED_QUESTION")
            resolved = ""
        original = case["question"]
        additions = _active_additions(resolved, original)
        result["checks"]["exact_original_passthrough"] = resolved == original
        added_metrics, added_periods = metric_codes(additions), text_periods(additions)
        if expected_metric and added_metrics and added_metrics != {expected_metric}:
            # A quoted prior question can mention the old metric. Do not infer
            # which is active from token presence; request a human read instead.
            if case["type"] == "followup" and "yeu cau truoc da xac nhan" in fold(additions):
                review.append("Resolved text quotes a prior metric; verify the final active metric")
            else:
                errors.append("WRONG_INTENT_ADDED_METRIC")
        if expected_periods and added_periods and not added_periods.issubset(expected_periods):
            if case["type"] == "followup" and "thay ky cu bang ky moi" in fold(additions):
                review.append("Resolved text quotes an old interval; verify the final active interval")
            else:
                errors.append("WRONG_INTENT_ADDED_PERIOD" if expected_periods.intersection(explicit_periods)
                              else "SOURCE_CONTRACT_ADDED_PERIOD_CONFLICT")
        if expected.get("scope") == "separate" and re.search(r"\b(?:pham vi|bao cao) hop nhat\b", fold(additions)):
            errors.append("WRONG_INTENT_ADDED_SCOPE" if explicit_scope_separate else "SOURCE_CONTRACT_ADDED_SCOPE_CONFLICT")
        # Clear unchanged queries are sufficient even when slots stay UNKNOWN.
        # Followups need their inherited meaning in the actual answer input;
        # server history alone is not forwarded by /v1/query/answer.
        if case["type"] == "followup":
            bound_metric = metric_codes(resolved)
            bound_periods = text_periods(resolved)
            missing = []
            if expected_metric and expected_metric not in bound_metric:
                missing.append("metric")
            if expected_periods and not expected_periods.issubset(bound_periods):
                missing.append("period")
            if missing:
                errors.append("CONTEXT_DROPPED")
                result["checks"]["missing_from_bound_followup"] = missing
            result["checks"]["followup_bound_metric_codes"] = sorted(bound_metric)
            result["checks"]["followup_bound_periods"] = [list(v) for v in sorted(bound_periods, key=str)]
        elif additions and not actual_metric and not actual_periods and additions.strip():
            review.append("Nontrivial rewrite lacks typed corroboration; inspect preserved explicit intent")
    result["errors"] = list(dict.fromkeys(errors))
    result["review_reasons"] = list(dict.fromkeys(review))
    result["verdict"] = "FAIL" if errors else "REVIEW_REQUIRED" if review else "PASS"
    return result


def evaluate(run_directory):
    run = Path(run_directory).resolve()
    lock_path = run / "predictions_lock.json"
    if not lock_path.is_file():
        raise ValueError("Predictions must be locked before evaluation")
    lock = load_json(lock_path)
    if lock.get("status") != "LOCKED_QUESTION_UNDERSTANDING_30" or lock.get("records") != 30:
        raise ValueError("Invalid prediction lock status/count")
    cases_path, prereg_path = run / "cases.jsonl", run / "preregistration.json"
    if (digest(cases_path) != CASES_SHA256 or digest(prereg_path) != PREREGISTRATION_SHA256
            or lock.get("cases_sha256") != CASES_SHA256
            or lock.get("preregistration_sha256") != PREREGISTRATION_SHA256):
        raise ValueError("Preregistered cases or registration drift")
    outcomes_path = run / "outcomes.jsonl"
    if digest(outcomes_path) != lock.get("outcomes_sha256"):
        raise ValueError("Locked outcomes drift")
    cases, outcomes = load_jsonl(cases_path), load_jsonl(outcomes_path)
    if len(cases) != 30 or len(outcomes) != 30:
        raise ValueError("All 30 cases, including operational/setup failures, are required")
    by_id = {row.get("case_id"): row for row in outcomes}
    if len(by_id) != 30 or set(by_id) != {row["id"] for row in cases}:
        raise ValueError("Outcome IDs must match all unique case IDs")
    rows = [score_case(case, by_id[case["id"]]) for case in cases]
    grouped = {}
    for field in ("document_id", "type"):
        grouped[field] = {}
        for value in sorted({row[field] for row in rows}):
            selected = [row for row in rows if row[field] == value]
            grouped[field][value] = {"cases": len(selected), "verdicts": dict(Counter(row["verdict"] for row in selected)),
                "action_correct": sum(row["checks"].get("action_correct", False) for row in selected)}
    errors = Counter(error for row in rows for error in row["errors"])
    summary = {"version": VERSION, "evaluated_at_utc": datetime.now(timezone.utc).isoformat(),
        "status": "DIAGNOSTIC_AI_ASSISTED_REVIEW_NOT_HUMAN_ACCEPTED", "cases": 30,
        "verdicts": dict(Counter(row["verdict"] for row in rows)), "errors": dict(sorted(errors.items())),
        "three_requested_error_classes": {
            "missed_ambiguity": errors["MISSED_AMBIGUITY"],
            "unnecessary_clarification_current_question": errors["UNNECESSARY_CLARIFICATION"],
            "unnecessary_clarification_prior_setup": errors["PRIOR_UNNECESSARY_CLARIFICATION"],
            "wrong_intent_contradiction": sum(any(error.startswith("WRONG_INTENT_") for error in row["errors"]) for row in rows)},
        "incomplete_followup_context_dropped": errors["CONTEXT_DROPPED"],
        "action_correct_over_all_30": sum(row["checks"].get("action_correct", False) for row in rows),
        "friction_cases": sum(bool(row["friction"]) for row in rows),
        "by_group": grouped, "human_accepted": False,
        "pins": {"cases_sha256": CASES_SHA256, "preregistration_sha256": PREREGISTRATION_SHA256,
                 "outcomes_sha256": digest(outcomes_path), "predictions_lock_sha256": digest(lock_path)},
        "limits": ["Fixed 30 synthetic Vietnamese profit questions on three DEV reports, authored code blind.",
            "Evaluator/coordinator previously saw implementation; this is not globally blind or human acceptance.",
            "No financial answers, retrieval quality, arithmetic, representative user frequency, or production accuracy are scored.",
            "Unknown parser slots do not fail an otherwise clear original-question SEARCH.",
            "Contradictory active constraints and missing inherited context are separate error classes.",
            "Deterministic field and bounded linguistic checks identify auditable errors; unresolved semantics require manual review."]}
    return summary, rows


def write_outputs(run_directory, summary, rows):
    output = Path(run_directory) / "evaluation_independent_v1"
    output.mkdir(exist_ok=False)
    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    (output / "case_verdicts.jsonl").write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf8")
    lines = ["# Question-understanding diagnostic: independent review", "", "Thirty fixed synthetic cases; no financial answer or production accuracy claim.",
             "", f"Verdicts: {json.dumps(summary['verdicts'], ensure_ascii=False)}", "",
             "| Case | Expected → actual | Verdict | Errors / review |", "|---|---|---|---|"]
    for row in rows:
        details = "; ".join(row["errors"] + row["review_reasons"]).replace("|", "\\|")
        lines.append(f"| {row['case_id']} | {row['expected_action']} → {row['actual_action']} | {row['verdict']} | {details} |")
    lines.extend(["", "## Limits", ""] + ["- " + line for line in summary["limits"]])
    (output / "report.md").write_text("\n".join(lines) + "\n", encoding="utf8")
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-directory", required=True)
    parser.add_argument("--write", action="store_true", help="Write new evaluation files; never overwrite")
    args = parser.parse_args()
    summary, rows = evaluate(args.run_directory)
    if args.write:
        output = write_outputs(args.run_directory, summary, rows)
        print(str(output))
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
