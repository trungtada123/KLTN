from app.contexts.news.application.evaluation import (
    ndcg_at_k,
    percentile,
    promotion_gate,
    recall_at_k,
)


def report(**updates):
    value = {
        "split": "development",
        "labels_locked": True,
        "corpus_hash": "a",
        "protocol_hash": "fixed-protocol",
        "mechanical_claim_errors": 0,
        "human_review_complete": True,
        "human_unsupported_claim_rate": 0.0,
        "human_semantic_citation_correctness": 1.0,
        "cases_hash": "b",
        "lookahead_violations": 0,
        "citation_errors": 0,
        "citation_evaluated": True,
        "recall_at_8": 0.5,
        "ndcg_at_8": 0.6,
        "p95_seconds": 1.0,
    }
    value.update(updates)
    return value


def test_metrics_and_hybrid_promotion_require_measured_gains():
    assert recall_at_k(["b", "a"], {"a": 3, "c": 1}) == 0.5
    assert ndcg_at_k(["a", "c"], {"a": 3, "c": 1}) == 1
    assert percentile([1, 2, 3], 0.95) == 2.9
    assert promotion_gate(report(), report(recall_at_8=0.55))["approved"]
    assert not promotion_gate(report(), report(recall_at_8=0.54))["approved"]


def test_holdout_lookahead_and_unchecked_citations_block_promotion():
    for updates in (
        {"split": "holdout"},
        {"lookahead_violations": 1},
        {"citation_evaluated": False},
        {"p95_seconds": 16},
        {"corpus_hash": "different"},
        {"labels_locked": False},
        {"mechanical_claim_errors": 1},
        {"mechanical_claim_errors": None},
        {"human_review_complete": False},
        {"human_semantic_citation_correctness": None},
        {"human_unsupported_claim_rate": 0.1},
        {"protocol_hash": "different"},
    ):
        assert not promotion_gate(report(), report(recall_at_8=0.6, **updates))["approved"]
    assert promotion_gate(report(), report(ndcg_at_8=0.62), reranker=True)["approved"]
    assert not promotion_gate(report(), report(ndcg_at_8=0.619), reranker=True)["approved"]
