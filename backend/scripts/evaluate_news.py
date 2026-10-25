"""Evaluate a labeled frozen corpus offline; pending templates cannot produce research scores."""

import argparse
import hashlib
import json
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.contexts.news.application.evaluation import (
    ndcg_at_k,
    percentile,
    promotion_gate,
    recall_at_k,
    validate_case_labels,
)
from app.contexts.news.application.planner import plan_news_query
from app.contexts.news.application.service import NewsService, validate_claim
from app.contexts.news.domain.models import NewsDocument
from app.contexts.news.infrastructure.retrieval import retrieve_news
from app.contexts.news.infrastructure.semantic_retrieval import make_ranker

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

parser = argparse.ArgumentParser()
parser.add_argument("--corpus", type=Path)
parser.add_argument("--cases", type=Path)
parser.add_argument(
    "--method", choices=["bm25", "dense", "hybrid", "hybrid_reranker"], default="bm25"
)
parser.add_argument("--split", choices=["development", "holdout"], default="development")
parser.add_argument("--device", default="cpu")
parser.add_argument("--no-background", action="store_true")
parser.add_argument("--no-validator", action="store_true", help="Offline ablation only")
parser.add_argument("--human-review", type=Path, help="Independent review bound to run_hash")
parser.add_argument("--out", type=Path, required=True)
parser.add_argument("--baseline", type=Path)
parser.add_argument("--candidate", type=Path)
args = parser.parse_args()
if args.baseline and args.candidate:
    output = promotion_gate(
        json.loads(args.baseline.read_text()),
        json.loads(args.candidate.read_text()),
        reranker=args.method == "hybrid_reranker",
    )
else:
    if not args.corpus or not args.cases:
        parser.error("--corpus and --cases are required")
    corpus = json.loads(args.corpus.read_text(encoding="utf-8"))
    claimed_hash = corpus.pop("corpus_hash")
    actual_hash = hashlib.sha256(
        json.dumps(corpus, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    if claimed_hash != actual_hash:
        raise ValueError("Frozen corpus hash mismatch")
    cases = json.loads(args.cases.read_text(encoding="utf-8"))["cases"]
    docs = [NewsDocument.model_validate(item) for item in corpus["documents"]]
    validate_case_labels(cases, {doc.id for doc in docs})
    cases_hash = hashlib.sha256(args.cases.read_bytes()).hexdigest()
    ranker = make_ranker(args.method, device=args.device)
    selected = [case for case in cases if case["split"] == args.split]
    details, times, violations = [], [], 0
    citation_errors = 0
    mechanical_claim_errors = 0
    document_map = {doc.id: doc for doc in docs}
    # Warm model/cache once. Cold start is reported separately from measured queries.
    warm_query = plan_news_query(
        selected[0]["question"], context_as_of=datetime.fromisoformat(selected[0]["as_of"])
    )
    started = time.perf_counter()
    retrieve_news(warm_query, docs, ranker)
    cold = time.perf_counter() - started
    for case in selected:
        query = plan_news_query(
            case["question"],
            context_as_of=datetime.fromisoformat(case["as_of"]),
            snapshot_id=corpus["snapshot_id"],
        )
        if args.no_background:
            query = query.model_copy(update={"include_background": False})
        started = time.perf_counter()
        answer = NewsService(ranker, validate_claims=not args.no_validator).answer(
            query, docs, corpus["snapshot_id"]
        )
        elapsed = time.perf_counter() - started
        times.append(elapsed)
        ranked = list(
            dict.fromkeys(
                evidence["source_document_id"]
                for claim in answer["claims"]
                for evidence in claim.get("evidence", [])
            )
        )
        returned_documents = [document_map[key] for key in ranked]
        violations += sum(
            max(
                value
                for value in (
                    doc.published_at,
                    doc.updated_at,
                    doc.first_seen_at,
                    doc.ingested_at,
                    doc.available_at,
                    doc.annotation_known_at,
                )
                if value is not None
            )
            > query.as_of
            for doc in returned_documents
        )
        for claim in answer["claims"]:
            valid, errors = validate_claim(claim, document_map, query.as_of)
            if claim.get("evidence"):
                mechanical_claim_errors += not valid
            for evidence in claim.get("evidence", []):
                doc = document_map.get(evidence["source_document_id"])
                citation_errors += (
                    doc is None
                    or doc.text[evidence["char_start"] : evidence["char_end"]] != evidence["quote"]
                    or doc.content_hash != evidence["source_hash"]
                )

        details.append(
            {
                "id": case["id"],
                "ranked": ranked,
                "recall_at_8": recall_at_k(ranked, case["qrels"]),
                "ndcg_at_8": ndcg_at_k(ranked, case["qrels"]),
                "abstained": not ranked,
                "expected_abstain": case["expected_abstain"],
                "seconds": elapsed,
                "freshness": sum(
                    bool(doc.published_at and doc.published_at >= query.window_start)
                    for doc in returned_documents
                )
                / max(1, len(returned_documents)),
                "ongoing_evidence": [
                    doc.id
                    for doc in returned_documents
                    if doc.published_at and doc.published_at < query.window_start
                ],
                "claims": answer["claims"],
                "warnings": answer["warnings"],
            }
        )
    answerable = [item for item in details if not item["expected_abstain"]]
    protocol = {
        "generator": "extractive-v1",
        "top_k": 8,
        "max_articles_per_event": 2,
        "background": not args.no_background,
        "validator": "disabled" if args.no_validator else "enabled",
        "code": {
            name: hashlib.sha256(
                (Path(__file__).resolve().parents[1] / "app/contexts/news" / name).read_bytes()
            ).hexdigest()
            for name in (
                "application/service.py",
                "application/planner.py",
                "domain/models.py",
                "infrastructure/retrieval.py",
            )
        },
    }
    protocol_hash = hashlib.sha256(json.dumps(protocol, sort_keys=True).encode()).hexdigest()
    # Claim IDs include a trace UUID: normalize these IDs for an independently
    # replayable review binding; source IDs, exact spans and statements stay fixed.
    review_payload = [
        {
            "id": item["id"],
            "claims": [
                {key: value for key, value in claim.items() if key not in {"id", "evidence_ids"}}
                for claim in item["claims"]
            ],
        }
        for item in details
    ]
    run_hash = hashlib.sha256(
        json.dumps(
            {
                "corpus": actual_hash,
                "cases": cases_hash,
                "protocol": protocol_hash,
                "method": args.method,
                "claims": review_payload,
            },
            ensure_ascii=False,
            sort_keys=True,
        ).encode()
    ).hexdigest()
    human = {}
    claim_count = sum(len(item["claims"]) for item in details)
    if args.human_review:
        human = json.loads(args.human_review.read_text(encoding="utf-8"))
        if (
            human.get("run_hash") != run_hash
            or not human.get("reviewers")
            or human.get("reviewed_claim_count") != claim_count
        ):
            raise ValueError("Human review must bind this exact run and cover all returned claims")
        for metric in ("human_unsupported_claim_rate", "human_semantic_citation_correctness"):
            value = human.get(metric)
            if not isinstance(value, (int, float)) or not 0 <= value <= 1:
                raise ValueError("Human review metrics must be measured fractions in [0,1]")
    output = {
        "protocol_hash": protocol_hash,
        "run_hash": run_hash,
        "claim_count": claim_count,
        "human_review_complete": bool(human),
        "method": args.method,
        "background": not args.no_background,
        "split": args.split,
        "corpus_hash": actual_hash,
        "cases_hash": cases_hash,
        "labels_locked": True,
        "recall_at_8": sum(item["recall_at_8"] for item in answerable) / max(1, len(answerable)),
        "ndcg_at_8": sum(item["ndcg_at_8"] for item in answerable) / max(1, len(answerable)),
        "p50_seconds": percentile(times, 0.5),
        "p95_seconds": percentile(times, 0.95),
        "cold_start_seconds": cold,
        "lookahead_violations": violations,
        "abstention_accuracy": sum(
            item["abstained"] == item["expected_abstain"] for item in details
        )
        / len(details),
        "citation_errors": citation_errors,
        "citation_evaluated": True,
        "mechanical_claim_errors": mechanical_claim_errors,
        "human_unsupported_claim_rate": human.get("human_unsupported_claim_rate"),
        "human_semantic_citation_correctness": human.get("human_semantic_citation_correctness"),
        "annotation_note": (
            "Exact quotes/offsets/hashes are checked automatically; "
            "factual truth and semantic attribution need human claim labels."
        ),
        "details": details,
    }
args.out.parent.mkdir(parents=True, exist_ok=True)
args.out.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
print(
    json.dumps(
        {key: value for key, value in output.items() if key != "details"},
        ensure_ascii=False,
        indent=2,
    )
)
