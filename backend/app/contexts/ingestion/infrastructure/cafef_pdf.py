"""Verify report identity from the PDF before marking a download ready."""

from __future__ import annotations

import os
import re
import subprocess
import unicodedata
from calendar import monthrange
from contextlib import suppress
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
IDENTITY_VERSION = 6
_SCOPE_LABEL = r"hop nhat|tong hop|cong ty me|rieng"
_HALF_YEAR_COVER_RANGE = re.compile(
    rf"(?:{_SCOPE_LABEL}) (?:giua nien do|ban nien)(?: da duoc soat xet)?"
    r"(?: tai ngay 30 (?:thang )?0?6 (?:nam )?(?P<closing>20\d{2}) va)?"
    r" cho (?:giai doan|ky ke toan|ky) tu ngay 0?1 (?:thang )?0?1 (?:nam )?"
    r"(?P<year>20\d{2}) den ngay 30 (?:thang )?0?6 (?:nam )?(?P=year)\b"
)
_YEAR_AND_Q4_COVER = re.compile(
    rf"(?:{_SCOPE_LABEL}) cho nam tai chinh ket thuc ngay 31 (?:thang )?12 (?:nam )?"
    r"(?P<year>20\d{2}) va cho (?:giai doan|ky ke toan|ky) tu ngay 0?1 (?:thang )?10 "
    r"(?:nam )?(?P=year) den ngay 31 (?:thang )?12 (?:nam )?(?P=year)\b"
)
_POSITION_DATE = re.compile(
    rf"\b(?:bang can doi ke toan|bao cao tinh hinh tai chinh)"
    rf"(?: (?:{_SCOPE_LABEL}))?"
    r"(?: quy (?:iv|iii|ii|i|[1-4])(?: nam)? 20\d{2})?"
    r" tai ngay (\d{1,2}) (?:thang )?(\d{1,2}) (?:nam )?(20\d{2})\b"
)
_BASIS_SCOPE = re.compile(rf"\bco so (?:lap|trinh bay) bao cao tai chinh ({_SCOPE_LABEL})\b")
_NOTES_HEADING = re.compile(r"\bthuyet minh bao cao tai chinh\b")
_LEGAL_ISSUER = re.compile(r"\b(?:cong ty (?:co phan|trach nhiem huu han)|ctcp)\b")
_INCOMPLETE_START_DATE = re.compile(
    r"\btu ngay (?:(?:\d{1,2} )?thang|thang \d{1,2}) nam (20\d{2})\b"
)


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


def _pdf_pages(pdf: pymupdf.Document, ocr: str | None, *, retry=False, cover_scan=None):
    for index in range(min(3 if retry else 8, pdf.page_count)):
        page = pdf[index]
        extracted = page.get_text()
        if not retry:
            yield index + 1, extracted
        if ocr and (retry or len(extracted.split()) < 45):
            dpi, mode = (220, "11") if retry else (140, "3")
            text = cover_scan if retry and index == 0 else None
            yield index + 1, text if text is not None else _ocr_text(page, ocr, dpi, mode)


def _ocr_text(page, ocr: str, dpi: int, mode: str, *, clip=None, language="vie+eng") -> str:
    region = page.rect if clip is None else clip
    scale = min(dpi / 72, 3000 / max(region.width, region.height, 1))
    pixels = page.get_pixmap(
        matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY, clip=clip,
    )
    result = subprocess.run(
        [ocr, "stdin", "stdout", "-l", language, "--psm", mode],
        input=pixels.tobytes("png"),
        capture_output=True,
        timeout=15,
        check=True,
        env={**os.environ, "OMP_THREAD_LIMIT": "1"},
    )
    return result.stdout.decode("utf-8")


def _scan_cover(page, ocr: str, company: str, hints: dict) -> tuple[str, dict]:
    text = _ocr_text(page, ocr, 220, "11")
    proof = _read_identity([(1, text)], company, hints)
    if proof["verification"] == "review" and "company" in proof["identity_evidence"]:
        missing = _INCOMPLETE_START_DATE.search(fold(text))
        if missing and str(hints.get("year")) == missing[1]:
            # Try the cover's title block in a second layout. Require the OCR
            # to actually read the date digits and revalidate all PDF evidence.
            width, height = page.rect.width, page.rect.height
            clip = pymupdf.Rect(0.08 * width, 0.22 * height, 0.92 * width, 0.76 * height)
            with suppress(OSError, subprocess.SubprocessError):
                focused = _ocr_text(page, ocr, 120, "6", clip=clip, language="vie")
                corrected = _read_identity([(1, focused)], company, hints)
                if corrected["verification"] == "verified" and corrected["period_end"]:
                    return focused, corrected
    return text, proof


def _open_pdf(source: bytes | Path) -> pymupdf.Document:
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
    pdf = pymupdf.open(filetype="pdf", **options)
    if not pdf.page_count or pdf.is_encrypted or pdf.is_repaired:
        pdf.close()
        raise ValueError("PDF cannot be opened intact")
    return pdf


def inspect_report(
    source: bytes | Path, company: str, hints: dict, *, ocr: str | None = None,
    disclosure_identity: dict | None = None,
) -> dict:
    """Validate the attachment and extract identity only if the disclosure is insufficient."""
    with _open_pdf(source) as pdf:
        document = {"page_count": pdf.page_count, "identity_version": IDENTITY_VERSION}
        if disclosure_identity is not None:
            return {**document, **disclosure_identity}
        cover = pdf[0]
        cover_facts = _read_identity([(1, cover.get_text())], company, hints)
        if cover_facts["verification"] == "verified" and cover_facts["period_end"]:
            return {**document, **cover_facts}
        cover_scan = None
        if ocr and not cover_facts.get("observations") and cover.get_image_info():
            with suppress(OSError, subprocess.SubprocessError):
                cover_scan, proof = _scan_cover(cover, ocr, company, hints)
                if proof["verification"] == "verified" and proof["period_end"]:
                    return {**document, **proof, "verification_method": LOCAL_OCR_METHOD}
        facts = _read_identity(_pdf_pages(pdf, None), company, hints)
        facts = _verify_notes_scope(pdf, facts, hints)
        if facts["verification"] == "review" and not facts["observations"]:
            if ocr:
                try:
                    # Read the cover and introductory pages at higher resolution first.
                    if cover_scan is None:
                        cover_scan, _ = _scan_cover(cover, ocr, company, hints)
                    pages = _pdf_pages(pdf, ocr, retry=True, cover_scan=cover_scan)
                    proof = _read_identity(pages, company, hints)
                    proof = _verify_notes_scope(pdf, proof, hints, ocr=ocr)
                    if proof["verification"] == "review" and not proof["observations"]:
                        standard = _read_identity(_pdf_pages(pdf, ocr), company, hints)
                        if "period" not in proof["identity_evidence"]:
                            standard = _verify_notes_scope(pdf, standard, hints, ocr=ocr)
                        if (
                            standard["verification"] == "verified" or standard["observations"]
                            or len(standard["identity_evidence"]) > len(proof["identity_evidence"])
                        ):
                            proof = standard
                    facts = {**proof, "verification_method": LOCAL_OCR_METHOD}
                    if facts["verification"] == "review":
                        facts["verification_reason"] = "Local OCR did not confirm report identity"
                except (OSError, subprocess.SubprocessError) as exc:
                    facts["verification_reason"] = f"Local OCR unavailable: {type(exc).__name__}"
            elif any(
                pdf[index].get_image_info() for index in range(min(3, pdf.page_count))
            ):
                facts["verification_reason"] = "PDF needs local OCR for identity"
        facts.pop("_heading_period", None)
        return {**document, **facts}


def _read_identity(pages, company: str, hints: dict) -> dict:
    terms = _company_terms(company)
    observed: list[str] = []
    inspected = []
    heading_periods = set()
    without_end = None
    for page, raw in pages:
        text = fold(raw)
        inspected.append((page, text))
        for title in _REPORT_TITLE.finditer(text):
            if not _matches_company(terms, text[:title.end() + 120]):
                continue
            next_title = _REPORT_TITLE.search(text, title.end())
            limit = min(title.end() + 250, next_title.start()) if next_title else title.end() + 250
            heading = text[title.end():limit]
            result = _read_heading(heading, title[0], hints)
            if isinstance(result, dict):
                if result["report_scope"] is None:
                    if page <= 3:
                        heading_periods.add((
                            result["report_frequency"], result["fiscal_quarter"],
                            result["fiscal_year"],
                        ))
                    continue
                result["verification_page"] = page
                result["identity_evidence"] = {
                    "company": {"value": company, "page": page},
                    "period": {
                        "value": result["period_end"]
                        or f"{result['fiscal_year']}-Q{result['fiscal_quarter']}",
                        "page": page,
                    },
                    "scope": {"value": result["report_scope"], "page": page},
                }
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
    evidence = _partial_identity(inspected, company, terms, hints, observed)
    result = {"verification": "review", "verification_reason": reason, "observations": observed,
              "identity_evidence": evidence}
    if len(heading_periods) == 1:
        result["_heading_period"] = next(iter(heading_periods))
    elif heading_periods:
        observed.append("PDF headings disagree on report frequency")
    return result


def _partial_identity(pages, company, terms, hints, observations):
    evidence = {}
    for page, text in pages:
        if page <= 3 and _matches_company(terms, text[:900]):
            evidence["company"] = {"value": company, "page": page}
            break
    if "company" not in evidence:
        return evidence
    # A date printed next to the primary balance-sheet heading is stronger than a
    # date in a comparison column, header boilerplate or a publication timestamp.
    for page, text in pages:
        if page > 3 or not (matched := _POSITION_DATE.search(text[:800])):
            continue
        day, month, year = map(int, matched.groups())
        prefix = text[:matched.start()]
        if _LEGAL_ISSUER.search(prefix) and not _matches_company(terms, prefix):
            observations.append(f"page {page}: company heading disagrees with source")
            break
        try:
            closed = date(year, month, day)
        except ValueError:
            continue
        frequency = hints.get("report_frequency")
        quarter = hints.get("quarter")
        expected_month = {"semiannual": 6, "annual": 12}.get(frequency)
        if frequency == "quarterly" and quarter in (1, 2, 3, 4):
            expected_month = quarter * 3
        if ((hints.get("year") and year != hints["year"])
                or (expected_month and month != expected_month)):
            observations.append(f"page {page}: printed period end disagrees with source")
        else:
            evidence["period"] = {"value": closed.isoformat(), "page": page}
        break
    return evidence


def _notes_scope(text):
    for basis in _BASIS_SCOPE.finditer(text):
        word = basis[1]
        passage = text[basis.end():basis.end() + 450]
        # Require a statement about how this very report was prepared. A title
        # from the table of contents or a general accounting rule is insufficient.
        own_report = (rf"\bbao cao tai chinh {word}(?: giua nien do)?"
                      r"(?: cua cong ty)? duoc (?:lap|trinh bay)\b")
        if re.search(own_report, passage):
            return _SCOPES[word]
    return None


def _scope_matches_hint(scope, hints):
    scope_hint = hints.get("report_scope")
    # M/MS alone denotes a non-consolidated feed category. An explicit PDF
    # parent-company label can refine it, but an explicit separate label cannot.
    advisory_parent = (
        scope == "parent" and scope_hint == "separate"
        and hints.get("report_scope_from_type") is True
        and hints.get("report_type") in {"M", "MS"}
    )
    return scope_hint in (None, scope) or advisory_parent


def _verify_notes_scope(pdf, facts, hints, *, ocr=None):
    if facts["verification"] != "review" or facts["observations"]:
        return facts
    evidence = facts["identity_evidence"]
    if "period" not in evidence:
        return facts
    closed = date.fromisoformat(evidence["period"]["value"])
    period_hint = facts.get("_heading_period")
    if period_hint:
        frequency, quarter, year = period_hint
    else:
        # June and December also close interim/annual reports. Those dates
        # need an explicit reporting frequency in the document.
        frequency, quarter, year = (
            hints.get(key) for key in ("report_frequency", "quarter", "year")
        )
        if frequency != "quarterly" or quarter not in (1, 3) or type(year) is not int:
            return facts
    end_month = quarter * 3 if quarter else {"semiannual": 6, "annual": 12}[frequency]
    if closed != date(year, end_month, monthrange(year, end_month)[1]):
        return facts

    notes = [(index, fold(pdf[index].get_text())) for index in range(3, min(12, pdf.page_count))]
    scope_hits = [(index + 1, scope) for index, text in notes if (scope := _notes_scope(text))]
    if not scope_hits and ocr and notes:
        start = next((index for index, text in notes if _NOTES_HEADING.search(text[:220])),
                     max(3, min(6, pdf.page_count - 4)))
        for index in range(start, min(start + 4, len(notes) + 3)):
            if scope := _notes_scope(fold(_ocr_text(pdf[index], ocr, 180, "3"))):
                scope_hits = [(index + 1, scope)]
                break
    if not scope_hits:
        return facts
    page, scope = scope_hits[0]
    if any(label != scope for _, label in scope_hits) or (
        not _scope_matches_hint(scope, hints)
    ):
        return {**facts, "observations": [f"page {page}: scope disagrees with source or PDF"]}
    return {
        "verification": "verified", "report_scope": scope, "report_frequency": frequency,
        "fiscal_year": closed.year, "fiscal_quarter": quarter, "period_end": closed.isoformat(),
        "verification_page": page, "identity_evidence": {
            **evidence, "scope": {"value": scope, "page": page},
        },
    }


def _read_heading(heading, title, hints):
    year_hint = str(hints.get("year") or "")
    frequency_hint = hints.get("report_frequency")
    quarter_hint = hints.get("quarter")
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
    cover_range = _HALF_YEAR_COVER_RANGE.match(heading[:220])
    proven_half_year = bool(cover_range and cover_range["closing"] in (None, cover_range["year"]))
    dual_cover = _YEAR_AND_Q4_COVER.match(heading[:220]) if title == "bao cao tai chinh" else None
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
    if cover_range and proven_half_year:
        frequency, year = "semiannual", cover_range["year"]
    elif dual_cover:
        # A year-end filing can explicitly report Q4 alongside the full year.
        # Use the source's Q4 edition only if the cover confirms that exact interval.
        year = dual_cover["year"]
        if frequency_hint == "quarterly" and quarter_hint == 4 and year == year_hint:
            frequency, report_quarter = "quarterly", 4
        else:
            frequency = "annual"
    elif quarter:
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
    # Some feeds group H1 attachments under Q2. With an explicit six-month
    # reporting interval on the cover, keep the PDF's frequency and source hints.
    compatible_h1 = (
        frequency == "semiannual" and frequency_hint == "quarterly" and quarter_hint == 2
        and year_hint == year
        and (proven_half_year or (hints.get("reviewed") is True and half_year is not None))
    )
    if (year_hint and year != year_hint) or (
        frequency_hint and frequency != frequency_hint and not compatible_h1
    ):
        return "period or frequency disagrees with source"
    if quarter_hint and frequency == "quarterly" and report_quarter != quarter_hint:
        return "quarter disagrees with source"
    if scope and not _scope_matches_hint(scope, hints):
        return "scope disagrees with source"
    if not scope and not (
        quarter or re.match(r"(?:ban nien|6 thang|sau thang|ca nam|nam tai chinh)\b", heading)
    ):
        return None
    month = {"semiannual": 6, "annual": 12}.get(frequency)
    if month is None:
        month = report_quarter * 3
    end = date(int(year), month, monthrange(int(year), month)[1])
    dates = re.findall(r"\b(\d{1,2}) (?:thang )?(\d{1,2}) (?:nam )?(20\d{2})\b", heading)
    period_end_present = any(
        (int(day), int(mo), int(yr)) == (end.day, end.month, end.year) for day, mo, yr in dates
    )
    if not period_end_present and (frequency != "quarterly" or dates):
        if scope:
            return "expected period end not found"
        if dates:
            return None
    return {
        "verification": "verified",
        "report_scope": scope,
        "report_frequency": frequency,
        "fiscal_year": int(year),
        "fiscal_quarter": report_quarter if frequency == "quarterly" else None,
        "period_end": end.isoformat() if period_end_present else None,
    }
