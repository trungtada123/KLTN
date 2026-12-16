"""Post-lock DEV error taxonomy; never changes or reruns a prediction."""

import argparse
from collections import Counter
from pathlib import Path
import sys

OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
from finagent_v11.engine import metric_matches, binding_blockers
from finagent_v11.experiments import load_catalog
from finagent_v11.models import QuerySpec
from finagent_v11.retrieval import compatible_metadata
from finagent_v11.storage import digest, read_json, read_jsonl, write_json


def diagnose(attempt):
    attempt = Path(attempt).resolve()
    if attempt.parent != OWN / "runs" or not attempt.name.startswith("capability_r3"):
        raise ValueError("unregistered diagnostic boundary")
    lock = read_json(attempt / "prediction_lock.json")
    if lock.get("PREDICTIONS_LOCKED") is not True or (attempt / "failure.json").exists():
        raise ValueError("cannot diagnose an incomplete prediction attempt")
    items = [item for item in lock["predictions"] if item["arm"] == "combined_hybrid"]
    results = []
    for item in items:
        if digest(item["path"]) != item["sha256"]:
            raise ValueError("locked prediction drift")
        facts, _ = load_catalog(item["facts_path"])
        counts, reason_counts, rows = Counter(), Counter(), []
        for prediction in read_jsonl(item["path"]):
            spec = QuerySpec.from_dict(prediction["query_spec"])
            status = prediction["status"]
            reason_counts.update(prediction.get("reasons", []))
            operands = []
            for operand in spec.operands:
                exact = [fact for fact in facts if metric_matches(fact, operand)]
                metadata = [fact for fact in exact if compatible_metadata(fact, operand)]
                ready = [fact for fact in metadata if not binding_blockers(fact, operand)]
                candidate_ids = {record["fact_id"] for record in prediction.get("retrieval", {}).get(
                    operand.role, {}).get("candidates", [])}
                in_window = [fact for fact in ready if fact.fact_id in candidate_ids]
                stage = ("METRIC_OR_TABLE_HINT_NOT_RESOLVED" if not exact else
                         "QUERY_SOURCE_METADATA_MISMATCH" if not metadata else
                         "SOURCE_METADATA_OR_GROUNDING_BLOCKED" if not ready else
                         "AMBIGUOUS_VERIFIED_BINDING" if len(ready) > 1 else
                         "VERIFIED_FACT_OUTSIDE_CANDIDATE_BUDGET" if not in_window else "BINDING_READY")
                blockers = Counter(reason for fact in metadata for reason in binding_blockers(fact, operand))
                operands.append({"role": operand.role, "metric": operand.metric, "stage": stage,
                                 "metric_table_match_count": len(exact), "metadata_compatible_count": len(metadata),
                                 "verified_count": len(ready), "verified_in_candidates": len(in_window),
                                 "blockers": dict(blockers)})
                counts[stage] += 1
            rows.append({"qa_id": prediction["qa_id"], "status": status,
                         "clarification_reasons": list(spec.clarification_reasons), "operands": operands})
        results.append({"dataset": item["dataset"], "arm": item["arm"],
                        "operand_stage_counts_not_qa_counts": dict(counts), "reason_counts": dict(reason_counts),
                        "per_question": rows})
    report = {"classification": "POST_LOCK_SOURCE_DIAGNOSTIC_NOT_A_NEW_PREDICTION_OR_GOLD_SCORE",
              "results": results, "gold_content_reads": 0, "predictions_rerun": False,
              "rules_modified": False, "fpt_content_reads": 0, "new_model_calls": 0}
    write_json(attempt / "evaluation/binding_diagnostic.json", report)
    lines = ["# Diagnostic Binding Sau Khóa Predictions", "",
             "Phân tích source/catalog và QuerySpec đã khóa, không rerun hay sửa rules. "
             "Các count bên dưới là operands, không phải số câu hỏi hay answer accuracy.", ""]
    for result in results:
        lines += ["## " + result["dataset"], "", "| Tầng | Số operands |", "|---|---:|"]
        lines += [f"| {stage} | {count} |" for stage, count in result["operand_stage_counts_not_qa_counts"].items()]
        lines.append("")
    lines += ["Metric/table hint không resolve không có nghĩa tài liệu thiếu bằng chứng. "
              "Nó có thể là tên chỉ tiêu câu hỏi khác leaf label/hierarchy hoặc parser chưa tách hết ngữ cảnh. "
              "Không dùng diagnostic này để nới substring matching hoặc sửa Gold. "
              "Revision tiếp theo cần metric linking có hierarchy và xác minh nguồn, đăng ký run mới.", ""]
    with (attempt / "evaluation/binding_diagnostic.md").open("x", encoding="utf-8", newline="\n") as stream:
        stream.write("\n".join(lines))
    return {item["dataset"]: item["operand_stage_counts_not_qa_counts"] for item in results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("attempt", type=Path)
    args = parser.parse_args()
    print(diagnose(args.attempt))
