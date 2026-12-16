"""HPG source-only typed-fact profile, never QA authoring or predictions."""

import argparse
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import sys

OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
from finagent_v11.facts import ingest_document, _metric_label
from finagent_v11.storage import (DevelopmentAccessGuard, digest, read_json, read_jsonl,
                                  verify_v1_integrity, write_json, write_jsonl)


def verify_intake(project, attempt):
    registration = read_json(OWN / "datasets/dev/hpg_registration.json")
    intake = read_json(attempt / "intake_manifest.json")
    if intake["status"] != "HPG_CANONICAL_SOURCE_READY_FOR_HUMAN_REVIEW":
        raise ValueError("HPG intake not canonical-source ready")
    expected_doc = registration["source_document_id"]
    if (intake["source_document_id"] != expected_doc or intake["pdf_sha256"] != registration["pdf_sha256"]
            or not intake["v1_integrity_before"]["passed"] or not intake["v1_integrity_after"]["passed"]):
        raise ValueError("HPG intake identity/integrity drift")
    source_paths = {}
    for relative, pin in intake["artifacts"].items():
        path = (attempt / relative).resolve()
        if not path.is_relative_to(attempt) or digest(path) != pin["sha256"] or path.stat().st_size != pin["size_bytes"]:
            raise ValueError("HPG intake artifact drift")
        source_paths[relative] = path
    for relative, expected in intake["implementation_hashes"].items():
        if digest(project / relative) != expected:
            raise ValueError("Frozen upstream implementation drift")
    pdf = Path(intake["pdf_path"]).resolve()
    if digest(pdf) != registration["pdf_sha256"] or pdf.stat().st_size != registration["pdf_size_bytes"]:
        raise ValueError("HPG original PDF drift")
    manifest = read_json(source_paths["phase8/source_registry/document_manifest.json"])
    if manifest["source_document_id"] != expected_doc or manifest["pdf"]["sha256"] != registration["pdf_sha256"]:
        raise ValueError("HPG source document manifest drift")
    return registration, intake, source_paths, pdf, manifest


def integrity_paths(project):
    base = project / "finagent_final"
    manifest = read_json(base / "FINAL_PIPELINE_MANIFEST.json")
    run = read_json(base / "FINAL_RUN_MANIFEST.json")
    return [base / "FINAL_PIPELINE_MANIFEST.json", base / "FINAL_RUN_MANIFEST.json",
            *[base / relative for relative in manifest["package_hashes"]],
            *[base / item["path"] for item in run["artifacts"]]]


def validate_fact_links(facts, registry):
    lookup = {record["source_unit_id"]: record for record in registry}
    for fact in facts:
        record = lookup[fact.source_unit_id]
        table = record["table"]
        if (fact.source_document_id != record["source_document_id"] or fact.block_id != record["block_id"]
                or fact.table_id != table["table_id"] or fact.page != record["page"]
                or fact.row != table["row"] or fact.col != table["col"]
                or fact.raw_value != record["text"] or fact.source_quote != record["text"]
                or fact.grounding != record["grounding"]):
            raise ValueError("Fact canonical identity/quote/grounding drift")
        if not fact.context_source_ids or any(source_id not in lookup for source_id in fact.context_source_ids):
            raise ValueError("Fact context canonical IDs missing")
        if not any(_metric_label(lookup[source_id].get("text") or "") == fact.metric
                   for source_id in fact.context_source_ids):
            raise ValueError("Decoded metric has no canonical label source")
    return {"passed": True, "facts_verified": len(facts), "identity_coordinates_quote_grounding_exact": True,
            "all_context_ids_exist": True, "metric_labels_resolve_to_canonical_context_ids": True,
            "parser_quality_human_review_complete": False}


def profile(project, attempt, output):
    project = Path(project).resolve()
    attempt = Path(attempt).resolve()
    output = Path(output).resolve()
    if not attempt.is_relative_to(OWN / "data/hpg_dev") or not output.is_relative_to(OWN / "runs"):
        raise ValueError("HPG source/profile paths must stay inside v1.1")
    before = verify_v1_integrity(project)
    registration, intake, paths, pdf, manifest = verify_intake(project, attempt)
    original_hashes = {str(path): digest(path) for path in [*paths.values(), pdf, attempt / "intake_manifest.json"]}
    fact_code = OWN / "src/finagent_v11/facts.py"
    fact_rule_hash = digest(fact_code)
    verification_files = integrity_paths(project)
    allowed = [*paths.values(), pdf, attempt / "intake_manifest.json", *verification_files]
    output.mkdir(parents=True, exist_ok=False)
    guard = DevelopmentAccessGuard(project, allowed)
    guard.install()
    tables = read_json(paths["output/tables_reconstructed.json"])
    registry = read_jsonl(paths["phase8/source_registry/source_registry.jsonl"])
    result = ingest_document(tables, registry, manifest)
    facts = result["facts"]
    validation = validate_fact_links(facts, registry)
    if digest(fact_code) != fact_rule_hash or any(digest(path) != sha for path, sha in original_hashes.items()):
        raise ValueError("Source/rule changed during ingestion")
    after = verify_v1_integrity(project)
    facts_path = output / "facts.jsonl"
    write_jsonl(facts_path, [fact.to_dict() for fact in facts])
    receipt = {"version": "1.1.0.dev1", "dataset": "hpg_dev3", "dataset_role": registration["role"],
        "source_document_id": registration["source_document_id"], "sources": {
            "tables": {"path": str(paths["output/tables_reconstructed.json"]), "sha256": digest(paths["output/tables_reconstructed.json"])},
            "registry": {"path": str(paths["phase8/source_registry/source_registry.jsonl"]), "sha256": digest(paths["phase8/source_registry/source_registry.jsonl"])},
            "manifest": {"path": str(paths["phase8/source_registry/document_manifest.json"]), "sha256": digest(paths["phase8/source_registry/document_manifest.json"])},
            "pdf": {"path": str(pdf), "sha256": registration["pdf_sha256"]},
            "intake_manifest": {"path": str(attempt / "intake_manifest.json"), "sha256": digest(attempt / "intake_manifest.json")}},
        "all_intake_source_hashes": original_hashes, "fact_rule_source_sha256": fact_rule_hash,
        "fact_sha256": digest(facts_path), "fact_count": len(facts), "diagnostics": result["diagnostics"],
        "v1_integrity": after, "v1_integrity_before": before, "v1_integrity_after": after,
        "source_consistency_validation": validation, "timestamp": datetime.now(timezone.utc).isoformat(),
        "source_human_review_status": "PENDING_HUMAN_SOURCE_REVIEW", "gold_reads": 0, "gemini_calls": 0,
        "predictions_executed": False, "qa_authored": False, "fpt_content_reads": 0,
        "production_release_approved": False}
    write_json(output / "facts_manifest.json", receipt)
    risks = Counter(flag for fact in facts for flag in fact.risk_flags)
    counts = {"unit": Counter(fact.unit or "UNKNOWN" for fact in facts),
              "scope": Counter(fact.scope for fact in facts), "period_kind": Counter(fact.period_kind for fact in facts),
              "basis": Counter(fact.basis for fact in facts)}
    samples = []
    sampled = set()
    for fact in facts:
        key = (fact.page, fact.table_id)
        if key not in sampled:
            sampled.add(key)
            samples.append(fact.to_dict())
        if len(samples) >= 12:
            break
    profile_data = {"status": "HPG_TYPED_FACT_PROFILE_READY_FOR_SOURCE_REVIEW", "fact_count": len(facts),
        "complete_metadata_without_risk_flags": sum(not fact.risk_flags for fact in facts),
        "risk_counts": dict(sorted(risks.items())), "metadata_counts": {name: dict(sorted(values.items())) for name, values in counts.items()},
        "sample_selection": "FIRST_FACT_OF_FIRST_12_TABLES_IN_SOURCE_ORDER_NO_QUESTIONS_OR_GOLD",
        "samples": samples, "not_qa_accuracy": True, "parser_quality_human_review_complete": False}
    write_json(output / "source_profile.json", profile_data)
    write_json(output / "source_validation.json", validation)
    write_json(output / "access_log.json", {"events": guard.events, "gold_content_reads": 0,
        "gemini_calls": 0, "predictions_executed": False, "qa_authoring_executed": False,
        "fpt_content_reads": 0, "frozen_integrity_hash_reads_only": [str(path) for path in verification_files],
        "limitation": "Source-only program flow with Python audit guard, not an OS hostile-code sandbox."})
    return {"status": profile_data["status"], "output": str(output), "fact_count": len(facts),
            "fact_sha256": receipt["fact_sha256"], "diagnostics": result["diagnostics"], "source_validation": validation}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, default=OWN.parent)
    parser.add_argument("--attempt", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    import json
    print(json.dumps(profile(args.project_root, args.attempt, args.output), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
