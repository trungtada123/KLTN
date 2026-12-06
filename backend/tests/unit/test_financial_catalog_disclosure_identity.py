import json

import pytest
from scripts.build_financial_catalog import _check_disclosed_identity
from scripts.financial_source_preparation import PreparationError


@pytest.mark.parametrize(("company", "heading", "page", "scope", "accepted"), [
    ("Công ty cổ phần Sao Mai", "Báo cáo tài chính riêng quý III năm 2026", 1, "separate", True),
    ("Công ty cổ phần Sao Mai", "Báo cáo tài chính công ty mẹ quý III năm 2026", 2, "parent", True),
    ("Công ty cổ phần Sao Mai", "Báo cáo tài chính công ty mẹ quý III năm 2026", 2,
     "separate", False),
    ("Công ty cổ phần Sao Mai", "Báo cáo tài chính riêng quý III năm 2026", 1, "parent", False),
    ("Công ty cổ phần Sao Việt", "Báo cáo tài chính riêng quý III năm 2026", 1, "separate", False),
    ("Công ty cổ phần Sao Mai", "Báo cáo tài chính riêng quý IV năm 2026", 1, "separate", False),
    ("Công ty cổ phần Sao Mai", "Báo cáo tài chính riêng quý III năm 2025", 1, "separate", False),
    ("Công ty cổ phần Sao Mai", "Báo cáo tài chính hợp nhất quý III năm 2026", 1,
     "separate", False),
    ("Công ty cổ phần Sao Mai", "Báo cáo tài chính quý III năm 2026", 1, "separate", False),
    ("Công ty cổ phần Sao Mai", "Báo cáo tài chính riêng quý III năm 2026", 8, "separate", False),
    ("", "", 1, "separate", False),
])
def test_prepared_cafef_pages_corroborate_the_filing_before_publication(
    tmp_path, company, heading, page, scope, accepted,
):
    registry = tmp_path / "source_registry.jsonl"
    registry.write_text("\n".join(json.dumps(row) for row in [
        {"page": 1, "source_type": "text", "text": "CÔNG BỐ THÔNG TIN"},
        {"page": page, "source_type": "text", "text": company},
        {"page": page, "source_type": "text", "text": heading},
    ]), encoding="utf-8")
    disclosure = {
        "source": "cafef", "verification_method": "cafef_disclosure",
        "company_name": "Công ty cổ phần Sao Mai", "report_scope": scope,
        "fiscal_year": 2026, "fiscal_quarter": 3, "report_frequency": "quarterly",
    }

    if accepted:
        _check_disclosed_identity(disclosure, registry)
    else:
        with pytest.raises(PreparationError) as failure:
            _check_disclosed_identity(disclosure, registry)
        assert failure.value.status == "PREPARATION_REVIEW"
        assert failure.value.code == "CAFEF_PDF_IDENTITY_UNCONFIRMED"


def test_pdf_verified_catalog_entry_does_not_need_disclosure_corroboration(tmp_path):
    _check_disclosed_identity({"source": "cafef", "verification_method": "local_ocr"},
                              tmp_path / "unavailable.jsonl")
