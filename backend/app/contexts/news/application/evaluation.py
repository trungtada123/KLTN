"""Offline retrieval metrics and conservative promotion gates for frozen research runs."""

from __future__ import annotations

import math
from collections.abc import Sequence


def recall_at_k(ranked: Sequence[str], relevant: dict[str, int], k: int = 8) -> float:
    positive = {key for key, grade in relevant.items() if grade > 0}
    return len(set(ranked[:k]) & positive) / len(positive) if positive else 0.0


def ndcg_at_k(ranked: Sequence[str], relevant: dict[str, int], k: int = 8) -> float:
    def dcg(grades):
        return sum((2**grade - 1) / math.log2(index + 2) for index, grade in enumerate(grades))

    ideal = dcg(sorted(relevant.values(), reverse=True)[:k])
    actual = dcg([relevant.get(key, 0) for key in ranked[:k]])
    return actual / ideal if ideal else 0.0


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    position = (len(ordered) - 1) * p
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def promotion_gate(baseline: dict, candidate: dict, *, reranker: bool = False) -> dict:
    reasons = []
    for report in (baseline, candidate):
        if report.get("split") != "development":
            reasons.append("holdout_cannot_select_configuration")
        if not report.get("labels_locked"):
            reasons.append("human_labels_not_locked")
        if report.get("lookahead_violations", 0) != 0:
            reasons.append("lookahead_detected")
        if not report.get("citation_evaluated"):
            reasons.append("citations_not_evaluated")
        if report.get("citation_errors", 0) != 0:
            reasons.append("citation_error_detected")
        if report.get("mechanical_claim_errors") != 0:
            reasons.append("mechanical_claim_error_or_unchecked")
        if (
            report.get("human_unsupported_claim_rate") is None
            or report.get("human_semantic_citation_correctness") is None
            or not report.get("human_review_complete")
        ):
            reasons.append("human_claim_review_incomplete")
        elif (
            report["human_unsupported_claim_rate"] != 0
            or report["human_semantic_citation_correctness"] != 1
        ):
            reasons.append("unsupported_or_miscited_claim")
    if baseline.get("corpus_hash") != candidate.get("corpus_hash") or baseline.get(
        "cases_hash"
    ) != candidate.get("cases_hash"):
        reasons.append("corpus_or_case_budget_changed")
    if not baseline.get("protocol_hash") or baseline.get("protocol_hash") != candidate.get(
        "protocol_hash"
    ):
        reasons.append("generator_validator_or_budget_changed")
    if candidate.get("p95_seconds", float("inf")) > 15:
        reasons.append("snapshot_p95_exceeds_15_seconds")
    if reranker:
        if candidate.get("ndcg_at_8", 0) - baseline.get("ndcg_at_8", 0) < 0.02 - 1e-9:
            reasons.append("reranker_ndcg_gain_below_002")
    else:
        if candidate.get("recall_at_8", 0) - baseline.get("recall_at_8", 0) < 0.05 - 1e-9:
            reasons.append("hybrid_recall_gain_below_5pp")
        if candidate.get("ndcg_at_8", 0) < baseline.get("ndcg_at_8", 0):
            reasons.append("ndcg_regressed")
    return {"approved": not reasons, "reasons": list(dict.fromkeys(reasons))}


def validate_case_labels(cases: list[dict], documents: set[str]) -> None:
    if (
        len(cases) != 60
        or sum(case["split"] == "development" for case in cases) != 30
        or sum(case["split"] == "holdout" for case in cases) != 30
    ):
        raise ValueError("Research requires exactly 60 cases, 30 development and 30 holdout")
    groups: dict[str, set[str]] = {}
    double = 0
    for case in cases:
        if case["event_group"].startswith("pending-"):
            raise ValueError("Bind real event/time groups before locking labels")
        groups.setdefault(case["event_group"], set()).add(case["split"])
        if (
            case.get("annotation_status") != "locked"
            or not case.get("as_of")
            or not isinstance(case.get("expected_abstain"), bool)
        ):
            raise ValueError(f"Incomplete human labels for {case['id']}")
        annotators = set(case.get("annotators", []))
        if not annotators:
            raise ValueError("At least one human annotator is required per case")
        double += len(annotators) >= 2
        qrels = case.get("qrels", {})
        if any(key not in documents or grade not in {0, 1, 2, 3} for key, grade in qrels.items()):
            raise ValueError("Qrels must reference exact corpus IDs with grades 0..3")
        if not case["expected_abstain"] and not any(grade > 0 for grade in qrels.values()):
            raise ValueError("Answerable cases require positive relevance labels")
    if any(len(splits) != 1 for splits in groups.values()):
        raise ValueError("The same event/time group must not cross development and holdout")
    if double < math.ceil(len(cases) * 0.2):
        raise ValueError("At least 20% of cases require two independent human annotators")
