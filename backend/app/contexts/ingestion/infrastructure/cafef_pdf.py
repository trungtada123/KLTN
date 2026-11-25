"""Verify report identity from the PDF before marking a download ready."""

from __future__ import annotations

import os
import re
import subprocess
import unicodedata
from calendar import monthrange
from datetime import date
from pathlib import Path

import pymupdf

_SCOPES = {
    "hop nhat": "consolidated", "tong hop": "combined",
    "cong ty me": "parent", "cong ty mie": "parent", "rieng": "separate",
}
_REPORT_TITLE = re.compile(
    r"\b(?:bao cao tai chinh|financial statements|bang can doi ke toan"
    r"|bao cao tinh hinh tai chinh)\b"
)
_QUARTER = re.compile(r"\bquy (iv|iii|ii|i|[1-4])(?: nam)? (20\d{2})\b")
# Common scan error in Roman III. Accept only with compatible source metadata.
_OCR_QUARTER = re.compile(r"\bquy (ill|lll) nam (20\d{2})\b")
_YEARS = re.compile(r"\b20\d{2}\b")
LOCAL_OCR_METHOD = "local_ocr"


def fold(value: str) -> str:
    normal = unicodedata.normalize("NFKD", value.casefold().replace("đ", "d"))
    return " ".join(re.findall(r"[a-z0-9]+", normal.encode("ascii", "ignore").decode()))


def _company_terms(name: str) -> tuple[str, ...]:
    short = re.sub(
        r"^(?:(?:tong )?cong ty (?:co phan|trach nhiem huu han|tnhh)|ctcp|tap doan) ",
        "",
        fold(name),
    )
    short = re.sub(r" (?:cong ty co phan|ctcp)$", "", short)
    return tuple(short.split())


def _matches_company(terms: tuple[str, ...], text: str) -> bool:
    return bool(terms) and re.search(rf"\b{' '.join(terms)}\b", text) is not None


def _pdf_pages(pdf: pymupdf.Document, ocr: str | None, *, retry=False):
    for index in range(min(3 if retry else 8, pdf.page_count)):
        page = pdf[index]
        extracted = page.get_text()
        if not retry:
            yield index + 1, extracted
        if ocr and (retry or len(extracted.split()) < 45):
            dpi, mode = (220, "11") if retry else (140, "3")
            png = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY).tobytes("png")
            result = subprocess.run(
                [ocr, "stdin", "stdout", "-l", "vie+eng", "--psm", mode],
                input=png,
                capture_output=True,
                timeout=15,
                check=True,
                env={**os.environ, "OMP_THREAD_LIMIT": "1"},
            )
            yield index + 1, result.stdout.decode("utf-8")


def inspect_report(
    source: bytes | Path, company: str, hints: dict, *, ocr: str | None = None,
) -> dict:
    """Return a strict identity receipt or a review reason for the raw attachment."""
    if isinstance(source, Path):
        with source.open("rb") as stream:
            header = stream.read(5)
            stream.seek(max(0, source.stat().st_size - 2048))
            tail = stream.read()
        options = {"filename": str(source)}
    else:
        header, tail = source[:5], source[-2048:]
        options = {"stream": source}
    if header != b"%PDF-" or b"%%EOF" not in tail:
        raise ValueError("invalid PDF markers")
    with pymupdf.open(filetype="pdf", **options) as pdf:
        if not pdf.page_count or pdf.is_encrypted or pdf.is_repaired:
            raise ValueError("PDF cannot be opened intact")
        facts = _read_identity(_pdf_pages(pdf, None), company, hints)
        if facts["verification"] == "review":
            if ocr:
                try:
                    # Read the cover and introductory pages at higher resolution first.
                    proof = _read_identity(_pdf_pages(pdf, ocr, retry=True), company, hints)
                    if proof["verification"] == "review":
                        proof = _read_identity(_pdf_pages(pdf, ocr), company, hints)
                    facts = {**proof, "verification_method": LOCAL_OCR_METHOD}
                    if facts["verification"] == "review":
                        facts["verification_reason"] = "Local OCR did not confirm report identity"
                except (OSError, subprocess.SubprocessError) as exc:
                    facts["verification_reason"] = f"Local OCR unavailable: {type(exc).__name__}"
            elif not facts["observations"] and any(
                pdf[index].get_image_info() for index in range(min(3, pdf.page_count))
            ):
                facts["verification_reason"] = "PDF needs local OCR for identity"
        return {"page_count": pdf.page_count, **facts}


def _read_identity(pages, company: str, hints: dict) -> dict:
    terms = _company_terms(company)
    observed: list[str] = []
    without_end = None
    for page, raw in pages:
        text = fold(raw)
        for title in _REPORT_TITLE.finditer(text):
            if not _matches_company(terms, text[:title.end() + 120]):
                continue
            next_title = _REPORT_TITLE.search(text, title.end())
            limit = min(title.end() + 250, next_title.start()) if next_title else title.end() + 250
            heading = text[title.end():limit]
            result = _read_heading(heading, title[0], hints)
            if isinstance(result, dict):
                result["verification_page"] = page
                if result["period_end"]:
                    if without_end and any(result[key] != without_end[key] for key in (
                        "report_scope", "report_frequency", "fiscal_year", "fiscal_quarter",
                    )):
                        continue
                    return result
                if without_end is None:
                    without_end = result
                continue
            if result and len(observed) < 8:
                observed.append(f"page {page}: {result}")
    if without_end:
        return without_end
    reason = "company, period and scope could not be verified together"
    return {"verification": "review", "verification_reason": reason, "observations": observed}


def _read_heading(heading, title, hints):
    year_hint = str(hints.get("year") or "")
    frequency_hint = hints.get("report_frequency")
    quarter_hint = hints.get("quarter")
    scope_hint = hints.get("report_scope")
    heading = heading.strip()
    if not heading:
        return None
    # Bind the scope to the heading. Later explanations often refer to a
    # different report and must not override the immediate report type.
    scope_text = heading.strip().removeprefix("bao cao ").removeprefix("giua nien do ")
    scope = next((
        value for word, value in _SCOPES.items() if re.match(rf"{word}\b", scope_text)
    ), None)
    if not scope and title in {"bang can doi ke toan", "bao cao tinh hinh tai chinh"}:
        next_date = re.match(
            r"\s*(?:quy (?:iv|iii|ii|i|[1-4])(?: nam)? 20\d{2})?\s*"
            r"tai ngay \d{1,2} (?:thang )?\d{1,2} (?:nam )?20\d{2}\s*",
            heading,
        )
        if next_date:
            after_period = heading[next_date.end():]
            scope = next((
                value for word, value in _SCOPES.items()
                if re.match(rf"{word}\b", after_period)
            ), None)
    if scope in {"separate", "parent"} and scope_hint in {"separate", "parent"}:
        scope = scope_hint
    quarter = _QUARTER.search(heading[:220])
    scanned_quarter = _OCR_QUARTER.search(heading[:160]) if quarter_hint == 3 else None
    observed_year = next(
        (y for y in _YEARS.findall(heading) if not year_hint or y == year_hint), None,
    )
    two_quarters = {"i": 1, "ii": 2, "iii": 3, "iv": 4}
    report_quarter = int(quarter[1]) if quarter and quarter[1].isdigit() else (
        two_quarters[quarter[1]] if quarter else None
    )
    nine_months = re.search(r"\b30 (?:thang )?0?9 (?:nam )?(20\d{2})\b", heading)
    first_quarter = re.match(
        r"giua nien do(?: da duoc soat xet)?(?: cho ky ke toan)?"
        r" (?:tai ngay|ket thuc ngay) 31 (?:thang )?0?3 (?:nam )?(20\d{2})\b",
        re.sub(r"^(?:hop nhat|tong hop|cong ty me|rieng) ", "", heading),
    )
    half_year = re.search(r"\b(?:ban nien|6 thang|sau thang)\b", heading[:180])
    if not half_year:
        # "Giữa niên độ" can also describe nine-month statements. Use it for
        # a half-year only when the same heading explicitly closes on June 30.
        half_year = re.search(
            r"\bgiua nien do(?: rieng| hop nhat)?(?: da duoc soat xet)?(?: tiep theo)?"
            r"(?: cho ky (?:ke toan|tai chinh|hoat dong))?"
            r" (?:tai ngay|ket thuc ngay) 30 (?:thang )?0?6 (?:nam )?20\d{2}\b",
            heading[:180],
        )
    annual = re.search(r"\b(?:ket thuc ngay 31 (?:thang )?12|ca nam|nam tai chinh)\b", heading)
    if quarter:
        frequency, year = "quarterly", quarter[2]
    elif scanned_quarter and year_hint == scanned_quarter[2]:
        frequency, year, report_quarter = "quarterly", scanned_quarter[2], 3
    elif first_quarter and frequency_hint == "quarterly" and quarter_hint == 1:
        frequency, year, report_quarter = "quarterly", first_quarter[1], 1
    elif nine_months and frequency_hint == "quarterly" and quarter_hint == 3:
        frequency, year, report_quarter = "quarterly", nine_months[1], 3
    elif half_year and observed_year:
        frequency, year = "semiannual", observed_year
    elif annual and observed_year:
        frequency, year = "annual", observed_year
    else:
        return None
    reviewed_half_year = (
        frequency == "semiannual" and frequency_hint == "quarterly" and quarter_hint == 2
        and hints.get("reviewed") is True and half_year is not None and year_hint == year
    )
    if (year_hint and year != year_hint) or (
        frequency_hint and frequency != frequency_hint and not reviewed_half_year
    ):
        return "period or frequency disagrees with source"
    if quarter_hint and frequency == "quarterly" and report_quarter != quarter_hint:
        return "quarter disagrees with source"
    if not scope or (scope_hint and scope_hint != scope):
        return "scope mismatch or missing"
    month = {"semiannual": 6, "annual": 12}.get(frequency)
    if month is None:
        month = report_quarter * 3
    end = date(int(year), month, monthrange(int(year), month)[1])
    dates = re.findall(r"\b(\d{1,2}) (?:thang )?(\d{1,2}) (?:nam )?(20\d{2})\b", heading)
    period_end_present = any(
        (int(day), int(mo), int(yr)) == (end.day, end.month, end.year) for day, mo, yr in dates
    )
    if not period_end_present and (frequency != "quarterly" or dates):
        return "expected period end not found"
    return {
        "verification": "verified",
        "report_scope": scope,
        "report_frequency": frequency,
        "fiscal_year": int(year),
        "fiscal_quarter": report_quarter if frequency == "quarterly" else None,
        "period_end": end.isoformat() if period_end_present else None,
    }
