"""Source-only metadata observations; never changes inference selection."""

import argparse
from collections import Counter
from copy import deepcopy
import importlib
import json
from pathlib import Path
import sys
import tempfile

OWN = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
(OWN / ".runtime_cache").mkdir(exist_ok=True)
sys.pycache_prefix = tempfile.mkdtemp(prefix="context_observer_", dir=OWN / ".runtime_cache")
sys.path.insert(0, str(OWN / "scripts"))
sys.path.insert(0, str(OWN / "src"))
import measure_source_metric_binding as previous
import measure_source_row_description as m
from finagent_v11.frozen_reference_r5 import FROZEN_PIPELINE_SHA256
from finagent_v11.storage import digest, read_json, read_jsonl, write_json, write_jsonl

STATUSES = {"VERIFIED", "UNRESOLVED", "CONTRADICTED"}
PROTOCOL = OWN / "docs/source_context_resolver_protocol_20261025.md"


def boundary(value):
    path = Path(value)
    path = (OWN / path).resolve() if not path.is_absolute() else path.resolve()
    m.require(path.parent == OWN / "runs" and path.name.startswith("source_context_"), "new context output boundary")
    return path


def code_pins():
    names = ("scripts/observe_source_context.py", "tests/test_observe_source_context.py",
        "scripts/source_context_resolver_v1.py", "tests/test_source_context_resolver_v1.py",
        "tests/test_source_context_review_contrasts.py",
        "scripts/source_metric_spans_v1.py", "tests/test_source_metric_spans_v1.py",
        "scripts/measure_source_metric_binding.py", "scripts/source_metric_binding_v1.py",
        "scripts/measure_source_row_description.py", "src/finagent_v11/frozen_reference_r5.py",
        "scripts/cardinality_source_catalog_v1.py", "src/finagent_v11/facts.py",
        "src/finagent_v11/models.py", "src/finagent_v11/storage.py")
    return {str(path): digest(path) for path in [PROTOCOL, *(OWN / name for name in names)]}


def source_inputs(reference=None):
    """Read registration metadata only; never hydrate old prediction layers."""
    reference = Path(reference or previous.REFERENCE).resolve()
    lock_path, registration_path = reference / "prediction_lock.json", reference / "preregistration.json"
    m.require(digest(lock_path) == previous.REFERENCE_SHA256, "reference lock drift")
    lock = read_json(lock_path)
    m.require(lock.get("PREDICTIONS_LOCKED") is True
        and digest(registration_path) == lock["preregistration_sha256"], "reference registration drift")
    registration = read_json(registration_path)
    frozen_root = OWN.parent / "finagent_final"
    frozen_manifest = frozen_root / "FINAL_PIPELINE_MANIFEST.json"
    m.require(digest(frozen_manifest) == FROZEN_PIPELINE_SHA256, "frozen source manifest drift")
    package_pins = read_json(frozen_manifest)["package_hashes"]
    implementation = {}
    for relative, expected in package_pins.items():
        path = (frozen_root / relative).resolve()
        m.require(path.is_relative_to(frozen_root), "frozen package path escaped")
        implementation[str(path)] = expected
    inputs = {str(lock_path): previous.REFERENCE_SHA256,
        str(registration_path): lock["preregistration_sha256"], str(frozen_manifest): FROZEN_PIPELINE_SHA256}
    contexts = {}
    for dataset in m.DATASETS:
        saved = registration["datasets"][dataset]
        paths = {}
        for name in ("upstream/tables_reconstructed.json", "upstream/source_registry.jsonl",
                     "upstream/document_manifest.json"):
            path = Path(saved["paths"][name]).resolve()
            m.require(path.is_relative_to(OWN.parent) and not m.sensitive_path(path), "forbidden source path")
            expected = registration["input_pins"].get(str(path))
            m.require(isinstance(expected, str) and len(expected) == 64, "source has no accepted pin")
            inputs[str(path)], paths[name] = expected, str(path)
        for name in ("questions.jsonl", "structure_candidates.jsonl"):
            path = reference / dataset / name
            pin = lock["attempt_artifacts"][dataset + "/" + name]
            inputs[str(path)], paths[name] = pin["sha256"], str(path)
        contexts[dataset] = {"paths": paths, "source_document_id": saved["source_document_id"]}
    return {"inputs": inputs, "implementation_pins": implementation,
        "frozen_root": frozen_root, "frozen_pins": package_pins, "datasets": contexts,
        "registration_reads_before_guard": [str(lock_path), str(registration_path), str(frozen_manifest)],
        "prior_prediction_layers_loaded": False}


def snapshot_sources(output, pins):
    snapshots = {}
    for name, expected in pins.items():
        source = Path(name)
        if not source.is_relative_to(OWN):
            continue
        relative = source.relative_to(OWN)
        target = output / "source_snapshot" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as handle:
            handle.write(source.read_bytes())
        m.require(digest(target) == expected, "source snapshot drift")
        snapshots[str(relative)] = {"path": str(target.relative_to(output)), "sha256": expected}
    return snapshots


def validate_witnesses(value, registry):
    count = 0
    if isinstance(value, dict):
        if "exact_quote" in value:
            identity = value.get("source_unit_id")
            quote = value["exact_quote"]
            m.require(identity in registry and isinstance(quote, str) and quote.strip()
                and quote in registry[identity]["text"], "witness does not resolve to canonical source")
            count += 1
        for item in value.values():
            count += validate_witnesses(item, registry)
    elif isinstance(value, list):
        count += sum(validate_witnesses(item, registry) for item in value)
    return count


def validate_state(state, registry):
    m.require(isinstance(state, dict) and state.get("status") in STATUSES
        and isinstance(state.get("reason"), str), "three-state metadata contract")
    count = validate_witnesses(state, registry)
    if state["status"] == "VERIFIED":
        m.require(state.get("value") is not None and count > 0, "verified metadata lacks source witness")
    if state["status"] == "CONTRADICTED":
        m.require(count > 0, "contradiction must have explicit canonical evidence")
    return count


def unique_candidates(rows):
    result = {}
    fields = ("candidate_type", "candidate_role", "page", "table_id", "row", "col", "value",
              "row_label", "column_path", "period_aliases", "source_document_id", "source_unit_id",
              "rowspan", "colspan")
    for row in rows:
        for candidate in row["candidates"]:
            identity = candidate["candidate_id"]
            if identity in result:
                m.require(all(candidate.get(key) == result[identity].get(key) for key in fields),
                    "source candidate identity/context changes between queries")
            else:
                result[identity] = candidate
    return list(result.values())


def frozen_spec_factory(integration):
    context = integration.constraint_context({}, {}, {}, {})
    assignment = previous.closure_value(context["build_constraint_plan"], "find_constraint_assignment")
    return previous.closure_value(assignment, "build_operand_spec")


def observe(output):
    output = boundary(output)
    m.require(not output.exists(), "append-only observation attempt required")
    output.mkdir()
    guard = None
    try:
        backend = source_inputs()
        code = {**backend["implementation_pins"], **code_pins()}
        inputs = backend["inputs"]
        importlib.import_module("numpy.testing")
        guard = m.stage_guard(OWN.parent, output, set(inputs) | set(code))
        guard.install()
        m.verify_pins(inputs, guard)
        m.verify_pins(code, guard)
        snapshots = snapshot_sources(output, code)
        write_json(output / "preregistration.json", {"timestamp": m.now(),
            "classification": "SOURCE_CONTEXT_METADATA_OBSERVATION_NOT_INFERENCE_REVISION",
            "input_pins": inputs, "implementation_pins": code,
            "source_snapshot": snapshots,
            "datasets": {name: {"paths": context["paths"], "source_document_id": context["source_document_id"]}
                for name, context in backend["datasets"].items()},
            "previous_dev_gold_exposure": True, "selector_changed": False, "operands_changed": False,
            "registration_reads_before_guard": backend["registration_reads_before_guard"],
            "prior_prediction_layers_loaded": False,
            "gemini_calls": 0, "binding_integration_authorized_by_this_observation": False})
        summaries = {}
        with m.frozen_modules(backend["frozen_root"], backend["frozen_pins"], guard):
            integration = importlib.import_module("finagent.orchestration.integration")
            cardinality = importlib.import_module("cardinality_source_catalog_v1")
            catalog_module = importlib.import_module("source_metric_binding_v1")
            context_module = importlib.import_module("source_context_resolver_v1")
            spans_module = importlib.import_module("source_metric_spans_v1")
            builder = frozen_spec_factory(integration)
            for dataset in m.DATASETS:
                destination = output / dataset
                destination.mkdir()
                paths = backend["datasets"][dataset]["paths"]
                questions = m.questions_from_raw(read_jsonl(paths["questions.jsonl"]))
                candidates = read_jsonl(paths["structure_candidates.jsonl"])
                tables = read_json(paths["upstream/tables_reconstructed.json"])
                registry = read_jsonl(paths["upstream/source_registry.jsonl"])
                manifest = read_json(paths["upstream/document_manifest.json"])
                lookup = {row["source_unit_id"]: row for row in registry}
                m.require(len(lookup) == len(registry) and all(row["source_document_id"] == manifest["source_document_id"]
                    for row in registry), "canonical registry identity drift")
                unique = unique_candidates(candidates)
                before = deepcopy(candidates)
                index = context_module.build_context_index(tables, registry, manifest)
                observations, review_queue, witnesses = [], [], 0
                for candidate in unique:
                    observation = context_module.resolve_source_context(candidate, index)
                    m.require(observation == context_module.resolve_source_context(candidate, index), "metadata nondeterminism")
                    for key in ("period", "unit"):
                        witnesses += validate_state(observation[key], lookup)
                        if observation[key]["status"] != "VERIFIED":
                            review_queue.append({"candidate_id": candidate["candidate_id"], "field": key,
                                "status": observation[key]["status"], "reason": observation[key]["reason"]})
                    observations.append({"candidate_id": candidate["candidate_id"], **observation})
                catalog = catalog_module.build_source_catalog(unique, tables=tables,
                    source_registry=registry, document_manifest=manifest)
                by_qa = {row["qa_id"]: row for row in candidates}
                specs = []
                for question in questions:
                    qa_id, text = question["qa_id"], question["question"]
                    operation = integration.detect_operation(text)[0]
                    hint, _ = cardinality.infer_source_witnessed_cardinality(text,
                        infer_frozen=integration.infer_question_cardinality, candidates=by_qa[qa_id]["candidates"],
                        tables=tables, calculation_route=operation is not None)
                    spec = builder(question=text, operation=operation, target_cardinality=hint["target_cardinality"])
                    spec_before, catalog_before = deepcopy(spec), deepcopy(catalog)
                    proposal = spans_module.resolve_metric_spans(text, catalog=catalog, operation=operation,
                        operand_spec=spec, build_operand_spec=builder, tables=tables, source_registry=registry)
                    m.require(proposal == spans_module.resolve_metric_spans(text, catalog=catalog, operation=operation,
                        operand_spec=spec, build_operand_spec=builder, tables=tables, source_registry=registry), "metric span nondeterminism")
                    m.require(spec == spec_before and catalog == catalog_before, "metric span input mutation")
                    m.require(proposal["status"] in STATUSES and proposal["original_operand_spec"] == spec,
                        "metric resolver changed original operand spec")
                    witnesses += validate_witnesses(proposal, lookup)
                    if proposal["status"] == "VERIFIED":
                        proposed = proposal["proposed_operand_spec"]
                        m.require([row["role"] for row in proposed["roles"]] == [row["role"] for row in spec["roles"]],
                            "metric resolver changed operation role count/order")
                    specs.append({**question, "operation": operation, **proposal})
                m.require(candidates == before, "metadata observation mutated candidates")
                summary = {"source_document_id": manifest["source_document_id"], "questions": len(questions),
                    "unique_candidates": len(unique), "period_states": dict(Counter(r["period"]["status"] for r in observations)),
                    "unit_states": dict(Counter(r["unit"]["status"] for r in observations)),
                    "operand_spec_states": dict(Counter(r["status"] for r in specs)),
                    "witness_quotes_validated": witnesses, "candidates_unchanged": True,
                    "selector_executed": False, "binding_executed": False,
                    "metadata_observations_are_not_accuracy": True}
                summaries[dataset] = summary
                write_jsonl(destination / "metadata_observations.jsonl", observations)
                write_jsonl(destination / "operand_spec_observations.jsonl", specs)
                write_jsonl(destination / "review_queue.jsonl", review_queue)
                write_json(destination / "summary.json", summary)
                print("CONTEXT_OBSERVED", dataset, len(unique), flush=True)
        m.verify_pins(inputs, guard)
        m.verify_pins(code, guard)
        m.require(guard.gold_content_reads == 0 and not guard.denied, "source observation isolation failed")
        write_json(output / "summary.json", {"status": "METADATA_OBSERVATIONS_COMPLETE_NOT_BINDING_VALIDATED",
            "datasets": summaries, "answer_accuracy": None, "calculation_accuracy": None,
            "binding_integration_executed": False, "production_release_approved": False})
        write_json(output / "access_log.json", {"events": guard.events, "denied_events": guard.denied,
            "gold_content_reads": 0, "gemini_calls": 0, "network_calls": 0, "fpt_content_reads": 0})
        write_json(output / "observation_lock.json", {"OBSERVATIONS_LOCKED": True, "timestamp": m.now(),
            "preregistration_sha256": digest(output / "preregistration.json"),
            "access_log_sha256": digest(output / "access_log.json"), "artifacts": m.artifact_pins(output)})
        return {"status": "METADATA_OBSERVATIONS_COMPLETE_NOT_BINDING_VALIDATED", "datasets": summaries}
    except BaseException as error:
        if guard:
            guard.active = False
        write_json(output / "failure.json", {"status": "BLOCKED_METADATA_OBSERVATION", "error_type": type(error).__name__,
            "error": str(error), "gold_content_reads": guard.gold_content_reads if guard else 0,
            "denied_events": guard.denied if guard else []})
        raise
    finally:
        if guard:
            guard.active = False


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    print(json.dumps(observe(args.output), ensure_ascii=False))
