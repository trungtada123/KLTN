"""One-change offline replay of source-witnessed cardinality; no new retrieval."""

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
sys.pycache_prefix = tempfile.mkdtemp(prefix="source_cardinality_", dir=OWN / ".runtime_cache")
sys.path.insert(0, str(OWN / "scripts"))
sys.path.insert(0, str(OWN / "src"))
import measure_source_row_description as m
import run_source_row_verbalization as sealed
from finagent_v11.storage import digest, read_json, read_jsonl, write_json, write_jsonl

ARMS = ("control", "source_cardinality")
PROTOCOL = OWN / "docs/source_cardinality_pilot_protocol_20261022.md"
CLASSIFICATION = "OFFLINE_SOURCE_WITNESSED_CARDINALITY_COUNTERFACTUAL_NOT_FRESH_RETRIEVAL"
LAYER_FILES = {**m.LAYER_FILES, "cardinality_hints.jsonl": "cardinality_hints",
               "auxiliary.jsonl": "auxiliary"}
PILOT_POSITIONS = (1, 25, 41, 46)


def boundary(output):
    output = Path(output)
    output = (OWN / output).resolve() if not output.is_absolute() else output.resolve()
    m.require(output.parent == OWN / "runs" and output.name.startswith("source_cardinality_"), "output boundary")
    return output


def code_pins():
    paths = [Path(__file__).resolve(), PROTOCOL, OWN / "scripts/cardinality_source_catalog_v1.py",
        OWN / "scripts/run_source_row_verbalization.py",
        OWN / "scripts/evaluate_live_baseline_r5_research_inputs_addendum.py",
        OWN / "scripts/evaluate_live_baseline_r5_table_container_addendum.py"]
    return {str(path): digest(path) for path in paths}


def exact_control(replayed, directory):
    for name, key in m.LAYER_FILES.items():
        m.require(replayed[key] == read_jsonl(directory / name), "control packaging parity: " + name)


def calculation_invariants(control, variant):
    for key in ("trace", "structured_plans"):
        m.require(len(control[key]) == len(variant[key]), "truncated backend layer: " + key)
        m.require([r.get("qa_id") for r in control[key]] == [r.get("qa_id") for r in variant[key]],
            "backend ID/order mutation: " + key)
    for key in ("e1_plans", "operation_predictions", "s2_rankings"):
        m.require(control[key] == variant[key], "unexpected calculation/ranking mutation: " + key)
    for before, after in zip(control["trace"], variant["trace"]):
        if before["route"] == "calculation":
            m.require(before == after, "calculation trace changed")
    for before, after in zip(control["structured_plans"], variant["structured_plans"]):
        if before["answer_mode"] == "calculation":
            m.require(before == after, "calculation structured plan changed")


@contextmanager
def catalog_binding(integration, questions, candidates, tables, adapter, operation):
    original = integration.infer_question_cardinality
    by_question = {q["question"]: q["qa_id"] for q in questions}
    m.require(len(by_question) == len(questions), "question mapping must be unique")
    by_id = {r["qa_id"]: r["candidates"] for r in candidates}
    audits = []
    def infer(question):
        hint, audit = adapter.infer_source_witnessed_cardinality(question, infer_frozen=original,
            candidates=by_id[by_question[question]], tables=tables,
            calculation_route=operation(question)[0] is not None)
        audits.append({"qa_id": by_question[question], **audit})
        return hint
    integration.infer_question_cardinality = infer
    try:
        yield audits
    finally:
        integration.infer_question_cardinality = original


def predict(output):
    output = boundary(output)
    m.require(not output.exists(), "new append-only attempt required")
    output.mkdir()
    guard = None
    try:
        backend = sealed.load_locked_backend()
        code = sealed.merge_pins(backend["implementation_pins"], code_pins())
        inputs = backend["inputs"]
        importlib.import_module("numpy.testing")
        guard = m.stage_guard(OWN.parent, output, set(inputs) | set(code))
        guard.install()
        m.verify_pins(inputs, guard)
        m.verify_pins(code, guard)
        prereg = {"classification": CLASSIFICATION, "timestamp": m.now(), "arms": list(ARMS),
            "source_backend_lock_sha256": sealed.SOURCE_LOCK_SHA256,
            "input_pins": inputs, "implementation_pins": code, "datasets": backend["datasets"],
            "raw_atomic_scores": "HELD_FIXED_ROW_DESCRIPTION_LOCKED_BACKEND",
            "changed_component": "QUESTION_CARDINALITY_SOURCE_WITNESSED_INTERNAL_CONJUNCTION_ONLY",
            "calculation_guard": "EXACT_DETECTED_CALCULATION_HINT_UNCHANGED",
            "previous_dev_gold_exposure": True, "gold_reads_in_this_inference": 0,
            "new_embeddings": False, "new_retrieval": False, "gemini_calls": 0,
            "pilot_positions_one_based": list(PILOT_POSITIONS),
            "pilot_selection": "FIXED_POSITIONS_DEV_MECHANISM_DIAGNOSTIC_NOT_RANDOM_ACCURACY_SAMPLE",
            "gate": "EXACT_SELECTION_OR_EXACT_PLAN_GAIN_WITH_NO_COMPLETE_LOSS_NO_SAW_AGGREGATE_LOSS_AND_CALC_INVARIANT"}
        write_json(output / "preregistration.json", prereg)
        items = []
        with m.frozen_modules(backend["frozen_root"], backend["frozen_pins"], guard):
            integration = importlib.import_module("finagent.orchestration.integration")
            adapter = importlib.import_module("cardinality_source_catalog_v1")
            for dataset in m.DATASETS:
                source = backend["source"] / dataset
                directory = output / dataset
                directory.mkdir()
                questions = read_jsonl(source / "questions.jsonl")
                candidates = read_jsonl(source / "row_description/structure_candidates.jsonl")
                rankings = read_jsonl(source / "row_description/atomic_rankings.jsonl")
                tables = read_json(backend["datasets"][dataset]["paths"]["upstream/tables_reconstructed.json"])
                for name, rows in (("questions.jsonl", questions), ("structure_candidates.jsonl", candidates),
                    ("atomic_rankings.jsonl", rankings), ("raw_top5.jsonl", read_jsonl(source / "raw_top5.jsonl"))):
                    write_jsonl(directory / name, rows)
                control = integration.reconstruct(questions, candidates, rankings)
                exact_control(control, source / "row_description")
                with catalog_binding(integration, questions, candidates, tables, adapter,
                                     integration.detect_operation) as audits:
                    variant = integration.reconstruct(questions, candidates, rankings)
                calculation_invariants(control, variant)
                write_jsonl(directory / "cardinality_audit.jsonl", audits)
                for arm, results in (("control", control), ("source_cardinality", variant)):
                    target = directory / arm
                    target.mkdir()
                    for name, key in LAYER_FILES.items():
                        m.validate_layers(results[key], questions, name)
                        write_jsonl(target / name, results[key])
                    items.append({"dataset": dataset, "arm": arm, "qa_count": len(questions),
                        "qa_ids": [q["qa_id"] for q in questions]})
                print("CARDINALITY_REPLAY", dataset, "50", flush=True)
        m.verify_pins(inputs, guard)
        m.verify_pins(code, guard)
        m.require(guard.gold_content_reads == 0 and not guard.denied, "isolation failure")
        write_json(output / "access_log.json", {"events": guard.events, "denied_events": guard.denied,
            "gold_content_reads": 0, "gemini_calls": 0, "network_calls": 0, "fpt_content_reads": 0})
        write_json(output / "prediction_lock.json", {"PREDICTIONS_LOCKED": True, "timestamp": m.now(),
            "classification": CLASSIFICATION, "result_sets": items, "qa_count": 200,
            "gold_reads_before_lock": 0, "preregistration_sha256": digest(output / "preregistration.json"),
            "access_log_sha256": digest(output / "access_log.json"), "attempt_artifacts": m.artifact_pins(output)})
        return {"status": "BACKEND_PREDICTIONS_LOCKED_NOT_EVALUATED", "qa_count": 200}
    except BaseException as error:
        if guard:
            guard.active = False
        write_json(output / "failure.json", {"error_type": type(error).__name__,
            "gold_reads": guard.gold_content_reads if guard else 0,
            "denied_events": guard.denied if guard else []})
        raise
    finally:
        if guard:
            guard.active = False


def verify_lock(output):
    output = boundary(output)
    m.require(not (output / "failure.json").exists(), "failed attempt")
    lock = read_json(output / "prediction_lock.json")
    prereg = read_json(output / "preregistration.json")
    access = read_json(output / "access_log.json")
    m.require(lock.get("PREDICTIONS_LOCKED") is True and lock.get("qa_count") == 200
        and lock.get("gold_reads_before_lock") == 0 and access.get("gold_content_reads") == 0
        and access.get("denied_events") == [], "joint lock failed")
    m.require(digest(output / "preregistration.json") == lock["preregistration_sha256"]
        and digest(output / "access_log.json") == lock["access_log_sha256"], "metadata drift")
    m.verify_pins(prereg["input_pins"])
    m.verify_pins(prereg["implementation_pins"])
    for name, pin in lock["attempt_artifacts"].items():
        path = (output / name).resolve()
        m.require(path.is_relative_to(output) and digest(path) == pin["sha256"]
            and path.stat().st_size == pin["size_bytes"], "artifact drift")
    m.require({(i["dataset"], i["arm"]) for i in lock["result_sets"]}
        == {(d, a) for d in m.DATASETS for a in ARMS} and len(lock["result_sets"]) == 4,
        "matrix incomplete")
    for dataset in m.DATASETS:
        questions = read_jsonl(output / dataset / "questions.jsonl")
        m.require(m.questions_from_raw(questions) == questions, "question schema or count drift")
        for arm in ARMS:
            item = next(i for i in lock["result_sets"] if i["dataset"] == dataset and i["arm"] == arm)
            m.require(item.get("qa_count") == 50 and item.get("qa_ids") == [q["qa_id"] for q in questions],
                "result set metadata drift")
            for name in LAYER_FILES:
                m.validate_layers(read_jsonl(output / dataset / arm / name), questions, name)
    return prereg, lock


def evaluate(output):
    output = boundary(output)
    m.require(not (output / "evaluation").exists(), "append-only evaluation")
    prereg, lock = verify_lock(output)
    import evaluate_live_baseline_r5_research_inputs_addendum as adapters
    benchmark, helpers, serializer, source_receipt = adapters.frozen_evaluation_modules(OWN.parent)
    backend = sealed.load_locked_backend()
    trace_path = OWN.parent / adapters.TRACE_PATH
    golds = [c["gold_path"] for c in prereg["datasets"].values()]
    allowed = set(prereg["input_pins"]) | set(prereg["implementation_pins"]) | {str(trace_path)}
    guard = m.stage_guard(OWN.parent, output, allowed, golds=golds + [trace_path])
    guard.install()
    try:
        expected = {d: [q["qa_id"] for q in read_jsonl(output / d / "questions.jsonl")] for d in m.DATASETS}
        traces, trace_receipt = adapters.read_reference_traces(OWN.parent, expected["sawaco_dev"])
        reports, changes, observations = {}, [], []
        with m.frozen_modules(backend["frozen_root"], backend["frozen_pins"], guard):
            with adapters.legacy_table_evidence_binding(observations):
                evaluator = adapters.research_evaluator(benchmark.evaluate_layers, traces, expected,
                    helpers, observations, serializer=serializer)
                for dataset in m.DATASETS:
                    context = prereg["datasets"][dataset]
                    m.require(digest(context["gold_path"]) == context["gold_sha256"], "Gold drift")
                    gold = read_jsonl(context["gold_path"])
                    tables, chunks, registry, raw = m.source_data(context)
                    m.require([g["id"] for g in gold] == expected[dataset], "Gold order mismatch")
                    canonical = benchmark.canonical_gold_ids(gold, registry)
                    metrics = {}
                    for arm in ARMS:
                        layers = {name: read_jsonl(output / dataset / arm / name) for name in LAYER_FILES}
                        candidates = read_jsonl(output / dataset / "structure_candidates.jsonl")
                        rankings = read_jsonl(output / dataset / "atomic_rankings.jsonl")
                        report = evaluator(gold, raw, rankings, layers["inference_trace.jsonl"], candidates,
                            layers["e1_plans.jsonl"], tables.get("tables", tables), chunks, registry, final_answers=None)
                        reports[dataset, arm] = report
                        metrics[arm] = m.qa_metrics(report, canonical, rankings)
                    for qa_id in expected[dataset]:
                        before, after = (metrics[a][qa_id] for a in ARMS)
                        gains = [k for k in before if before[k] is not None and after[k] is not None and after[k] > before[k]]
                        losses = [k for k in before if before[k] is not None and after[k] is not None and after[k] < before[k]]
                        changes.append({"dataset": dataset, "qa_id": qa_id, "control": before,
                            "source_cardinality": after, "gains": gains, "losses": losses})
                    m.require(digest(context["gold_path"]) == context["gold_sha256"], "Gold mutation")
        m.verify_pins(prereg["input_pins"], guard)
        m.verify_pins(prereg["implementation_pins"], guard)
        m.require(not guard.denied, "evaluation boundary failure")
        summary_rows = [{"dataset": d, "arm": a, "raw": r["raw_retrieval"]["overall"],
            "atomic": r["atomic_ranking"]["overall"], "selected": r["layered"]["overall"],
            "calculation": r["calculation"]["overall"]} for (d, a), r in reports.items()]
        exact_keys = ("layered.EvidenceExactSetMatch", "layered.GroundedPlanExact")
        acb_gain = any(sum(bool(r["source_cardinality"].get(k)) for r in changes if r["dataset"] == "acb_dev2")
            > sum(bool(r["control"].get(k)) for r in changes if r["dataset"] == "acb_dev2") for k in exact_keys)
        complete_losses = [r["qa_id"] for r in changes if r["control"].get("layered.GroundedPlanComplete")
            and not r["source_cardinality"].get("layered.GroundedPlanComplete")]
        saw_losses = [r["qa_id"] for r in changes if r["dataset"] == "sawaco_dev" and r["losses"]]
        summary = {"status": "OFFLINE_BACKEND_MEASURED_NOT_FINAL_ANSWER_ACCURACY", "reports": summary_rows,
            "changed_qa": [r["qa_id"] for r in changes if r["gains"] or r["losses"]],
            "gate": {"passed": acb_gain and not complete_losses and not saw_losses,
                "acb_exactness_increased": acb_gain, "prior_complete_losses": complete_losses,
                "sawaco_any_metric_losses": saw_losses, "calculation_invariant": True},
            "answer_accuracy": None, "gemini_calls": 0, "production_release_approved": False,
            "source_evaluator": source_receipt, "trace_receipt": trace_receipt, "adapter_observations": observations}
        dest = output / "evaluation"
        dest.mkdir()
        for (d, a), report in reports.items():
            write_json(dest / f"{d}_{a}.json", report)
        write_jsonl(dest / "per_question_changes.jsonl", changes)
        write_json(dest / "summary.json", summary)
        write_json(dest / "access_log.json", {"events": guard.events, "denied_events": guard.denied,
            "gold_reads_after_lock": guard.gold_content_reads, "gemini_calls": 0, "network_calls": 0})
        write_json(dest / "manifest.json", {"files": m.artifact_pins(dest),
            "prediction_lock_sha256": digest(output / "prediction_lock.json"), "self_reference": False})
        return summary
    except BaseException as error:
        guard.active = False
        if not (output / "evaluation_failure.json").exists():
            write_json(output / "evaluation_failure.json", {"error_type": type(error).__name__,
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
    print(json.dumps({k: result[k] for k in ("status", "gate") if k in result}, ensure_ascii=False))
