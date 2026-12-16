"""Source-curation proposals only; never apply metadata or alter typed facts."""

from datetime import datetime, timezone
from pathlib import Path
import sys

OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
from finagent_v11.storage import digest, read_json, read_jsonl, write_json, verify_v1_integrity


def propose():
    project = OWN.parent
    output = OWN / "runs/ingestion_hpg_v1"
    receipt = read_json(output / "facts_manifest.json")
    for item in receipt["sources"].values():
        if digest(item["path"]) != item["sha256"]:
            raise ValueError("HPG source hash drift")
    if digest(output / "facts.jsonl") != receipt["fact_sha256"]:
        raise ValueError("HPG typed fact hash drift")
    registry = {record["source_unit_id"]: record for record in read_jsonl(receipt["sources"]["registry"]["path"])}
    doc_id = receipt["source_document_id"]
    def citation(source_id, quote=None):
        record = registry[source_id]
        quote = record["text"] if quote is None else quote
        if record["source_document_id"] != doc_id or quote not in record["text"]:
            raise ValueError("Noncanonical source quote")
        return {"source_document_id": doc_id, "source_unit_id": source_id, "page": record["page"],
                "block_id": record["block_id"], "cell_id": record["cell_id"], "table": record["table"],
                "exact_quote": quote, "grounding": record["grounding"]}
    comparative_balance = "Số liệu so sánh Bảng Cân đối kế toán riêng giữa niên độ và các thuyết minh tương ứng là số liệu của\nbáo cáo tài chính riêng cho năm tài chính kết thúc ngày 31 tháng 12 năm 2024 đã được kiểm toán."
    comparative_duration = "Số liệu so sánh trên Báo cáo kết quả hoạt động kinh doanh riêng giữa niên độ, Báo cáo lưu chuyển tiền\ntệ riêng giữa niên độ và các thuyết minh tương ứng là số liệu của báo cáo tài chính riêng giữa niên độ cho\nkỳ hoạt động 6 tháng kết thúc ngày 30 tháng 6 năm 2024 đã được soát xét."
    presentation_unit = "Báo cáo tài chính riêng giữa niên độ kèm theo được trình bày bằng Đồng Việt Nam (VND), theo nguyên\ntắc giá gốc và phù hợp với chuẩn mực kế toán, chế độ kế toán doanh nghiệp Việt Nam và các quy định\npháp lý có liên quan đến việc lập và trình bày báo cáo tài chính giữa niên độ."
    fiscal_calendar = "Kỳ kế toán năm của Công ty bắt đầu từ ngày 01 tháng 01 và kết thúc vào ngày 31 tháng 12."
    configs = [
        ("table-1", 7, "text-35", "table_cell-19", "table_cell-24", "table_cell-25", "instant"),
        ("table-2", 8, "text-39", "table_cell-259", "table_cell-264", "table_cell-265", "instant"),
        ("table-3", 9, "text-43", "table_cell-397", "table_cell-402", "table_cell-403", "duration"),
        ("table-4", 10, "text-47", "table_cell-503", "table_cell-507", "table_cell-508", "duration"),
        ("table-5", 11, "text-52", "table_cell-637", "table_cell-636", "table_cell-637", "duration"),
    ]
    proposals = []
    for table_id, page, caption, unit, current, previous, kind in configs:
        for source_id in (unit, current, previous):
            record = registry[source_id]
            if record["page"] != page or record["table"]["table_id"] != table_id:
                raise ValueError("Header citation table/page drift")
        if registry[caption]["page"] != page:
            raise ValueError("Caption citation page drift")
        proposals.append({
            "proposal_id": "HPG_SOURCE_METADATA_" + table_id.upper().replace("-", "_"),
            "status": "PENDING_HUMAN_APPROVAL", "applied": False, "target_table_id": table_id, "page": page,
            "metadata_scope": "TABLE_STATEMENT_CONTEXT_NOT_UNCONDITIONAL_FACT_OVERRIDE",
            "statement_kind": kind, "scope": "separate", "native_unit": "VND", "unit_scale_conversion": False,
            "current_column": {"source_cell_id": current, "column_index": registry[current]["table"]["col"],
                               "header_text": registry[current]["text"], "period_end": "2025-06-30",
                               "period_start": None if kind == "instant" else "2025-01-01"},
            "comparative_column": {"source_cell_id": previous, "column_index": registry[previous]["table"]["col"],
                                   "header_text": registry[previous]["text"],
                                   "period_end": "2024-12-31" if kind == "instant" else "2024-06-30",
                                   "period_start": None if kind == "instant" else "2024-01-01"},
            "evidence": [citation(caption), citation(unit), citation(current), citation(previous),
                         citation("text-70", comparative_balance if kind == "instant" else comparative_duration),
                         citation("text-70", presentation_unit), citation("text-70", fiscal_calendar)],
            "row_level_temporal_semantics_required": True,
            "notes": ["Kỳ được đề xuất từ caption và thuyết minh so sánh explicit, không tự gán từ nhãn đầu/cuối kỳ.",
                      "01/01 của duration là suy luận calendar từ kỳ 6 tháng kết thúc 30/06 và lịch năm đã nêu; cần human xác nhận.",
                      "Dòng tiền đầu/cuối kỳ và số dư thời điểm cần temporal semantics riêng; không ép tất cả row thành duration.",
                      "Unit declaration của toàn bảng phải xét vị trí trang; không tự cho một currency mention trong prose làm unit.",
                      "Inline %, cổ phiếu hoặc unit explicit riêng của từng cell không được bị VND table context overwrite."]})
    renders = []
    for relative in ("pdf_review/render_receipt.json", "pdf_review_context/render_receipt.json"):
        render = read_json(output / relative)
        if render["pdf_sha256"] != receipt["sources"]["pdf"]["sha256"]:
            raise ValueError("Reviewed PDF identity drift")
        for artifact in render["artifacts"]:
            if digest(artifact["path"]) != artifact["sha256"]:
                raise ValueError("Reviewed page render drift")
            renders.append(artifact)
    record = {"status": "PENDING_HUMAN_APPROVAL_NOT_APPLIED", "classification": "SOURCE_GROUNDED_METADATA_CURATION_PROPOSAL",
              "dataset": "hpg_dev3", "source_document_id": doc_id, "timestamp": datetime.now(timezone.utc).isoformat(),
              "pdf_sha256": receipt["sources"]["pdf"]["sha256"], "source_registry_sha256": receipt["sources"]["registry"]["sha256"],
              "facts_sha256_unchanged": receipt["fact_sha256"], "fact_rules_modified": False,
              "proposal_count": len(proposals), "proposals": proposals, "full_pdf_pages_visually_inspected": renders,
              "gold_reads": 0, "gemini_calls": 0, "qa_authored": False, "predictions_executed": False,
              "fpt_content_reads": 0, "global_parser_quality_accepted": False,
              "v1_integrity_after": verify_v1_integrity(project)}
    write_json(output / "metadata_review_proposals_hpg.json", record)
    if digest(output / "facts.jsonl") != receipt["fact_sha256"]:
        raise ValueError("Facts unexpectedly changed")
    print("PENDING_HUMAN_APPROVAL_NOT_APPLIED: 5 source-context proposals; facts unchanged.")


if __name__ == "__main__":
    propose()
