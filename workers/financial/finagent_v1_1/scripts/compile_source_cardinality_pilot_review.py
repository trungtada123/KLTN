"""Append-only compilation of provisional reviews; never calls a model."""

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import evaluate_source_cardinality_pilot as evaluator
import run_source_cardinality_pilot as controller
from finagent_v11.storage import digest, read_json, read_jsonl, write_json, write_jsonl


def merge_notes(packets, batches):
    notes = [note for batch in batches for note in batch]
    evaluator.validate_annotations(packets, notes)
    evaluator.require(all(note.get("review_classification") == "MODEL_ASSISTED_PROVISIONAL"
        for note in notes), "no implicit human review acceptance")
    index = {note["review_id"]: note for note in notes}
    return [index[packet["review_id"]] for packet in packets]


def factual_summary(notes, arms):
    result = {}
    for arm in arms:
        rows = [note for note in notes if note["arm"] == arm]
        evaluator.require(len(rows) == 8, "full denominator required")
        result[arm] = {
            "questions": 8,
            "factual_content_correct": sum(row["content_correct"] is True for row in rows),
            "correct_fully_supported": sum(row["verdict"] == "CORRECT_SUPPORTED" for row in rows),
            "wrong_factual_assertions": sum(row["wrong_assertion"] is True for row in rows),
            "verdict_counts": dict(Counter(row["verdict"] for row in rows)),
            "by_dataset": {dataset: {
                "questions": len(subset := [row for row in rows if row["dataset"] == dataset]),
                "factual_content_correct": sum(row["content_correct"] is True for row in subset),
                "correct_fully_supported": sum(row["verdict"] == "CORRECT_SUPPORTED" for row in subset),
                "wrong_factual_assertions": sum(row["wrong_assertion"] is True for row in subset)}
                for dataset in sorted({row["dataset"] for row in rows})}}
    return {"status": "MODEL_ASSISTED_PROVISIONAL_HUMAN_REVIEW_PENDING", "per_arm": result,
        "factual_correct_is_not_full_prompt_support": True, "human_accepted": False,
        "generalization_accuracy": None, "production_release_approved": False}


def escaped(value):
    return str(value).replace("|", "\\|").replace("\n", "<br>")


def review_source(value):
    path = Path(value)
    path = (controller.OWN / path).resolve() if not path.is_absolute() else path.resolve()
    evaluator.require(path.is_relative_to(controller.OWN / "runs")
        and not evaluator.backend_measure.sensitive_path(path), "allowed DEV review file required")
    return path


def review_markdown(packets, notes):
    indexed = {row["review_id"]: row for row in notes}
    groups = {}
    for packet in packets:
        groups.setdefault((packet["dataset"], packet["qa_id"]), []).append(packet)
    lines = ["# Đối chiếu 8 câu DEV × 4 nhánh", "",
        "Đánh giá hỗ trợ bởi mô hình, chưa phải human acceptance. Mẫu chẩn đoán được chọn trước API; "
        "không đại diện accuracy toàn bộ tập. Cột nhận xét chỉ dùng evidence thực sự có trong prompt.", "",
        "S1 lịch sử dùng tối đa 5 atomic evidence. RAW là nhánh chẩn đoán mới dùng nguyên raw Top5 C1. "
        "Hai nhánh S2 dùng exact ablation answer-only, không phải production cell18.", ""]
    for (dataset, qa_id), rows in groups.items():
        lines.extend(["## " + dataset + " / " + qa_id, "", rows[0]["question"], "",
            "| Nhánh | Đáp án thực tế | Kết luận tạm thời | Nhận xét |",
            "|---|---|---|---|"])
        for packet in rows:
            note = indexed[packet["review_id"]]
            lines.append("| " + " | ".join(escaped(value) for value in (
                packet["arm"], packet["answer_text"], note["verdict"], note["rationale"])) + " |")
        lines.extend(["", "Gold chỉ được mở sau khi khóa đủ 32 outcomes: "
            + str(rows[0]["gold_reference_after_lock"]["gold_answer"]), ""])
    return "\n".join(lines) + "\n"


def compile_reviews(generation, sources, output):
    generation, output = controller.boundary(generation), controller.boundary(output)
    evaluator.require(not output.exists(), "new review output directory required")
    verified = controller.verify_generation_lock(generation)
    directory = generation / "evaluation"
    manifest = read_json(directory / "report_manifest.json")
    for relative, pin in manifest["files"].items():
        path = (directory / relative).resolve()
        evaluator.require(not Path(relative).is_absolute() and path.is_relative_to(directory)
            and digest(path) == pin["sha256"] and path.stat().st_size == pin["size_bytes"],
            "sealed evaluation artifact drift")
    addendum_path = directory / "schema_compatibility_addendum.json"
    addendum = read_json(addendum_path)
    evaluator.require(addendum["generation_lock_sha256"] == digest(generation / "prediction_lock.json")
        and addendum["original_evaluator_sha256"] == digest(evaluator.__file__)
        and addendum["addendum_source_sha256"] == digest(Path(__file__).with_name(
            "evaluate_source_cardinality_pilot_addendum.py")), "evaluation compatibility source drift")
    source_paths = [review_source(source) for source in sources]
    evaluator.require(len(source_paths) == len(set(source_paths)) == 2, "two distinct review sources required")
    source_pins = {str(path): digest(path) for path in source_paths}
    packets = read_jsonl(directory / "review_packets.jsonl")
    notes = merge_notes(packets, [read_jsonl(path) for path in source_paths])
    summary = factual_summary(notes, verified["preregistration"]["arms"])
    evaluator.require(all(digest(path) == source_pins[str(path)] for path in source_paths), "review source mutation")
    output.mkdir(parents=True)
    combined = output / "review_notes.jsonl"
    write_jsonl(combined, notes)
    official = evaluator.compile_saved_review(generation, combined)
    write_json(output / "summary.json", summary)
    with (output / "review_table.md").open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(review_markdown(packets, notes))
    evidence_paths = [directory / "report_manifest.json", addendum_path,
        directory / "model_assisted_review/manifest.json", Path(evaluator.__file__),
        Path(__file__), Path(__file__).with_name("evaluate_source_cardinality_pilot_addendum.py"),
        controller.OWN / "tests/test_compile_source_cardinality_pilot_review.py",
        controller.OWN / "tests/test_evaluate_source_cardinality_pilot_addendum.py",
        generation.parent / (generation.name + ".evaluate.stderr.log"),
        generation.parent / (generation.name + ".evaluate_addendum.stdout.log"),
        generation.parent / (generation.name + ".evaluate_addendum.stderr.log")]
    write_json(output / "compilation_manifest.json", {
        "timestamp": evaluator.now(), "generation_lock_sha256": digest(generation / "prediction_lock.json"),
        "review_source_pins": source_pins,
        "evaluation_recovery_and_compiler_pins": {str(path): digest(path) for path in evidence_paths},
        "output_files": evaluator.backend_measure.artifact_pins(output),
        "original_compiler_status": official["status"],
        "post_lock_schema_addendum_registered_after_first_gold_read": True,
        "self_reference": False, "gemini_calls": 0, "prediction_rewrites": 0,
        "human_accepted": False, "production_release_approved": False})
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--generation", required=True)
    parser.add_argument("--reviews", nargs=2, required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    print(json.dumps(compile_reviews(args.generation, args.reviews, args.output), ensure_ascii=False, indent=2))
