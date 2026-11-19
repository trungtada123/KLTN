"""Allowlisted quality summaries: raw provider rows and exception text stay in storage."""

import re

REASONS = {
    "non_finite_number",
    "missing_required_field",
    "malformed_row",
    "conflicting_duplicate",
    "future_timestamp",
    "out_of_range",
    "wrong_symbol",
    "empty_history",
    "invalid_pagination",
    "invalid_ohlc",
    "invalid_ohlcv",
    "invalid_volume",
    "invalid_numeric",
    "provider_timeout",
    "source_error",
    "network_error",
    "invalid_json",
    "rate_limited",
    "history_disappeared",
    "collector_interrupted",
    "collector_cancelled",
    "CancelledError",
    "TimeoutError",
}


def reason_code(value):
    if not value:
        return None
    if not isinstance(value, str):
        return "source_error"
    return (
        value
        if value in REASONS or re.fullmatch(r"http_[1-5][0-9]{2}", str(value))
        else "source_error"
    )


def quality_summary(value):
    value = value if isinstance(value, dict) else {}
    result = {
        key: int(value[key])
        for key in (
            "received_count",
            "accepted_count",
            "rejected_count",
            "duplicate_count",
            "retained_rejected_count",
            "nontrading_rows",
            "zero_rows",
        )
        if isinstance(value.get(key), int)
    }
    status = value.get("status")
    result["status"] = (
        status
        if isinstance(status, str)
        and status in {"accepted", "accepted_with_rejections", "failed", "no_data"}
        else "unknown"
    )
    result["reason"] = reason_code(value.get("reason"))
    return result
