"""Aggregate locked DEV measurements without changing predictions or scoring."""

from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
from finagent_v11.storage import digest, read_json, write_json


def report():
    cloud = OWN / "runs/metadata_queryspec_matched_r1"
    local = OWN / "runs/metadata_queryspec_local_r1"
    output = OWN / "runs/metadata_queryspec_results_r1"
    summaries = [read_json(root / "evaluation/summary.json") for root in (cloud, local)]
    results = [row for summary in summaries for row in summary["results"]]
    if len(results) != 42 or any(row["qa_count"] != 50 for row in results):
        raise ValueError("incomplete matched evaluations")
    output.mkdir(exist_ok=False)
    primary = [row for row in results if row["candidate_budget"] == 40]
    write_json(output / "summary.json", {
        "status": "METADATA_QUERYSPEC_DEV_MEASURED_NOT_PRODUCTION_ACCEPTED",
        "primary_budget": 40, "results_all_budgets": results,
        "source_summaries": {str(root / "evaluation/summary.json"): digest(root / "evaluation/summary.json")
                             for root in (cloud, local)},
        "protocol_sha256": digest(OWN / "configs/benchmark_protocol_v2_r1.json"),
        "gold_modified": False, "predictions_rerun": False, "fpt_content_reads": 0,
        "production_release_approved": False, "timestamp": datetime.now(timezone.utc).isoformat()})
    labels = {"baseline_saved": "Baseline đã khóa", "engine_only": "Chỉ engine mới",
              "metadata_only": "Metadata mới + intent cũ", "queryspec_only": "Cloud QuerySpec mới + facts cũ",
              "combined": "Metadata + cloud QuerySpec mới", "local_queryspec_only": "Local QuerySpec mới + facts cũ",
              "local_combined": "Metadata + local QuerySpec mới"}
    lines = ["# Kết Quả Metadata Và QuerySpec v1.1", "",
             "Đã đo thực tế trên cùng 50 QA SAWACO và 50 QA ACB; ACB/SAWACO là DEV đã xem.",
             "Cùng protocol v2-r1 và cùng evaluator cho mọi nhánh. K40 là primary được đăng ký trước chấm.",
             "Không chọn budget theo Gold, không sửa Gold, không dùng Gemini làm answer generator/judge.", "",
             "## Kết Quả Chính", "",
             "Numeric đúng là **giá trị/đơn vị/kỳ theo contract, canonical source, renderer và relation nếu có** được xác minh.",
             "Không phải chỉ citation đúng. Narrative/mixed-text/quan hệ thiếu Gold contract vẫn cần semantic review; chưa có overall semantic accuracy hoàn chỉnh.", "",
             "| Dataset | Nhánh | Coverage | Numeric đúng / 50 | Numeric đúng / đã trả lời numeric | Calculation strict | Candidate đủ evidence / 50 |",
             "|---|---|---:|---:|---:|---:|---:|"]
    for row in primary:
        counts = row["counts"]
        correct = counts.get("numeric_answers_correct", 0)
        answered_numeric = counts.get("answered_supported_numeric_qa", 0)
        lines.append(f"| {row['dataset']} | {labels[row['arm']]} | {row['answer_count']}/50 ({row['coverage']:.0%}) | "
                     f"{correct}/50 ({correct / 50:.0%}) | {correct}/{answered_numeric} | "
                     f"{counts.get('strict_calculation_match', 0)}/{counts.get('calculation_qa', 0)} | "
                     f"{row['canonical_candidate_coverage_qa']}/50 |")
    lines += ["", "## Metadata Nguồn", "",
              "Các catalog mới được rebuild source-only, không đọc questions/Gold/predictions. Field-level witness IDs resolve; raw values, coordinates, grounding và source hashes giữ nguyên.",
              "Số fact có thể thay đổi vì rules nhận header/đơn vị/số có ngữ nghĩa rõ hơn; không phải sửa source cell.", "",
              "| Dataset | Facts cũ → mới | Facts đủ metadata, không risk | Kỳ xác định | Unit xác định |",
              "|---|---:|---:|---:|---:|"]
    for name, directory in (("ACB", "ingestion_acb_metadata_r1"), ("SAWACO", "ingestion_sawaco_metadata_r1"), ("HPG", "ingestion_hpg_metadata_r1")):
        profile = read_json(OWN / "runs" / directory / "source_profile.json")
        lines.append(f"| {name} | {profile['previous_fact_count']} → {profile['fact_count']} | "
                     f"{profile['complete_metadata_without_risk_flags']} | {profile['period_known']} | {profile['unit_known']} |")
    lines += ["", "HPG chưa có Gold human-reviewed nên không đo accuracy. Thiếu/mâu thuẫn nguồn tiếp tục unknown, không tự gán kỳ hoặc đơn vị để tăng coverage.",
              "", "## Cloud Runtime", "",
              "| Dataset | Network attempts | HTTP 200 | HTTP 503 | Không HTTP status | Intent qua validation | p50 / p95 giây |",
              "|---|---:|---:|---:|---:|---:|---:|"]
    for dataset in ("sawaco_dev", "acb_dev2"):
        runtime = read_json(cloud / dataset / "runtime.json")
        lock = read_json(cloud / dataset / "prediction_lock.json")
        statuses = runtime["http_status_counts"]
        lines.append(f"| {dataset} | {runtime['network_attempts']} | {statuses.get('200', 0)} | {statuses.get('503', 0)} | "
                     f"{statuses.get('None', 0)} | {lock['validated_intents']}/50 | {runtime['intent_p50_seconds']:.2f} / {runtime['intent_p95_seconds']:.2f} |")
    lines += ["", "Cloud intent mới và baseline intent là các lần gọi khác nhau; khác biệt gồm prompt/validator và biến thiên API/model. Không gán mọi chênh lệch cho metadata/QuerySpec.",
              "SAWACO cloud có sự cố 503/timeout nặng. Nhánh local đăng ký thêm trước Gold cho mọi câu, không phải fallback chọn từng câu.",
              "ACB bị ngắt runtime: giữ 40 intent cũ byte-exact; request 41 timeout được giữ failure không hỏi lại; chỉ gọi 42–50. Unknown latency của request bị ngắt không được bịa.",
              "Latency cloud không đại diện latency toàn API copilot; engine timing riêng có trong prediction lock. Không tính tiền khi chưa đăng ký billing tier.",
              "", "## Các Nút Chặn Còn Lại", ""]
    for dataset in ("sawaco_dev", "acb_dev2"):
        path = local / "evaluation" / f"{dataset}_local_combined_k40.json"
        evaluation = read_json(path)
        reasons = Counter(reason for row in evaluation["per_question"] if not row["answered"] for reason in row.get("reasons", []))
        lines.append(f"### {dataset}: bản kết hợp local")
        lines.append("")
        for reason, count in reasons.most_common(10):
            lines.append(f"- `{reason}`: {count} QA.")
        lines.append("")
    lines += ["## Kết Luận Và Giới Hạn", "",
              "- Đây là benchmark DEV có ablation, không phải bằng chứng generalization trên tài liệu mới. FPT vẫn chưa đọc nội dung.",
              "- Không promote candidate vào service hoặc production trong task này. UI/service cũ không tự đổi catalog/rules theo benchmark.",
              "- Full-answer semantic accuracy chưa hoàn tất; không gọi numeric selective accuracy là độ đúng toàn bộ hệ thống.",
              "- Legacy SAWACO thiếu một số unit/period annotations: evaluator ghi canonical ID anchoring thay vì tự bổ sung Gold. Calculation giữ mẫu số đủ 12/7.",
              "- Actual evaluation có adapter I/O canonical-context để tránh quét PDF aliases ngoài allowlist; tất cả pinned inference code/expected hashes/predictions giữ nguyên.",
              "- Guard local không phải OS sandbox, còn thiếu một số socket entry points như sendmsg. Log zero network phản ánh closed program flow, không chứng minh chống mã độc.",
              "- Chi tiết mọi K10/20/40 nằm ở summary.json; không chọn K tốt nhất sau chấm rồi gọi là kết quả held-out."]
    (output / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"report": str(output / "report.md"), "primary_result_sets": len(primary), "all_result_sets": len(results)}, ensure_ascii=False))


if __name__ == "__main__":
    report()
