"""Development two-path retrieval over typed facts, independent of raw Top5."""

from collections import defaultdict
from math import isfinite
import re

from rank_bm25 import BM25Okapi

from .models import Fact, OperandSpec, fold
from .query import unit_key


def tokens(value):
    return re.findall(r"[^\W_]+", fold(value), flags=re.UNICODE)


def descriptor(fact):
    return " | ".join((fact.metric, *fact.metric_path, *fact.column_path,
                       fact.table_title, fact.scope, fact.basis, fact.unit or ""))


def compatible_metadata(fact, operand):
    if operand.period_end and fact.period_end != operand.period_end:
        return False
    if operand.period_start and fact.period_start != operand.period_start:
        return False
    if operand.period_kind != "unknown" and fact.period_kind != operand.period_kind:
        return False
    if operand.unit and unit_key(fact.unit or "") != unit_key(operand.unit):
        return False
    if operand.scope != "unknown" and fact.scope != operand.scope:
        return False
    if operand.basis in {"gross", "net"} and fact.basis != operand.basis:
        return False
    if operand.sign_convention != "as_reported" and fact.sign_convention != operand.sign_convention:
        return False
    return True


class FactRetriever:
    def __init__(self, facts: list[Fact], *, candidate_budget=40, dense_encoder=None):
        if not 1 <= candidate_budget <= 200:
            raise ValueError("candidate_budget outside 1..200")
        self.facts = sorted(facts, key=lambda f: f.fact_id)
        self.budget = candidate_budget
        self.by_id = {f.fact_id: f for f in self.facts}
        if len(self.by_id) != len(self.facts):
            raise ValueError("duplicate fact_id")
        self.documents = {f.source_document_id for f in facts}
        if len(self.documents) > 1:
            raise ValueError("one document per retriever")
        self.bm25 = BM25Okapi([tokens(descriptor(f)) or ["__unlabelled__"] for f in self.facts]) if self.facts else None
        self.dense_encoder = dense_encoder
        self.vectors = None
        if dense_encoder is not None and self.facts:
            import numpy as np
            import faiss
            self.vectors = np.asarray(dense_encoder([descriptor(f) for f in self.facts]), dtype="float32")
            if self.vectors.ndim != 2 or self.vectors.shape[0] != len(self.facts) or not np.isfinite(self.vectors).all():
                raise ValueError("invalid dense corpus embeddings")
            if (np.linalg.norm(self.vectors, axis=1) == 0).any():
                raise ValueError("zero dense vector")
            faiss.normalize_L2(self.vectors)

    def retrieve(self, operand: OperandSpec):
        if self.bm25 is None:
            return {"candidates": [], "trace": {"budget": self.budget, "corpus": 0}}
        query = " ".join((operand.metric, operand.table_hint))
        raw_scores = self.bm25.get_scores(tokens(query))
        lexical = sorted(range(len(self.facts)), key=lambda i: (-float(raw_scores[i]), self.facts[i].fact_id))
        allowed = {i for i, f in enumerate(self.facts) if compatible_metadata(f, operand)}
        # A separate table path contributes all eligible cells in the best tables.
        table_scores = defaultdict(float)
        for i in allowed:
            table = self.facts[i].table_id
            table_scores[table] = max(table_scores[table], float(raw_scores[i]))
        table_order = sorted(table_scores, key=lambda t: (-table_scores[t], t))
        table_rank = {t: i + 1 for i, t in enumerate(table_order)}
        fact_rank = {i: rank + 1 for rank, i in enumerate(i for i in lexical if i in allowed)}
        dense_rank = {}
        if self.vectors is not None:
            import numpy as np
            import faiss
            vector = np.asarray(self.dense_encoder([query]), dtype="float32")
            if vector.shape != (1, self.vectors.shape[1]) or not np.isfinite(vector).all() or np.linalg.norm(vector) == 0:
                raise ValueError("invalid dense query embedding")
            faiss.normalize_L2(vector)
            values = (self.vectors @ vector.T).reshape(-1)
            dense_order = sorted(allowed, key=lambda i: (-float(values[i]), self.facts[i].fact_id))
            dense_rank = {i: r + 1 for r, i in enumerate(dense_order)}
        scored = []
        for i in allowed:
            score = 1 / (60 + fact_rank[i]) + 1 / (60 + table_rank[self.facts[i].table_id])
            if dense_rank:
                score += 1 / (60 + dense_rank[i])
            if not isfinite(score):
                raise ValueError("nonfinite retrieval score")
            scored.append({"fact_id": self.facts[i].fact_id, "score": score,
                           "bm25_score": float(raw_scores[i]), "lexical_rank": fact_rank[i],
                           "table_rank": table_rank[self.facts[i].table_id],
                           "dense_rank": dense_rank.get(i)})
        scored.sort(key=lambda r: (-r["score"], r["fact_id"]))
        return {"candidates": scored[:self.budget], "trace": {
            "algorithm_version": "v11_two_path_rrf_development", "rrf_k": 60,
            "budget": self.budget, "corpus": len(self.facts), "eligible_facts": len(allowed),
            "eligible_tables": len(table_order), "dense_enabled": self.vectors is not None,
            "raw_top5_dependency": False}}
