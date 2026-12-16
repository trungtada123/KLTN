"""Pin already-frozen authorities; never read held-out Gold annotations."""

import hashlib
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
FINAL = ROOT / "finagent_final"


def main():
    dev = json.loads((ROOT / "phase9_9_reconstruction_audit/colab_runtime_regression/runtime_immutable_manifest.json").read_bytes())["files"]
    for rel, expected in dev.items():
        assert hashlib.sha256((ROOT / rel).read_bytes()).hexdigest() == expected, "Original frozen drift: " + rel
    additional = ["phase9_9_reconstruction_audit/colab_runtime_regression/raw_source_bundle.json",
                  "phase9_9_reconstruction_audit/colab_runtime_regression/upstream_source_bundle.json",
                  "phase9_9_reconstruction_audit/colab_runtime_regression/atomic_source_bundle.json"]
    for rel in additional:
        dev[rel] = hashlib.sha256((ROOT / rel).read_bytes()).hexdigest()
    heldout = ROOT / "heldout_acb_2025_h1"
    freeze_data = (heldout / "QA/gold_freeze_manifest.json").read_bytes()
    assert hashlib.sha256(freeze_data).hexdigest() == "224e727ebd06b057987b6d14e2d8d692de606a2f67f054f8a0f964cfb7c15f49"
    freeze = json.loads(freeze_data)
    assert freeze["GOLD_LOCKED"] is True
    locked_data = (heldout / "QA/gold_locked_hashes.json").read_bytes()
    assert hashlib.sha256(locked_data).hexdigest() == "fbcfff053cc33c8a8caee20f3954563a1ae5a1ea305897bb9ec16b35c35c636f"
    locked = json.loads(locked_data)
    approved = {item["path"]: item["sha256"] for item in locked["entries"]
                if item["path"] in {"QA/questions_inference.jsonl", "QA/gold_freeze_manifest.json"}
                or item.get("role") == "CANONICAL_INFERENCE_FREE_SOURCE"}
    final_gold = next(item for item in locked["entries"] if item["path"] == "QA/qa_gold_heldout.jsonl")
    inference = {"heldout_acb_2025_h1/" + name: expected for name, expected in approved.items()}
    # Accepted C1 is used only as integrity target, not cached ranking or prediction input.
    inference["heldout_acb_2025_h1/retrieval/raw/reference_inputs/chunks_c1.jsonl"] = "b24ab038965e5331f8de07ecd7cb0f9a684ca163eccfff68aa629aba5751344e"
    contract = {"dataset_id": "ACB_2025_H1_HELDOUT", "GOLD_LOCKED": True, "inputs": inference,
                "gold_path": "heldout_acb_2025_h1/QA/qa_gold_heldout.jsonl", "gold_sha256": final_gold["sha256"],
                "canonical_pdf_path": "heldout_acb_2025_h1/input/ACB_2025_Q2_6T_Soatxet_Congtyme.pdf",
                "canonical_pdf_aliases": ["heldout_acb_2025_h1/input/ACB_2025_H1.pdf"],
                "canonical_pdf_sha256": "30edafd23d1a667aed843c1b05078deead27e9af19f7285d93821957efbb1b4c",
                "source_document_id": "doc_30edafd23d1a667aed843c1b", "qa_count": 50,
                "gold_content_opened": False, "failed_10_4_outputs_are_prediction_inputs": False}
    config = {"scientific_decisions": {"chunker": "C1", "model": "BAAI/bge-m3", "dense": "normalized_float32_FAISS_IP",
              "raw_dense_top_k": 20, "raw_bm25_top_k": 20, "raw_rrf_k": 60, "raw_top_k": 5,
              "raw_corpus_batch": 8, "raw_query_batch": 16, "raw_max_seq_length": 8192,
              "atomic": "S2_HYBRID_RRF", "atomic_rrf_k": 60, "atomic_batch": 32, "atomic_max_seq_length": 1024,
              "non_calculation_selector": "C2_TARGET", "calculation_window": 20,
              "matcher": "E1_CONSTRAINT_AWARE_K20", "calculation_intent": "question_only", "decimal_precision": 50,
              "historical_phase9_5_source_status": "SOURCE_NOT_RECOVERED", "integration_adapter": "RECONSTRUCTED_GLUE_NOT_HISTORICAL_SOURCE",
              "verbalization": "PRODUCTION_PHASE9_6_CELL18", "guard": "DIAGNOSTIC_ONLY"},
              "runtime": {"python": "3.11", "device_environment": "CUDA_IF_AVAILABLE_ELSE_CPU_EXACT_HISTORICAL_POLICY", "historical_package_lock": "UNKNOWN_NOT_PINNED",
              "model_revision": "FORWARD_PIN_BEFORE_DEV_LIVE_RUN"},
              "human_approved_empty_bm25_input_guard_exception": {"approved": True, "retain_all_documents": True,
              "empty_tokens": [], "tokenizer_modified": False, "scoring_ranking_modified": False,
              "historical_exact_input_guard_if_exception_used": False, "basis": "Human explicitly accepted input-guard exception before final packaging"}}
    outputs = {"dev_frozen_hashes.json": {"files": dev}, "heldout_input_contract.json": contract, "frozen_pipeline.json": config}
    for name, value in outputs.items():
        (FINAL / "configs" / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"dev_pins_verified": len(dev), "heldout_inference_source_pins": len(inference), "heldout_gold_content_reads": 0}, indent=2))


if __name__ == "__main__":
    main()
