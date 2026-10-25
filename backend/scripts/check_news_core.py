"""Replay 15 real-corpus acceptance cases without web or human-label claims.

This is a regression/smoke runner, deliberately separate from evaluate_news.py's
locked 60-case research protocol. Expectations were reviewed by an agent and
remain pending human review; passing cannot promote dense/hybrid retrieval.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.contexts.news.application.planner import plan_news_query
from app.contexts.news.application.service import NewsService
from app.contexts.news.domain.models import NewsDocument, content_sha256
from app.contexts.query.application.news_synthesis import synthesize_news_result


class OfflineGateway:
    def enabled(self) -> bool:
        return False


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def checks(case: dict, result: dict, documents: dict[str, NewsDocument]) -> dict:
    errors: list[str] = []
    cited: set[str] = set()
    as_of = parse_time(case["as_of"])
    citation_count = 0
    lookahead = 0
    for claim in result["claims"]:
        for evidence in claim.get("evidence", []):
            citation_count += 1
            doc_id = evidence.get("source_document_id")
            document = documents.get(doc_id)
            if document is None:
                errors.append("citation_document_missing")
                continue
            cited.add(doc_id)
            start, end = evidence.get("char_start"), evidence.get("char_end")
            quote = evidence.get("quote", "")
            if (
                not isinstance(start, int)
                or not isinstance(end, int)
                or not 0 <= start < end <= len(document.text)
                or document.text[start:end] != quote
                or evidence.get("source_hash") != content_sha256(document.text)
                or evidence.get("source_url") != document.canonical_url
            ):
                errors.append("citation_span_hash_or_url_mismatch")
            for field in (
                "published_at", "updated_at", "first_seen_at", "ingested_at",
                "available_at", "annotation_known_at",
            ):
                timestamp = getattr(document, field)
                if timestamp is not None and timestamp > as_of:
                    lookahead += 1
                    errors.append("lookahead_" + field)
            if claim.get("claim_type") == "fact" and claim.get("statement") != quote:
                errors.append("extractive_fact_changed")
    expectation = case.get("expectations", {})
    if len(cited) < expectation.get("min_articles", 0):
        errors.append("too_few_relevant_articles")
    if expectation.get("abstain") and cited:
        errors.append("expected_abstention")
    for doc_id in expectation.get("required_documents", []):
        if doc_id not in cited:
            errors.append("required_relevant_article_missing:" + doc_id)
    for doc_id in expectation.get("excluded_documents", []):
        if doc_id in cited:
            errors.append("irrelevant_article_selected:" + doc_id)
    for marker in expectation.get("answer_contains", []):
        if marker not in result["answer"]:
            errors.append("answer_missing_marker:" + marker)
    return {
        "passed": not errors,
        "errors": sorted(set(errors)),
        "articles": len(cited),
        "citation_count": citation_count,
        "lookahead_violations": lookahead,
        "selected_documents": sorted(cited),
    }


async def replay(args: argparse.Namespace) -> dict:
    corpus = json.loads(args.corpus.read_text(encoding="utf-8"))
    canonical = {key: value for key, value in corpus.items() if key != "corpus_hash"}
    actual_hash = hashlib.sha256(
        json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    cases = json.loads(args.cases.read_text(encoding="utf-8"))
    if actual_hash != corpus["corpus_hash"] or actual_hash != cases["corpus_hash"]:
        raise ValueError("Corpus content/hash or case binding changed")
    documents = [NewsDocument.model_validate(item) for item in corpus["documents"]]
    by_id = {document.id: document for document in documents}
    results = []
    for case in cases["cases"]:
        started = time.perf_counter()
        query = plan_news_query(
            case["question"], context_as_of=parse_time(case["as_of"]),
            snapshot_id=corpus["snapshot_id"], mode="snapshot", top_k=8,
        )
        result = NewsService().answer(query, documents, snapshot_id=corpus["snapshot_id"])
        result = await synthesize_news_result(
            case["question"], result, OfflineGateway(), user_id="offline-core",
        )
        results.append({
            "case": case, "resolved_tickers": query.tickers,
            "window_start": query.window_start.isoformat(), "result": result,
            "elapsed_seconds": time.perf_counter() - started,
            "checks": checks(case, result, by_id),
        })
    output = {
        "purpose": "Real-corpus mechanical acceptance; not human gold or research promotion",
        "annotation_status": "agent_review_pending_human",
        "corpus_hash": actual_hash,
        "cases_hash": hashlib.sha256(args.cases.read_bytes()).hexdigest(),
        "gateway": "disabled; deterministic synthesis evaluated",
        "human_semantic_correctness": None,
        "case_count": len(results),
        "passed_cases": sum(item["checks"]["passed"] for item in results),
        "lookahead_violations": sum(item["checks"]["lookahead_violations"] for item in results),
        "results": results,
    }
    if args.baseline:
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
        if baseline["corpus_hash"] != actual_hash:
            raise ValueError("Baseline uses a different corpus")
        old = {item["case"]["id"]: item for item in baseline["results"]}
        comparisons = []
        for item in results:
            previous = old[item["case"]["id"]]
            if any(
                previous["case"][key] != item["case"][key]
                for key in ("question", "as_of")
            ):
                raise ValueError("Baseline question or knowledge-time boundary changed")
            before = checks(item["case"], previous["result"], by_id)
            comparisons.append({
                "id": item["case"]["id"], "before": before, "after": item["checks"],
                "answer_chars_before": len(previous["result"]["answer"]),
                "answer_chars_after": len(item["result"]["answer"]),
            })
        output["baseline_passed_cases"] = sum(item["before"]["passed"] for item in comparisons)
        output["comparison"] = comparisons
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    output = asyncio.run(replay(args))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = {
        key: value for key, value in output.items() if key not in {"results", "comparison"}
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if output["passed_cases"] != output["case_count"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
