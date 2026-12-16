"""Fresh predictions from saved parser boundary, with audited stage separation."""

from datetime import datetime, timezone
import gc
import hashlib
import json
from pathlib import Path
import time

from .config import configure_runtime
from .io.artifacts import ArtifactIO, IntegrityFailure, file_hash, validate_questions, verify_prediction_lock


PACKAGE_ROOT = Path(__file__).resolve().parents[2]
PROJECT_ROOT = PACKAGE_ROOT.parent


def read_config(name):
    return json.loads((PACKAGE_ROOT / "configs" / name).read_bytes())


def dataset_inputs(dataset):
    if dataset == "dev":
        pins = read_config("dev_frozen_hashes.json")["files"]
        paths = {
            "structure": "landingai_parser/output/report_structure.json",
            "pdf": "landingai_parser/input/SAWACO_Baocaotaichinh_Q3_2025_Congtyme.pdf",
            "queries": "phase9_9_reconstruction_audit/blocker_resolution/queries_dev_gold_stripped.jsonl",
        }
        return paths, {PROJECT_ROOT / rel: pins[rel] for rel in paths.values()}, "SAWACO_DEV"
    contract = read_config("heldout_input_contract.json")
    paths = {"structure": "heldout_acb_2025_h1/output/report_structure.json", "queries": "heldout_acb_2025_h1/QA/questions_inference.jsonl"}
    pdfs = [rel for rel in [contract["canonical_pdf_path"], *contract["canonical_pdf_aliases"]] if (PROJECT_ROOT / rel).is_file()]
    matches = [rel for rel in pdfs if file_hash(PROJECT_ROOT / rel) == contract["canonical_pdf_sha256"]]
    if not matches:
        raise IntegrityFailure("Canonical PDF missing or document drift")
    paths["pdf"] = matches[0]
    allowed = {PROJECT_ROOT / rel: expected for rel, expected in contract["inputs"].items()
               if rel in paths.values() or Path(rel).name == "gold_freeze_manifest.json"}
    allowed[PROJECT_ROOT / paths["pdf"]] = contract["canonical_pdf_sha256"]
    return paths, allowed, contract["dataset_id"]


def persist_upstream(io, upstream):
    io.write_json("upstream/tables_reconstructed.json", upstream["tables"])
    for name, key in (("chunks_c1", "c1_rows"), ("chunks_c3", "c3_rows"), ("source_registry", "source_registry"),
                      ("blocks", "blocks"), ("table_cells", "table_cells"), ("c1_provenance", "provenance")):
        io.write_jsonl("upstream/" + name + ".jsonl", upstream[key])
    io.write_json("upstream/document_manifest.json", upstream["manifest"])


def verify_dev_activation(package_root):
    from .config.integrity import REQUIRED_DEV_CHECKS
    root = Path(package_root).resolve()
    directory = root / "runs/dev_regression"
    lock = verify_prediction_lock(directory)
    report_path = directory / "final_dev_regression.json"
    pins = {item["path"]: item["sha256"] for item in lock["artifacts"]}
    if lock.get("dataset_id") != "SAWACO_DEV" or "final_dev_regression.json" not in pins:
        raise IntegrityFailure("DEV regression report is not prediction-locked")
    report = json.loads(report_path.read_bytes())
    package_hash = file_hash(root / "FINAL_PIPELINE_MANIFEST.json")
    if (report.get("status") != "PASS_FINAL_DEV_REGRESSION" or report.get("fresh_live_embeddings_executed") is not True
            or report.get("cached_embeddings_used_as_prediction_inputs") is not False or report.get("qa_count") != 50
            or not isinstance(report.get("checks"), dict) or not REQUIRED_DEV_CHECKS.issubset(report["checks"])
            or not all(check.get("passed") is True for check in report["checks"].values())
            or report.get("package_manifest_sha256") != package_hash or lock.get("package_manifest_sha256") != package_hash):
        raise IntegrityFailure("ACB blocked: fresh DEV PASS for the exact current package is not verified")
    return report


def run_predictions(dataset, output_directory):
    configure_runtime(PACKAGE_ROOT)
    from .config.integrity import verify_package_manifest
    package_checks = verify_package_manifest(PACKAGE_ROOT)
    package_hash = file_hash(PACKAGE_ROOT / "FINAL_PIPELINE_MANIFEST.json")
    if dataset == "acb":
        if Path(output_directory).resolve() != (PACKAGE_ROOT / "runs/acb_heldout/predictions").resolve():
            raise IntegrityFailure("Held-out predictions must use the canonical immutable output directory")
        verify_dev_activation(PACKAGE_ROOT)
    paths, allowed, dataset_id = dataset_inputs(dataset)
    dataset_allowed = dict(allowed)
    package_allowed = {PACKAGE_ROOT / check["path"]: check["expected"] for check in package_checks}
    package_allowed[PACKAGE_ROOT / "FINAL_PIPELINE_MANIFEST.json"] = package_hash
    allowed.update(package_allowed)
    io = ArtifactIO(PROJECT_ROOT, PACKAGE_ROOT, output_directory, allowed,
                    "dev_regression" if dataset == "dev" else "heldout_inference")
    if any(io.output.iterdir()):
        raise IntegrityFailure("Fresh prediction directory must be empty; never reuse failed outputs")
    configs = read_config("frozen_pipeline.json")
    io.install_guard()
    started = time.perf_counter()
    try:
        structure = io.read_json(PROJECT_ROOT / paths["structure"])
        questions = validate_questions(io.read_jsonl(PROJECT_ROOT / paths["queries"]))
        if len(questions) != 50:
            raise IntegrityFailure("Expected 50 questions")
        pdf_hash = hashlib.sha256(io.read_bytes(PROJECT_ROOT / paths["pdf"])).hexdigest()
        from .chunking import reconstruct_upstream
        upstream = reconstruct_upstream(structure, pdf_hash)
        expected_chunks = 137 if dataset == "dev" else 426
        if len(upstream["c1_rows"]) != expected_chunks:
            raise IntegrityFailure("C1 count drift")
        persist_upstream(io, upstream)
        from .retrieval.models import load_bge_model
        from .retrieval.engine import RawRetriever
        revision_lock = PACKAGE_ROOT / "configs/model_revision.json"
        model = load_bge_model(revision_lock)
        raw_allocation = model.finagent_allocation_metadata
        raw = RawRetriever(model, configs["human_approved_empty_bm25_input_guard_exception"]["approved"])
        raw.build(upstream["c1_rows"], io.output)
        mapping = io.output / "raw_mapping.jsonl"
        io.produced.add(mapping)
        results = raw.predict(questions)
        for name, key in (("raw_dense_top5", "r0"), ("raw_bm25_top5", "r1"), ("raw_top5", "r2"),
                          ("dense_top20", "dense_top20"), ("bm25_top20", "bm25_top20"), ("rrf_rankings", "rrf_rankings")):
            io.write_jsonl(name + ".jsonl", results[key])
        io.write_json("raw_runtime.json", raw.audit)
        model = None
        raw.release_model()
        gc.collect()
        from .atomic import run_atomic_pipeline
        atomic_model = load_bge_model(revision_lock, atomic=True)
        atomic_allocation = atomic_model.finagent_allocation_metadata
        atomic = run_atomic_pipeline(upstream, results["r2"], atomic_model)
        for name, key in (("atomic_candidates", "atomic_sets"), ("structure_candidates", "candidates"), ("atomic_rankings", "rankings")):
            io.write_jsonl(name + ".jsonl", atomic[key])
        for strategy, rows in atomic["all_rankings"].items():
            io.write_jsonl("atomic_" + strategy + ".jsonl", rows)
        atomic_model = None
        gc.collect()
        from .orchestration import reconstruct
        integrated = reconstruct(questions, atomic["candidates"], atomic["rankings"])
        for name, key in (("inference_trace", "trace"), ("structured_answer_plans", "structured_plans"), ("e1_plans", "e1_plans"),
                          ("cardinality_hints", "cardinality_hints"), ("operation_predictions", "operation_predictions"),
                          ("p3_predictions", "p3_predictions"), ("c2_predictions", "c2_predictions"), ("constraint_audit", "constraint_audit"),
                          ("assignment_audit", "assignment_audit"), ("integration_auxiliary", "auxiliary")):
            io.write_jsonl(name + ".jsonl", integrated[key])
        from .verbalization.prompts import plan_to_prompt, SYSTEM_PROMPT
        prompt_hashes = [{"qa_id": plan["qa_id"], "system_prompt_sha256": hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest(),
                          "user_prompt_sha256": hashlib.sha256(plan_to_prompt(plan).encode()).hexdigest()} for plan in integrated["structured_plans"]]
        io.write_jsonl("rendered_prompt_hashes.jsonl", prompt_hashes)
        io.write_json("prediction_runtime.json", {"elapsed_seconds": time.perf_counter() - started, "dataset": dataset_id,
                      "package_hash_checks": package_checks,
                      "model_revision": json.loads(revision_lock.read_bytes()), "cached_prediction_inputs": False,
                      "gold_content_reads": 0, "gemini_calls": 0, "scientific_decisions": configs["scientific_decisions"],
                      "raw_input_guard_exception": raw.audit, "classification": integrated["classification"]})
        io.write_json("model_allocation_runtime.json", {"raw": raw_allocation, "atomic": atomic_allocation,
                      "low_cpu_mem_usage": True, "parameter_dtype": "torch.float32", "model_revision": json.loads(revision_lock.read_bytes()),
                      "precision_batch_sequence_length_modified": False})
        # Re-hash every source immediately before publication.
        for path, expected in allowed.items():
            if file_hash(path) != expected:
                raise IntegrityFailure("Input drift before prediction lock")
        verify_package_manifest(PACKAGE_ROOT)
        io.write_json("prediction_access_log.json", {"stage": io.stage, "events": io.audit,
                      "gold_content_reads": 0, "gemini_calls": 0, "failed_10_4_artifact_inputs": 0})
        metadata = {"historical_phase9_5_source_status": "SOURCE_NOT_RECOVERED", "integration_adapter": integrated["classification"],
                    "package_manifest_sha256": package_hash,
                    "raw_input_guard_exception_applied": raw.audit["input_guard_exception_applied"], "gold_reads_before_lock": 0}
        if dataset == "dev":
            return {"io": io, "upstream": upstream, "raw": results, "atomic": atomic, "integrated": integrated,
                    "input_hashes": {str(path.relative_to(PROJECT_ROOT)): digest for path, digest in dataset_allowed.items()}, "metadata": metadata}
        lock = io.lock_predictions(dataset_id, {str(path.relative_to(PROJECT_ROOT)): digest for path, digest in dataset_allowed.items()}, metadata)
        print("PREDICTIONS_LOCKED=true; dataset=" + dataset_id, flush=True)
        return {"io": io, "upstream": upstream, "raw": results, "atomic": atomic, "integrated": integrated, "lock": lock}
    except Exception as error:
        if not io.locked:
            io.write_json("pipeline_failure.json", {"status": "PIPELINE_INCOMPLETE", "error_type": type(error).__name__, "error": str(error),
                          "stage": io.stage, "gold_content_reads": 0, "gemini_calls": 0, "events": io.audit})
        raise
