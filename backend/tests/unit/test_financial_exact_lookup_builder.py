import pytest
from app.integrations.financial_report_selection import fold
from scripts.build_financial_exact_lookup import _balance_scope, _relative_period


@pytest.mark.parametrize(
    ("reason", "source", "page", "allowed"),
    [
        ("CURRENT_END_COLUMN_PLUS_OWNED_STATEMENT_DATE", "heading", 7, True),
        ("CURRENT_END_COLUMN_PLUS_OWNED_STATEMENT_DATE", "nearby", 7, False),
        ("CURRENT_END_COLUMN_PLUS_OWNED_STATEMENT_DATE", "heading", 6, False),
        ("EXPLICIT_SOURCE_INSTANT", "heading", 7, False),
    ],
)
def test_relative_period_requires_own_current_end_statement_proof(reason, source, page, allowed):
    period = {
        "reason": reason,
        "witnesses": [{"kind": "LOCAL_REPORT_TITLE", "source_unit_id": source, "page": page}],
    }
    result = _relative_period(
        {}, {"page": 7}, {}, {}, {"source_id": "heading"}, None, lambda *_: period
    )
    assert result is (period if allowed else None)


@pytest.mark.parametrize(
    ("quote", "scope"),
    [
        ("BÁO CÁO TÌNH HÌNH TÀI CHÍNH HỢP NHẤT", "consolidated"),
        ("Bảng cân đối kế toán giữa niên độ riêng", "separate"),
        ("Báo cáo tình hình tài chính (tiếp theo)", None),
        ("Thuyết minh báo cáo tình hình tài chính hợp nhất", None),
    ],
)
def test_balance_scope_requires_its_own_explicit_report_heading(quote, scope):
    assert _balance_scope({"quote": quote, "scope": None}, fold) == scope
