"""Publish measured R2 results without changing predictions or choosing an arm."""

import argparse
import math
from pathlib import Path
import sys

OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
from finagent_v11.storage import digest, read_json, write_json


def percent(value):
    return "chưa đo" if value is None else f"{100 * value:.1f}%"


def publish(attempt):
    attempt = Path(attempt).resolve()
    if attempt.parent != OWN / "runs" or not attempt.name.startswith(("capability_r2", "capability_r3")):
        raise ValueError("unregistered report output boundary")
    summary_path = attempt / "evaluation/summary.json"
    summary = read_json(summary_path)
    lock = read_json(attempt / "prediction_lock.json")
    if lock.get("PREDICTIONS_LOCKED") is not True or not summary["global_lock_verified_before_gold"]:
        raise ValueError("no measured locked experiment to publish")
    rows = summary["results"]
    lines = ["# Kết Quả " + summary.get("policy", {}).get("revision", "capability_r2").replace("_", " ").title(), "",
             "`DEV_MEASURED_NOT_PRODUCTION_ACCEPTED`", "",
             "SAWACO và ACB là DEV đã được phân tích, không phải test độc lập của v1.1. "
             "FPT chưa mở nội dung. K40 và primary arm `combined_hybrid` được đăng ký trước khi chấm.", "",
             "## Numeric Theo Cùng Protocol V2", "",
             "| Tập | Nhánh | Tỷ lệ trả lời | Numeric strict / toàn bộ QA | Numeric strict / numeric QA | Calculation strict | Candidate complete / toàn bộ QA | Trích đoạn chờ review |",
             "|---|---|---:|---:|---:|---:|---:|---:|"]
    for item in rows:
        if "strict_v2" not in item:
            continue
        strict, common = item["strict_v2"], item["common"]
        counts = strict["counts"]
        lines.append(f"| {item['dataset']} | {item['arm']} | {percent(strict['coverage'])} | "
                     f"{counts['numeric_answers_correct']}/{strict['qa_count']} | "
                     f"{counts['numeric_answers_correct']}/{counts['supported_numeric_qa']} | "
                     f"{counts['strict_calculation_match']}/"
                     f"{counts['calculation_qa']} | {strict['canonical_candidate_coverage_qa']}/{strict['qa_count']} | "
                     f"{common['source_excerpt_draft_count']} |")
    lines += ["", "Numeric strict yêu cầu value, canonical source, native unit, period theo annotation Gold, "
              "renderer và calculation operands. Giới hạn annotation legacy về unit/kỳ vẫn theo protocol V2, "
              "không diễn giải thành kiểm tra metadata explicit đầy đủ. Abstention vẫn nằm trong mẫu số toàn bộ QA. "
              "Source excerpt không được tính là answer/numeric accuracy. Tỷ lệ trả lời không phải độ chính xác.", "",
              "## Baseline V1 Đầy Đủ", "",
              "Baseline `frozen_v1_recorded` là kết quả lưu đã khóa của raw hybrid + atomic + "
              "selector/E1 + production verbalizer; KHÔNG phải prototype R1 và KHÔNG phải "
              "fresh rerun. Prose gốc giữ nguyên; không bổ sung metadata thiếu từ Gold hay catalog mới.", "",
              "Protocol V2 đòi exact renderer riêng của v1.1, nên không ép prose v1 thành format mới "
              "để tính một con số answer accuracy giả. Rubric chung bên dưới chỉ so sánh structured "
              "backend claims (value/source/operation/result); KHÔNG chứng minh final answer đúng ngữ nghĩa. "
              "Cột claims độc lập với status trả lời. Cột kết hợp còn yêu cầu đã trả lời và final citations đầy đủ. "
              "Các claims có value/source đúng nhưng thiếu hoặc sai unit/kỳ không được coi là strict metadata PASS.", "",
              "| Tập | Nhánh | Claims value/source đúng / toàn bộ QA | Đã trả lời + claims + final evidence / toàn bộ QA | Structured calculation | Claims đúng + unit/kỳ explicit khớp |",
              "|---|---|---:|---:|---:|---:|"]
    for item in rows:
        common = item["common"]
        counts = common["counts"]
        lines.append(f"| {item['dataset']} | {item['arm']} | {counts.get('structured_numeric_claims_correct', 0)}/{common['qa_count']} | "
                     f"{counts.get('answered_evidence_supported_structured_numeric_claims_correct', 0)}/{common['qa_count']} | "
                     f"{counts.get('structured_calculation_correct', 0)}/{counts.get('all_gold_calculation_traces', 0)} | "
                     f"{counts.get('strict_explicit_metadata_structured_claims_correct', 0)} |")
    lines += ["", "Số ở cột metadata là count, không phải tỷ lệ accuracy trên một mẫu số đã loại câu khó. "
              "Chi tiết explicit support và actual missing metadata nằm trong `common.denominators`, "
              "`common.counts` và per-question evaluation. Không điền metadata actual từ Gold; "
              "không mine số từ prose; không LLM judge. Structured calculation kiểm operation, operands, "
              "result và actual arithmetic; không xác minh riêng prediction formula string hay full trace semantics.", ""]
    runtime_items = [item for item in lock.get("predictions", []) if item.get("runtime_path")]
    if runtime_items:
        lines += ["## Runtime Offline", "",
                  "| Tập | Nhánh | Tổng build + batch trả lời (giây) | Warm answer p50 (ms) | Warm answer p95 (ms) |",
                  "|---|---|---:|---:|---:|"]
        for item in runtime_items:
            path = Path(item["runtime_path"]).resolve()
            if path.parent != attempt / item["dataset"] or digest(path) != item["runtime_sha256"]:
                raise ValueError("locked runtime receipt drift")
            runtime = read_json(path)
            values = sorted(runtime["per_question_answer_seconds"])
            if not values:
                raise ValueError("missing measured runtime latencies")
            p50 = values[math.ceil(.5 * len(values)) - 1] * 1000
            p95 = values[math.ceil(.95 * len(values)) - 1] * 1000
            lines.append(f"| {item['dataset']} | {item['arm']} | {runtime['elapsed_seconds_including_build']:.2f} | {p50:.2f} | {p95:.2f} |")
        lines += ["", "Warm answer latency dùng embeddings của batch câu hỏi đã chuẩn bị trong run; "
                  "KHÔNG phải end-to-end latency của một request mới. Tổng build gồm chi phí tạo corpus/query "
                  "embeddings trong nhánh, và nhánh hybrid đầu còn gồm model load. Mỗi runtime JSON giữ "
                  "latencies, package versions và model/source hashes. Lần đo mới có 0 network/Gemini calls; "
                  "chi phí điện/phần cứng và cloud production chưa đo. Không tái gọi baseline v1 để lấy latency.", ""]
    historical_path = attempt / "evaluation/historical_numeric_atom_report.json"
    if historical_path.exists():
        historical = read_json(historical_path)
        lines += ["## Diagnostic Theo Hàm Numeric Của Notebook", "",
                  "Dùng nguyên hàm `numeric_gold_match` frozen, trên cùng supported-numeric subset V2 "
                  "cho mọi nhánh. Đây chỉ là numeric-atoms diagnostic, KHÔNG kiểm source/unit/kỳ, "
                  "có thể match số không liên quan trong prose, không thay numeric strict hoặc semantic accuracy.", "",
                  "| Tập | Nhánh | Numeric atoms match / numeric QA |",
                  "|---|---|---:|"]
        for item in historical["results"]:
            lines.append(f"| {item['dataset']} | {item['arm']} | {item['numeric_atom_match_count']}/{item['supported_numeric_qa']} |")
        lines += ["", "Mẫu số chung này không được gọi là mẫu số historical gốc của notebook. "
                  "Prose baseline giữ nguyên; source excerpts không tính answered. "
                  "Chi tiết và pre-Gold plan nằm trong diagnostic JSON cùng thư mục evaluation.", ""]
    lines += ["## Giới Hạn Và Quyết Định", "",
              "- Chưa có full semantic answer accuracy chung cho prose v1 và narrative v1.1; "
              "cần independent review, không thay bằng điểm từ cùng LLM.",
              "- Narrative mới chỉ là trích đoạn nguyên văn có provenance, status "
              "`SOURCE_EXCERPT_FOR_REVIEW`, không phải verbalizer production đã hoàn thiện.",
              "- Benchmark mới offline, không gọi Gemini, không báo cloud latency/cost là 0 cho "
              "một production pipeline có LLM. Cloud 503 vẫn là hạng mục vận hành riêng chưa được giải quyết bởi run này.",
              "- Corpus và query embeddings được tạo live bằng BGE-M3 trong hybrid arm; "
              "typed-fact/table fusion là composition mới v1.1, không gọi historical exact.",
              "- V1, Gold, run cũ và expected frozen hashes không sửa. Không promote catalog/source vào service.",
              "- Chưa freeze v1.1, chưa mở FPT. Cần thông qua DEV quality review trước khi "
              "chọn candidate, preregister release thresholds và freeze để test độc lập.", "",
              "## Thứ Tự Tiếp Theo", "",
              "1. Review lỗi còn lại theo từng tầng: QuerySpec, metadata, candidates, binding, calculation và answer.",
              "2. Bổ sung grounded answer/narrative contract và independent semantic grading; "
              "giữ source excerpts là draft riêng.",
              "3. Đo end-to-end latency/API stability/cost và chốt ngưỡng chất lượng trước test mới.",
              "4. Chỉ khi DEV đủ điều kiện mới freeze v1.1 và mở FPT; sau đó shadow copilot có reviewer, "
              "không tự động phát hành con số.", "",
              f"Summary SHA-256: `{digest(summary_path)}`", ""]
    with (attempt / "report.md").open("x", encoding="utf-8", newline="\n") as stream:
        stream.write("\n".join(lines))
    receipt = {"status": "DEV_MEASURED_NOT_PRODUCTION_ACCEPTED", "summary_sha256": digest(summary_path),
               "report_sha256": digest(attempt / "report.md"), "primary_arm": "combined_hybrid",
               "posthoc_arm_selection": False, "production_release_approved": False,
               "fpt_content_reads": 0, "full_semantic_accuracy_proven": False}
    write_json(attempt / "report_manifest.json", receipt)
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("attempt", type=Path)
    args = parser.parse_args()
    print(publish(args.attempt))
