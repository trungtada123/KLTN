"""Post-lock compatibility: historical S1 sends up to five available atoms."""

import argparse
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import evaluate_source_cardinality_pilot as original
import run_source_cardinality_pilot as controller
from finagent_v11.storage import digest, write_json


def atomic_context(prompt, expected_ids, original_context):
    if prompt.get("arm") != controller.adapter.S1_ATOMIC:
        return original_context(prompt)
    marker = "RAG EVIDENCE TOP-5:\n"
    text = prompt.get("user_prompt")
    original.require(isinstance(text, str) and marker in text, "historical S1 prompt marker")
    payload = json.loads(text.split(marker, 1)[1])
    original.require(isinstance(payload, list) and len(payload) <= 5
        and all(isinstance(row, dict) for row in payload), "historical S1 up-to-five schema")
    original.require([row.get("evidence_id") for row in payload] == expected_ids[prompt["qa_id"]],
        "historical atomic prefix differs from sealed ranking")
    return {"format": "RAG_EVIDENCE_TOP5", "payload": payload}


def run(generation):
    generation = controller.boundary(generation)
    verified = controller.verify_generation_lock(generation)
    expected = {r["qa_id"]: [item["candidate_id"] for item in r["ranked_candidates"][:5]]
        for r in verified["prepared"]["rankings"]}
    prior = original.provided_context
    original.provided_context = lambda prompt: atomic_context(prompt, expected, prior)
    try:
        result = original.evaluate(generation)
    finally:
        original.provided_context = prior
    directory = generation / "evaluation"
    write_json(directory / "schema_compatibility_addendum.json", {
        "classification": "POST_LOCK_EVALUATION_INPUT_SCHEMA_COMPATIBILITY_NOT_INFERENCE_CHANGE",
        "reason": "Exact historical S1 takes up to RAG_TOP_K available atoms, not an obligatory five",
        "prior_evaluation_opened_gold": True,
        "original_evaluator_sha256": digest(original.__file__),
        "addendum_source_sha256": digest(__file__),
        "generation_lock_sha256": digest(generation / "prediction_lock.json"),
        "original_failure_log": str(generation.parent / (generation.name + ".evaluate.stderr.log")),
        "expected_atomic_prefix_ids": expected,
        "raw_top5_validation_unchanged": True, "s2_validation_unchanged": True,
        "predictions_prompts_gold_metric_implementations_modified": False,
        "gemini_calls": 0, "human_accepted_accuracy": None})
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--generation", required=True)
    result = run(parser.parse_args().generation)
    print(json.dumps({"status": result["status"], "qa_outcomes": result["qa_outcomes"]}))
