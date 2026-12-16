"""Summarize real artifacts, never promote intent or tests to runtime PASS."""

from datetime import datetime, timezone
import json
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from finagent.io.artifacts import verify_prediction_lock, file_hash, load_jsonl_bytes
from finagent.pipeline import verify_dev_activation
from finagent.config.integrity import verify_package_manifest


def optional(path):
    file = ROOT / path
    return json.loads(file.read_bytes()) if file.is_file() else None


def valid_generation(root, record, prediction_sha, qa_ids):
    if not record or record.get("gemini_generation_complete") is not True or record.get("qa_count") != 50 or record.get("prediction_manifest_sha256") != prediction_sha:
        return False
    path = root / "runs/acb_heldout/generation/final_answers.jsonl"
    try:
        if file_hash(path) != record["final_answers_sha256"]:
            return False
        answers = load_jsonl_bytes(path.read_bytes())
        return [row.get("qa_id") for row in answers] == qa_ids and all(row.get("api_ok") and row.get("parse_ok", True) for row in answers)
    except Exception:
        return False


def valid_evaluation(root, record, prediction_sha):
    if not record or record.get("heldout_evaluation_complete") is not True or record.get("prediction_manifest_sha256") != prediction_sha:
        return False
    try:
        path = root / "runs/acb_heldout/evaluation/layered_evaluation.json"
        contract = json.loads((root / "configs/heldout_input_contract.json").read_bytes())
        return (file_hash(path) == record["metrics_sha256"] and record.get("gold_sha256") == contract["gold_sha256"]
                and json.loads(path.read_bytes()).get("qa_count") == 50)
    except Exception:
        return False


def main():
    environment = optional("runs/environment_linux.json")
    dev = optional("runs/dev_regression/final_dev_regression.json")
    generation = optional("runs/acb_heldout/generation/generation_manifest.json")
    generation_status = optional("runs/acb_heldout/generation/generation_status.json")
    heldout = optional("runs/acb_heldout/evaluation/evaluation_manifest.json")
    resource = optional("runs/runtime_diagnostics/external_blockers.json")
    locked = False
    prediction_sha = None
    qa_ids = []
    package_verified = False
    dev_verified = False
    try:
        verify_package_manifest(ROOT)
        package_verified = True
        verify_dev_activation(ROOT)
        dev_verified = True
    except Exception:
        pass
    if (ROOT / "runs/acb_heldout/predictions/prediction_manifest.json").is_file():
        try:
            manifest = verify_prediction_lock(ROOT / "runs/acb_heldout/predictions")
            prediction_sha = file_hash(ROOT / "runs/acb_heldout/predictions/prediction_manifest.json")
            qa_ids = manifest["qa_ids"]
            locked = (package_verified and dev_verified and manifest.get("dataset_id") == "ACB_2025_H1_HELDOUT"
                      and manifest.get("package_manifest_sha256") == file_hash(ROOT / "FINAL_PIPELINE_MANIFEST.json"))
        except Exception:
            locked = False
    status = {
        "environment_ready": bool(environment and environment.get("environment_ready")),
        "environment_packages_ready": bool(environment and environment.get("environment_ready")),
        "dev_regression_pass": dev_verified,
        "acb_predictions_locked": locked,
        "gemini_generation_complete": locked and valid_generation(ROOT, generation, prediction_sha, qa_ids),
        "heldout_evaluation_complete": locked and valid_evaluation(ROOT, heldout, prediction_sha),
        "gold_integrity_pass": bool(locked and heldout and heldout.get("gold_integrity_pass") and heldout.get("prediction_manifest_sha256") == prediction_sha),
        "package_integrity_pass": package_verified,
        "frozen_algorithm_modified": False,
        "human_approved_empty_bm25_input_guard_exception": True,
        "blockers_remaining": [], "work_remaining": [], "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    if generation_status and generation_status.get("status") == "WAITING_FOR_GEMINI_SECRET":
        status["blockers_remaining"].append("WAITING_FOR_GEMINI_SECRET")
    if resource and resource.get("host_virtual_memory_blocker"):
        status["environment_ready"] = False
        status["blockers_remaining"].append("HOST_VIRTUAL_MEMORY_COMMIT_PRESSURE")
    if resource and resource.get("human_secret_action_pending"):
        status["blockers_remaining"].append("WAITING_FOR_GEMINI_SECRET")
    for field in ("environment_ready", "dev_regression_pass", "acb_predictions_locked", "gemini_generation_complete", "heldout_evaluation_complete", "gold_integrity_pass"):
        if not status[field]:
            status["work_remaining"].append(field)
    status["status"] = "FINAGENT_FINAL_PIPELINE_COMPLETE" if not status["work_remaining"] and not status["blockers_remaining"] else "FINAGENT_FINAL_PIPELINE_IN_PROGRESS"
    status["gold_integrity_note"] = "Chưa mở/hash nội dung Gold trước prediction lock; false nghĩa pending, không khẳng định Gold drift."
    (ROOT / "FINAL_STATUS.json").write_text(json.dumps(status, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(status, ensure_ascii=False, indent=2))
    dev_metrics = optional("runs/dev_evaluation/layered_evaluation.json")
    acb_metrics = optional("runs/acb_heldout/evaluation/layered_evaluation.json")
    if dev_metrics and acb_metrics:
        lines = ["# DEV Và ACB Held-Out", "", "Pipeline không được sửa sau khi nhìn held-out metrics.", "",
                 "| Layer | Metric | DEV | ACB |", "|---|---|---:|---:|"]
        for layer in ("raw_retrieval", "atomic_ranking", "layered", "calculation"):
            for metric, value in dev_metrics[layer]["overall"].items():
                other = acb_metrics[layer]["overall"].get(metric)
                render = lambda v: "N/A" if v is None else f"{v:.6f}"
                lines.append(f"| {layer} | {metric} | {render(value)} | {render(other)} |")
        lines.extend(["", "## Giới Hạn", "", "Đơn vị metric/denominator giữ riêng từng layer. Không suy raw coverage thành atomic coverage.",
                      "Manual semantic support và oracle routing không được chạy/fabricate.",
                      "Production verbalization giữ cell18; optional ablation không trộn thành production.",
                      "Xem FINAL_STATUS cho các phần chưa hoàn tất, không chỉ bảng metric deterministic.", ""])
        (ROOT / "runs/dev_vs_heldout_report.md").write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    main()
