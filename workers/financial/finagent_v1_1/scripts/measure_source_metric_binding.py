"""One-change, append-only offline experiment for source-witnessed binding."""

import argparse
from contextlib import contextmanager
from copy import deepcopy
import importlib
import json
from pathlib import Path
import sys
import tempfile

OWN = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
(OWN / ".runtime_cache").mkdir(exist_ok=True)
sys.pycache_prefix = tempfile.mkdtemp(prefix="metric_binding_", dir=OWN / ".runtime_cache")
sys.path.insert(0, str(OWN / "scripts"))
sys.path.insert(0, str(OWN / "src"))
import measure_source_cardinality as prior
import measure_source_row_description as m
import run_source_row_verbalization as sealed
from finagent_v11.storage import digest, read_json, read_jsonl, write_json, write_jsonl

REFERENCE = OWN / "runs/source_cardinality_20261022_a"
REFERENCE_SHA256 = "3112e44f94ed253f838f11b52aeb377e159af7a6e25ce11bd0c24349a529fd97"
ARMS = ("control", "source_metric_binding")
PROTOCOL = OWN / "docs/source_metric_binding_protocol_20261022.md"
CLASSIFICATION = "V1_1_SOURCE_WITNESSED_BINDING_OFFLINE_NOT_FROZEN_V1_OR_FRESH_RETRIEVAL"
LAYER_FILES = prior.LAYER_FILES


def boundary(value):
    path = Path(value)
    path = (OWN / path).resolve() if not path.is_absolute() else path.resolve()
    m.require(path.parent == OWN / "runs" and path.name.startswith("source_metric_binding_"), "output boundary")
    return path


def source_backend():
    m.require(digest(REFERENCE / "prediction_lock.json") == REFERENCE_SHA256, "accepted cardinality lock drift")
    prereg, lock = prior.verify_lock(REFERENCE)
    backend = sealed.load_locked_backend()
    extra = {str(REFERENCE / name): digest(REFERENCE / name)
        for name in ("prediction_lock.json", "preregistration.json", "access_log.json")}
    for relative, pin in lock["attempt_artifacts"].items():
        extra[str((REFERENCE / relative).resolve())] = pin["sha256"]
    backend["inputs"] = sealed.merge_pins(backend["inputs"], prereg["input_pins"], extra)
    backend["implementation_pins"] = sealed.merge_pins(backend["implementation_pins"], prereg["implementation_pins"])
    return backend


def code_pins():
    names = ("scripts/measure_source_metric_binding.py", "scripts/source_metric_binding_v1.py",
        "scripts/source_metric_binding_measurement.py", "scripts/measure_source_cardinality.py",
        "tests/test_measure_source_metric_binding.py", "tests/test_source_metric_binding_v1.py",
        "tests/test_source_metric_binding_measurement.py", "docs/source_metric_binding_protocol_20261022.md")
    return {str(OWN / name): digest(OWN / name) for name in names}


def closure_value(function, name):
    namespace = dict(zip(function.__code__.co_freevars,
        (cell.cell_contents for cell in function.__closure__ or ())))
    m.require(name in namespace and callable(namespace[name]), "frozen lexical dependency missing: " + name)
    return namespace[name]


def exact_operand_spec(context, question, operation, hint):
    assignment = closure_value(context["build_constraint_plan"], "find_constraint_assignment")
    builder = closure_value(assignment, "build_operand_spec")
    return builder(question=question, operation=operation, target_cardinality=hint.get("target_cardinality"))


def calculation_plan(original, decision, spec, metadata, ranking, context):
    action = decision["decision"]
    if action == "KEEP_ORIGINAL":
        return original
    plan = deepcopy(original)
    plan.pop("assignment_score", None)
    plan.update(strategy="V1_1_SOURCE_METRIC_BINDING_K20", constraint_level=None)
    if action == "NO_VALID_BINDING":
        plan.update(status="source_binding_insufficient_support", planner_ready=False,
            selected_evidence_ids=[], operands=[], result=None, rounded_result=None,
            execution_status="source_binding_not_verified")
        return plan
    m.require(action == "BOUND", "unknown binding decision")
    rows = decision["operands"]
    m.require([r["role"] for r in rows] == [r["role"] for r in spec["roles"]], "operand role order mutation")
    ids = decision["selected_evidence_ids"]
    m.require(ids == [r["evidence_id"] for r in rows] and len(ids) == len(set(ids)), "operand ID mismatch")
    ranks = {r["candidate_id"]: r for r in ranking["ranked_candidates"][:20]}
    m.require(set(ids) <= set(ranks), "binding escaped calculation prefix20")
    operands = []
    for bound, role in zip(rows, spec["roles"]):
        identifier = bound["evidence_id"]
        number = context["parse_decimal"](metadata[identifier].get("value"))
        m.require(number is not None and number.is_finite(), "canonical operand is not finite numeric")
        operands.append({"role": role["role"], "focus": role["focus"], "evidence_id": identifier,
            "value": number, "rank": ranks[identifier]["rank"], "source_binding_verified": True})
    operation = original["operation"]
    result, execution = context["execute_formula"](operation=operation, operands=operands)
    plan.update(status="source_binding_verified", selected_evidence_ids=ids, operands=operands,
        formula_id=operation, formula=context["formula_registry"][operation],
        relation=decision.get("relation", spec["relation"]),
        result=result, rounded_result=context["rounded_result"](operation, result),
        planner_ready=result is not None and execution == "success", execution_status=execution)
    if not plan["planner_ready"]:
        plan.update(status="source_binding_execution_not_ready", selected_evidence_ids=[], operands=[],
            result=None, rounded_result=None)
    return plan


@contextmanager
def binding_hooks(integration, adapter, questions, candidates, rankings, tables, chunks, registry, manifest):
    original_select, original_context = integration.select_c2, integration.constraint_context
    queries = {row["qa_id"]: row for row in questions}
    metadata = {row["qa_id"]: {c["candidate_id"]: c for c in row["candidates"]} for row in candidates}
    ranking = {row["qa_id"]: row for row in rankings}
    catalogs, audits = {}, {}
    for row in questions:
        qa_id = row["qa_id"]
        catalogs[qa_id] = adapter.build_source_catalog(list(metadata[qa_id].values()), tables=tables,
            source_registry=registry, document_manifest=manifest, chunks=chunks)

    def bind(qa_id, hint, original_plan, operation=None, spec=None):
        decision = adapter.bind_source_metric(queries[qa_id]["question"],
            candidates=list(metadata[qa_id].values()), ranked_candidates=ranking[qa_id]["ranked_candidates"],
            hint=hint, original_plan=original_plan, catalog=catalogs[qa_id], operation=operation,
            operand_spec=spec)
        m.require(decision["decision"] in {"BOUND", "KEEP_ORIGINAL", "NO_VALID_BINDING"}, "binder decision")
        ids = decision["selected_evidence_ids"]
        m.require(isinstance(ids, list) and len(ids) == len(set(ids)), "binding ID schema")
        if decision["decision"] != "KEEP_ORIGINAL":
            prefix = ranking[qa_id]["ranked_candidates"][:20 if operation is not None else 5]
            m.require(set(ids) <= {r["candidate_id"] for r in prefix}, "binding escaped candidate budget")
        if decision["decision"] == "NO_VALID_BINDING":
            m.require(not ids, "rejected binding retains evidence")
        audits[qa_id] = {"qa_id": qa_id, "question": queries[qa_id]["question"],
            "original_selected_evidence_ids": original_plan.get("selected_evidence_ids", []),
            "operation_unchanged": operation, **decision}
        return decision

    def select(*args, **kwargs):
        selections = original_select(*args, **kwargs)
        hints = args[4] if len(args) > 4 else kwargs["QUESTION_HINTS"]
        for qa_id, query in queries.items():
            if integration.detect_operation(query["question"])[0] is not None:
                continue
            decision = bind(qa_id, hints[qa_id], {"selected_evidence_ids": selections[qa_id]})
            if decision["decision"] != "KEEP_ORIGINAL":
                selections[qa_id] = decision["selected_evidence_ids"]
        return selections

    def factory(ranking_input, metadata_input, hints, operations):
        context = original_context(ranking_input, metadata_input, hints, operations)
        build = context["build_constraint_plan"]
        def plan(qa_id):
            original, constraints, assignments = build(qa_id)
            operation = operations[qa_id]["operation"]
            if operation is None:
                return original, constraints, assignments
            spec = exact_operand_spec({**context, "build_constraint_plan": build},
                queries[qa_id]["question"], operation, hints[qa_id])
            decision = bind(qa_id, hints[qa_id], original, operation, spec)
            audits[qa_id]["frozen_e1_proposal_not_new_binding_score"] = context["json_safe"](original)
            updated = calculation_plan(original, decision, spec, metadata[qa_id], ranking[qa_id], context)
            return updated, [{**row, "audit_scope": "ORIGINAL_FROZEN_E1_PROPOSAL_NOT_NEW_BINDING"}
                for row in constraints], [{**row, "audit_scope": "ORIGINAL_FROZEN_E1_PROPOSAL_NOT_NEW_BINDING"}
                for row in assignments]
        context["build_constraint_plan"] = plan
        return context

    integration.select_c2, integration.constraint_context = select, factory
    try:
        yield catalogs, audits
    finally:
        integration.select_c2, integration.constraint_context = original_select, original_context


def invariants(control, variant, questions):
    for name in ("operation_predictions", "s2_rankings", "cardinality_hints"):
        m.require(control[name] == variant[name], "fixed component changed: " + name)
    for name, key in LAYER_FILES.items():
        m.validate_layers(variant[key], questions, name)
    for before, after in zip(control["trace"], variant["trace"]):
        for name in ("route", "predicted_operation", "predicted_calculation", "retrieval_k", "retrieved_evidence_ids"):
            m.require(before[name] == after[name], "route/operation/window/ranks changed")
        m.require(set(after["selected_evidence_ids"]) <= set(after["retrieved_evidence_ids"]), "evidence escaped prefix")
    for plan in variant["structured_plans"]:
        if plan["status"] != "ready":
            m.require(not plan["allowed_evidence"] and plan["canonical_direct_value"] is None,
                "rejected plan retains publishable evidence")
            m.require(plan["calculation"] is None or plan["calculation"]["result"] is None,
                "rejected plan retains publishable result")


def predict(output):
    output = boundary(output)
    m.require(not output.exists(), "new append-only attempt required")
    output.mkdir()
    guard = None
    try:
        backend = source_backend()
        code = sealed.merge_pins(backend["implementation_pins"], code_pins())
        inputs = backend["inputs"]
        importlib.import_module("numpy.testing")
        guard = m.stage_guard(OWN.parent, output, set(inputs) | set(code))
        guard.install()
        m.verify_pins(inputs, guard)
        m.verify_pins(code, guard)
        write_json(output / "preregistration.json", {"classification": CLASSIFICATION, "timestamp": m.now(),
            "arms": ARMS, "input_pins": inputs, "implementation_pins": code, "datasets": backend["datasets"],
            "reference_lock_sha256": REFERENCE_SHA256, "control_arm": "source_cardinality",
            "previous_dev_gold_exposure": True, "raw_atomic_retrieval_and_operation": "UNCHANGED",
            "new_retrieval": False, "gemini_calls": 0, "production_release_approved": False,
            "capability_gate": "NO_DATASET_STRICT_READY_CALC_OR_READY_COMPLETE_LOSS_AND_AT_LEAST_ONE_GAIN"})
        items = []
        with m.frozen_modules(backend["frozen_root"], backend["frozen_pins"], guard):
            integration = importlib.import_module("finagent.orchestration.integration")
            cardinality = importlib.import_module("cardinality_source_catalog_v1")
            adapter = importlib.import_module("source_metric_binding_v1")
            for dataset in m.DATASETS:
                reference, directory = REFERENCE / dataset, output / dataset
                directory.mkdir()
                questions = read_jsonl(reference / "questions.jsonl")
                candidates = read_jsonl(reference / "structure_candidates.jsonl")
                rankings = read_jsonl(reference / "atomic_rankings.jsonl")
                tables, chunks, registry, raw = m.source_data(backend["datasets"][dataset])
                manifest = read_json(backend["datasets"][dataset]["paths"]["upstream/document_manifest.json"])
                for name, rows in (("questions.jsonl", questions), ("structure_candidates.jsonl", candidates),
                    ("atomic_rankings.jsonl", rankings), ("raw_top5.jsonl", raw)):
                    write_jsonl(directory / name, rows)
                with prior.catalog_binding(integration, questions, candidates, tables, cardinality,
                                           integration.detect_operation):
                    control = integration.reconstruct(questions, candidates, rankings)
                    for name, key in LAYER_FILES.items():
                        m.require(control[key] == read_jsonl(reference / "source_cardinality" / name),
                            "control replay drift: " + name)
                    with binding_hooks(integration, adapter, questions, candidates, rankings,
                                       tables, chunks, registry, manifest) as (catalogs, audits):
                        variant = integration.reconstruct(questions, candidates, rankings)
                invariants(control, variant, questions)
                m.require(set(audits) == {q["qa_id"] for q in questions}, "binding audit incomplete")
                write_jsonl(directory / "binding_audit.jsonl", [audits[q["qa_id"]] for q in questions])
                write_jsonl(directory / "source_catalog.jsonl", [{"qa_id": q["qa_id"],
                    "catalog": catalogs[q["qa_id"]]} for q in questions])
                for arm, results in (("control", control), ("source_metric_binding", variant)):
                    target = directory / arm
                    target.mkdir()
                    for name, key in LAYER_FILES.items():
                        m.validate_layers(results[key], questions, name)
                        write_jsonl(target / name, results[key])
                    items.append({"dataset": dataset, "arm": arm, "qa_count": len(questions),
                        "qa_ids": [q["qa_id"] for q in questions]})
                print("BINDING_REPLAY_LOCKABLE", dataset, len(questions), flush=True)
        m.verify_pins(inputs, guard)
        m.verify_pins(code, guard)
        m.require(guard.gold_content_reads == 0 and not guard.denied, "prediction isolation failed")
        write_json(output / "access_log.json", {"events": guard.events, "denied_events": guard.denied,
            "gold_content_reads": 0, "gemini_calls": 0, "network_calls": 0, "fpt_content_reads": 0})
        write_json(output / "prediction_lock.json", {"PREDICTIONS_LOCKED": True, "timestamp": m.now(),
            "classification": CLASSIFICATION, "result_sets": items, "qa_count": 200,
            "gold_reads_before_lock": 0, "preregistration_sha256": digest(output / "preregistration.json"),
            "access_log_sha256": digest(output / "access_log.json"), "attempt_artifacts": m.artifact_pins(output)})
        return {"status": "BINDING_PREDICTIONS_LOCKED_NOT_EVALUATED", "qa_count": 200}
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


def verify_lock(output):
    output = boundary(output)
    m.require(not (output / "failure.json").exists(), "failed prediction attempt")
    lock, prereg, access = (read_json(output / name) for name in
        ("prediction_lock.json", "preregistration.json", "access_log.json"))
    m.require(lock["PREDICTIONS_LOCKED"] is True and lock["qa_count"] == 200
        and lock["gold_reads_before_lock"] == 0 and access["gold_content_reads"] == 0
        and access["denied_events"] == [], "invalid joint lock")
    m.require(digest(output / "preregistration.json") == lock["preregistration_sha256"]
        and digest(output / "access_log.json") == lock["access_log_sha256"], "metadata drift")
    m.verify_pins(prereg["input_pins"])
    m.verify_pins(prereg["implementation_pins"])
    for relative, pin in lock["attempt_artifacts"].items():
        path = (output / relative).resolve()
        m.require(path.is_relative_to(output) and digest(path) == pin["sha256"]
            and path.stat().st_size == pin["size_bytes"], "attempt artifact drift")
    qa_by_dataset = {}
    for dataset in m.DATASETS:
        questions = read_jsonl(output / dataset / "questions.jsonl")
        m.require(m.questions_from_raw(questions) == questions, "question projection drift")
        qa_by_dataset[dataset] = [q["qa_id"] for q in questions]
        for arm in ARMS:
            for name in LAYER_FILES:
                m.validate_layers(read_jsonl(output / dataset / arm / name), questions, name)
    expected = {(d, a) for d in m.DATASETS for a in ARMS}
    m.require(len(lock["result_sets"]) == 4 and {(i["dataset"], i["arm"]) for i in lock["result_sets"]} == expected,
        "matrix incomplete")
    m.require(all(i["qa_count"] == 50 and i["qa_ids"] == qa_by_dataset[i["dataset"]]
        for i in lock["result_sets"]), "matrix identity drift")
    return prereg, lock


def evaluate(output):
    output = boundary(output)
    m.require(not (output / "evaluation").exists(), "new append-only evaluation required")
    prereg, lock = verify_lock(output)
    import source_metric_binding_measurement as metrics
    import evaluate_live_baseline_r5_research_inputs_addendum as adapters
    benchmark, helpers, serializer, receipt = adapters.frozen_evaluation_modules(OWN.parent)
    backend = source_backend()
    trace_path = OWN.parent / adapters.TRACE_PATH
    golds = [c["gold_path"] for c in prereg["datasets"].values()]
    guard = m.stage_guard(OWN.parent, output, set(prereg["input_pins"])
        | set(prereg["implementation_pins"]) | {str(trace_path)}, golds=golds + [trace_path])
    guard.install()
    try:
        expected = {d: [q["qa_id"] for q in read_jsonl(output / d / "questions.jsonl")] for d in m.DATASETS}
        traces, trace_receipt = adapters.read_reference_traces(OWN.parent, expected["sawaco_dev"])
        reports, readiness, observations, changes = {}, {}, [], []
        with m.frozen_modules(backend["frozen_root"], backend["frozen_pins"], guard):
            with adapters.legacy_table_evidence_binding(observations):
                evaluator = adapters.research_evaluator(benchmark.evaluate_layers, traces, expected,
                    helpers, observations, serializer=serializer)
                for dataset in m.DATASETS:
                    context = prereg["datasets"][dataset]
                    m.require(digest(context["gold_path"]) == context["gold_sha256"], "Gold drift")
                    gold = read_jsonl(context["gold_path"])
                    m.require([g["id"] for g in gold] == expected[dataset], "Gold identity drift")
                    tables, chunks, registry, raw = m.source_data(context)
                    candidates = read_jsonl(output / dataset / "structure_candidates.jsonl")
                    rankings = read_jsonl(output / dataset / "atomic_rankings.jsonl")
                    for arm in ARMS:
                        root = output / dataset / arm
                        report = evaluator(gold, raw, rankings, read_jsonl(root / "inference_trace.jsonl"), candidates,
                            read_jsonl(root / "e1_plans.jsonl"), tables.get("tables", tables), chunks, registry,
                            final_answers=None)
                        reports[dataset, arm] = report
                        readiness[dataset, arm] = metrics.backend_readiness_metrics(report,
                            read_jsonl(root / "structured_answer_plans.jsonl"))
                    m.require(digest(context["gold_path"]) == context["gold_sha256"], "Gold mutation")
        m.verify_pins(prereg["input_pins"], guard)
        m.verify_pins(prereg["implementation_pins"], guard)
        m.require(not guard.denied, "evaluation boundary failure")
        capability = metrics.capability_gate({d: readiness[d, "control"] for d in m.DATASETS},
            {d: readiness[d, "source_metric_binding"] for d in m.DATASETS})
        summary = {"status": "OFFLINE_BINDING_MEASURED_NOT_FINAL_ANSWER_ACCURACY",
            "reports": [{"dataset": d, "arm": a, "raw": report["raw_retrieval"]["overall"],
                "atomic": report["atomic_ranking"]["overall"], "selected": report["layered"]["overall"],
                "calculation": report["calculation"]["overall"], "readiness": readiness[d, a]["overall"]}
                for (d, a), report in reports.items()], "capability_gate": capability,
            "answer_accuracy": None, "semantic_accuracy": None, "gemini_calls": 0,
            "production_release_approved": False, "source_evaluator": receipt,
            "trace_receipt": trace_receipt, "adapter_observations": observations}
        destination = output / "evaluation"
        destination.mkdir()
        for (dataset, arm), report in reports.items():
            write_json(destination / f"{dataset}_{arm}.json", report)
            write_json(destination / f"{dataset}_{arm}_readiness.json", readiness[dataset, arm])
        write_json(destination / "summary.json", summary)
        write_json(destination / "access_log.json", {"events": guard.events, "denied_events": guard.denied,
            "gold_reads_after_lock": guard.gold_content_reads, "gold_reads_before_lock": 0,
            "gemini_calls": 0, "network_calls": 0, "prediction_rewrites": 0})
        write_json(destination / "manifest.json", {"files": m.artifact_pins(destination),
            "prediction_lock_sha256": digest(output / "prediction_lock.json"), "self_reference": False})
        return summary
    except BaseException as error:
        guard.active = False
        if not (output / "evaluation_failure.json").exists():
            write_json(output / "evaluation_failure.json", {"error_type": type(error).__name__, "error": str(error),
                "denied_events": guard.denied, "status": "INCOMPLETE_EVALUATION"})
        raise
    finally:
        guard.active = False


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("predict", "evaluate"))
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    result = (predict if args.stage == "predict" else evaluate)(args.output)
    print(json.dumps({key: result[key] for key in ("status", "capability_gate") if key in result}, ensure_ascii=False))
