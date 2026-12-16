"""Append-only, question-free DEV catalogs with canonical source witnesses."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys


OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
sys.path.insert(0, str(OWN / "scripts"))

from finagent_v11 import facts as base
from finagent_v11 import facts_r5
from finagent_v11.storage import digest, write_json, write_jsonl
from verify_notebook_reuse_r5 import ReplayGuard, canonical, decode, require


RECEIPTS = {
    "sawaco_dev": ("runs/ingestion_sawaco_metadata_r2/facts_manifest.json",
                   "b4eea9a0b37320699c9cb23569671da0ec5dbb2de909971afd36cb117f0abe13"),
    "acb_dev2": ("runs/ingestion_acb_metadata_r2/facts_manifest.json",
                 "75e95b9466b6f559c7c1a75add878f749b92fd1bcfaf76bb66e6496969132258"),
    "hpg_dev3": ("runs/ingestion_hpg_v1/facts_manifest.json",
                 "25f042979243797a4fd41f4b4af534aed091373a8d95f92df90cd40bb37f0578"),
}


class SourceOnlyGuard(ReplayGuard):
    def register_produced(self, path):
        path = Path(path).resolve()
        require(path.is_relative_to(self.output) and path.is_file(),
                "only created artifacts in the new run may be rehashed")
        self.allowed.add(path)

    def audit(self, event, args):
        if self.active and event == "open" and args and not isinstance(args[0], int):
            path = Path(os.fsdecode(args[0])).resolve()
            mode, flags = args[1], args[2] if len(args) > 2 else 0
            writing = any(c in str(mode or "") for c in "wax+") or bool(
                flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT))
            # Source paths are explicit. Old result/QA content is not a source dependency.
            forbidden = not writing and any(
                part.casefold().startswith(("questions_", "qa_gold", "predictions"))
                or part.casefold() in {"evaluation", "retrieval", "generation", "chunks"}
                for part in path.parts) and not path.is_relative_to(self.own / "src")
            external_unregistered = (not writing and not path.is_relative_to(self.project)
                                     and path not in self.allowed
                                     and not any(path.is_relative_to(root) for root in self.runtime_roots)
                                     and path.suffix not in {".py", ".pyc", ".so"})
            if forbidden or external_unregistered:
                self.denied.append({"event": event, "path": str(path), "writing": writing})
                raise PermissionError("source-only builder forbids QA/prediction/unregistered data")
        return super().audit(event, args)


def validate_document(manifest, pdf_sha256, source_document_id):
    require(isinstance(pdf_sha256, str) and len(pdf_sha256) == 64
            and all(c in "0123456789abcdef" for c in pdf_sha256), "invalid PDF hash")
    require(manifest.get("pdf", {}).get("sha256") == pdf_sha256
            and manifest.get("source_document_id") == source_document_id == "doc_" + pdf_sha256[:24],
            "canonical PDF/source identity drift")
    return source_document_id


def result_bytes(result):
    value = dict(result, facts=[fact.to_dict() for fact in result["facts"]])
    return canonical(value)


def validate_result(result, registry, manifest):
    lookup = {row["source_unit_id"]: row for row in registry}
    require(len(lookup) == len(registry) and all(
        row["source_document_id"] == manifest["source_document_id"] for row in registry),
        "registry duplicate/document identity drift")
    facts = result["facts"]
    require(len({fact.source_unit_id for fact in facts}) == len(facts), "duplicate fact source cell")

    def cell(value):
        record = lookup[value["source_unit_id"]]
        location = record["table"]
        require(record.get("source_type") == "table_cell"
                and value["source_document_id"] == record["source_document_id"]
                and value["block_id"] == record["block_id"]
                and value["table_id"] == location["table_id"] and value["page"] == record["page"]
                and value["row"] == location["row"] and value["col"] == location["col"]
                and value["raw_value"] == value["source_quote"] == record["text"]
                and value["grounding"] == record["grounding"], "canonical cell identity/text/grounding drift")
        require(base._numeric(value["raw_value"], value.get("unit")) == value["value"],
                "numeric scalar differs from source decoder")
        require(all(source_id in lookup for source_id in value["context_source_ids"]),
                "unresolved canonical context ID")

    for fact in facts:
        cell(fact.to_dict())
        require(any(base._metric_label(lookup[source_id].get("text") or "") == fact.metric
                    or facts_r5._column_label(lookup[source_id].get("text") or "") == fact.metric
                    for source_id in fact.context_source_ids), "metric lacks canonical label witness")
    unresolved_ids = set()
    for value in result["unresolved_numeric_cells"]:
        cell(value)
        require(value["metric"] is None and "metric_semantics_unresolved" in value["risk_flags"]
                and value["source_unit_id"] not in unresolved_ids
                and value["source_unit_id"] not in {fact.source_unit_id for fact in facts},
                "unresolved cell promoted/invented or duplicated")
        unresolved_ids.add(value["source_unit_id"])
    for context in result["source_hierarchy"].values():
        for witness in context["witnesses"]:
            text = lookup[witness["source_unit_id"]]["text"]
            require(witness["exact_quote"] in text and witness["label"] in witness["exact_quote"],
                    "source hierarchy quote does not resolve")
    require({row["source_unit_id"] for row in result["metadata_derivations"]}
            == {fact.source_unit_id for fact in facts}, "metadata trace coverage mismatch")
    return {"passed": True, "facts_verified": len(facts), "unresolved_verified": len(unresolved_ids),
            "canonical_identity_quote_value_grounding_exact": True, "all_context_ids_resolve": True,
            "hierarchy_quotes_resolve": True, "unresolved_not_bindable": True}


def run(output, project=OWN.parent):
    project, output = Path(project).resolve(), Path(output).resolve()
    require(output.parent == OWN / "runs" and output.name.startswith("source_metadata_r5_"),
            "new source-only output must stay in own runs")
    output.mkdir(exist_ok=False)
    guard = SourceOnlyGuard(project, output)
    sys.addaudithook(guard.audit)
    guard.active = True
    pins, raw_sources, inputs = {}, {}, {}

    def read(path, expected=None, binary_only=False):
        path = Path(path).resolve()
        guard.allowed.add(path)
        raw = path.read_bytes()
        actual = hashlib.sha256(raw).hexdigest()
        require(expected is None or actual == expected, "source hash drift: " + str(path))
        pins[str(path)] = {"sha256": actual, "size_bytes": len(raw), "hash_only": binary_only}
        return raw

    try:
        for path in (Path(__file__), OWN / "src/finagent_v11/facts.py", OWN / "src/finagent_v11/facts_r5.py",
                     OWN / "src/finagent_v11/models.py", OWN / "src/finagent_v11/storage.py",
                     OWN / "scripts/verify_notebook_reuse_r5.py"):
            read(path)
        for dataset, (relative, expected) in RECEIPTS.items():
            receipt = decode(read(OWN / relative, expected))
            source_paths = {}
            blobs = {}
            for key in ("tables", "registry", "manifest", "pdf"):
                pin = receipt["sources"][key]
                path = Path(pin["path"]).resolve()
                raw = read(path, pin["sha256"], binary_only=key == "pdf")
                source_paths[key] = str(path)
                if key != "pdf":
                    blobs[key] = raw
            inputs[dataset] = {"receipt_path": str(OWN / relative), "receipt_sha256": expected,
                               "sources": source_paths, "source_document_id": receipt["source_document_id"]}
            raw_sources[dataset] = blobs
        write_json(output / "preregistration.json", {
            "stage": "R5_SOURCE_ONLY_CATALOG_BUILD", "timestamp": datetime.now(timezone.utc).isoformat(),
            "rule_version": facts_r5.RULE_VERSION, "datasets": inputs, "input_pins": pins,
            "questions_allowed": False, "predictions_allowed": False, "network_allowed": False,
            "not_accuracy_experiment": True, "hpg_pending_human_metadata_overrides_applied": False})
        summaries = {}
        for dataset, blobs in raw_sources.items():
            registry = [decode(line) for line in blobs["registry"].splitlines() if line.strip()]
            manifest = decode(blobs["manifest"])
            pdf_pin = pins[inputs[dataset]["sources"]["pdf"]]
            validate_document(manifest, pdf_pin["sha256"], inputs[dataset]["source_document_id"])
            tables = decode(blobs["tables"])
            result = facts_r5.ingest_document(tables, registry, manifest)
            repeated = facts_r5.ingest_document(tables, registry, manifest)
            require(result_bytes(result) == result_bytes(repeated), "source build is not deterministic")
            validation = validate_result(result, registry, manifest)
            directory = output / dataset
            directory.mkdir()
            write_jsonl(directory / "facts.jsonl", [fact.to_dict() for fact in result["facts"]])
            write_jsonl(directory / "metadata_derivations.jsonl", result["metadata_derivations"])
            write_jsonl(directory / "unresolved_numeric_cells.jsonl", result["unresolved_numeric_cells"])
            write_json(directory / "source_hierarchy.json", result["source_hierarchy"])
            for path in directory.iterdir():
                guard.register_produced(path)
            summary = {"dataset": dataset, "source_document_id": manifest["source_document_id"],
                       "diagnostics": result["diagnostics"], "validation": validation,
                       "repeat_result_canonical_sha256": hashlib.sha256(result_bytes(result)).hexdigest(),
                       "artifact_hashes": {path.name: digest(path) for path in directory.iterdir()},
                       "source_only": True, "answer_accuracy": None, "production_release_approved": False}
            write_json(directory / "facts_manifest.json", summary)
            summaries[dataset] = summary
        for name, pin in pins.items():
            require(digest(name) == pin["sha256"], "input changed during source build")
        require(not guard.denied, "source-only audit denied events")
        status = {"status": "SOURCE_METADATA_R5_READY_FOR_REVIEW_NOT_ACCURACY_MEASURED",
                  "timestamp": datetime.now(timezone.utc).isoformat(), "datasets": summaries,
                  "question_reads": 0, "gold_content_reads": 0, "prediction_reads": 0,
                  "gemini_calls": 0, "fpt_content_reads": 0, "automatic_release_authorized": False}
        write_json(output / "summary.json", status)
        lines = ["# Metadata R5: Source-Only\n", "`SOURCE_METADATA_R5_READY_FOR_REVIEW_NOT_ACCURACY_MEASURED`\n",
                 "| Tập | Facts decoder cũ | Facts R5 | Date-axis khôi phục | Numeric chưa rõ nhãn |",
                 "|---|---:|---:|---:|---:|"]
        for dataset, value in summaries.items():
            d = value["diagnostics"]
            lines.append(f"| {dataset} | {d['base_fact_count']} | {d['fact_count']} | {d['recovered_date_axis_cells']} | {d['unresolved_numeric_cells']} |")
        lines += ["", "Facts có source/quote/coordinates/value/grounding canonical; heading witnesses resolve.",
                  "Dòng chưa rõ nhãn giữ riêng, không tự gọi là Tổng và không được binding.",
                  "Các số đếm là representation inventory, không phải candidate coverage hay answer accuracy.",
                  "Không đọc câu hỏi, Gold, predictions hoặc FPT; không gọi Gemini; không áp HPG metadata override đang chờ review.",
                  "Giữ nguyên frozen v1 và R4c. Audit Python là closed-flow, không phải OS sandbox."]
        with (output / "report.md").open("x", encoding="utf-8", newline="\n") as handle:
            handle.write("\n".join(lines) + "\n")
        write_json(output / "access_log.json", {"events": guard.events, "denied": guard.denied,
                                               "question_reads": 0, "gold_content_reads": 0,
                                               "prediction_reads": 0, "network_calls": 0, "fpt_content_reads": 0})
        return status
    except Exception as error:
        write_json(output / "failure.json", {"status": "BLOCKED_SOURCE_METADATA_R5",
                                             "error_type": type(error).__name__, "error": str(error),
                                             "denied": guard.denied, "events": guard.events})
        raise
    finally:
        guard.active = False


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    value = run(args.output)
    print(json.dumps({"status": value["status"], "datasets": {
        name: item["diagnostics"]["fact_count"] for name, item in value["datasets"].items()},
        "gold_content_reads": 0, "question_reads": 0, "gemini_calls": 0}, indent=2))
