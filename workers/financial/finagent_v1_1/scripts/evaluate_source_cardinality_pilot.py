"""Post-lock diagnostics and source review packets for the small DEV pilot."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import importlib
import json
from pathlib import Path
import sys
import tempfile
from types import ModuleType

OWN = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
(OWN / ".runtime_cache").mkdir(exist_ok=True)
sys.pycache_prefix = tempfile.mkdtemp(prefix="pilot_evaluation_", dir=OWN / ".runtime_cache")
sys.path.insert(0, str(OWN / "scripts"))
sys.path.insert(0, str(OWN / "src"))

import measure_source_row_description as backend_measure
import run_source_row_verbalization as sealed
from finagent_v11.storage import digest, read_json, read_jsonl, write_json, write_jsonl

VERDICTS = {"CORRECT_SUPPORTED", "PARTIAL", "INCORRECT", "ABSTAINED", "API_FAILURE",
            "PARSE_FAILURE", "EMPTY", "NEEDS_HUMAN_REVIEW"}
ANSWER_METRIC_RELATIVE = "src/finagent/evaluation/answer.py"
RULE_VERSION = "SOURCE_CARDINALITY_PILOT_POSTLOCK_DIAGNOSTICS_V1"


def require(condition, message):
    if not condition:
        raise ValueError("PILOT_EVALUATION: " + message)


def now():
    return datetime.now(timezone.utc).isoformat()


def identity(row):
    return row.get("dataset"), row.get("qa_id"), row.get("arm")


def validate_matrix(items, selection, arms, run_order=None):
    require(isinstance(selection, list) and len(selection) == 8, "eight selected questions required")
    require(isinstance(arms, (tuple, list)) and len(arms) == len(set(arms)) == 4, "four distinct arms required")
    pairs = [(row.get("dataset"), row.get("qa_id")) for row in selection]
    require(len(set(pairs)) == 8 and len({p[0] for p in pairs}) == 2, "selection identity mismatch")
    require(all(sum(p[0] == d for p in pairs) == 4 for d in {p[0] for p in pairs}), "balanced datasets required")
    require(all(isinstance(row.get("question"), str) and row["question"].strip()
                and isinstance(row.get("qa_id"), str) and row["qa_id"] for row in selection), "invalid question")
    expected = {(d, q, arm) for d, q in pairs for arm in arms}
    require(isinstance(items, list) and len(items) == 32, "complete 32-outcome barrier required")
    ids = [identity(row) for row in items]
    require(len(set(ids)) == 32 and set(ids) == expected, "missing/duplicate pilot outcome")
    questions = {(row["dataset"], row["qa_id"]): row["question"] for row in selection}
    require(all(row.get("question") == questions[row["dataset"], row["qa_id"]] for row in items), "question mutation")
    if run_order is not None:
        require(ids == [identity(row) for row in run_order], "generation order changed")


def historical_answer(row):
    value = row.get("historical_output")
    require(isinstance(value, dict), "historical output missing")
    require(isinstance(value.get("answer_text", ""), str), "answer text must remain a string")
    return value


def classify(row, is_abstention):
    result = historical_answer(row)
    terminal = str(row.get("terminal_status") or "").upper()
    if terminal in {"API_FAILURE", "PARSE_FAILURE", "EMPTY", "ABSTAINED"}:
        return terminal
    if result.get("api_ok") is not True:
        return "API_FAILURE"
    text = result.get("answer_text", "")
    if not text.strip():
        return "EMPTY"
    return "ABSTAINED" if is_abstention(text) else "ANSWERED"


def provided_context(prompt):
    text = prompt.get("user_prompt")
    require(isinstance(text, str) and isinstance(prompt.get("system_prompt"), str), "exact prompt missing")
    marker = "RAG EVIDENCE TOP-5:\n"
    if marker in text:
        payload = json.loads(text.split(marker, 1)[1])
        require(isinstance(payload, list) and len(payload) == 5, "S1/raw provided evidence must have five items")
        return {"format": "RAG_EVIDENCE_TOP5", "payload": payload}
    marker = "STRUCTURED ANSWER PLAN:\n"
    require(text.startswith(marker), "unknown user prompt contract")
    payload = json.loads(text[len(marker):])
    require(isinstance(payload, dict) and isinstance(payload.get("allowed_evidence"), list), "S2 provided plan schema")
    return {"format": "STRUCTURED_ANSWER_PLAN", "payload": payload}


def provided_ids(context):
    payload = context["payload"]
    rows = payload if isinstance(payload, list) else payload["allowed_evidence"]
    require(all(isinstance(row, dict) for row in rows), "provided evidence item schema")
    values = [row.get("evidence_id") or row.get("chunk_id") or row.get("candidate_id") for row in rows]
    require(all(isinstance(value, str) and value for value in values), "provided evidence ID missing")
    return values


def review_packet(row, prompt, gold, registry, chunks, metric):
    require(identity(row) == identity(prompt), "prompt/outcome identity mismatch")
    context = provided_context(prompt)
    identifiers = provided_ids(context)
    registry_index = {}
    for source in registry:
        for field in ("source_unit_id", "cell_id", "block_id", "id"):
            if source.get(field):
                registry_index.setdefault(source[field], []).append(source)
    chunk_index = {chunk["chunk_id"]: chunk for chunk in chunks}
    witnesses = []
    for identifier in identifiers:
        witnesses.append({"provided_id": identifier,
            "canonical_registry_rows": registry_index.get(identifier, []),
            "canonical_raw_chunk": chunk_index.get(identifier),
            "role": "SOURCE_REFERENCE_FOR_ACTUAL_PROVIDED_ID_NOT_ADDED_TO_MODEL_INPUT"})
    answer = historical_answer(row)
    text = answer.get("answer_text", "")
    review_id = hashlib.sha256((RULE_VERSION + ":" + ":".join(identity(row))).encode("utf-8")).hexdigest()[:20]
    return {"review_id": review_id, "dataset": row["dataset"], "qa_id": row["qa_id"], "arm": row["arm"],
        "question": row["question"], "answer_text": text, "terminal_class": classify(row, metric.is_abstention),
        "historical_output": answer, "generation_receipt": row,
        "actual_system_prompt": prompt["system_prompt"], "actual_user_prompt": prompt["user_prompt"],
        "actual_provided_context": context, "provided_source_witnesses": witnesses,
        "gold_reference_after_lock": gold,
        "gold_reference_is_not_model_input": True, "gold_reference_must_not_be_used_to_invent_prompt_support": True,
        "model_emitted_used_evidence_labels": None,
        "citation_contract": "ANSWER_ONLY_NO_USED_EVIDENCE_LABELS_ASSERTED",
        "numeric_atom_diagnostic": metric.numeric_gold_match(text, gold.get("gold_answer", "")),
        "token_f1_diagnostic": metric.token_f1(text, gold.get("gold_answer", "")),
        "semantic_verdict": None, "human_verdict": None, "model_assisted_verdict": None,
        "review_status": "PENDING_SOURCE_SEMANTIC_REVIEW", "production_release_approved": False}


def diagnostic_summary(packets, arms):
    result = {}
    for arm in arms:
        rows = [row for row in packets if row["arm"] == arm]
        require(len(rows) == 8, "full per-arm denominator required")
        atoms = [row["numeric_atom_diagnostic"] for row in rows if row["numeric_atom_diagnostic"] is not None]
        counts = Counter(row["terminal_class"] for row in rows)
        result[arm] = {"questions": 8, "terminal_counts": dict(counts),
            "answered_count": counts["ANSWERED"], "answer_coverage": counts["ANSWERED"] / 8,
            "numeric_atom_matches": sum(value is True for value in atoms), "numeric_atom_denominator": len(atoms),
            "numeric_match_is_not_semantic_accuracy": True, "correct_source_period_unit_answers": None,
            "semantic_accuracy": None, "wrong_assertions": None, "narrative_semantic_accuracy": None,
            "human_review_complete": False}
    return {"status": "PILOT_DIAGNOSTICS_COMPLETE_SEMANTIC_REVIEW_PENDING", "qa_outcomes": 32,
        "per_arm": result, "model_assisted_semantic_accuracy": None, "human_semantic_accuracy": None,
        "small_dev_diagnostic_not_generalization_measure": True, "production_release_approved": False}


def validate_annotations(packets, annotations):
    require(isinstance(annotations, list) and len(annotations) == len(packets) == 32, "32 annotations required")
    by_id = {row["review_id"]: row for row in packets}
    require(len(by_id) == 32 and len({row.get("review_id") for row in annotations}) == 32,
            "duplicate annotation or packet")
    require({row.get("review_id") for row in annotations} == set(by_id), "annotation coverage mismatch")
    for note in annotations:
        packet = by_id[note["review_id"]]
        require(note.get("verdict") in VERDICTS and note.get("human_verdict") is None, "annotation verdict/schema")
        require(all(note.get(k) == packet[k] for k in ("dataset", "qa_id", "arm")), "annotation identity mutation")
        require(isinstance(note.get("rationale"), str) and note["rationale"].strip(), "review rationale required")
        for key in ("content_correct", "provided_support", "period_unit_scope_correct", "wrong_assertion"):
            require(note.get(key) is None or type(note[key]) is bool, "review boolean schema")
        quotes = note.get("actual_provided_witness_quotes")
        require(isinstance(quotes, list) and all(isinstance(q, str) and q.strip()
                and q in packet["actual_user_prompt"] for q in quotes), "witness quote absent from actual prompt")
        if note["verdict"] == "CORRECT_SUPPORTED":
            require(packet["terminal_class"] == "ANSWERED" and bool(quotes)
                and all(note.get(k) is True for k in ("content_correct", "provided_support", "period_unit_scope_correct"))
                and note.get("wrong_assertion") is False, "supported verdict lacks required checks")
        if note.get("wrong_assertion") is True:
            require(packet["terminal_class"] == "ANSWERED" and bool(quotes), "wrong-assertion classification requires an answer and source")
        if packet["terminal_class"] in {"API_FAILURE", "PARSE_FAILURE", "EMPTY", "ABSTAINED"}:
            require(note["verdict"] == packet["terminal_class"], "terminal failures/abstention must remain in denominator")
    return by_id


def compile_review(packets, annotations, arms):
    validate_annotations(packets, annotations)
    summaries = {}
    for arm in arms:
        rows = [row for row in annotations if row["arm"] == arm]
        require(len(rows) == 8, "annotation arm denominator")
        counts = Counter(row["verdict"] for row in rows)
        summaries[arm] = {"questions": 8, "verdict_counts": dict(counts),
            "correct_supported": counts["CORRECT_SUPPORTED"],
            "model_assisted_provisional_supported_accuracy": counts["CORRECT_SUPPORTED"] / 8,
            "model_assisted_wrong_assertions": sum(row.get("wrong_assertion") is True for row in rows),
            "pending_human_review": 8, "human_semantic_accuracy": None}
    return {"status": "MODEL_ASSISTED_PROVISIONAL_HUMAN_REVIEW_PENDING", "per_arm": summaries,
        "human_verdict": None, "human_accepted": False, "production_release_approved": False,
        "wrong_assertions_are_not_calibrated_confidence": True,
        "small_diagnostic_sample_not_full_dataset_accuracy": True}


def evaluate(generation, output=None):
    controller = importlib.import_module("run_source_cardinality_pilot")
    generation = controller.boundary(generation)
    dest = Path(output).resolve() if output else generation / "evaluation"
    require(dest == generation / "evaluation" and not dest.exists(), "new append-only generation/evaluation output required")
    verified = controller.verify_generation_lock(generation)
    prereg, lock, items = verified["preregistration"], verified["lock"], verified["items"]
    selection = verified["selection"]
    arms = prereg["arms"]
    validate_matrix(items, selection, arms, prereg.get("run_order"))
    prompts = verified["prompts"]
    prompt_by_identity = {identity(prompt): prompt for prompt in prompts}
    require(len(prompts) == len(prompt_by_identity) == 32
        and set(prompt_by_identity) == {identity(row) for row in items}, "prompt matrix mismatch")
    require(prereg["implementation_pins"].get(str(Path(__file__).resolve())) == digest(Path(__file__)),
            "evaluator must be pinned before API generation")
    backend = sealed.load_locked_backend()
    metric_path = backend["frozen_root"] / ANSWER_METRIC_RELATIVE
    require(digest(metric_path) == backend["frozen_pins"][ANSWER_METRIC_RELATIVE], "frozen numeric metric source drift")
    golds = [context["gold_path"] for context in backend["datasets"].values()]
    allowed = set(backend["inputs"]) | set(backend["implementation_pins"])
    allowed |= set(prereg["input_pins"]) | set(prereg["implementation_pins"])
    allowed |= {str(path.resolve()) for path in generation.rglob("*") if path.is_file() and not path.is_relative_to(dest)}
    guard = backend_measure.stage_guard(OWN.parent, generation, allowed, golds=golds)
    guard.install()
    try:
        metric = ModuleType("pilot_exact_frozen_answer_metric")
        metric.__file__ = str(metric_path)
        exec(compile(metric_path.read_bytes(), str(metric_path), "exec"), vars(metric))
        references, source_context = {}, {}
        for dataset, context in backend["datasets"].items():
            require(digest(context["gold_path"]) == context["gold_sha256"], "Gold hash drift")
            gold_rows = read_jsonl(context["gold_path"])
            require(len(gold_rows) == 50 and len({r["id"] for r in gold_rows}) == 50, "Gold identity/count drift")
            references[dataset] = {r["id"]: r for r in gold_rows}
            _, chunks, registry, _ = backend_measure.source_data(context)
            source_context[dataset] = chunks, registry
        packets = []
        for row in items:
            prompt = prompt_by_identity[identity(row)]
            gold = references[row["dataset"]][row["qa_id"]]
            require(gold["question"] == row["question"], "Gold/source question mismatch")
            chunks, registry = source_context[row["dataset"]]
            packets.append(review_packet(row, prompt, gold, registry, chunks, metric))
        summary = diagnostic_summary(packets, arms)
        backend_measure.verify_pins(prereg["input_pins"], guard)
        backend_measure.verify_pins(prereg["implementation_pins"], guard)
        backend_measure.verify_pins(backend["inputs"], guard)
        for context in backend["datasets"].values():
            require(digest(context["gold_path"]) == context["gold_sha256"], "Gold mutation")
        require(not guard.denied and guard.gold_content_reads > 0, "post-lock source access audit failed")
        dest.mkdir()
        write_jsonl(dest / "review_packets.jsonl", packets)
        write_json(dest / "diagnostics.json", summary)
        write_json(dest / "access_log.json", {"timestamp": now(), "generation_lock_verified_before_gold": True,
            "gold_content_reads_after_lock": guard.gold_content_reads, "gold_reads_before_lock": 0,
            "network_calls": 0, "gemini_calls": 0, "prediction_rewrites": 0,
            "events": guard.events, "denied_events": guard.denied,
            "prior_dev_gold_exposure": True})
        write_json(dest / "report_manifest.json", {"rule_version": RULE_VERSION, "timestamp": now(),
            "generation_lock_sha256": digest(generation / "prediction_lock.json"),
            "metric_source_sha256": digest(metric_path), "files": backend_measure.artifact_pins(dest),
            "self_reference": False, "semantic_review_complete": False, "production_release_approved": False})
        return summary
    finally:
        guard.active = False


def compile_saved_review(generation, annotations):
    controller = importlib.import_module("run_source_cardinality_pilot")
    generation = controller.boundary(generation)
    verified = controller.verify_generation_lock(generation)
    dest = generation / "evaluation"
    manifest = read_json(dest / "report_manifest.json")
    for relative, pin in manifest["files"].items():
        path = (dest / relative).resolve()
        require(not Path(relative).is_absolute() and path.is_relative_to(dest)
            and digest(path) == pin["sha256"] and path.stat().st_size == pin["size_bytes"], "evaluation packet drift")
    annotation_path = Path(annotations).resolve()
    require(annotation_path.is_relative_to(OWN / "runs") and not backend_measure.sensitive_path(annotation_path),
            "annotation path must be an allowed DEV run artifact")
    before = digest(annotation_path)
    packets = read_jsonl(dest / "review_packets.jsonl")
    notes = read_jsonl(annotation_path)
    summary = compile_review(packets, notes, verified["preregistration"]["arms"])
    target = dest / "model_assisted_review"
    require(not target.exists() and digest(annotation_path) == before, "new immutable review addendum required")
    target.mkdir()
    write_jsonl(target / "annotations.jsonl", notes)
    write_json(target / "summary.json", summary)
    write_json(target / "manifest.json", {"timestamp": now(),
        "annotation_source_path": str(annotation_path), "annotation_source_sha256": before,
        "review_packets_sha256": digest(dest / "review_packets.jsonl"),
        "generation_lock_sha256": digest(generation / "prediction_lock.json"),
        "files": backend_measure.artifact_pins(target), "self_reference": False,
        "human_acceptance": False, "no_model_or_gold_calls_in_compiler": True})
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--generation", required=True)
    parser.add_argument("--output")
    parser.add_argument("--annotations")
    args = parser.parse_args()
    require(not (args.annotations and args.output), "review compiler does not accept a new evaluation output")
    result = compile_saved_review(args.generation, args.annotations) if args.annotations else evaluate(args.generation, args.output)
    print(json.dumps(result, ensure_ascii=False, indent=2))
