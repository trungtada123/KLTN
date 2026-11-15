"""Bounded real-model smoke on a fixed public news corpus; no human gold claims."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import sys
import time
from copy import deepcopy
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.contexts.news.application.planner import plan_news_query
from app.contexts.news.application.service import NewsService
from app.contexts.news.domain.models import NewsDocument
from app.contexts.query.application.news_synthesis import synthesize_news_result
from app.contexts.query.infrastructure.gemini_text_to_sql import GeminiTextToSql
from app.core.config import get_settings
from check_news_core import checks, parse_time


async def run(args) -> dict:
    settings = get_settings()
    gateway = GeminiTextToSql()
    if not gateway.enabled():
        raise ValueError("Configure GEMINI_API_KEY and LLM_ENABLED before this real-model check")
    corpus = json.loads(args.corpus.read_text(encoding="utf-8"))
    canonical = {key: value for key, value in corpus.items() if key != "corpus_hash"}
    digest = hashlib.sha256(
        json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    if digest != corpus["corpus_hash"]:
        raise ValueError("Frozen corpus hash changed")
    documents = [NewsDocument.model_validate(item) for item in corpus["documents"]]
    by_id = {doc.id: doc for doc in documents}
    questions = [
        "Tin tức FPT gần đây có gì đáng chú ý và có thể ảnh hưởng như thế nào?",
        "Tin tức VCB gần đây có gì đáng chú ý?",
        "Chính sách công bố sáu tháng trước nào còn hiệu lực và ảnh hưởng FPT hiện tại?",
        "Tổng hợp tin tức tài chính gần đây có gì đáng chú ý?",
    ]
    rows = []
    cache = args.output.parent / "cache" / settings.gemini_model
    for question in questions[: args.limit]:
        case = {"question": question, "as_of": corpus["as_of"], "expectations": {}}
        planned = plan_news_query(
            question,
            context_as_of=parse_time(corpus["as_of"]),
            snapshot_id=corpus["snapshot_id"],
            mode="snapshot",
            top_k=8,
        )
        raw = NewsService().answer(planned, documents, snapshot_id=corpus["snapshot_id"])
        original_claims = deepcopy(raw["claims"])
        started = time.perf_counter()
        final = await synthesize_news_result(
            question,
            raw,
            gateway,
            user_id="grounded-live-qa",
            cache_root=cache,
            interpretation_context={
                "as_of": corpus["as_of"],
                "dataset_snapshot_id": corpus["snapshot_id"],
                "news_mode": "snapshot",
            },
        )
        mechanical = checks(case, final, by_id)
        mechanical["claims_immutable"] = original_claims == final["claims"]
        rows.append(
            {
                "question": question,
                "result": final,
                "checks": mechanical,
                "llm_accepted": "news_final_synthesis_llm" in final["warnings"],
                "elapsed_seconds": round(time.perf_counter() - started, 3),
            }
        )
    return {
        "purpose": "Real Gemini smoke with fixed public evidence; not human semantic gold",
        "model": settings.gemini_model,
        "corpus_hash": digest,
        "human_semantic_correctness": None,
        "case_count": len(rows),
        "accepted_llm_cases": sum(row["llm_accepted"] for row in rows),
        "results": rows,
    }


if __name__ == "__main__":
    logging.getLogger("httpx").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--limit", type=int, choices=range(1, 5), default=4)
    arguments = parser.parse_args()
    report = asyncio.run(run(arguments))
    arguments.output.parent.mkdir(parents=True, exist_ok=True)
    arguments.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {key: value for key, value in report.items() if key != "results"}, ensure_ascii=False
        )
    )
