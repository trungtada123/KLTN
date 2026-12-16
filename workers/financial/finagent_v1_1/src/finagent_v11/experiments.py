"""Development-only budget experiments; predictions precede any Gold reads."""

from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
import hashlib
import json
from pathlib import Path
import time

from .engine import Copilot
from .facts import ingest_document
from .storage import (ROOT, DevelopmentAccessGuard, digest, read_json, read_jsonl,
                      resolve_sources, verify_v1_integrity, write_json, write_jsonl)


def ingest(project_root, dataset, output):
    integrity = verify_v1_integrity(project_root)
    context = resolve_sources(project_root, dataset)
    output = Path(output).resolve()
    if not output.is_relative_to(ROOT):
        raise ValueError("outputs must belong to finagent_v1_1")
    output.mkdir(parents=True, exist_ok=False)
    guard = DevelopmentAccessGuard(project_root, context["sources"].values())
    guard.install()
    result = ingest_document(read_json(context["sources"]["tables"]),
                             read_jsonl(context["sources"]["registry"]), context["manifest"])
    path = output / "facts.jsonl"
    write_jsonl(path, [f.to_dict() for f in result["facts"]])
    receipt = {"version": "1.1.0.dev1", "dataset": dataset, "dataset_role": context["config"]["role"],
               "source_document_id": context["source_document_id"], "sources": {
                   name: {"path": str(path), "sha256": context["source_hashes"][name]}
                   for name, path in context["sources"].items()},
               "fact_sha256": digest(path), "fact_count": len(result["facts"]),
               "diagnostics": result["diagnostics"], "v1_integrity": integrity,
               "gold_reads": 0, "gemini_calls": 0, "production_release_approved": False}
    write_json(output / "facts_manifest.json", receipt)
    write_json(output / "access_log.json", {"events": guard.events, "gold_reads": 0})
    return receipt


def load_catalog(path):
    from .storage import load_facts
    path = Path(path).resolve()
    receipt = read_json(path.parent / "facts_manifest.json")
    if digest(path) != receipt["fact_sha256"]:
        raise ValueError("typed facts hash drift")
    for item in receipt["sources"].values():
        if digest(item["path"]) != item["sha256"]:
            raise ValueError("typed fact source hash drift")
    facts = load_facts(path)
    if len(facts) != receipt["fact_count"] or any(f.source_document_id != receipt["source_document_id"] for f in facts):
        raise ValueError("fact catalog identity drift")
    return facts, receipt


def _decimal(value):
    try:
        answer = Decimal(str(value))
        return answer if answer.is_finite() else None
    except InvalidOperation:
        return None


def _gold_decimal(value):
    import re
    text = str(value).strip()
    if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)%?", text) or len(text) > 1000:
        return None
    return _decimal(text.removesuffix("%"))


def _calculation_match(prediction, target):
    from .models import fold
    calc = target.get("calculation") or {}
    if not calc:
        return None, None
    expected = _gold_decimal(calc.get("result", target.get("gold_answer")))
    if expected is None:
        raise ValueError("Gold calculation result is not an explicit numeric answer")
    places = calc.get("round_decimal_places", max(0, -expected.as_tuple().exponent))
    if type(places) is not int or not 0 <= places <= 50 or calc.get("rounding", "ROUND_HALF_UP") != "ROUND_HALF_UP":
        raise ValueError("unsupported explicit Gold rounding policy")
    candidate_calc = prediction.get("calculation") or {}
    candidate = _decimal(candidate_calc.get("result"))
    expected_unit = calc.get("result_unit", target.get("unit"))
    def unit_key(unit):
        key = fold(unit or "")
        return "ratio" if key in {"times", "lan"} else key
    unit_match = bool(expected_unit) and unit_key(candidate_calc.get("unit")) == unit_key(expected_unit)
    operation_match = candidate_calc.get("operation") == calc.get("operation")
    with localcontext() as ctx:
        ctx.prec = max(100, len(expected.as_tuple().digits) + places + 10)
        quantum = Decimal(1).scaleb(-places)
        numeric_match = candidate is not None and candidate.quantize(quantum, rounding=ROUND_HALF_UP) == expected.quantize(quantum, rounding=ROUND_HALF_UP)
    matched = prediction["status"] == "VERIFIED_DRAFT" and numeric_match and unit_match and operation_match
    return bool(matched), {"expected_result": str(expected), "expected_unit": expected_unit,
                           "operation": calc.get("operation"), "decimal_places": places,
                           "rounding": "ROUND_HALF_UP", "numeric_match": bool(numeric_match),
                           "unit_match": unit_match, "operation_match": operation_match,
                           "result_origin": "calculation.result" if "result" in calc else "gold_answer"}


def _quote_key(text):
    import unicodedata
    from .models import fold
    text = unicodedata.normalize("NFKC", str(text))
    for a, b in (("–", "-"), ("—", "-"), ("“", '"'), ("”", '"')):
        text = text.replace(a, b)
    return fold(text)


def canonical_gold_ids(row, registry):
    by_id = {r["source_unit_id"]: r for r in registry}
    result = []
    for item in row.get("evidence", []):
        identifier = item.get("cell_id") or item.get("block_id") or item.get("source_unit_id")
        if identifier:
            if identifier not in by_id:
                raise ValueError("Gold source ID not in canonical registry")
            result.append(identifier)
            continue
        quote = _quote_key(item.get("quote", ""))
        matches = [r["source_unit_id"] for r in registry
                   if r.get("source_type") == "text" and r.get("page") == item.get("page")
                   and quote and quote in _quote_key(r.get("text", ""))]
        if len(matches) != 1:
            raise ValueError("Gold quote is ambiguous/unresolved in canonical registry")
        result.append(matches[0])
    return set(result)


def evaluate_development(predictions, gold_rows, registry):
    gold = {row.get("id", row.get("qa_id")): row for row in gold_rows}
    prediction_ids = [r.get("qa_id") for r in predictions]
    if (not predictions or len(gold) != len(gold_rows) or len(predictions) != len(gold_rows)
            or any(not isinstance(i, str) or not i for i in (*gold, *prediction_ids))
            or len(set(prediction_ids)) != len(prediction_ids) or set(gold) != set(prediction_ids)):
        raise ValueError("evaluation IDs/order identity mismatch")
    counts = Counter()
    rows = []
    for prediction in predictions:
        qa_id = prediction["qa_id"]
        target = gold[qa_id]
        counts[prediction["status"]] += 1
        answered = prediction["status"] == "VERIFIED_DRAFT"
        expected_ids = canonical_gold_ids(target, registry)
        selected_ids = {e["source_unit_id"] for e in prediction["citations"]}
        strict_complete = answered and expected_ids.issubset(selected_ids)
        calc_match, calc_policy = _calculation_match(prediction, target)
        correct = strict_complete and (calc_match is not False)
        counts["strict_complete_answered"] += int(strict_complete)
        counts["strict_correct_answered"] += int(correct)
        counts["calculation_with_result"] += int(calc_policy is not None)
        counts["calculation_result_match"] += int(calc_match is True)
        rows.append({"qa_id": qa_id, "category": target.get("category"), "status": prediction["status"],
                     "strict_canonical_evidence_complete": strict_complete,
                     "calculation_result_match": calc_match, "expected_source_ids": sorted(expected_ids),
                     "calculation_evaluation_policy": calc_policy,
                     "selected_source_ids": sorted(selected_ids), "reasons": prediction["reasons"]})
    answered = counts["VERIFIED_DRAFT"]
    return {"classification": "DEVELOPMENT_SEEN_DATA_NOT_HELDOUT_V11", "qa_count": len(predictions),
            "answer_count": answered, "coverage": answered / len(predictions),
            "strict_canonical_selective_accuracy": counts["strict_correct_answered"] / answered if answered else None,
            "strict_canonical_accuracy_all_questions": counts["strict_correct_answered"] / len(predictions),
            "counts": dict(counts), "per_question": rows,
            "semantic_equivalence_manual_review": "NOT_RUN", "same_model_judge_used": False,
            "numeric_lookup_metric_note": "Lookup correctness requires canonical evidence; this is not a semantic answer judge.",
            "calculation_note": "Explicit result or numeric gold_answer; exact at Gold precision, native unit and operation required. No numeric extraction from narrative.",
            "evaluation_policy_version": "v11_dev_calc_gold_precision_2",
            "production_release_approved": False}


def reevaluate_locked(project_root, dataset, attempt, output):
    """Versioned evaluation addendum; never reruns or edits prior predictions."""
    context = resolve_sources(project_root, dataset)
    attempt, output = Path(attempt).resolve(), Path(output).resolve()
    if not attempt.is_relative_to(ROOT) or not output.is_relative_to(ROOT):
        raise ValueError("evaluation paths must belong to v1.1")
    lock = read_json(attempt / "prediction_lock.json")
    if lock.get("PREDICTIONS_LOCKED") is not True:
        raise ValueError("predictions are not locked")
    question_path = Path(project_root) / context["config"]["questions_path"]
    questions = read_jsonl(question_path)
    expected_order = [q["qa_id"] for q in questions]
    if digest(question_path) != lock["questions_sha256"] or digest(question_path) != context["config"]["questions_sha256"]:
        raise ValueError("evaluation question identity drift")
    if lock["experiment_role"] != context["config"]["role"]:
        raise ValueError("evaluation dataset role drift")
    if read_json(attempt / "summary.json")["dataset"] != dataset:
        raise ValueError("evaluation dataset identity drift")
    catalogs = [p for p in (ROOT / "runs").rglob("facts_manifest.json")
                if read_json(p).get("fact_sha256") == lock["facts_sha256"]]
    if not catalogs:
        raise ValueError("locked fact catalog provenance not found")
    _, catalog = load_catalog(catalogs[0].parent / "facts.jsonl")
    if (catalog["source_document_id"] != context["source_document_id"] or
            {k: v["sha256"] for k, v in catalog["sources"].items()} != context["source_hashes"]):
        raise ValueError("evaluation source identity drift")
    pending = []
    for item in lock["predictions"]:
        path = Path(item["path"]).resolve()
        if not path.is_relative_to(attempt) or digest(path) != item["sha256"]:
            raise ValueError("locked prediction drift")
        rows = read_jsonl(path)
        if len(rows) != item["qa_count"] or [r["qa_id"] for r in rows] != expected_order:
            raise ValueError("locked prediction count/order drift")
        pending.append((item, rows))
    gold_path = Path(project_root) / context["config"]["gold_path"]
    guard = DevelopmentAccessGuard(project_root, context["sources"].values(), gold_path)
    guard.install()
    guard.predictions_locked = True
    if digest(gold_path) != context["config"]["gold_sha256"]:
        raise ValueError("original Gold hash drift")
    gold, registry = read_jsonl(gold_path), read_jsonl(context["sources"]["registry"])
    output.mkdir(parents=True, exist_ok=False)
    summaries = []
    for item, rows in pending:
        report = evaluate_development(rows, gold, registry)
        report.update(candidate_budget=item["budget"], original_prediction_sha256=item["sha256"],
                      original_prediction_lock_sha256=digest(attempt / "prediction_lock.json"),
                      predictions_rerun=False)
        write_json(output / f"evaluation_k{item['budget']}.json", report)
        summaries.append({name: report[name] for name in ("candidate_budget", "qa_count", "answer_count", "coverage",
                                                          "strict_canonical_selective_accuracy", "strict_canonical_accuracy_all_questions", "counts")})
    result = {"dataset": dataset, "evaluation_addendum_only": True, "predictions_rerun": False,
              "original_attempt": str(attempt), "budgets": summaries, "gold_sha256": digest(gold_path),
              "gold_modified": False, "gemini_calls": 0, "gold_reads_before_lock": 0,
              "production_release_approved": False, "timestamp": datetime.now(timezone.utc).isoformat()}
    write_json(output / "summary.json", result)
    write_json(output / "access_log.json", {"events": guard.events, "gold_reads_before_lock": guard.gold_reads_before_lock})
    return result


def _load_incomplete_intents(attempt, questions, model):
    from .intent_provider import INTENT_JSON_SCHEMA, SYSTEM_PROMPT, parse_provider_json
    from .models import QuerySpec
    attempt = Path(attempt).resolve()
    if not attempt.is_relative_to(ROOT) or (attempt / "prediction_lock.json").exists():
        raise ValueError("intent resume requires a separate incomplete v1.1 attempt")
    prompt_sha = hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest()
    schema_sha = hashlib.sha256(json.dumps(INTENT_JSON_SCHEMA, sort_keys=True).encode()).hexdigest()
    rows, hashes = {}, {}
    gap = False
    for index, question in enumerate(questions, 1):
        path = attempt / ("intent_" + question["qa_id"] + ".json")
        if not path.exists():
            gap = True
            continue
        if gap:
            raise ValueError("incomplete intent rows must form an ordered prefix")
        receipt_path = attempt / f"cloud_receipts/request_{index:03d}.json"
        row, receipt = read_json(path), read_json(receipt_path)
        if (row["qa_id"] != question["qa_id"] or row["query_spec"]["question"] != question["question"]
                or receipt["requested_model"] != model
                or receipt["question_sha256"] != hashlib.sha256(question["question"].encode()).hexdigest()
                or receipt["system_prompt_sha256"] != prompt_sha or receipt["schema_sha256"] != schema_sha):
            raise ValueError("saved intent input/model/prompt/schema drift")
        if row["error_type"] is None:
            spec = parse_provider_json(json.dumps(row["query_spec"], ensure_ascii=False), question["question"])
        else:
            spec = QuerySpec("lookup", (), question=question["question"],
                             clarification_reasons=("CLOUD_INTENT_VALIDATION_FAILED",))
        rows[question["qa_id"]] = {**row, "query_spec": spec.to_dict(),
                                    "revalidated_saved_intent": True, "new_network_attempts": 0,
                                    "original_intent_path": str(path)}
        for source in (path, receipt_path):
            hashes[str(source)] = digest(source)
    calls = list((attempt / "cloud_receipts").glob("call_*.json"))
    for path in calls:
        hashes[str(path)] = digest(path)
    if not rows or len(rows) == len(questions) or len(calls) >= 100:
        raise ValueError("intent resume has no incomplete bounded work")
    return rows, hashes, len(calls)


def run_experiment(project_root, dataset, facts_path, output, budgets=(10, 20, 40), cloud_model=None, resume_intents=None):
    project = Path(project_root).resolve()
    integrity = verify_v1_integrity(project)
    context = resolve_sources(project, dataset)
    facts, receipt = load_catalog(facts_path)
    if receipt["source_document_id"] != context["source_document_id"]:
        raise ValueError("experiment source identity drift")
    question_path = project / context["config"]["questions_path"]
    gold_path = project / context["config"]["gold_path"]
    allowed = list(context["sources"].values()) + [question_path]
    output = Path(output).resolve()
    if not output.is_relative_to(ROOT):
        raise ValueError("outputs must belong to v1.1")
    output.mkdir(parents=True, exist_ok=False)
    questions = read_jsonl(question_path)
    if len(questions) != 50 or len({q["qa_id"] for q in questions}) != 50 or any(set(q) != {"qa_id", "question"} for q in questions):
        raise ValueError("questions must be exactly 50 unique inference-only records")
    question_sha = digest(question_path)
    if question_sha != context["config"]["questions_sha256"]:
        raise ValueError("inference question hash drift")
    cached_rows, cached_hashes, previous_calls = {}, {}, 0
    if resume_intents:
        if not cloud_model:
            raise ValueError("intent resume requires explicit cloud model")
        cached_rows, cached_hashes, previous_calls = _load_incomplete_intents(resume_intents, questions, cloud_model)
    transport, provider = None, None
    if cloud_model:
        import os
        from dotenv import dotenv_values
        from .cloud_intent import GeminiIntentTransport
        from .intent_provider import StructuredIntentProvider
        secret = os.environ.get("GEMINI_API_KEY")
        if not secret:
            secret = dotenv_values(project / "finagent_final/.env").get("GEMINI_API_KEY")
        transport = GeminiIntentTransport(secret, model=cloud_model, receipt_directory=output / "cloud_receipts",
                                          max_calls=100 - previous_calls, min_interval_seconds=6.5, max_attempts=2, max_wall_seconds=90)
        provider = StructuredIntentProvider(transport, enabled=True, model=cloud_model, max_attempts=1, timeout_seconds=60)
    guard = DevelopmentAccessGuard(project, allowed, gold_path)
    guard.install()
    implementation_hashes = {str(p.relative_to(ROOT)): digest(p)
                             for p in sorted((ROOT / "src").rglob("*.py"))}
    write_json(output / "input_snapshot.json", {
        "dataset": dataset, "questions_sha256": question_sha, "facts_sha256": receipt["fact_sha256"],
        "source_document_id": context["source_document_id"], "implementation_hashes": implementation_hashes,
        "resume_intents_from": str(resume_intents) if resume_intents else None,
        "saved_intents_revalidated": len(cached_rows), "saved_intent_input_hashes": cached_hashes,
        "previous_network_attempts": previous_calls, "network_attempts_total_budget": 100,
        "gold_reads": 0, "classification": "PRE_PREDICTION_INPUT_SNAPSHOT_NO_GOLD"})
    specs, intent_rows = {}, []
    if provider:
        from .models import QuerySpec
        for question in questions:
            if question["qa_id"] in cached_rows:
                from .models import QuerySpec
                row = cached_rows[question["qa_id"]]
                specs[question["qa_id"]] = QuerySpec.from_dict(row["query_spec"])
                intent_rows.append(row)
                write_json(output / ("intent_" + question["qa_id"] + ".json"), row)
                continue
            started = time.perf_counter()
            try:
                spec = provider.propose(question["question"])
                failure = None
                failure_reason = None
            except (ValueError, RuntimeError) as exc:
                spec = QuerySpec("lookup", (), question=question["question"],
                                 clarification_reasons=("CLOUD_INTENT_VALIDATION_FAILED",))
                failure = type(exc).__name__
                failure_reason = transport._redact(str(exc.__cause__ or exc))[:2000]
            specs[question["qa_id"]] = spec
            intent_rows.append({"qa_id": question["qa_id"], "query_spec": spec.to_dict(),
                                "error_type": failure, "failure_reason": failure_reason,
                                "latency_seconds": time.perf_counter() - started})
            write_json(output / ("intent_" + question["qa_id"] + ".json"), intent_rows[-1])
        write_jsonl(output / "intent_proposals.jsonl", intent_rows)
    pending = []
    for budget in budgets:
        engine = Copilot(facts, candidate_budget=budget)
        rows = []
        start = time.perf_counter()
        for question in questions:
            result = engine.answer(question["question"], specs.get(question["qa_id"]))
            rows.append({"qa_id": question["qa_id"], **result})
        path = output / f"predictions_k{budget}.jsonl"
        write_jsonl(path, rows)
        pending.append((budget, rows, path, time.perf_counter() - start))
    prediction_lock = {"PREDICTIONS_LOCKED": True, "experiment_role": context["config"]["role"],
                       "dataset": dataset, "source_document_id": context["source_document_id"],
                       "questions_sha256": question_sha, "facts_sha256": receipt["fact_sha256"],
                       "budgets_preregistered_for_this_run": list(budgets), "budget_selected": False,
                       "implementation_hashes": implementation_hashes,
                       "predictions": [{"budget": budget, "path": str(path), "sha256": digest(path), "qa_count": len(rows)}
                                       for budget, rows, path, elapsed in pending], "gold_reads_before_lock": 0}
    write_json(output / "prediction_lock.json", prediction_lock)
    if any(digest(row["path"]) != row["sha256"] for row in prediction_lock["predictions"]):
        raise ValueError("prediction lock integrity failure")
    if any(digest(ROOT / name) != value for name, value in implementation_hashes.items()):
        raise ValueError("implementation changed during prediction stage")
    if any(digest(path) != value for path, value in cached_hashes.items()):
        raise ValueError("saved intent input changed during new prediction stage")
    guard.predictions_locked = True
    if digest(gold_path) != context["config"]["gold_sha256"]:
        raise ValueError("original Gold hash drift")
    gold = read_jsonl(gold_path)
    registry = read_jsonl(context["sources"]["registry"])
    reports = []
    for budget, rows, path, elapsed in pending:
        report = evaluate_development(rows, gold, registry)
        report.update(candidate_budget=budget, runtime_seconds=elapsed, predictions_sha256=digest(path))
        write_json(output / f"evaluation_k{budget}.json", report)
        reports.append({k: report[k] for k in ("candidate_budget", "runtime_seconds", "qa_count", "answer_count",
                                               "coverage", "strict_canonical_selective_accuracy",
                                               "strict_canonical_accuracy_all_questions")})
    summary = {"dataset": dataset, "dataset_role": context["config"]["role"], "budgets": reports,
               "v1_integrity": integrity, "gold_sha256": digest(gold_path), "gold_modified": False,
               "gold_reads_before_prediction_lock": guard.gold_reads_before_lock, "gemini_calls": transport.calls if transport else 0,
               "intent_model": cloud_model, "llm_answer_generation_calls": 0,
               "resumed_saved_intents": len(cached_rows), "previous_network_attempts": previous_calls,
               "total_network_attempts_this_intent_set": previous_calls + (transport.calls if transport else 0),
               "resume_intent_attempt": str(resume_intents) if resume_intents else None,
               "live_bge_embeddings_executed": False, "retrieval_mode": "BM25_TYPED_FACT_TABLE_FUSION",
               "heldout_v11_claimed": False, "production_release_approved": False,
               "timestamp": datetime.now(timezone.utc).isoformat()}
    write_json(output / "summary.json", summary)
    write_json(output / "access_log.json", {"events": guard.events, "gold_reads_before_lock": guard.gold_reads_before_lock})
    return summary
