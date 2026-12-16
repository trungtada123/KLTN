"""Structure-aware atomic inference from exact verified Phase9 source."""

from .candidates import generate_atomic_candidates
from .representation import structure_candidates
from .ranking import rank_all


def run_atomic_pipeline(upstream, r2_rows, encoder):
    """Generate fresh candidates, scores and all rankings; never load predictions."""
    from .scoring import score_candidates
    from . import candidates, representation, ranking, scoring

    original = generate_atomic_candidates(
        upstream["c1_rows"], upstream["c3_rows"], upstream["tables"],
        upstream["source_registry"], upstream["provenance"], r2_rows,
    )
    structure = structure_candidates(
        original["candidate_sets"], upstream["tables"], upstream["source_registry"],
    )
    scored = score_candidates(
        structure["question_rows"], structure["instance_rows"],
        structure["instances_by_qa"], encoder,
    )
    ranked = rank_all(
        structure["question_rows"], structure["instances_by_qa"],
        scored["bm25_scores"], scored["dense_scores"],
    )
    return {
        "atomic_sets": original["candidate_sets"],
        "candidates": structure["candidate_sets"],
        "structure_candidate_sets": structure["candidate_sets"],
        "rankings": ranked["S2_HYBRID_RRF"],
        "all_rankings": ranked,
        "instance_rows": structure["instance_rows"],
        "question_rows": structure["question_rows"],
        "bm25_scores": scored["bm25_scores"],
        "dense_scores": scored["dense_scores"],
        "question_embeddings": scored["question_embeddings"],
        "candidate_embeddings": scored["candidate_embeddings"],
        "metrics": {"generation": original["metrics"],
                    "representation": structure["metrics"],
                    "live_scoring": {"dense_seconds": scored["dense_seconds"],
                                     "max_seq_length": 1024, "batch_size": 32,
                                     "normalize_embeddings": True,
                                     "cached_score_reads": 0}},
        "source_provenance": {
            "candidate_generation": candidates.SOURCE_PROVENANCE,
            "structure_representation": representation.SOURCE_PROVENANCE,
            "live_scoring": scoring.SOURCE_PROVENANCE,
            "ranking": ranking.SOURCE_PROVENANCE,
        },
    }


__all__ = ["generate_atomic_candidates", "structure_candidates", "rank_all", "run_atomic_pipeline"]
