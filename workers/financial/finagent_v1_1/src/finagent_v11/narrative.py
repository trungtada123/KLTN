"""Source-extractive review drafts, explicitly not semantic answer verification."""

import math
from copy import deepcopy

from rank_bm25 import BM25Okapi

from .retrieval import tokens


class SourceNarrative:
    def __init__(self, registry, *, session=None, evidence_budget=3):
        if type(evidence_budget) is not int or not 1 <= evidence_budget <= 5:
            raise ValueError("invalid narrative evidence budget")
        registry = deepcopy(list(registry))
        if any(not isinstance(row, dict) for row in registry):
            raise ValueError("canonical registry records must be objects")
        identifiers = [row.get("source_unit_id") for row in registry]
        if any(not isinstance(key, str) or not key.strip() for key in identifiers):
            raise ValueError("missing canonical source identity")
        if len(set(identifiers)) != len(identifiers):
            raise ValueError("duplicate/missing canonical source identity")
        documents = [row.get("source_document_id") for row in registry]
        if any(not isinstance(key, str) or not key.strip() for key in documents):
            raise ValueError("missing canonical source document identity")
        self.documents = frozenset(documents)
        self.source_document_id = next(iter(self.documents)) if self.documents else None
        if len(self.documents) > 1:
            raise ValueError("one source document per narrative retriever")
        for row in registry:
            if row.get("source_type") != "text":
                continue
            grounding = row.get("grounding")
            if (not isinstance(row.get("block_id"), str) or not row["block_id"].strip()
                    or type(row.get("page")) is not int or row["page"] < 1
                    or not isinstance(grounding, dict) or type(grounding.get("page")) is not int
                    or grounding["page"] != row["page"]):
                raise ValueError("invalid canonical narrative page/block/grounding")
        self.rows = sorted((row for row in registry if row.get("source_type") == "text"
                            and isinstance(row.get("text"), str) and row["text"].strip()
                            and tokens(row["text"])), key=lambda row: row["source_unit_id"])
        self.budget, self.session = evidence_budget, session
        self.bm25 = BM25Okapi([tokens(row["text"]) for row in self.rows]) if self.rows else None
        self.index = None
        if session is not None and self.rows:
            import faiss
            vectors = session.encode_documents([row["text"] for row in self.rows])
            self.index = faiss.IndexFlatIP(vectors.shape[1])
            self.index.add(vectors)

    def answer(self, question):
        empty = {"status": "NEEDS_REVIEW", "answer_text": "", "citations": [],
                 "reasons": ["no_source_backed_narrative_excerpt"],
                 "answer_kind": "source_excerpt", "semantic_answer_verified": False,
                 "human_review_required": True, "automatic_release_authorized": False}
        if self.bm25 is None:
            return empty
        scores = self.bm25.get_scores(tokens(question))
        lexical = sorted(range(len(self.rows)), key=lambda i: (-float(scores[i]), self.rows[i]["source_unit_id"]))
        lexical_rank = {index: rank for rank, index in enumerate(lexical, 1)}
        dense_rank = {}
        if self.index is not None:
            vector = self.session.encode_queries([question])
            values, indices = self.index.search(vector, len(self.rows))
            order = sorted(zip(values[0], indices[0]),
                           key=lambda pair: (-float(pair[0]), self.rows[int(pair[1])]["source_unit_id"]))
            dense_rank = {int(index): rank for rank, (_, index) in enumerate(order, 1)}
        elif not any(set(tokens(question)).intersection(tokens(row["text"])) for row in self.rows):
            return empty
        ranked = []
        for index, row in enumerate(self.rows):
            score = 1 / (60 + lexical_rank[index])
            if dense_rank:
                score += 1 / (60 + dense_rank[index])
            if not math.isfinite(score):
                raise ValueError("nonfinite narrative score")
            ranked.append({"source_unit_id": row["source_unit_id"], "score": score,
                           "bm25_score": float(scores[index]), "dense_rank": dense_rank.get(index),
                           "lexical_rank": lexical_rank[index], "index": index})
        ranked.sort(key=lambda row: (-row["score"], row["source_unit_id"]))
        selected = ranked[:self.budget]
        citations = []
        for item in selected:
            row = self.rows[item["index"]]
            citations.append(deepcopy({name: row.get(name) for name in (
                "source_unit_id", "source_document_id", "block_id", "page", "grounding")} | {
                    "raw_quote": row["text"], "source_type": "text"}))
        return {"status": "SOURCE_EXCERPT_FOR_REVIEW", "answer_text": "\n\n".join(item["raw_quote"] for item in citations),
                "citations": citations, "reasons": [], "answer_kind": "source_excerpt",
                "verification_scope": "CANONICAL_QUOTE_ONLY_NOT_ANSWER_COMPLETENESS",
                "semantic_answer_verified": False, "human_review_required": True,
                "automatic_release_authorized": False,
                "retrieval": {"narrative": {"candidates": [
                    {key: value for key, value in item.items() if key != "index"} for item in selected],
                    "trace": {"algorithm": "V11_NEW_CANONICAL_TEXT_RRF", "rrf_k": 60,
                              "budget": self.budget, "dense_enabled": self.index is not None}}}}
