"""Company-independent names for concepts; not source availability or answers.

Callers may attach these aliases to a verified source candidate. The existence
of an alias alone cannot establish that a report contains the requested row.
"""

FINANCIAL_PROFIT_ALIASES = {
    "gross_profit": ("lợi nhuận gộp", "lãi gộp"),
    "pretax_profit": (
        "lợi nhuận trước thuế",
        "lợi nhuận kế toán trước thuế",
        "tổng lợi nhuận kế toán trước thuế",
        "lãi trước thuế",
    ),
    "aftertax_profit": (
        "lợi nhuận sau thuế",
        "lợi nhuận sau thuế thu nhập doanh nghiệp",
        "lợi nhuận sau thuế TNDN",
        "lãi sau thuế",
    ),
    "profit_attributable_to_parent_shareholders": (
        "lợi nhuận sau thuế của cổ đông công ty mẹ",
        "lợi nhuận sau thuế thu nhập doanh nghiệp của cổ đông công ty mẹ",
        "lợi nhuận sau thuế thuộc về cổ đông công ty mẹ",
        "lãi sau thuế của cổ đông công ty mẹ",
    ),
    "profit_attributable_to_noncontrolling_interests": (
        "lợi nhuận sau thuế của cổ đông không kiểm soát",
        "lợi nhuận/(lỗ) sau thuế của cổ đông không kiểm soát",
        "lợi nhuận (lỗ) sau thuế của cổ đông không kiểm soát",
        "lãi sau thuế của cổ đông không kiểm soát",
    ),
}

FINANCIAL_METRIC_ALIASES = {
    **FINANCIAL_PROFIT_ALIASES,
    "net_revenue": ("doanh thu thuần", "doanh thu thuần bán hàng và cung cấp dịch vụ"),
    "inventory": ("inventories", "hàng tồn kho", "tổng hàng tồn kho"),
    "fixed_assets": ("tài sản cố định", "tổng tài sản cố định"),
    "current_liabilities": ("short_term_liabilities", "nợ phải trả ngắn hạn", "nợ ngắn hạn"),
    "customer_deposits": (
        "tiền gửi của khách hàng", "tiền gửi khách hàng", "tiền khách hàng gửi vào",
    ),
    "selling_expenses": ("selling_costs", "chi phí bán hàng"),
    "cost_of_goods_sold": ("cogs", "giá vốn", "giá vốn hàng bán", "chi phí hàng bán"),
    "loan_receivables": ("các khoản cho vay", "khoản cho vay"),
    "customer_loan_loss_allowance": (
        "allowance_for_credit_losses_on_customer_loans",
        "loan_loss_provision",
        "dự phòng rủi ro cho vay khách hàng",
    ),
    "net_interest_income": ("thu nhập lãi thuần", "tiền lãi thuần"),
    "net_foreign_exchange_trading_income": (
        "lãi thuần từ hoạt động kinh doanh ngoại hối", "lãi thuần từ kinh doanh ngoại hối",
        "lãi thuần kinh doanh ngoại hối",
    ),
    "net_service_income": (
        "lãi thuần từ hoạt động dịch vụ", "lãi thuần hoạt động dịch vụ", "lãi thuần từ dịch vụ",
    ),
    "fvtpl_financial_assets": (
        "FVTPL",
        "tài sản tài chính loại FVTPL",
        "tài sản tài chính FVTPL",
        "tài sản FVTPL",
        "tài sản tài chính ghi nhận thông qua lãi/lỗ",
        "các tài sản tài chính ghi nhận thông qua lãi/lỗ (FVTPL)",
    ),
    "operating_cash_flow": (
        "net_cash_from_operating_activities",
        "net_cash_flow_from_operating_activities",
        "lưu chuyển tiền thuần từ hoạt động kinh doanh",
        "lưu chuyển tiền thuần từ các hoạt động kinh doanh",
        "dòng tiền thuần từ hoạt động kinh doanh",
    ),
    "financial_income": (
        "financial_revenue",
        "doanh thu hoạt động tài chính",
        "doanh thu từ hoạt động tài chính",
        "doanh thu tài chính",
    ),
    "investment_cash_receipts": (
        "tiền thu lãi cho vay, cổ tức và lợi nhuận được chia",
        "tiền thu từ lãi cho vay, cổ tức và lợi nhuận được chia",
        "tiền thực thu từ lãi cho vay, cổ tức và lợi nhuận được chia",
        "thu lãi tiền cho vay, cổ tức, lợi nhuận được chia",
    ),
}
