"""Label the currently registered financial reports for Telegram."""

from __future__ import annotations

import re
from hashlib import sha256

from app.integrations.financial_report_selection import (
    COMPANY_ALIASES,
    PERIOD,
    current_report_documents,
    edition_period,
    fold,
)

DOCUMENT_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
TICKER = re.compile(r"[A-Z0-9]{1,16}")
REPORT_CHOICE = re.compile(r"astro:report:([a-f0-9]{16})")
REPORT_PAGE = re.compile(r"astro:reports:([A-Z0-9]{1,16}|all):(\d{1,6})")
SCOPE_LABELS = {"separate": "Riêng", "consolidated": "Hợp nhất", "combined": "Tổng hợp"}


def ready_reports(rows: list) -> list[dict]:
    return current_report_documents([
        row for row in rows
        if isinstance(row, dict)
        and row.get("status") == "ready"
        and isinstance(row.get("document_id"), str)
        and DOCUMENT_ID.fullmatch(row["document_id"])
        and isinstance(row.get("ticker"), str)
        and TICKER.fullmatch(row["ticker"])
        and isinstance(row.get("title"), str) and row["title"].strip()
    ])


def report_label(report: dict) -> str:
    _, _, from_title = report["title"].partition(" · ")
    label = str(report.get("period") or from_title or report["title"])
    scope = SCOPE_LABELS.get(report.get("catalog_scope"))
    if scope and not re.search(rf"\b{fold(scope)}\b", fold(label)):
        label += f" · {scope}"
    return label


def report_sort_key(report: dict) -> tuple[str, str]:
    closing_day = str(report.get("period_end") or "")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", closing_day):
        return closing_day, report["title"]
    if match := PERIOD.search(fold(report_label(report))):
        year, kind, period = edition_period(match)
        month = period * 3 if kind == "quarter" else period
        return f"{year:04}-{month:02}-01", report["title"]
    return "", report["title"]


def report_choice_key(report: dict) -> str:
    return sha256(report["document_id"].encode()).hexdigest()[:16]


def matching_report_tickers(reports: list[dict], search: str) -> list[str]:
    folded = " ".join(fold(search).split())
    if not folded:
        return []
    tickers = {report["ticker"] for report in reports}
    if folded.upper() in tickers:
        return [folded.upper()]
    exact, partial = set(), set()
    for report in reports:
        ticker = report["ticker"]
        aliases = (*COMPANY_ALIASES.get(ticker, ()), report.get("company_name"))
        for alias in aliases:
            if isinstance(alias, str):
                name = " ".join(fold(alias).split())
                if name == folded:
                    exact.add(ticker)
                elif len(folded) >= 3 and f" {folded} " in f" {name} ":
                    partial.add(ticker)
    return sorted(exact or partial)
