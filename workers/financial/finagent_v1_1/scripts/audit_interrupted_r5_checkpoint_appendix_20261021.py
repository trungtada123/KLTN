"""Verify remaining source-code pins and persisted runtime metadata only."""

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path


ROOT = Path("/mnt/d/experiments")
AUDIT = ROOT / "finagent_v1_1/runs/capability_r5_interrupted_audit_20261021_a"


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def main():
    seal_path = AUDIT / "checkpoint_seal.json"
    seal_hash = digest(seal_path)
    seal = load(seal_path)
    attempt = Path(seal["source_attempt"])
    old_checks = load(AUDIT / "pin_verification.json")
    checks = []
    code_root = ROOT / "finagent_final/src/finagent/evaluation"
    for row in old_checks:
        if row["status"] == "PASS":
            continue
        path = Path(row["path"]).resolve()
        assert path.is_relative_to(code_root)
        assert path.suffix in {".py", ".md"} or path == code_root / "source_lineage.json"
        actual = digest(path)
        checks.append({"path": str(path), "expected": row["expected"], "actual": actual,
                       "status": "PASS" if actual == row["expected"] else "DRIFT",
                       "classification": "SOURCE_CODE_HASH_ONLY_NOT_EVALUATION_OUTPUT"})
    runtime = {}
    for dataset in ("sawaco_dev", "acb_dev2"):
        runtime[dataset] = {}
        for path in sorted((attempt / dataset).glob("*_runtime.json")):
            row = load(path)
            runtime[dataset][path.name] = {
                "sha256": digest(path),
                **{key: row.get(key) for key in ("typed_build_seconds", "answer_seconds",
                    "shared_intents_and_narrative_are_separate", "gold_content_reads",
                    "semantic_answer_accuracy", "status_counts")}}
    inventory_valid = all((attempt / name).stat().st_size == item["size_bytes"]
                          and digest(attempt / name) == item["sha256"]
                          for name, item in seal["artifacts"].items())
    assert inventory_valid
    assert all(row["status"] == "PASS" for row in checks)
    assert digest(seal_path) == seal_hash
    report = {
        "status": "CHECKPOINT_INTEGRITY_APPENDIX_NOT_INFERENCE_PASS",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "checkpoint_seal_path": str(seal_path), "checkpoint_seal_sha256": seal_hash,
        "source_attempt_file_count": len(seal["artifacts"]),
        "source_inventory_reverified_unchanged": inventory_valid,
        "earlier_skip_reason": "Conservative path filter skipped evaluation implementation source files, not evaluation data.",
        "additional_source_code_pin_checks": checks,
        "combined_pin_status_counts": {"PASS": sum(row["status"] == "PASS" for row in old_checks)
                                            + sum(row["status"] == "PASS" for row in checks)},
        "combined_pin_count": len(old_checks),
        "persisted_runtime_metadata": runtime,
        "source_runtime_metadata_not_recovered_execution_log": True,
        "gold_content_reads": 0, "fpt_content_reads": 0, "hpg_content_reads": 0,
        "provider_answer_semantics_analyzed": False, "api_calls": 0,
        "source_attempt_modified": False,
        "warnings": ["Complete source guard access log was not persisted before interruption.",
                     "Persisted gold_content_reads=0 is an observed declaration, not proof of missing historical events.",
                     "This seal was created after interruption; it is not a pre-interruption hash-at-write log."]}
    output = AUDIT / "implementation_runtime_appendix.json"
    assert not output.exists()
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    text = """# Kiem tra checkpoint R5 bi gian doan

Audit nay chi kiem tra integrity, khong cham dap an va khong tao prediction lock.

- Snapshot hien tai: 1.173 files; seal duoc tao sau gian doan, khong phai event log lich su.
- 459 implementation/dependency pins da rehash; khong drift. 11 pin code evaluation duoc kiem tra hash o appendix, khong doc evaluation outputs hay Gold.
- 410 logical request receipts: 405 COMPLETE_PENDING_VALIDATION va 5 EXACT_REQUEST_CACHE_HIT.
- 437 network receipts: 405 HTTP 200, 30 HTTP 429, 2 HTTP 500.
- Request 411 chi co call 437 / attempt 1 / HTTP 429; khong co terminal request receipt. Khong retry request nay khi resume va khong sua original.
- SAWACO: 5 aggregate arm files, moi file 50 QA unique va dung thu tu questions inference.
- ACB: r4_control 15 checkpoints; witness_only 14; query_only 14; metadata_only va combined chua co checkpoint. Chua co aggregate ACB.
- Shared QuerySpec R4/R5 da co 50 record moi tap; narrative 10 record moi tap. Khong thay loi/bo outcome de cai thien diem.
- Runtime artifact SAWACO cua 5 arms co gold_content_reads=0; day la persisted declaration, khong thay the complete source guard access log bi thieu.

Resume phai dung thu muc moi, pin seal va giu ngan sach tong 437 + new calls <= 1200. Chi sau khi du 12 result sets va joint lock moi duoc cham R5. Chua co bang diem R5 hop le.
"""
    markdown = AUDIT / "checkpoint_integrity_report.md"
    assert not markdown.exists()
    markdown.write_text(text, encoding="utf-8")
    registry = AUDIT / "appendix_hash_registry.json"
    assert not registry.exists()
    registry.write_text(json.dumps({"self_reference": False, "artifacts": {
        path.name: {"sha256": digest(path), "size_bytes": path.stat().st_size}
        for path in (output, markdown, Path(__file__))}}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": report["status"], "all_pin_checks_passed":
        report["combined_pin_status_counts"]["PASS"] == report["combined_pin_count"],
        "pin_count": report["combined_pin_count"], "source_inventory_reverified_unchanged": inventory_valid,
        "appendix_sha256": digest(output), "seal_sha256": seal_hash,
        "runtime_metadata": runtime}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
