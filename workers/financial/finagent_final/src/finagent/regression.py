"""Strict layer-specific fresh DEV regression before held-out activation."""

import json
import hashlib
from pathlib import Path

from .pipeline import PROJECT_ROOT, PACKAGE_ROOT, read_config, run_predictions


def ordered_comparison(predicted, expected, outer_key="results", id_key="chunk_id", limit=None):
    rows = []
    for pred, target in zip(predicted, expected):
        p = [item[id_key] for item in pred[outer_key]][:limit]
        e = [item[id_key] for item in target[outer_key]][:limit]
        if pred["qa_id"] != target["qa_id"] or p != e:
            rows.append({"qa_id": pred["qa_id"], "predicted_ids": p, "expected_ids": e})
    passed = len(predicted) == len(expected) == 50 and not rows
    return {"passed": passed, "qa_count": len(predicted), "mismatches": rows}


def exact_comparison(predicted, expected):
    mismatch = []
    if isinstance(predicted, list) and isinstance(expected, list):
        for index, (left, right) in enumerate(zip(predicted, expected)):
            if left != right:
                mismatch.append({"index": index, "qa_id": left.get("qa_id") if isinstance(left, dict) else None})
        passed = len(predicted) == len(expected) and not mismatch
        return {"passed": passed, "records": len(predicted), "expected_records": len(expected), "mismatches": mismatch}
    return {"passed": predicted == expected}


def run_dev(output):
    prediction = run_predictions("dev", output)
    io = prediction["io"]
    pins = read_config("dev_frozen_hashes.json")["files"]
    expected = {PROJECT_ROOT / rel: digest for rel, digest in pins.items() if rel.startswith("landingai_parser/")}
    prompt_reference = "phase9_9_reconstruction_audit/blocker_resolution/rendered_prompt_hashes_dev.json"
    expected[PROJECT_ROOT / prompt_reference] = pins[prompt_reference]
    io.allow_dev_expected(expected)
    prefix = PROJECT_ROOT / "landingai_parser"
    def rows(relative):
        return io.read_jsonl(prefix / relative)
    checks = {}
    upstream = prediction["upstream"]
    targets = io.read_json(prefix / "output/tables_reconstructed.json")
    checks["tables"] = exact_comparison(upstream["tables"]["tables"], targets["tables"])
    for key, target in (("c1_rows", "chunks/chunks_c1.jsonl"), ("c3_rows", "chunks/chunks_c3.jsonl"),
                        ("source_registry", "phase8/source_registry/source_registry.jsonl"), ("provenance", "phase8/provenance/c1_chunk_provenance.jsonl")):
        checks[key] = exact_comparison(upstream[key], rows(target))
    raw = prediction["raw"]
    for key, target in (("r0", "phase6/retrieval_results/results_r0_dense.jsonl"), ("r1", "phase6/retrieval_results/results_r1_bm25.jsonl"),
                        ("r2", "phase6/retrieval_results/results_r2_hybrid.jsonl")):
        checks[key + "_top5"] = ordered_comparison(raw[key], rows(target))
    # Cached expected vectors/index are opened only after every fresh prediction is materialized.
    import faiss
    import numpy as np
    from rank_bm25 import BM25Okapi
    from .retrieval.scoring import create_search_functions
    from .retrieval.tokenizer import bm25_tokenize
    expected_mapping = rows("phase5/mappings/mapping_c1.jsonl")
    index_path = prefix / "phase5/indexes/index_c1.faiss"
    query_path = prefix / "phase5/question_embeddings.npy"
    io.read_bytes(index_path)
    io.read_bytes(query_path)
    index = faiss.read_index(str(index_path))
    query_vectors = np.load(query_path, allow_pickle=False)
    bm25 = BM25Okapi([bm25_tokenize(row["content"]) for row in upstream["c1_rows"]])
    funcs = create_search_functions(index, bm25, expected_mapping, expected_mapping)
    questions = [row["question"] for row in raw["r2"]]
    dense20 = [{"qa_id": row["qa_id"], "results": [{**item, "chunk_id": expected_mapping[item["position"]]["chunk_id"]}
                                               for item in funcs["dense_search"](vector, 20)]}
               for row, vector in zip(raw["r2"], query_vectors)]
    lexical20 = [{"qa_id": row["qa_id"], "results": [{**item, "chunk_id": expected_mapping[item["position"]]["chunk_id"]}
                                                 for item in funcs["bm25_search"](question, 20)]} for row, question in zip(raw["r2"], questions)]
    checks["dense_top20_reference_replay"] = ordered_comparison(raw["dense_top20"], dense20)
    checks["bm25_top20_reference_replay"] = ordered_comparison(raw["bm25_top20"], lexical20)
    checks["expected_dense_top20_reference_validates_saved_top5"] = ordered_comparison(dense20, rows("phase6/retrieval_results/results_r0_dense.jsonl"), limit=5)
    atomic = prediction["atomic"]
    checks["atomic_candidate_payload"] = exact_comparison(atomic["atomic_sets"], rows("phase9/candidates/atomic_candidate_sets.jsonl"))
    checks["structure_candidate_payload"] = exact_comparison(atomic["candidates"], rows("phase9/structure_aware/structure_candidate_sets.jsonl"))
    expected_rankings = rows("phase9/structure_aware/rankings_s2_hybrid_rrf.jsonl")
    for limit in (5, 20, None):
        checks["atomic_S2_order_" + str(limit or "full")] = ordered_comparison(atomic["rankings"], expected_rankings, "ranked_candidates", "candidate_id", limit)
    integrated = prediction["integrated"]
    from .verbalization.prompts import plan_to_prompt
    reference_prompts = [row for row in io.read_json(PROJECT_ROOT / prompt_reference) if row["component"] == "production_verbalizer"]
    expected_prompt_hashes = {row["qa_id"]: row["user_prompt_sha256"] for row in reference_prompts}
    live_prompt_hashes = {plan["qa_id"]: hashlib.sha256(plan_to_prompt(plan).encode("utf-8")).hexdigest()
                         for plan in integrated["structured_plans"]}
    checks["rendered_production_prompts"] = {"passed": len(expected_prompt_hashes) == len(live_prompt_hashes) == 50
                                            and live_prompt_hashes == expected_prompt_hashes,
                                            "qa_count": len(live_prompt_hashes),
                                            "mismatched_qa_ids": [qa_id for qa_id, digest in live_prompt_hashes.items()
                                                                  if expected_prompt_hashes.get(qa_id) != digest]}
    for key, target in (("trace", "phase9/layered_end_to_end/inference_trace_pre_gold.jsonl"),
                        ("structured_plans", "phase9/final_verbalization/structured_answer_plans.jsonl"),
                        ("e1_plans", "phase9/constraint_aware_operand_matching/winner_predictions.jsonl"),
                        ("cardinality_hints", "phase9/selection_cardinality_aware/question_cardinality_hints.jsonl"),
                        ("p3_predictions", "phase9/selection_structure_aware/selected_evidence_winner.jsonl"),
                        ("c2_predictions", "phase9/selection_cardinality_aware/selected_evidence_c2_target.jsonl"),
                        ("constraint_audit", "phase9/constraint_aware_operand_matching/constraint_audit.jsonl"),
                        ("assignment_audit", "phase9/constraint_aware_operand_matching/assignment_audit.jsonl")):
        checks[key] = exact_comparison(integrated[key], rows(target))
    passed = all(check["passed"] for check in checks.values())
    report = {"status": "PASS_FINAL_DEV_REGRESSION" if passed else "BLOCKED_FINAL_DEV_REGRESSION",
              "package_manifest_sha256": prediction["metadata"]["package_manifest_sha256"],
              "fresh_live_embeddings_executed": True, "cached_embeddings_used_as_prediction_inputs": False,
              "qa_count": 50, "checks": checks, "float_scores_bitwise_required": False,
              "ID_order_and_deterministic_outputs_required": True, "acb_inference_executed": False,
              "gold_content_reads_heldout": 0, "raw_top20_expected_authority": "FROZEN_STATE_REFERENCE_REPLAY_NOT_SERIALIZED_TOP20"}
    io.write_json("final_dev_regression.json", report)
    io.write_bytes("dev_regression_report.md", ("# Final DEV Regression\n\n" + report["status"] + "\n\n"
                   + "\n".join("- " + name + ": " + ("PASS" if check["passed"] else "FAIL") for name, check in checks.items())
                   + "\n\nKhông tune parameters; không đọc Gold ACB. Scores float chỉ diagnostic, ID/order và output deterministic là gate.\n").encode("utf-8"))
    if passed:
        io.lock_predictions("SAWACO_DEV", prediction["input_hashes"], prediction["metadata"])
    print(report["status"], flush=True)
    return report
