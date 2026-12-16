"""Metadata-qualified, calculation-only DEV counterfactual; no API calls."""

import argparse
from contextlib import contextmanager
import importlib
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import observe_source_context as observation
import measure_source_metric_binding as previous
import measure_source_cardinality as cardinality_measure
import run_source_row_verbalization as sealed
from finagent_v11.storage import digest, read_json, read_jsonl, write_json, write_jsonl

OWN, m = previous.OWN, previous.m
ARMS = ("control", "source_metric_binding")
METADATA = OWN / "runs/source_context_observation_20261025_d"
METADATA_SHA256 = "0e04f86714864580b3f7d7cb494caa0d1ceb06ad433ee488053bbdba36621d8e"
PROTOCOL = OWN / "docs/context_guided_binding_protocol_20261025.md"


def boundary(value):
    path = Path(value)
    path = (OWN / path).resolve() if not path.is_absolute() else path.resolve()
    m.require(path.parent == OWN / "runs" and path.name.startswith("context_guided_binding_"), "context binding boundary")
    return path


def qualify_metadata():
    lock_path = METADATA / "observation_lock.json"
    m.require(digest(lock_path) == METADATA_SHA256, "metadata lock drift")
    lock, prereg = read_json(lock_path), read_json(METADATA / "preregistration.json")
    m.require(lock["OBSERVATIONS_LOCKED"] is True and digest(METADATA / "preregistration.json")
        == lock["preregistration_sha256"], "metadata registration drift")
    access = read_json(METADATA / "access_log.json")
    m.require(digest(METADATA / "access_log.json") == lock["access_log_sha256"]
        and access["gold_content_reads"] == access["gemini_calls"] == access["network_calls"] == 0
        and not access["denied_events"], "metadata isolation failure")
    pins = {str(lock_path): METADATA_SHA256, str(METADATA / "preregistration.json"): lock["preregistration_sha256"]}
    for relative, pin in lock["artifacts"].items():
        path = (METADATA / relative).resolve()
        m.require(path.is_relative_to(METADATA) and digest(path) == pin["sha256"]
            and path.stat().st_size == pin["size_bytes"], "metadata artifact drift")
        pins[str(path)] = pin["sha256"]
    m.verify_pins(prereg["implementation_pins"])
    m.verify_pins(prereg["input_pins"])
    rows = {r["candidate_id"]: r for r in read_jsonl(METADATA / "sawaco_dev/metadata_observations.jsonl")}
    specs = {r["qa_id"]: r for r in read_jsonl(METADATA / "sawaco_dev/operand_spec_observations.jsonl")}
    relative = ["table_cell-742", "table_cell-743", "table_cell-721", "table_cell-722", "table_cell-669", "table_cell-676"]
    m.require(all(rows[i]["period"]["status"] == rows[i]["unit"]["status"] == "VERIFIED"
        and rows[i]["period"]["value"]["period_kind"] == "duration"
        and not rows[i]["period"]["value"]["cumulative"] for i in relative), "relative-quarter fixtures unresolved")
    m.require(all(rows[i]["unit"]["status"] == "VERIFIED"
        and rows[i]["unit"]["reason"] == "PROVEN_STATEMENT_CONTINUATION_UNIT"
        for i in ("table_cell-343", "table_cell-418")), "continuation unit fixtures unresolved")
    for qa_id in ("sawaco_032", "sawaco_033"):
        spec = specs[qa_id]
        m.require(spec["status"] == "VERIFIED" and len(spec["proposed_operand_spec"]["roles"]) == 2
            and all(len(role["source_metric_identity"].split()) > 2
                    for role in spec["proposed_operand_spec"]["roles"]), "compound metric fixtures unresolved")
    return pins, {"metadata_lock_sha256": METADATA_SHA256, "three_source_groups_verified": True,
        "fixture_ids_are_diagnostic_only_not_binding_rules": True, "gold_used_for_qualification": False}


def code_pins():
    names = ("scripts/measure_context_guided_binding.py", "scripts/context_guided_binding_v1.py",
        "tests/test_context_guided_binding_v1.py", "tests/test_measure_context_guided_binding.py",
        "docs/context_guided_binding_protocol_20261025.md")
    return sealed.merge_pins(previous.code_pins(), observation.code_pins(),
        {str(OWN / name): digest(OWN / name) for name in names})


def source_backend():
    """Register source and expected control files without loading predictions."""
    backend = observation.source_inputs()
    registration = read_json(previous.REFERENCE / "preregistration.json")
    lock = read_json(previous.REFERENCE / "prediction_lock.json")
    for dataset in m.DATASETS:
        saved = registration["datasets"][dataset]
        context = backend["datasets"][dataset]
        for name in ("upstream/chunks_c1.jsonl", "raw_top5.jsonl"):
            path = Path(saved["paths"][name]).resolve()
            m.require(not m.sensitive_path(path) and str(path) in registration["input_pins"], "unregistered replay source")
            context["paths"][name] = str(path)
            backend["inputs"][str(path)] = registration["input_pins"][str(path)]
        for relative in [dataset + "/atomic_rankings.jsonl",
                         *(dataset + "/source_cardinality/" + name for name in previous.LAYER_FILES)]:
            path = previous.REFERENCE / relative
            backend["inputs"][str(path)] = lock["attempt_artifacts"][relative]["sha256"]
        context["gold_path"], context["gold_sha256"] = saved["gold_path"], saved["gold_sha256"]
    return backend


@contextmanager
def proposed_focus_executor():
    original = previous.calculation_plan
    def execute(plan, decision, spec, metadata, ranking, context):
        proposed = decision.get("proposed_operand_spec", decision.get("audit", {}).get("proposed_operand_spec"))
        if decision["decision"] == "BOUND":
            m.require(isinstance(proposed, dict) and [r["role"] for r in proposed["roles"]]
                == [r["role"] for r in spec["roles"]], "proposed role shape changed")
            spec = proposed
        return original(plan, decision, spec, metadata, ranking, context)
    previous.calculation_plan = execute
    try:
        yield
    finally:
        previous.calculation_plan = original


def predict(output):
    output = boundary(output)
    m.require(not output.exists(), "append-only context binding attempt required")
    metadata_pins, qualification = qualify_metadata()
    output.mkdir()
    guard = None
    try:
        backend = source_backend()
        inputs = sealed.merge_pins(backend["inputs"], metadata_pins)
        code = sealed.merge_pins(backend["implementation_pins"], code_pins())
        importlib.import_module("numpy.testing")
        guard = m.stage_guard(OWN.parent, output, set(inputs) | set(code))
        guard.install()
        m.verify_pins(inputs, guard)
        m.verify_pins(code, guard)
        snapshots = observation.snapshot_sources(output, code)
        write_json(output / "preregistration.json", {"timestamp": m.now(), "arms": ARMS,
            "classification": "CONTEXT_GUIDED_CALC_BINDING_OFFLINE_NOT_FRESH_RETRIEVAL_OR_FROZEN_V1",
            "variant_schema_label": "source_metric_binding",
            "variant_implementation": "context_guided_binding_v1",
            "input_pins": inputs, "implementation_pins": code, "source_snapshot": snapshots,
            "datasets": backend["datasets"], "qualification": qualification,
            "previous_dev_gold_exposure": True, "changed_component": "CALCULATION_BINDING_ONLY",
            "pre_guard_registration": "METADATA_ONLY_NO_PREDICTION_HYDRATION",
            "old_control_layers": "REGRESSION_TARGET_READ_UNDER_STAGE_GUARD_NOT_PREDICTION_INPUT",
            "non_calculation_component": "UNCHANGED_NOT_VERIFIED_BY_NEW_ADAPTER",
            "publication_policy": "UNRESOLVED_PROPOSAL_RETAINED_IN_AUDIT_NOT_PUBLISHED_NO_FALLBACK",
            "reference_lock_sha256": previous.REFERENCE_SHA256,
            "rubric_changed": False, "gemini_calls": 0, "production_release_approved": False})
        items = []
        with m.frozen_modules(backend["frozen_root"], backend["frozen_pins"], guard):
            integration = importlib.import_module("finagent.orchestration.integration")
            cardinality = importlib.import_module("cardinality_source_catalog_v1")
            adapter_module = importlib.import_module("context_guided_binding_v1")
            builder = observation.frozen_spec_factory(integration)
            for dataset in m.DATASETS:
                reference, directory = previous.REFERENCE / dataset, output / dataset
                directory.mkdir()
                questions = read_jsonl(reference / "questions.jsonl")
                candidates = read_jsonl(reference / "structure_candidates.jsonl")
                rankings = read_jsonl(reference / "atomic_rankings.jsonl")
                tables, chunks, registry, raw = m.source_data(backend["datasets"][dataset])
                manifest = read_json(backend["datasets"][dataset]["paths"]["upstream/document_manifest.json"])
                for name, rows in (("questions.jsonl", questions), ("structure_candidates.jsonl", candidates),
                                   ("atomic_rankings.jsonl", rankings), ("raw_top5.jsonl", raw)):
                    write_jsonl(directory / name, rows)
                adapter = adapter_module.ContextBindingAdapter(build_operand_spec=builder)
                with cardinality_measure.catalog_binding(integration, questions, candidates, tables,
                        cardinality, integration.detect_operation):
                    control = integration.reconstruct(questions, candidates, rankings)
                    for name, key in previous.LAYER_FILES.items():
                        m.require(control[key] == read_jsonl(reference / "source_cardinality" / name), "control drift: " + name)
                    with proposed_focus_executor(), previous.binding_hooks(integration, adapter, questions,
                            candidates, rankings, tables, chunks, registry, manifest) as (catalogs, audits):
                        variant = integration.reconstruct(questions, candidates, rankings)
                previous.invariants(control, variant, questions)
                m.require(control["c2_predictions"] == variant["c2_predictions"], "C2 changed in calculation-only attempt")
                for key in ("trace", "structured_plans"):
                    for before, after in zip(control[key], variant[key]):
                        if before.get("route", before.get("answer_mode")) != "calculation":
                            m.require(before == after, "non-calculation output changed")
                write_jsonl(directory / "binding_audit.jsonl", [audits[q["qa_id"]] for q in questions])
                write_jsonl(directory / "source_catalog.jsonl", [{"qa_id": q["qa_id"], "catalog": catalogs[q["qa_id"]]} for q in questions])
                for arm, results in (("control", control), ("source_metric_binding", variant)):
                    target = directory / arm
                    target.mkdir()
                    for name, key in previous.LAYER_FILES.items():
                        write_jsonl(target / name, results[key])
                    items.append({"dataset": dataset, "arm": arm, "qa_count": 50, "qa_ids": [q["qa_id"] for q in questions]})
                print("CONTEXT_BINDING_REPLAY", dataset, "50", flush=True)
        m.verify_pins(inputs, guard)
        m.verify_pins(code, guard)
        m.require(guard.gold_content_reads == 0 and not guard.denied, "binding isolation failed")
        write_json(output / "access_log.json", {"events": guard.events, "denied_events": guard.denied,
            "gold_content_reads": 0, "network_calls": 0, "gemini_calls": 0, "fpt_content_reads": 0})
        write_json(output / "prediction_lock.json", {"PREDICTIONS_LOCKED": True, "timestamp": m.now(),
            "qa_count": 200, "result_sets": items, "gold_reads_before_lock": 0,
            "preregistration_sha256": digest(output / "preregistration.json"),
            "access_log_sha256": digest(output / "access_log.json"), "attempt_artifacts": m.artifact_pins(output)})
        return {"status": "CONTEXT_BINDING_LOCKED_NOT_EVALUATED"}
    except BaseException as error:
        if guard:
            guard.active = False
        write_json(output / "failure.json", {"error_type": type(error).__name__, "error": str(error),
            "gold_content_reads": guard.gold_content_reads if guard else 0,
            "denied_events": guard.denied if guard else []})
        raise
    finally:
        if guard:
            guard.active = False


def evaluate(output):
    # Parameterize the existing evaluator; its functions and metric source stay unchanged.
    old_boundary, old_arms, old_backend = previous.boundary, previous.ARMS, previous.source_backend
    previous.boundary, previous.ARMS, previous.source_backend = boundary, ARMS, source_backend
    try:
        return previous.evaluate(output)
    finally:
        previous.boundary, previous.ARMS, previous.source_backend = old_boundary, old_arms, old_backend


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("predict", "evaluate"))
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    result = (predict if args.stage == "predict" else evaluate)(args.output)
    print(json.dumps({key: result[key] for key in ("status", "capability_gate") if key in result}, ensure_ascii=False))
