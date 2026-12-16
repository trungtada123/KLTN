"""Append-only, pre-Gold local QuerySpec ablation with a joint cloud barrier."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time

SCRIPT_PATH = Path(__file__).resolve()
sys.path.insert(0, str(SCRIPT_PATH.parents[1] / "src"))

from finagent_v11 import matched_benchmark
from finagent_v11.engine import Copilot
from finagent_v11.experiments import load_catalog
from finagent_v11.query import parse_question
from finagent_v11.storage import (ROOT, DevelopmentAccessGuard, digest, read_json, read_jsonl,
                                 resolve_sources, verify_v1_integrity, write_json, write_jsonl)

BUDGETS = (10, 20, 40)
ARMS = {"local_queryspec_only": "old", "local_combined": "new"}
DATASETS = {"sawaco_dev": ("ingestion_sawaco_v4", "ingestion_sawaco_metadata_r1"),
            "acb_dev2": ("ingestion_acb_v4", "ingestion_acb_metadata_r1")}
PROTOCOL_PATH = matched_benchmark.PROTOCOL_PATH
PROTOCOL_SHA256 = matched_benchmark.PROTOCOL_SHA256
INTENT_POLICY = "ONE_PURE_LOCAL_QUERYSPEC_PER_QUESTION_SHARED_ACROSS_ARMS_AND_BUDGETS"
STATUS = "LOCAL_QUERYSPEC_ABLATION_COMPLETE_NOT_PRODUCTION_ACCEPTANCE"


def _now():
    return datetime.now(timezone.utc).isoformat()


def _boundary(path, name):
    path = Path(path).resolve()
    if path != (ROOT / "runs" / name).resolve():
        raise ValueError("unregistered append-only attempt boundary")
    return path


def _implementation_pins():
    return {str(path): digest(path) for path in [*sorted((ROOT / "src").rglob("*.py")), SCRIPT_PATH]}


def _install_no_network_guard():
    def audit(event, args):
        if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
            raise PermissionError("local ablation does not permit network calls")
    sys.addaudithook(audit)


def _contexts(project):
    contexts = {dataset: resolve_sources(project, dataset) for dataset in DATASETS}
    for context in contexts.values():
        path = project / context["config"]["questions_path"]
        questions = read_jsonl(path)
        matched_benchmark.validate_questions(questions)
        if digest(path) != context["config"]["questions_sha256"]:
            raise ValueError("question hash drift")
    return contexts


class _PreGoldGuard(DevelopmentAccessGuard):
    def __init__(self, project, allowed, gold_paths):
        super().__init__(project, allowed)
        self.gold_paths = {str(Path(path).resolve()) for path in gold_paths}

    def check(self, path, writing=False):
        if not writing:
            try:
                resolved = str(Path(path).resolve())
            except (TypeError, ValueError):
                resolved = None
            if resolved in self.gold_paths and not self.predictions_locked:
                self.gold_reads_before_lock += 1
                raise PermissionError("Gold read before global local/cloud prediction locks")
        super().check(path, writing)


def _guard(project, contexts, additional=()):
    allowed = [path for context in contexts.values() for path in context["sources"].values()]
    allowed += [project / context["config"]["questions_path"] for context in contexts.values()]
    golds = [project / context["config"]["gold_path"] for context in contexts.values()]
    guard = _PreGoldGuard(project, [*allowed, *additional], golds)
    guard.install()
    return guard


def _frozen_read_paths(project):
    base = project / "finagent_final"
    if not base.exists():
        return []
    paths = [base / "FINAL_RUN_MANIFEST.json", base / "FINAL_PIPELINE_MANIFEST.json"]
    registry, manifest = (read_json(path) for path in paths)
    paths += [base / item["path"] for item in registry["artifacts"]]
    paths += [base / name for name in manifest["package_hashes"]]
    if any(not path.resolve().is_relative_to(base.resolve()) for path in paths):
        raise ValueError("frozen v1 integrity manifest boundary drift")
    return paths


def _catalog_paths(dataset):
    return {version: (ROOT / "runs" / name / "facts.jsonl").resolve()
            for version, name in zip(("old", "new"), DATASETS[dataset])}


def _dependencies(project, contexts):
    paths = {PROTOCOL_PATH.resolve()}
    for dataset, context in contexts.items():
        paths.update(Path(path).resolve() for path in context["sources"].values())
        paths.add((project / context["config"]["questions_path"]).resolve())
        for path in _catalog_paths(dataset).values():
            paths.update((path, path.parent / "facts_manifest.json"))
    for path in (ROOT / "configs/datasets.json", ROOT / "datasets/unseen/fpt_registration.json"):
        if path.exists():
            paths.add(path.resolve())
    return {str(path): digest(path) for path in sorted(paths)}


def _catalogs(dataset, context):
    result = {}
    for version, path in _catalog_paths(dataset).items():
        # Check receipt destinations before load_catalog hashes any source path.
        receipt = read_json(path.parent / "facts_manifest.json")
        if (receipt["source_document_id"] != context["source_document_id"] or
                set(receipt["sources"]) != set(context["sources"]) or
                any(Path(item["path"]).resolve() != Path(context["sources"][name]).resolve() or
                    item["sha256"] != context["source_hashes"][name]
                    for name, item in receipt["sources"].items())):
            raise ValueError("local catalog source identity drift")
        result[version], _ = load_catalog(path)
    return result


def validate_local_matrix(items):
    observed = [(item["arm"], item["budget"]) for item in items]
    expected = {(arm, budget) for arm in ARMS for budget in BUDGETS}
    if len(observed) != 6 or set(observed) != expected:
        raise ValueError("missing or duplicate local variant")


def _validate_policy(prereg, local=True):
    arms = ({name: {"metadata": version, "queryspec": "pure_local_new"} for name, version in ARMS.items()}
            if local else {"baseline_saved": {"rerun": False},
                           **{name: {"metadata": pair[0], "queryspec": pair[1]}
                              for name, pair in matched_benchmark.ARMS.items()}})
    policy = INTENT_POLICY if local else "ONE_NEW_CLOUD_INTENT_PER_QUESTION_SHARED_ACROSS_ARMS_AND_BUDGETS"
    if (prereg.get("arms") != arms or prereg.get("budgets") != list(BUDGETS) or
            prereg.get("primary_budget") != 40 or prereg.get("posthoc_budget_selection") is not False or
            prereg.get("intent_policy") != policy or prereg.get("semantic_repair_or_fallback") is not False or
            any(prereg.get(key) != 0 for key in ("gold_reads", "fpt_content_reads", "llm_answer_generation_calls"))):
        raise ValueError("preregistered ablation policy drift")
    if local and (prereg.get("registration_stage") != "PRE_GOLD" or prereg.get("network_calls") != 0):
        raise ValueError("local preregistration is not pre-Gold/offline")


def predict_local(project, output):
    """Register both datasets before parsing; never import a cloud provider or grader."""
    project = Path(project).resolve()
    output = _boundary(output, "metadata_queryspec_local_r1")
    if output.exists():
        raise FileExistsError(output)
    integrity = verify_v1_integrity(project)
    contexts = _contexts(project)
    guard = _guard(project, contexts)
    _install_no_network_guard()
    catalogs = {dataset: _catalogs(dataset, context) for dataset, context in contexts.items()}
    matched_benchmark.verify_pins({PROTOCOL_PATH: PROTOCOL_SHA256})
    pins, code = _dependencies(project, contexts), _implementation_pins()
    common = {
        "registration_stage": "PRE_GOLD", "classification": "DEVELOPMENT_SEEN_DATA_NOT_HELDOUT",
        "arms": {name: {"metadata": version, "queryspec": "pure_local_new"} for name, version in ARMS.items()},
        "budgets": list(BUDGETS), "primary_budget": 40, "posthoc_budget_selection": False,
        "intent_policy": INTENT_POLICY, "semantic_repair_or_fallback": False,
        "registration_basis": "Cloud runtime availability observed before any Gold read; separately registered offline ablation, never per-question fallback.",
        "cloud_runtime_observation": {"dataset": "sawaco_dev", "network_attempts": 97,
                                      "http_503": 59, "timeouts": 33, "http_200": 5, "validated_intents": 2},
        "gold_reads": 0, "fpt_content_reads": 0, "network_calls": 0, "llm_answer_generation_calls": 0,
        "implementation_pins": code, "v1_integrity": integrity, "timestamp": _now(),
        "limitation": "Seen DEV data; pure local parser arm is separate from cloud intent arms. Runtime availability is not an answer accuracy measurement.",
    }
    output.mkdir(parents=True, exist_ok=False)
    global_prereg = {**common, "datasets": list(DATASETS), "dependency_pins": pins,
                     "qa_count_per_dataset": 50, "expected_prediction_sets": 12}
    write_json(output / "preregistration.json", global_prereg)
    # The second registration must exist before even the first parser invocation.
    for dataset, context in contexts.items():
        attempt = output / dataset
        attempt.mkdir(exist_ok=False)
        write_json(attempt / "preregistration.json", {
            **common, "dataset": dataset, "qa_count": 50, "source_document_id": context["source_document_id"],
            "questions_sha256": context["config"]["questions_sha256"], "dependency_pins": pins,
            "global_preregistration_sha256": digest(output / "preregistration.json")})
    all_items, dataset_locks = [], {}
    for dataset, context in contexts.items():
        attempt = output / dataset
        questions = read_jsonl(project / context["config"]["questions_path"])
        order = matched_benchmark.validate_questions(questions)
        intents, specs = [], {}
        for question in questions:
            started = time.perf_counter()
            spec = parse_question(question["question"])
            if spec.question != question["question"]:
                raise ValueError("local parser changed original question")
            specs[question["qa_id"]] = spec
            intents.append({"qa_id": question["qa_id"], "query_spec": spec.to_dict(),
                            "latency_seconds": time.perf_counter() - started})
        write_jsonl(attempt / "intent_proposals.jsonl", intents)
        matched_benchmark.validate_intent_rows(intents, questions)
        pending = []
        for arm, version in ARMS.items():
            for budget in BUDGETS:
                engine = Copilot(catalogs[dataset][version], candidate_budget=budget)
                rows, timings = [], []
                for question in questions:
                    started = time.perf_counter()
                    rows.append({"qa_id": question["qa_id"],
                                 **engine.answer(question["question"], specs[question["qa_id"]])})
                    timings.append(time.perf_counter() - started)
                path = attempt / f"{arm}_k{budget}.jsonl"
                write_jsonl(path, rows)
                pending.append({"arm": arm, "budget": budget, "path": str(path), "sha256": digest(path),
                                "qa_count": 50, "facts_sha256": digest(_catalog_paths(dataset)[version]),
                                "engine_p50_seconds": matched_benchmark._percentile(timings, .5),
                                "engine_p95_seconds": matched_benchmark._percentile(timings, .95)})
        write_json(attempt / "runtime.json", {
            "python_version": sys.version, "intent_provider": "PURE_LOCAL_PARSE_QUESTION", "parse_calls": 50,
            "parser_versions": dict(Counter(spec.parser for spec in specs.values())),
            "clarification_intents": sum(bool(spec.clarification_reasons) for spec in specs.values()),
            "network_calls": 0, "llm_answer_generation_calls": 0, "live_bge_executed": False,
            "retrieval_mode": "BM25_TYPED_FACT_TABLE_FUSION", "production_release_approved": False,
            "intent_p50_seconds": matched_benchmark._percentile([row["latency_seconds"] for row in intents], .5),
            "intent_p95_seconds": matched_benchmark._percentile([row["latency_seconds"] for row in intents], .95)})
        validate_local_matrix(pending)
        for item in pending:
            matched_benchmark.verify_prediction_item(item, attempt, order)
        matched_benchmark.verify_pins(pins)
        matched_benchmark.verify_pins(code)
        lock = {"PREDICTIONS_LOCKED": True, "dataset": dataset, "qa_order": order,
                "source_document_id": context["source_document_id"], "predictions": pending,
                "preregistration_sha256": digest(attempt / "preregistration.json"),
                "intent_sha256": digest(attempt / "intent_proposals.jsonl"),
                "runtime_sha256": digest(attempt / "runtime.json"),
                "old_catalog": str(_catalog_paths(dataset)["old"]), "new_catalog": str(_catalog_paths(dataset)["new"]),
                "gold_reads_before_lock": guard.gold_reads_before_lock, "network_calls": 0,
                "llm_answer_generation_calls": 0, "fpt_content_reads": 0, "timestamp": _now()}
        write_json(attempt / "prediction_lock.json", lock)
        dataset_locks[dataset] = {"path": str(attempt / "prediction_lock.json"),
                                  "sha256": digest(attempt / "prediction_lock.json")}
        all_items.extend({"dataset": dataset, **item} for item in pending)
    matched_benchmark.verify_pins(pins)
    matched_benchmark.verify_pins(code)
    write_json(output / "access_log.json", {"events": guard.events, "gold_content_reads": 0,
               "gold_reads_before_global_lock": guard.gold_reads_before_lock, "fpt_content_reads": 0,
               "network_calls": 0, "llm_answer_generation_calls": 0})
    write_json(output / "prediction_lock.json", {
        "PREDICTIONS_LOCKED": True, "datasets": list(DATASETS), "dataset_locks": dataset_locks,
        "predictions": all_items, "preregistration_sha256": digest(output / "preregistration.json"),
        "access_log_sha256": digest(output / "access_log.json"), "gold_reads_before_global_lock": 0,
        "network_calls": 0, "llm_answer_generation_calls": 0, "fpt_content_reads": 0, "timestamp": _now()})
    return {"status": "LOCAL_QUERYSPEC_PREDICTIONS_GLOBALLY_LOCKED_NOT_YET_EVALUATED",
            "prediction_sets": 12, "questions_parsed": 100, "network_calls": 0, "gold_reads": 0}


def verify_local_locks(project, output):
    project = Path(project).resolve()
    output = _boundary(output, "metadata_queryspec_local_r1")
    contexts = _contexts(project)
    prereg = read_json(output / "preregistration.json")
    lock = read_json(output / "prediction_lock.json")
    _validate_policy(prereg)
    if (prereg.get("datasets") != list(DATASETS) or prereg.get("qa_count_per_dataset") != 50 or
            prereg.get("expected_prediction_sets") != 12 or lock.get("PREDICTIONS_LOCKED") is not True or
            lock.get("datasets") != list(DATASETS) or set(lock["dataset_locks"]) != set(DATASETS) or
            lock["preregistration_sha256"] != digest(output / "preregistration.json") or
            lock["access_log_sha256"] != digest(output / "access_log.json") or
            any(lock.get(key) != 0 for key in ("gold_reads_before_global_lock", "network_calls", "llm_answer_generation_calls", "fpt_content_reads"))):
        raise ValueError("global local prediction lock drift")
    if prereg["dependency_pins"] != _dependencies(project, contexts) or prereg["implementation_pins"] != _implementation_pins():
        raise ValueError("local dependency/implementation pin drift")
    matched_benchmark.verify_pins(prereg["dependency_pins"])
    matched_benchmark.verify_pins(prereg["implementation_pins"])
    pending, all_items = [], []
    for dataset, context in contexts.items():
        attempt = output / dataset
        path = attempt / "prediction_lock.json"
        if lock["dataset_locks"][dataset] != {"path": str(path), "sha256": digest(path)}:
            raise ValueError("local dataset lock drift")
        dataset_prereg = read_json(attempt / "preregistration.json")
        item_lock = read_json(path)
        _validate_policy(dataset_prereg)
        if (dataset_prereg.get("dataset") != dataset or dataset_prereg.get("qa_count") != 50 or
                dataset_prereg.get("source_document_id") != context["source_document_id"] or
                dataset_prereg.get("questions_sha256") != context["config"]["questions_sha256"] or
                dataset_prereg.get("dependency_pins") != prereg["dependency_pins"] or
                dataset_prereg.get("implementation_pins") != prereg["implementation_pins"] or
                dataset_prereg.get("global_preregistration_sha256") != lock["preregistration_sha256"]):
            raise ValueError("local dataset preregistration drift")
        _verify_dataset_lock(item_lock, dataset, context, attempt)
        runtime = read_json(attempt / "runtime.json")
        if (runtime.get("intent_provider") != "PURE_LOCAL_PARSE_QUESTION" or runtime.get("parse_calls") != 50 or
                runtime.get("network_calls") != 0 or runtime.get("llm_answer_generation_calls") != 0):
            raise ValueError("local runtime policy drift")
        questions = read_jsonl(project / context["config"]["questions_path"])
        order = matched_benchmark.validate_questions(questions)
        matched_benchmark.validate_intent_rows(read_jsonl(attempt / "intent_proposals.jsonl"), questions)
        if item_lock["qa_order"] != order or item_lock.get("network_calls") != 0:
            raise ValueError("local question order/network policy drift")
        catalogs = _catalogs(dataset, context)
        validate_local_matrix(item_lock["predictions"])
        for item in item_lock["predictions"]:
            if item["qa_count"] != 50 or item["facts_sha256"] != digest(_catalog_paths(dataset)[ARMS[item["arm"]]]):
                raise ValueError("local variant fact/count drift")
            rows = matched_benchmark.verify_prediction_item(item, attempt, order)
            pending.append((dataset, item, rows, catalogs[ARMS[item["arm"]]]))
            all_items.append({"dataset": dataset, **item})
    if lock["predictions"] != all_items:
        raise ValueError("global local variant matrix drift")
    return contexts, pending


def _verify_dataset_lock(lock, dataset, context, attempt):
    if (lock.get("PREDICTIONS_LOCKED") is not True or lock.get("dataset") != dataset or
            lock.get("source_document_id") != context["source_document_id"] or
            lock["preregistration_sha256"] != digest(attempt / "preregistration.json") or
            lock["intent_sha256"] != digest(attempt / "intent_proposals.jsonl") or
            lock["runtime_sha256"] != digest(attempt / "runtime.json") or
            any(lock.get(key) != 0 for key in ("gold_reads_before_lock", "llm_answer_generation_calls", "fpt_content_reads")) or
            any(Path(lock[f"{version}_catalog"]).resolve() != path for version, path in _catalog_paths(dataset).items())):
        raise ValueError("dataset prediction lock drift")


def verify_cloud_locks(project, cloud_root):
    """Strengthen existing cloud preflight, including exactly three saved baselines."""
    project = Path(project).resolve()
    cloud_root = _boundary(cloud_root, "metadata_queryspec_matched_r1")
    contexts = _contexts(project)
    for dataset, context in contexts.items():
        attempt = cloud_root / dataset
        prereg = read_json(attempt / "preregistration.json")
        lock = read_json(attempt / "prediction_lock.json")
        _validate_policy(prereg, local=False)
        if prereg.get("dataset") != dataset:
            raise ValueError("cloud preregistration dataset drift")
        _verify_dataset_lock(lock, dataset, context, attempt)
        questions = read_jsonl(project / context["config"]["questions_path"])
        order = matched_benchmark.validate_questions(questions)
        if lock["qa_order"] != order:
            raise ValueError("cloud question order drift")
        matched_benchmark.validate_intent_rows(read_jsonl(attempt / "intent_proposals.jsonl"), questions)
        matched_benchmark.validate_variant_matrix(lock["predictions"])
        for item in lock["predictions"]:
            version = "new" if item["arm"] in {"metadata_only", "combined"} else "old"
            if item["qa_count"] != 50 or item["facts_sha256"] != digest(_catalog_paths(dataset)[version]):
                raise ValueError("cloud variant fact/count drift")
            matched_benchmark.verify_prediction_item(item, attempt, order)
        baseline = (ROOT / "runs" / matched_benchmark.DATASETS[dataset][1]).resolve()
        if Path(prereg["baseline_attempt"]).resolve() != baseline:
            raise ValueError("cloud baseline boundary drift")
        baseline_lock = read_json(baseline / "prediction_lock.json")
        if (baseline_lock.get("PREDICTIONS_LOCKED") is not True or baseline_lock.get("dataset") != dataset or
                baseline_lock.get("questions_sha256") != context["config"]["questions_sha256"] or
                baseline_lock.get("facts_sha256") != digest(_catalog_paths(dataset)["old"])):
            raise ValueError("saved baseline lock identity drift")
        baseline_items = baseline_lock["predictions"]
        if len(baseline_items) != 3 or {item["budget"] for item in baseline_items} != set(BUDGETS):
            raise ValueError("saved baseline budget matrix drift")
        for item in baseline_items:
            if item["qa_count"] != 50:
                raise ValueError("saved baseline count drift")
            matched_benchmark.verify_prediction_item(item, baseline, order)
        matched_benchmark.validate_intent_rows(read_jsonl(baseline / "intent_proposals.jsonl"), questions)
        expected_paths = {str((project / context["config"]["questions_path"]).resolve()),
                          str(_catalog_paths(dataset)["old"]), str(_catalog_paths(dataset)["new"]),
                          str(baseline / "intent_proposals.jsonl"), str(baseline / "prediction_lock.json"),
                          str(PROTOCOL_PATH.resolve()), *[str(Path(path).resolve()) for path in context["sources"].values()],
                          *[str(Path(item["path"]).resolve()) for item in baseline_items]}
        if set(prereg["dependency_pins"]) != expected_paths or prereg["implementation_pins"] != matched_benchmark._implementation_pins():
            raise ValueError("cloud dependency/implementation pin coverage drift")
        matched_benchmark.verify_pins(prereg["dependency_pins"])
        matched_benchmark.verify_pins(prereg["implementation_pins"])
        receipts = {str(path.resolve()) for path in (attempt / "cloud_receipts").glob("*.json")}
        if set(lock["cloud_receipt_pins"]) != receipts:
            raise ValueError("cloud receipt pin coverage drift")
        matched_benchmark.verify_pins(lock["cloud_receipt_pins"])
        _catalogs(dataset, context)
    return contexts


def evaluate_local(project, output, cloud_root):
    """Both local and cloud verification barriers precede the first Gold read."""
    project = Path(project).resolve()
    output = _boundary(output, "metadata_queryspec_local_r1")
    cloud_root = _boundary(cloud_root, "metadata_queryspec_matched_r1")
    if (output / "evaluation").exists() or (cloud_root / "evaluation").exists():
        raise FileExistsError("evaluation is append-only and must not already exist")
    integrity = verify_v1_integrity(project)
    matched_benchmark.verify_pins({PROTOCOL_PATH: PROTOCOL_SHA256})
    initial_contexts = _contexts(project)
    guard = _guard(project, initial_contexts, _frozen_read_paths(project))
    contexts, pending = verify_local_locks(project, output)
    verify_cloud_locks(project, cloud_root)
    guard.allowed.update(str((project / context["config"]["gold_path"]).resolve()) for context in contexts.values())
    guard.predictions_locked = True
    _install_no_network_guard()
    # Existing evaluator installs its Gold-permitting guard only after checking
    # both cloud locks again. Local lock verification above adds a joint barrier.
    cloud_result = matched_benchmark.evaluate_matched(project, cloud_root)
    if cloud_result["result_sets"] != 30:
        raise ValueError("cloud evaluation did not produce exactly 30 result sets")
    from finagent_v11.evaluation_v2 import evaluate_answers
    protocol = read_json(PROTOCOL_PATH)
    evaluation = output / "evaluation"
    evaluation.mkdir(exist_ok=False)
    golds, registries = {}, {}
    for dataset, context in contexts.items():
        gold_path = project / context["config"]["gold_path"]
        if digest(gold_path) != context["config"]["gold_sha256"]:
            raise ValueError("original Gold drift")
        golds[dataset] = read_jsonl(gold_path)
        registries[dataset] = read_jsonl(context["sources"]["registry"])
    summaries = []
    for dataset, item, rows, facts in pending:
        report = evaluate_answers(rows, golds[dataset], registries[dataset], protocol)
        by_fact = {fact.fact_id: fact.source_unit_id for fact in facts}
        represented = {fact.source_unit_id for fact in facts}
        represented_qa = candidate_qa = 0
        for prediction, result in zip(rows, report["per_question"]):
            expected = set(result["expected_source_ids"])
            represented_qa += int(bool(expected) and expected.issubset(represented))
            candidates = {by_fact.get(candidate["fact_id"]) for role in prediction.get("retrieval", {}).values()
                          for candidate in role.get("candidates", [])}
            candidate_qa += int(bool(expected) and expected.issubset(candidates))
        report.update(dataset=dataset, arm=item["arm"], candidate_budget=item["budget"], budget=item["budget"],
                      predictions_sha256=item["sha256"], canonical_fact_coverage_qa=represented_qa,
                      canonical_candidate_coverage_qa=candidate_qa, predictions_rerun_during_evaluation=False)
        write_json(evaluation / f"{dataset}_{item['arm']}_k{item['budget']}.json", report)
        summaries.append({key: value for key, value in report.items() if key != "per_question"})
    summary = {"status": STATUS, "results": summaries, "protocol": protocol, "v1_integrity": integrity,
               "gold_read_before_global_locks": 0, "gold_modified": False, "fpt_content_reads": 0,
               "network_calls": 0, "gemini_evaluation_calls": 0, "production_release_approved": False,
               "cloud_summary_path": str(cloud_root / "evaluation/summary.json"),
               "cloud_summary_sha256": digest(cloud_root / "evaluation/summary.json"), "cloud_result_sets": 30}
    write_json(evaluation / "summary.json", summary)
    lines = ["# Ablation QuerySpec c\u1ee5c b\u1ed9", "",
             "D\u1eef li\u1ec7u DEV \u0111\u00e3 xem; kh\u00f4ng ph\u1ea3i ki\u1ec3m th\u1eed \u0111\u1ed9c l\u1eadp hay ch\u1ea5p nh\u1eadn production.",
             "Hai dataset \u0111\u0103ng k\u00fd PRE_GOLD; m\u1ed9t QuerySpec local cho m\u1ed7i c\u00e2u, d\u00f9ng chung hai nh\u00e1nh v\u00e0 ba K. K40 l\u00e0 primary.",
             "\u0110\u00e3 x\u00e1c minh to\u00e0n b\u1ed9 lock local/cloud tr\u01b0\u1edbc khi \u0111\u1ecdc Gold; c\u00f9ng protocol v2-r1.", "",
             "| Dataset | Nh\u00e1nh | Tr\u1ea3 l\u1eddi/50 | Numeric \u0111\u00fang/50 | Calculation \u0111\u00fang/t\u1ed5ng | Evidence complete | Candidate complete/50 |",
             "|---|---|---:|---:|---:|---:|---:|"]
    for report in summaries:
        if report["candidate_budget"] == 40:
            counts = report["counts"]
            lines.append(f"| {report['dataset']} | {report['arm']} | {report['answer_count']}/50 | "
                         f"{counts.get('numeric_answers_correct', 0)}/50 | "
                         f"{counts.get('strict_calculation_match', 0)}/{counts.get('calculation_qa', 0)} | "
                         f"{counts.get('canonical_evidence_complete_answered', 0)}/{report['answer_count']} | "
                         f"{report['canonical_candidate_coverage_qa']}/50 |")
    lines += ["", "Coverage th\u1ea5p v\u1eabn gi\u1eef m\u1eabu s\u1ed1 50; numeric kh\u00f4ng thay cho overall semantic accuracy.",
              "Nh\u00e1nh local l\u00e0 ablation ri\u00eang theo kh\u1ea3 d\u1ee5ng runtime, kh\u00f4ng fallback theo c\u00e2u h\u1ecfi hay ch\u1ecdn K sau ch\u1ea5m.",
              "Cloud c\u00f3 l\u1ed7i API v\u00e0 timeout; ch\u00eanh l\u1ec7ch cloud/local kh\u00f4ng ch\u1ee9ng minh nh\u00e2n qu\u1ea3 thu\u1ea7n t\u00fay.",
              "Narrative/text c\u1ea7n review semantic \u0111\u1ed9c l\u1eadp; FPT ch\u01b0a \u0111\u1ecdc n\u1ed9i dung. v1 v\u00e0 Gold g\u1ed1c kh\u00f4ng s\u1eeda."]
    with (evaluation / "report.md").open("x", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    write_json(evaluation / "access_log.json", {"events": guard.events, "all_local_and_cloud_predictions_locked_before_gold": True,
               "gold_read_before_global_locks": 0, "network_calls": 0, "fpt_content_reads": 0})
    return {"status": STATUS, "result_sets": 12, "cloud_result_sets": 30, "report": str(evaluation / "report.md")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("predict", "evaluate"))
    parser.add_argument("--project-root", type=Path, default=ROOT.parent)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cloud-root", type=Path, default=ROOT / "runs/metadata_queryspec_matched_r1")
    args = parser.parse_args()
    result = (predict_local(args.project_root, args.output) if args.stage == "predict" else
              evaluate_local(args.project_root, args.output, args.cloud_root))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
