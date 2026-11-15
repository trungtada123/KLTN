"""Company-independent names for concepts; not source availability or answers.

Callers may attach these aliases to a verified source candidate. The existence
of an alias alone cannot establish that a report contains the requested row.
"""

FINANCIAL_METRIC_ALIASES = {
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
}
