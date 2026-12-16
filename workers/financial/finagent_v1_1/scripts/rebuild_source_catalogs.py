"""Rebuild three development catalogs from canonical sources only, without QA."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
from finagent_v11.facts import ingest_document, _metric_label
from finagent_v11.storage import DevelopmentAccessGuard, digest, read_json, read_jsonl, write_json, write_jsonl


def rebuild(project, previous, output):
    project, previous, output = Path(project).resolve(), Path(previous).resolve(), Path(output).resolve()
    if not previous.is_relative_to(OWN / "runs") or not output.is_relative_to(OWN / "runs"):
        raise ValueError("Catalog paths must stay in v1.1 runs")
    old = read_json(previous / "facts_manifest.json")
    sources = old["sources"]
    if set(sources) - {"tables", "registry", "manifest", "pdf", "intake_manifest"}:
        raise ValueError("Unexpected source dependency")
    paths = {key: Path(pin["path"]).resolve() for key, pin in sources.items()}
    for key, path in paths.items():
        if digest(path) != sources[key]["sha256"]:
            raise ValueError("Canonical source drift: " + key)
    code_path = OWN / "src/finagent_v11/facts.py"
    code_sha = digest(code_path)
    output.mkdir(parents=True, exist_ok=False)
    guard = DevelopmentAccessGuard(project, list(paths.values()))
    guard.install()
    tables, registry, manifest = read_json(paths["tables"]), read_jsonl(paths["registry"]), read_json(paths["manifest"])
    if manifest["source_document_id"] != old["source_document_id"]:
        raise ValueError("Canonical document identity drift")
    result = ingest_document(tables, registry, manifest)
    second = ingest_document(tables, registry, manifest)
    serialized = [fact.to_dict() for fact in result["facts"]]
    if serialized != [fact.to_dict() for fact in second["facts"]] or result["metadata_derivations"] != second["metadata_derivations"]:
        raise ValueError("Source reconstruction is not deterministic")
    lookup = {record["source_unit_id"]: record for record in registry}
    for fact in result["facts"]:
        record = lookup[fact.source_unit_id]
        loc = record["table"]
        if (fact.source_document_id != record["source_document_id"] or fact.source_quote != record["text"]
                or fact.raw_value != record["text"] or fact.page != record["page"] or fact.table_id != loc["table_id"]
                or fact.row != loc["row"] or fact.col != loc["col"] or fact.grounding != record["grounding"]):
            raise ValueError("Canonical fact identity/text/coordinates drift")
        if not all(unit_id in lookup for unit_id in fact.context_source_ids):
            raise ValueError("Unresolved metadata witness")
        if not any(_metric_label(lookup[unit_id].get("text") or "") == fact.metric for unit_id in fact.context_source_ids):
            raise ValueError("Metric label lacks a canonical source")
    for trace in result["metadata_derivations"]:
        for field in ("period_end", "period_start", "period_kind", "unit", "scope"):
            if any(unit_id not in lookup for unit_id in trace[field]["witness_ids"]):
                raise ValueError("Unresolved field-level metadata witness")
    if digest(code_path) != code_sha or any(digest(path) != sources[key]["sha256"] for key, path in paths.items()):
        raise ValueError("Source/rule changed during reconstruction")
    write_jsonl(output / "facts.jsonl", serialized)
    write_jsonl(output / "metadata_derivations.jsonl", result["metadata_derivations"])
    facts = result["facts"]
    risks = Counter(flag for fact in facts for flag in fact.risk_flags)
    profile = {
        "status": "SOURCE_ONLY_METADATA_REVISION_READY_FOR_REVIEW",
        "fact_count": len(facts), "previous_fact_count": old["fact_count"],
        "complete_metadata_without_risk_flags": sum(not fact.risk_flags for fact in facts),
        "period_known": sum(fact.period_end is not None for fact in facts),
        "period_kind_known": sum(fact.period_kind != "unknown" for fact in facts),
        "unit_known": sum(fact.unit is not None for fact in facts),
        "duration_start_known": sum(fact.period_kind == "duration" and fact.period_start is not None for fact in facts),
        "risk_counts": dict(sorted(risks.items())),
        "metadata_counts": {
            key: dict(sorted(Counter(getattr(fact, key) or "UNKNOWN" for fact in facts).items()))
            for key in ("period_kind", "unit", "scope")
        },
        "previous_diagnostics": old["diagnostics"], "diagnostics": result["diagnostics"],
        "canonical_identity_coordinates_raw_quotes_grounding_preserved": True,
        "all_metadata_witness_ids_resolve": True, "repeat_reconstruction_byte_stable": True,
        "not_qa_accuracy": True, "gold_content_reads": 0, "question_reads": 0,
        "prediction_reads": 0, "gemini_calls": 0, "fpt_content_reads": 0,
        "pending_hpg_overrides_applied": False,
    }
    receipt = {
        "version": "1.1.0.dev2", "dataset": old["dataset"], "dataset_role": old.get("dataset_role"),
        "source_document_id": manifest["source_document_id"], "sources": sources,
        "fact_sha256": digest(output / "facts.jsonl"), "fact_count": len(facts),
        "metadata_derivations_sha256": digest(output / "metadata_derivations.jsonl"),
        "fact_rule_source_sha256": code_sha, "diagnostics": result["diagnostics"],
        "timestamp": datetime.now(timezone.utc).isoformat(), "previous_catalog": str(previous),
        "source_consistency_validation": {
            "passed": True, "facts_verified": len(facts), "identity_coordinates_quote_grounding_exact": True,
            "all_context_ids_exist": True, "metric_labels_resolve_to_canonical_context_ids": True,
        },
        "gold_reads": 0, "question_reads": 0, "gemini_calls": 0, "predictions_executed": False,
        "fpt_content_reads": 0, "production_release_approved": False,
    }
    write_json(output / "facts_manifest.json", receipt)
    write_json(output / "source_profile.json", profile)
    write_json(output / "access_log.json", {
        "events": guard.events, "allowed_canonical_sources": [str(path) for path in paths.values()],
        "gold_content_reads": 0, "question_reads": 0, "prediction_reads": 0, "gemini_calls": 0,
        "fpt_content_reads": 0, "parser_calls": 0,
        "limitation": "Closed source-only program flow plus Python audit guard; not an OS hostile-code sandbox.",
    })
    return {key: value for key, value in profile.items() if key not in {"previous_diagnostics", "diagnostics", "metadata_counts"}} | {
        "output": str(output), "fact_sha256": receipt["fact_sha256"],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, default=OWN.parent)
    parser.add_argument("--previous", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(rebuild(args.project_root, args.previous, args.output), ensure_ascii=False, indent=2))
