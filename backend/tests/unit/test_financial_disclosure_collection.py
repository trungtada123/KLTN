import hashlib
import json
import sqlite3
import sys
from dataclasses import replace
from datetime import date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pymupdf
import pytest
from app.contexts.ingestion.infrastructure.cafef_discovery import (
    CafeFDiscovery,
    DiscoveryError,
    DiscoveryRecord,
    _hints,
)
from app.contexts.ingestion.infrastructure.cafef_pdf import _read_identity, inspect_report
from scripts import download_financial_disclosures
from scripts.download_financial_disclosures import _download, run_collection

DAY_ONE = date(2026, 10, 20)
DAY_TWO = date(2026, 10, 21)
VIETNAM = ZoneInfo("Asia/Ho_Chi_Minh")
PDF_URL = "https://cafef1.mediacdn.vn/download/report.pdf"
ISSUERS = {"AAA": {"ticker": "AAA", "company_name": "Cong ty co phan Sao Mai", "exchange": "HOSE"}}


def _pdf(*, explicit_period=False):
    with pymupdf.open() as document:
        p = document.new_page()
        p.insert_text((36, 55), "Cong ty co phan Sao Mai")
        p.insert_text((36, 75), "Bao cao tai chinh hop nhat quy III nam 2026")
        if explicit_period:
            p.insert_text((36, 91), "Ket thuc ngay 30 thang 09 nam 2026")
        return document.tobytes()


@pytest.mark.parametrize(("label", "scope", "other"), [
    ("cong ty me", "parent", "separate"), ("rieng", "separate", "parent"),
])
def test_pdf_primary_scope_is_not_overwritten_by_source_hint(label, scope, other):
    company = "Cong ty co phan Sao Mai"
    page = f"{company}\nBao cao tai chinh {label} quy I nam 2025\nTai ngay 31 thang 03 nam 2025"
    hints = {"year": 2025, "quarter": 1, "report_frequency": "quarterly"}
    for supplied in (None, scope):
        result = _read_identity([(1, page)], company, {**hints, "report_scope": supplied})
        assert result["verification"] == "verified"
        assert result["report_scope"] == scope
        assert result["identity_evidence"]["scope"]["value"] == scope
    result = _read_identity([(1, page)], company, {**hints, "report_scope": other})
    assert result["verification"] == "review"
    assert result["observations"] == ["page 1: scope disagrees with source"]


@pytest.mark.parametrize("report_type", ["M", "MS"])
def test_type_only_nonconsolidated_hint_can_be_refined_by_pdf_parent_label(report_type):
    company = "Cong ty co phan Sao Mai"
    page = f"{company}\nBao cao tai chinh cong ty me quy I nam 2025\nTai ngay 31 thang 03 nam 2025"
    generic = _hints("BCTC quý 1/2025", "report.pdf", report_type)
    assert generic["report_scope_from_type"] is True
    result = _read_identity([(1, page)], company, generic)
    assert result["verification"] == "verified"
    assert result["report_scope"] == "parent"
    explicit = _hints("BCTC riêng quý 1/2025", "report.pdf", report_type)
    assert not explicit.get("report_scope_from_type")
    assert _read_identity([(1, page)], company, explicit)["verification"] == "review"


@pytest.mark.parametrize(("label", "scope", "other"), [
    ("cong ty me", "parent", "separate"), ("rieng", "separate", "parent"),
])
def test_pdf_notes_scope_uses_the_same_parent_identity_as_primary_heading(label, scope, other):
    company = "Cong ty co phan Sao Mai"
    with pymupdf.open() as pdf:
        for index in range(4):
            page = pdf.new_page()
            if index == 0:
                page.insert_text((30, 50), f"{company}\nBao cao tai chinh")
            elif index == 1:
                page.insert_text((30, 50), "Bang can doi ke toan\nTai ngay 31 thang 03 nam 2025")
            elif index == 3:
                page.insert_text((30, 50), f"Co so lap bao cao tai chinh {label}\n"
                                 f"Bao cao tai chinh {label} cua cong ty duoc lap theo chuan muc")
        source = pdf.tobytes()
    hints = {"year": 2025, "quarter": 1, "report_frequency": "quarterly"}
    result = inspect_report(source, company, {**hints, "report_scope": scope})
    assert result["report_scope"] == scope
    mismatch = inspect_report(source, company, {**hints, "report_scope": other})
    assert mismatch["verification"] == "review"
    assert mismatch["observations"] == ["page 4: scope disagrees with source or PDF"]


class Discovery:
    broken = False

    def aggregate(self, first, through):
        if self.broken:
            raise DiscoveryError("page 2 failed")
        return [
            DiscoveryRecord(
                ticker="AAA", source_identity="cafe:one",
                source_page_url="https://cafef.vn/cong-bo-aaa.chn",
                attachment_url=PDF_URL, original_filename="report.pdf",
                title="BCTC", observed_at=datetime(2026, 10, 20, tzinfo=VIETNAM),
                metadata={"quarter": 3, "year": 2026, "report_scope": "consolidated"},
            )
        ]

    def issuer(self, ticker, first, through):
        return []


def _run(client, directory, discovery, end=DAY_ONE, *, start=DAY_ONE, overlap=3, ocr=None, **settings):
    return run_collection(
        client, directory, ISSUERS, start=start, end=end, mode="incremental",
        max_bytes=1024 * 1024, ocr=ocr, overlap=overlap, discovery=discovery,
        **{"max_documents": 10, "retry_delay": 0, **settings},
    )


@pytest.mark.parametrize(("title", "period", "frequency", "quarter"), [
    ("hợp nhất quý III năm 2026", "2026-Q3", "quarterly", 3),
    ("bán niên năm 2026 (hợp nhất)", "2026-H1", "semiannual", None),
    ("hợp nhất năm 2026", "2026", "annual", None),
    ("công ty mẹ quý I năm 2026", "2026-Q1", "quarterly", 1),
])
def test_complete_cafef_disclosure_skips_content_and_upgrades_saved_pdf(
    tmp_path, monkeypatch, title, period, frequency, quarter,
):
    detail_url = "https://cafef.vn/du-lieu/aaa-123/bao-cao-tai-chinh.chn"
    with pymupdf.open() as document:
        document.new_page()
        body = document.tobytes()
    heading = f"Báo cáo tài chính {title}"
    filename = "AAA_VI_BaoCaoTaiChinh.pdf"
    disclosed = False
    downloads = []

    def respond(request):
        if str(request.url) == detail_url:
            detail = f'<div class="Box-TieuDe">{heading}</div>' if disclosed else ""
            return httpx.Response(200, text=f'''
                <div id="namebox"><h1>Công ty cổ phần Sao Mai (HOSE)</h1></div>
                <div id="newscontent"><div class="divContentArticlesDetail">{detail}
                    <div class="divLstFileAttach"><a href="{PDF_URL}">{filename}</a></div>
                </div></div>
            ''')
        assert str(request.url) == PDF_URL
        downloads.append(PDF_URL)
        return httpx.Response(200, content=body, headers={"Content-Type": "application/pdf"})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        cafef = CafeFDiscovery(client)

        class IssuerDiscovery(Discovery):
            def aggregate(self, *_):
                return []

            def issuer(self, ticker, *_):
                return cafef._disclosure(
                    ticker, f"AAA: {heading}", detail_url,
                    datetime(2026, 10, 20, tzinfo=VIETNAM), detail_url, 1,
                )

        discovery = IssuerDiscovery()
        assert _run(client, tmp_path, discovery)["inventory"] == {"review": 1}

        def unexpected_page_read(*args, **kwargs):
            pytest.fail("complete CafeF disclosure should not read PDF page content")

        monkeypatch.setattr(
            "app.contexts.ingestion.infrastructure.cafef_pdf._read_identity", unexpected_page_read,
        )
        disclosed = True
        saved = _run(client, tmp_path, discovery, ocr="unused-ocr")
        fresh = _run(client, tmp_path / "fresh", discovery, ocr="unused-ocr")
        assert saved["counts"]["verified_from_disclosure"] == 1
        assert saved["inventory"] == fresh["inventory"] == {"verified": 1}
        assert len(downloads) == 2

    for archive in (tmp_path, tmp_path / "fresh"):
        row = json.loads((archive / "manifest.jsonl").read_text(encoding="utf-8"))
        assert row["verification_method"] == "cafef_disclosure"
        assert row["identity_evidence"]["period"] == {"value": period, "page": None}
        assert row["report_frequency"] == frequency
        scope = "parent" if "công ty mẹ" in title else "consolidated"
        assert row["report_scope"] == scope
        assert row["identity_evidence"]["scope"] == {"value": scope, "page": None}
        assert row["fiscal_quarter"] == quarter
        assert row["period_end"] is None and row["page_count"] == 1


@pytest.mark.parametrize(("options", "expected"), [
    (["--profile", "demo"], {"PMS"}),
    (["--profile", "pilot"], {"PMS", "FPT", "PTX"}),
    (["--ticker", "shs"], {"SHS"}),
    ([], {"PMS", "FPT", "PTX", "SHS"}),
    (["--profile", "demo", "--ticker", "SHS"], None),
])
def test_cli_passes_selected_scope_to_collector(tmp_path, monkeypatch, options, expected):
    catalog = tmp_path / "issuers.json"
    catalog.write_text(json.dumps({"issuers": [
        {"ticker": code, "company_name": f"Company {code}", "exchange": "HNX"}
        for code in ("PMS", "FPT", "PTX", "SHS")
    ]}), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [
        "download_financial_disclosures", "--issuers", str(catalog),
        "--archive", str(tmp_path / "archive"), "--start", DAY_ONE.isoformat(), *options,
    ])
    collected = []

    def collect(_client, _archive, issuers, **_settings):
        collected.append(set(issuers))
        return {"problems": {}, "inventory": {}}

    monkeypatch.setattr(download_financial_disclosures, "run_collection", collect)
    if expected is None:
        with pytest.raises(SystemExit) as error:
            download_financial_disclosures.main()
        assert error.value.code == 2
        assert collected == []
    else:
        assert download_financial_disclosures.main() == 0
        assert collected == [expected]


def test_partial_source_failure_and_pdf_retry_keep_separate_state(tmp_path):
    body = _pdf()
    discovery = Discovery()
    calls = []

    def transport(request):
        calls.append(str(request.url))
        if len(calls) == 1:
            return httpx.Response(503, headers={"Retry-After": "30"})
        return httpx.Response(200, content=body, headers={"Content-Type": "application/pdf"})

    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        first = _run(client, tmp_path, discovery)
        assert first["inventory"] == {"retry": 1}
        aggregate = next(key for key in first["state"] if key.startswith("aggregate:"))
        assert first["state"][aggregate] == DAY_ONE.isoformat()

        discovery.broken = True
        second = _run(client, tmp_path, discovery, DAY_TWO)
        assert second["state"][aggregate] == DAY_ONE.isoformat()
        assert second["state"]["issuer:AAA"] == DAY_TWO.isoformat()
        assert second["inventory"] == {"verified": 1}
        assert second["problems"][aggregate] == "DiscoveryError: page 2 failed"

        discovery.broken = False
        third = _run(client, tmp_path, discovery, DAY_TWO)
        assert third["state"][aggregate] == DAY_TWO.isoformat()
        assert third["counts"].get("downloads_attempted", 0) == 0
        assert third["counts"]["reused"] == 1

    row = json.loads((tmp_path / "manifest.jsonl").read_text())
    assert row["sha256"] == hashlib.sha256(body).hexdigest()
    assert len(list((tmp_path / "pdfs").rglob("*.pdf"))) == 1
    assert calls == [PDF_URL, PDF_URL]


def test_old_cdn_is_used_when_the_same_path_is_missing_on_new_cdn(tmp_path):
    current = PDF_URL.replace("cafef1.", "cafefnew.")
    body = _pdf()
    visited = []

    def transport(request):
        visited.append(str(request.url))
        if request.url.host == "cafefnew.mediacdn.vn":
            return httpx.Response(404)
        return httpx.Response(200, content=body, headers={"Content-Type": "application/pdf"})

    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        with _download(client, current, 1024 * 1024, tmp_path) as artifact:
            path, digest, size, final_url = artifact
            assert path.read_bytes() == body
            assert digest == hashlib.sha256(body).hexdigest()
            assert size == len(body) and final_url == PDF_URL
        assert not list(tmp_path.iterdir())
    assert visited == [current, PDF_URL]


def test_retry_after_and_interrupted_download_are_retried_without_partial_bytes(
    tmp_path, monkeypatch,
):
    body = _pdf()
    waits = []
    calls = []
    monkeypatch.setattr("app.contexts.ingestion.infrastructure.cafef_http.time.sleep", waits.append)

    class Truncated(httpx.SyncByteStream):
        def __iter__(self):
            yield b"%PDF-" + b"z" * 65536
            raise httpx.ReadError("connection interrupted")

    def transport(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "3"})
        headers = {"Content-Type": "application/pdf"}
        if len(calls) == 2:
            return httpx.Response(200, stream=Truncated(), headers=headers)
        return httpx.Response(200, content=body, headers=headers)

    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        with _download(client, PDF_URL, 1024 * 1024, tmp_path) as artifact:
            assert artifact[0].read_bytes() == body
            assert artifact[1] == hashlib.sha256(body).hexdigest()
        assert not list(tmp_path.iterdir())
    assert len(calls) == 3 and waits[0] == 3 and 2 <= waits[1] <= 2.25


def test_html_served_as_pdf_is_not_kept(tmp_path):
    transport = httpx.MockTransport(lambda request: httpx.Response(
        200, content=b"<html>error</html>", headers={"Content-Type": "application/pdf"},
    ))
    with httpx.Client(transport=transport) as client:
        with pytest.raises(ValueError, match="Invalid PDF header"):
            with _download(client, PDF_URL, 1024 * 1024, tmp_path):
                pytest.fail("HTML was accepted as PDF")
    assert not list(tmp_path.iterdir())


def test_long_retry_after_leaves_pdf_queued_until_later_run(tmp_path):
    calls = []

    def transport(request):
        calls.append(request)
        return httpx.Response(429, headers={"Retry-After": "120"})

    def run(client):
        return run_collection(
            client, tmp_path, ISSUERS, start=DAY_ONE, end=DAY_ONE, mode="incremental",
            max_documents=10, max_bytes=1024 * 1024, ocr=None, overlap=3, discovery=Discovery(),
        )

    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        assert run(client)["inventory"] == {"retry": 1}
        again = run(client)
        assert again["counts"]["retry_waiting"] == 1
    assert len(calls) == 1


def test_other_company_or_scope_in_prose_does_not_verify_a_report():
    company = "Cong ty co phan Sao Mai"
    hints = {"year": 2026, "quarter": 3, "report_scope": "consolidated"}
    for pages in (
        [(1, f"{company}. Van ban truyen thong"),
         (2, "Cong ty co phan Khac. Bao cao tai chinh hop nhat quy III nam 2026")],
        [(1, f"{company}. Bao cao tai chinh rieng quy III nam 2026. "
          "Lien he bao cao hop nhat o tai lieu khac")],
    ):
        assert _read_identity(pages, company, hints)["verification"] == "review"


def test_scanned_cover_is_rechecked_locally_once_on_exact_saved_pdf(tmp_path, monkeypatch):
    with pymupdf.open(stream=_pdf(explicit_period=True)) as text_pdf, pymupdf.open() as scan:
        cover = scan.new_page()
        cover.insert_image(cover.rect, pixmap=text_pdf[0].get_pixmap())
        body = scan.tobytes(deflate=True)

    native = inspect_report(body, ISSUERS["AAA"]["company_name"], {})
    assert native["verification_reason"] == "PDF needs local OCR for identity"
    downloads = []
    attempts = []

    def transport(request):
        downloads.append(str(request.url))
        return httpx.Response(200, content=body, headers={"Content-Type": "application/pdf"})

    def mock_local_ocr(command, **_kwargs):
        attempts.append(command)
        text = b"Cong ty co phan Sao Mai\nBao cao tai chinh hop nhat quy III nam 2026\n"
        return SimpleNamespace(stdout=text + b"Ket thuc ngay 30 thang 09 nam 2026")

    monkeypatch.setattr("app.contexts.ingestion.infrastructure.cafef_pdf.subprocess.run", mock_local_ocr)
    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        discovery = Discovery()
        assert _run(client, tmp_path, discovery)["inventory"] == {"review": 1}
        assert attempts == []
        options = {"ocr": "/local/tesseract", "max_identity_rechecks": 1}
        confirmed = _run(client, tmp_path, discovery, **options)
        assert confirmed["counts"]["reverified_verified"] == 1
        assert _run(client, tmp_path, discovery, **options)["counts"].get("reverified", 0) == 0

    assert len(downloads) == len(attempts) == 1
    record = json.loads((tmp_path / "manifest.jsonl").read_text(encoding="utf-8"))
    assert record["verification_method"] == "local_ocr"
    assert record["sha256"] == hashlib.sha256(body).hexdigest()
    assert record["period_end"] == "2026-09-30"


def test_interim_cover_with_march_close_confirms_first_quarter_with_matching_source():
    company = "Cong ty co phan Sao Mai"
    cover = f"{company} Bao cao tai chinh hop nhat giua nien do tai ngay 31 thang 3 nam 2025"
    hints = {"report_frequency": "quarterly", "quarter": 1, "year": 2025}
    assert _read_identity([(1, cover)], company, hints)["period_end"] == "2025-03-31"
    assert _read_identity([(1, cover)], company, {**hints, "quarter": 2})["verification"] == "review"
    previous_period = cover.replace("tai ngay", "cho ky ke toan truoc tai ngay")
    assert _read_identity([(1, previous_period)], company, hints)["verification"] == "review"


def test_scan_quarter_and_financial_position_heading_use_specific_source_evidence():
    company = "Cong ty co phan Sao Mai"
    hints = {"year": 2026, "quarter": 3, "report_scope": "consolidated"}
    pages = [(1, f"{company}. Bao cao tai chinh. "
              "Bao cao tinh hinh tai chinh hop nhat quy ill nam 2026"
              " tai ngay 30 thang 09 nam 2026")]
    result = _read_identity(pages, company, hints)
    assert result["verification"] == "verified"
    assert result["fiscal_quarter"] == 3
    assert result["period_end"] == "2026-09-30"
    assert _read_identity(pages, company, {**hints, "quarter": 2})["verification"] == "review"
    assert _read_identity(pages, company, {**hints, "year": 2025})["verification"] == "review"


def test_period_end_on_later_matching_statement_beats_cover_without_date():
    company = "Cong ty co phan Sao Mai"
    pages = [
        (1, f"{company} Bao cao tai chinh hop nhat quy III nam 2026"),
        (2, f"{company} Bao cao tinh hinh tai chinh rieng quy III nam 2026 "
            "tai ngay 30 thang 09 nam 2026"),
        (3, f"{company} Bao cao tinh hinh tai chinh hop nhat quy III nam 2026 "
            "tai ngay 30 thang 09 nam 2026"),
    ]
    result = _read_identity(pages, company, {"quarter": 3, "year": 2026})
    assert result["report_scope"] == "consolidated"
    assert result["period_end"] == "2026-09-30"
    assert result["verification_page"] == 3


def test_reviewed_quarter_two_can_be_verified_as_half_year_only_with_pdf_period():
    company = "Cong ty co phan Sao Mai"
    hints = {
        "report_frequency": "quarterly", "quarter": 2, "year": 2026,
        "reviewed": True, "report_scope": "consolidated",
    }
    cover = f"{company} Bao cao tai chinh hop nhat cho ky 6 thang nam 2026"
    pages = [(1, cover + " ket thuc ngay 30 thang 06 nam 2026")]
    assert _read_identity(pages, company, hints)["report_frequency"] == "semiannual"
    assert _read_identity(pages, company, {**hints, "reviewed": False})["verification"] == "review"
    assert _read_identity([(1, cover)], company, hints)["verification"] == "review"


@pytest.mark.parametrize(("heading", "hints", "outcome"), [
    ("hợp nhất giữa niên độ tại ngày 30 tháng 6 năm 2023 và cho giai đoạn "
     "từ ngày 1 tháng 1 năm 2023 đến ngày 30 tháng 6 năm 2023", {}, "semiannual"),
    ("riêng bán niên cho kỳ từ ngày 01/01/2025 đến ngày 30/06/2025",
     {"year": 2025, "report_scope": "separate"}, "semiannual"),
    ("hợp nhất quý II năm 2023 tại ngày 30/06/2023", {}, "quarterly"),
    ("hợp nhất giữa niên độ tại ngày 30/06/2023", {}, "review"),
    ("hợp nhất giữa niên độ tại ngày 30/06/2023 và cho giai đoạn "
     "từ ngày 01/04/2023 đến ngày 30/06/2023", {}, "review"),
    ("hợp nhất giữa niên độ cho kỳ từ ngày 01/01/2022 đến ngày 30/06/2023", {}, "review"),
    ("hợp nhất giữa niên độ tại ngày 30/06/2022 và cho kỳ "
     "từ ngày 01/01/2023 đến ngày 30/06/2023", {}, "review"),
    ("hợp nhất giữa niên độ tại ngày 30/06/2023 ghi chú kỳ so sánh "
     "từ ngày 01/01/2023 đến ngày 30/06/2023", {}, "review"),
    ("hợp nhất giữa niên độ cho kỳ từ ngày 01/01/2023 đến ngày 30/06/2023",
     {"year": 2024}, "review"),
    ("hợp nhất giữa niên độ cho kỳ từ ngày 01/01/2023 đến ngày 30/06/2023",
     {"quarter": 3}, "review"),
    ("hợp nhất giữa niên độ cho kỳ từ ngày 01/01/2023 đến ngày 30/06/2023",
     {"report_scope": "separate"}, "review"),
    ("hợp nhất giữa niên độ cho kỳ từ ngày 01/01/2023 đến ngày 30/06/2023",
     {"report_frequency": "annual", "quarter": None}, "review"),
    ("hợp nhất giữa niên độ cho kỳ từ ngày 01/01/2023 đến ngày 30/09/2023", {}, "review"),
])
def test_quarter_two_source_and_pdf_cover_have_compatible_reporting_intervals(heading, hints, outcome):
    company = "Công ty Cổ phần Doanh nghiệp Mẫu"
    source = {
        "year": 2023, "report_frequency": "quarterly", "quarter": 2,
        "report_scope": "consolidated", "reviewed": False, **hints,
    }
    cover = f"{company}\nBáo cáo tài chính {heading}"
    report = _read_identity([(1, cover)], company, source)
    if outcome == "review":
        assert report["verification"] == "review"
    else:
        assert report["verification"] == "verified"
        assert report["report_frequency"] == outcome
        assert report["period_end"] == f"{source['year']}-06-30"
        assert report["fiscal_quarter"] == (2 if outcome == "quarterly" else None)
        assert report["identity_evidence"]["period"]["page"] == 1
    assert _read_identity([(1, cover)], "Công ty Cổ phần Khác", source)["verification"] == "review"


@pytest.mark.parametrize(("cover", "hints", "expected"), [
    ("năm tài chính kết thúc ngày 31 tháng 12 năm 2022 và cho giai đoạn "
     "từ ngày 1 tháng 10 năm 2022 đến ngày 31 tháng 12 năm 2022", {}, "quarterly"),
    ("năm tài chính kết thúc ngày 31/12/2025 và cho kỳ từ ngày 01/10/2025 đến ngày 31/12/2025",
     {"year": 2025, "report_scope": "separate"}, "quarterly"),
    ("năm tài chính kết thúc ngày 31/12/2022 và cho kỳ từ ngày 01/10/2022 đến ngày 31/12/2022",
     {"report_frequency": "annual", "quarter": None}, "annual"),
    ("năm tài chính kết thúc ngày 31/12/2022", {}, "review"),
    ("năm tài chính kết thúc ngày 31/12/2022 và cho kỳ từ ngày 01/01/2022 đến ngày 31/12/2022",
     {}, "review"),
    ("năm tài chính kết thúc ngày 31/12/2022 và cho kỳ từ ngày 01/10/2021 đến ngày 31/12/2022",
     {}, "review"),
    ("năm tài chính kết thúc ngày 31/12/2022 và cho kỳ từ ngày 01/10/2022 đến ngày 30/12/2022",
     {}, "review"),
    ("năm tài chính kết thúc ngày 31/12/2022, cột so sánh cho kỳ từ ngày 01/10/2022 đến ngày 31/12/2022",
     {}, "review"),
    ("năm tài chính kết thúc ngày 31/12/2022 và cho kỳ từ ngày 01/10/2022 đến ngày 31/12/2022",
     {"quarter": 3}, "review"),
    ("năm tài chính kết thúc ngày 31/12/2022 và cho kỳ từ ngày 01/10/2022 đến ngày 31/12/2022",
     {"year": 2023}, "review"),
])
def test_year_end_cover_can_support_q4_only_with_an_explicit_matching_interval(cover, hints, expected):
    company = "Công ty Cổ phần Doanh nghiệp Mẫu"
    source = {
        "year": 2022, "report_frequency": "quarterly", "quarter": 4,
        "report_scope": "consolidated", **hints,
    }
    scope = "riêng" if source["report_scope"] == "separate" else "hợp nhất"
    page = f"{company}\nBáo cáo tài chính {scope} cho {cover}"
    report = _read_identity([(1, page)], company, source)
    if expected == "review":
        assert report["verification"] == "review"
    else:
        assert report["verification"] == "verified"
        assert report["report_frequency"] == expected
        assert report["period_end"] == f"{source['year']}-12-31"
        assert report["fiscal_quarter"] == (4 if expected == "quarterly" else None)
        assert report["identity_evidence"]["period"]["page"] == 1
    assert _read_identity([(1, page)], "Công ty Cổ phần Khác", source)["verification"] == "review"
    different_scope = "consolidated" if scope == "riêng" else "separate"
    mismatched = _read_identity([(1, page)], company, {**source, "report_scope": different_scope})
    assert mismatched["verification"] == "review"


@pytest.mark.parametrize(("scope_label", "hints"), [
    ("riêng", {"report_frequency": "semiannual", "report_scope": "separate"}),
    ("hợp nhất", {"report_frequency": "quarterly", "quarter": 2,
                  "reviewed": True, "report_scope": "consolidated"}),
])
def test_interim_heading_with_june_close_verifies_as_half_year(scope_label, hints):
    company = "Công ty Cổ phần Cơ khí Xăng dầu"
    title = f"{company} Báo cáo tài chính {scope_label} giữa niên độ đã được soát xét"
    pages = [(2, f"{title} cho kỳ kế toán kết thúc ngày 30/6/2026")]

    assert _read_identity(pages, company, {**hints, "year": 2026}) == {
        "verification": "verified",
        "report_scope": hints["report_scope"],
        "report_frequency": "semiannual",
        "fiscal_year": 2026,
        "fiscal_quarter": None,
        "period_end": "2026-06-30",
        "verification_page": 2,
        "identity_evidence": {
            "company": {"value": company, "page": 2},
            "period": {"value": "2026-06-30", "page": 2},
            "scope": {"value": hints["report_scope"], "page": 2},
        },
    }
    for ending in (
        "cho kỳ kế toán kết thúc ngày 30/9/2026",
        "9 tháng năm 2026, kỳ trước kết thúc ngày 30/6/2026",
        "năm 2026",
    ):
        result = _read_identity([(2, f"{title} {ending}")], company, hints)
        assert result["verification"] == "review"


@pytest.mark.parametrize(("company", "docket", "hints", "body", "expected"), [
    ("Cong ty Co phan Sao Mai", "30 thang 09 nam 2027", {},
     "Bao cao tai chinh tong hop cua cong ty duoc lap tren co so ke toan don tich", True),
    ("Cong ty Co phan Khac", "30 thang 09 nam 2027", {},
     "Bao cao tai chinh tong hop cua cong ty duoc lap tren co so ke toan don tich", False),
    ("Cong ty Co phan Sao Mai", "30 thang 09 nam 2026", {},
     "Bao cao tai chinh tong hop cua cong ty duoc lap tren co so ke toan don tich", False),
    ("Cong ty Co phan Sao Mai", "30 thang 09 nam 2027", {"report_scope": "separate"},
     "Bao cao tai chinh tong hop cua cong ty duoc lap tren co so ke toan don tich", False),
    ("Cong ty Co phan Sao Mai", "30 thang 09 nam 2027", {},
     "Tham khao bao cao tai chinh tong hop tu cong ty me", False),
    ("Cong ty Co phan Sao Mai", "30 thang 06 nam 2027", {"quarter": 2},
     "Bao cao tai chinh tong hop cua cong ty duoc lap tren co so ke toan don tich", False),
])
def test_balance_sheet_date_and_own_basis_confirm_report_scope(company, docket, hints, body, expected):
    known_company = "Cong ty Co phan Sao Mai"
    with pymupdf.open() as pdf:
        for index in range(9):
            page = pdf.new_page()
            if index == 0:
                page.insert_text((30, 50), f"{company}\nBao cao tai chinh")
            elif index == 1:
                page.insert_text((30, 50), f"Bao cao tinh hinh tai chinh\nTai ngay {docket}")
            elif index == 8:
                page.insert_text((30, 50), f"Co so lap bao cao tai chinh tong hop\n{body}")
        source = pdf.tobytes()
    result = inspect_report(source, known_company, {
        "year": 2027, "quarter": 3, "report_frequency": "quarterly", **hints,
    })
    assert (result["verification"] == "verified") is expected
    if expected:
        assert result["report_scope"] == "combined"
        assert result["fiscal_quarter"] == 3
        assert result["identity_evidence"] == {
            "company": {"value": known_company, "page": 1},
            "period": {"value": "2027-09-30", "page": 2},
            "scope": {"value": "combined", "page": 9},
        }


@pytest.mark.parametrize("statement_issuer", ["", "Cong ty co phan Khac\n"])
def test_second_quarter_needs_explicit_period_and_same_company(statement_issuer):
    company = "Cong ty Co phan Sao Mai"
    with pymupdf.open() as pdf:
        cover = pdf.new_page()
        cover.insert_text((30, 50), f"{company}\nBao cao tai chinh quy II nam 2027")
        position = pdf.new_page()
        position.insert_text((30, 50), f"{statement_issuer}Bao cao tinh hinh tai chinh\n"
                             "Tai ngay 30 thang 06 nam 2027")
        pdf.new_page()
        notes = pdf.new_page()
        notes.insert_text((30, 50), "Co so lap bao cao tai chinh tong hop\n"
                          "Bao cao tai chinh tong hop cua cong ty duoc lap tren co so don tich")
        facts = inspect_report(pdf.tobytes(), company, {
            "report_frequency": "quarterly", "quarter": 2, "year": 2027,
        })
    if statement_issuer:
        assert facts["verification"] == "review"
        assert facts["observations"] == ["page 2: company heading disagrees with source"]
    else:
        assert facts["verification"] == "verified"
        assert facts["fiscal_quarter"] == 2
        assert facts["identity_evidence"]["scope"] == {"value": "combined", "page": 4}


def test_local_scope_search_stops_after_matching_basis_page(monkeypatch):
    pages = []
    company = "Cong ty Co phan Sao Mai"

    def scan_page(page, _ocr, _dpi, _mode):
        pages.append(page.number + 1)
        return {
            1: f"{company}\nBao cao tai chinh",
            2: "Bao cao tinh hinh tai chinh\nTai ngay 30 thang 09 nam 2027",
            9: "Co so lap bao cao tai chinh tong hop\n"
               "Bao cao tai chinh tong hop cua cong ty duoc lap tren co so don tich",
        }.get(page.number + 1, "")

    monkeypatch.setattr("app.contexts.ingestion.infrastructure.cafef_pdf._ocr_text", scan_page)
    with pymupdf.open() as pdf:
        for _ in range(25):
            pdf.new_page()
        facts = inspect_report(pdf.tobytes(), company, {
            "report_frequency": "quarterly", "quarter": 3, "year": 2027,
        }, ocr="/local/tesseract")
    assert facts["verification"] == "verified"
    assert facts["identity_evidence"]["scope"] == {"value": "combined", "page": 9}
    assert pages == [1, 2, 3, 7, 8, 9]


def test_full_text_cover_completes_identity_without_reading_following_pages(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("A complete cover should not need additional pages or OCR")

    monkeypatch.setattr("app.contexts.ingestion.infrastructure.cafef_pdf._pdf_pages", unexpected)
    monkeypatch.setattr("app.contexts.ingestion.infrastructure.cafef_pdf._ocr_text", unexpected)
    facts = inspect_report(_pdf(explicit_period=True), ISSUERS["AAA"]["company_name"], {},
                           ocr="/local/tesseract")
    assert facts["verification"] == "verified"
    assert facts["period_end"] == "2026-09-30"
    assert facts["verification_page"] == 1


@pytest.mark.parametrize("recovered", [True, False])
def test_scan_recovers_missing_date_digits_from_cover_before_reading_later_pages(
    monkeypatch, recovered,
):
    company = "Cong ty co phan Sao Mai"
    heading = (f"{company} Bao cao tai chinh hop nhat giua nien do tai ngay 30 thang 6 nam 2025 "
               "va cho giai doan tu ngay {start} nam 2025 den ngay 30 thang 6 nam 2025")
    calls = []

    def scan_page(page, _ocr, _dpi, mode, *, clip=None, language="vie+eng"):
        calls.append((page.number + 1, mode, clip is not None, language))
        if page.number != 0:
            return ""
        start = "1 thang 1" if clip is not None and recovered else "| thang |"
        return heading.format(start=start)

    monkeypatch.setattr("app.contexts.ingestion.infrastructure.cafef_pdf._ocr_text", scan_page)
    with pymupdf.open(stream=_pdf(explicit_period=True)) as source, pymupdf.open() as scan:
        cover = scan.new_page()
        cover.insert_image(cover.rect, pixmap=source[0].get_pixmap())
        scan.new_page()
        facts = inspect_report(scan.tobytes(), company, {
            "report_frequency": "quarterly", "quarter": 2, "year": 2025,
        }, ocr="/local/tesseract")
    if recovered:
        assert facts["verification"] == "verified"
        assert facts["report_frequency"] == "semiannual"
        assert facts["period_end"] == "2025-06-30"
        assert all(item["page"] == 1 for item in facts["identity_evidence"].values())
        assert calls == [(1, "11", False, "vie+eng"), (1, "6", True, "vie")]
    else:
        assert facts["verification"] == "review"
        assert calls[:2] == [(1, "11", False, "vie+eng"), (1, "6", True, "vie")]


def test_recheck_keeps_previous_bytes_when_the_same_source_url_changes(tmp_path):
    old = _pdf()
    with pymupdf.open(stream=old) as pdf:
        pdf[0].insert_text((40, 110), "Da dinh chinh")
        corrected = pdf.tobytes()
    bodies = iter([old, corrected])

    def transport(request):
        return httpx.Response(
            200, content=next(bodies), headers={"Content-Type": "application/pdf"},
        )

    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        first = _run(client, tmp_path, Discovery())
        second = _run(client, tmp_path, Discovery(), recheck=True)
        assert first["inventory"] == second["inventory"] == {"verified": 1}

    rows = [
        json.loads(line) for line in (tmp_path / "manifest.jsonl").read_text().splitlines()
    ]
    assert len(rows) == 2
    assert {row["current"]: row["sha256"] for row in rows} == {
        True: hashlib.sha256(corrected).hexdigest(), False: hashlib.sha256(old).hexdigest(),
    }
    assert all("replaces_sha256" not in row for row in rows)


def test_corrupt_local_copy_is_quarantined_and_fetched_again(tmp_path):
    body = _pdf()
    calls = []

    def transport(request):
        calls.append(str(request.url))
        return httpx.Response(200, content=body, headers={"Content-Type": "application/pdf"})

    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        _run(client, tmp_path, Discovery())
        path = next((tmp_path / "pdfs").rglob("*.pdf"))
        path.write_bytes(b"damaged")
        second = _run(client, tmp_path, Discovery())

    assert second["inventory"] == {"verified": 1}
    assert second["counts"]["invalid_local_quarantined"] == 1
    assert path.read_bytes() == body
    assert next((tmp_path / "quarantine").glob("*.pdf")).read_bytes() == b"damaged"
    assert calls == [PDF_URL, PDF_URL]


def test_gap_is_scanned_even_if_next_invocation_requests_only_the_current_day(tmp_path):
    body = _pdf()
    windows = []

    class RecordingDiscovery(Discovery):
        def aggregate(self, first, through):
            windows.append((first, through))
            return super().aggregate(first, through)

    def transport(request):
        return httpx.Response(200, content=body, headers={"Content-Type": "application/pdf"})

    after_gap = date(2026, 10, 24)
    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        _run(client, tmp_path, RecordingDiscovery())
        _run(client, tmp_path, RecordingDiscovery(), after_gap, start=after_gap)
    assert any(start <= DAY_TWO <= end for start, end in windows[1:])
    assert windows[-1][1] == after_gap


def test_later_issuer_batch_starts_at_its_original_enrollment_day(tmp_path):
    visited = []
    issuers = {**ISSUERS, "BBB": {**ISSUERS["AAA"], "ticker": "BBB"}}

    class RecordingDiscovery(Discovery):
        def aggregate(self, first, through):
            return []

        def issuer(self, ticker, first, through):
            visited.append((ticker, first, through))
            return []

    later = date(2026, 10, 24)
    with httpx.Client() as client:
        for day in (DAY_ONE, later):
            run_collection(
                client, tmp_path, issuers, start=day, end=day, mode="incremental", ocr=None,
                max_documents=1, max_bytes=1024, overlap=1, discovery=RecordingDiscovery(),
                max_issuer_scans=1,
            )
    assert visited == [("AAA", DAY_ONE, DAY_ONE), ("BBB", DAY_ONE, later)]


def test_collection_uses_december_listing_date_for_third_quarter_report(tmp_path):
    listed = datetime(2026, 12, 14, 16, 30, tzinfo=VIETNAM)
    record = replace(Discovery().aggregate(DAY_ONE, DAY_ONE)[0], observed_at=listed)
    body = _pdf(explicit_period=True)

    class DecemberDiscovery(Discovery):
        def aggregate(self, first, through):
            return [record] if first <= listed.date() <= through else []

    transport = httpx.MockTransport(lambda _: httpx.Response(
        200, content=body, headers={"Content-Type": "application/pdf"},
    ))
    with httpx.Client(transport=transport) as client:
        result = _run(client, tmp_path, DecemberDiscovery(), listed.date(), start=listed.date())

    assert result["discovery"]["complete"] is True
    assert result["counts"]["downloads_attempted"] == 1
    assert result["inventory"] == {"verified": 1}
    row = json.loads((tmp_path / "manifest.jsonl").read_text())
    assert datetime.fromisoformat(row["observed_at"]) == listed
    assert (row["fiscal_year"], row["fiscal_quarter"], row["period_end"]) == (2026, 3, "2026-09-30")


def test_healthy_daily_scan_finds_new_listing_inside_seven_day_overlap(tmp_path):
    beginning = date(2026, 10, 1)
    listed = datetime(2026, 10, 14, 16, 30, tzinfo=VIETNAM)
    record = replace(Discovery().aggregate(DAY_ONE, DAY_ONE)[0], observed_at=listed)
    body = _pdf(explicit_period=True)

    class LateDiscovery(Discovery):
        visible = False

        def aggregate(self, first, through):
            return [record] if self.visible and first <= listed.date() <= through else []

    discovery = LateDiscovery()
    transport = httpx.MockTransport(lambda _: httpx.Response(
        200, content=body, headers={"Content-Type": "application/pdf"},
    ))
    with httpx.Client(transport=transport) as client:
        initial = _run(client, tmp_path, discovery, start=beginning, overlap=7)
        discovery.visible = True
        daily = _run(client, tmp_path, discovery, DAY_TWO, start=beginning, overlap=7)

    assert initial["discovery"]["complete"] is True
    assert initial["inventory"] == {}
    assert daily["discovery"]["complete"] is True
    assert daily["discovery"]["audit_complete"] is None
    aggregate = next(key for key in daily["state"] if key.startswith("aggregate:"))
    channel = daily["discovery"]["channels"][aggregate]
    assert channel["cursor_before"] == DAY_ONE.isoformat()
    assert channel["cursor_after"] == DAY_TWO.isoformat()
    assert channel["start"] == "2026-10-13"
    assert channel["end"] == DAY_TWO.isoformat()
    assert daily["counts"]["downloads_attempted"] == 1
    assert daily["inventory"] == {"verified": 1}
    row = json.loads((tmp_path / "manifest.jsonl").read_text())
    assert datetime.fromisoformat(row["observed_at"]) == listed


def test_combined_audit_finds_old_late_item_and_preserves_daily_cursor_on_failure(tmp_path):
    beginning = date(2026, 10, 1)
    listed_date = date(2026, 10, 8)
    record = Discovery().aggregate(DAY_ONE, DAY_ONE)[0]
    body = _pdf()

    class LateDiscovery(Discovery):
        ready = False
        audit_broken = False

        def aggregate(self, first, through):
            if self.audit_broken and first == beginning:
                raise DiscoveryError("audit page 2 failed")
            if self.ready and first <= listed_date <= through:
                return [replace(record, observed_at=datetime.combine(listed_date, datetime.min.time(), VIETNAM))]
            return []

    discovery = LateDiscovery()
    transport = httpx.MockTransport(lambda _: httpx.Response(
        200, content=body, headers={"Content-Type": "application/pdf"},
    ))
    with httpx.Client(transport=transport) as client:
        _run(client, tmp_path, discovery, start=beginning)
        discovery.ready = discovery.audit_broken = True
        failed = _run(client, tmp_path, discovery, DAY_TWO, start=beginning, audit_start=beginning)
        discovery.audit_broken = False
        repaired = _run(client, tmp_path, discovery, DAY_TWO, start=beginning, audit_start=beginning)

    aggregate = next(key for key in failed["state"] if key.startswith("aggregate:"))
    assert failed["discovery"]["complete"] is True
    assert failed["discovery"]["audit_complete"] is False
    assert "audit page 2 failed" in failed["problems"][f"audit:{aggregate}"]
    assert failed["state"][aggregate] == repaired["state"][aggregate] == DAY_TWO.isoformat()
    assert repaired["discovery"]["audit_complete"] is True
    assert repaired["discovery"]["channels"][aggregate]["audit_backfill_start"] == beginning.isoformat()
    assert repaired["inventory"] == {"verified": 1}


def test_recheck_budgets_are_independent_and_failed_url_yields_to_others(tmp_path):
    record = Discovery().aggregate(DAY_ONE, DAY_ONE)[0]
    body = _pdf()
    first, second, third = [
        replace(record, source_identity=f"cafe:{label}", attachment_url=PDF_URL.replace("report", label))
        for label in ("first", "second", "third")
    ]
    calls = []
    failing = set()

    class MultipleReports(Discovery):
        records = [first, second]

        def aggregate(self, start, end):
            return self.records

    def transport(request):
        url = str(request.url)
        calls.append(url)
        return httpx.Response(
            200, content=b"not a PDF" if url in failing else body,
            headers={"Content-Type": "application/pdf"},
        )

    discovery = MultipleReports()
    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        _run(client, tmp_path, discovery)
        calls.clear()
        discovery.records.append(third)
        failing.add(first.attachment_url)
        settings = {"max_documents": 1, "recheck_budget": 1, "recheck_interval_days": 0, "retry_delay": 60}
        attempted = _run(client, tmp_path, discovery, **settings)
        assert calls == [third.attachment_url, first.attachment_url]
        calls.clear()
        continued = _run(client, tmp_path, discovery, **settings)

    assert attempted["inventory"] == {"verified": 3}
    assert attempted["counts"]["downloads_attempted"] == 1
    assert attempted["counts"]["recheck_failures"] == 1
    assert attempted["recheck"]["deferred"] == 1
    assert continued["counts"]["rechecked_unchanged"] == 1
    assert continued["recheck"]["waiting"] == 1
    assert calls == [second.attachment_url]


def test_recheck_one_url_updates_both_sources_and_keeps_previous_bytes_and_metadata(tmp_path):
    record = Discovery().aggregate(DAY_ONE, DAY_ONE)[0]
    old_pdf = _pdf(explicit_period=True)
    with pymupdf.open(stream=old_pdf) as pdf:
        pdf[0].insert_text((40, 110), "Da dinh chinh")
        corrected_pdf = pdf.tobytes()
    calls = []
    body = old_pdf

    class SharedURL(Discovery):
        title = "BCTC"

        def aggregate(self, start, end):
            return [replace(record, title=self.title)]

        def issuer(self, ticker, start, end):
            return [replace(record, source_identity="issuer:one", title=self.title)]

    def transport(request):
        calls.append(str(request.url))
        return httpx.Response(200, content=body, headers={"Content-Type": "application/pdf"})

    discovery = SharedURL()
    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        _run(client, tmp_path, discovery)
        calls.clear()
        discovery.title = "BCTC sua doi"
        unchanged = _run(client, tmp_path, discovery, recheck_budget=1, recheck_interval_days=0)
        rows = [json.loads(line) for line in (tmp_path / "manifest.jsonl").read_text().splitlines()]
        assert all(row["title"] == "BCTC" for row in rows)
        assert all(row["latest_source_observation"]["provenance"]["title"] == "BCTC sua doi" for row in rows)
        body = corrected_pdf
        replaced = _run(client, tmp_path, discovery, recheck_budget=1, recheck_interval_days=0)

    assert calls == [PDF_URL, PDF_URL]
    assert unchanged["counts"]["rechecked_unchanged"] == replaced["counts"]["rechecked_changed"] == 1
    history = [json.loads(line) for line in (tmp_path / "manifest.jsonl").read_text().splitlines()]
    assert {(row["current"], row["title"], row["sha256"]) for row in history} == {
        (False, "BCTC", hashlib.sha256(old_pdf).hexdigest()),
        (True, "BCTC sua doi", hashlib.sha256(corrected_pdf).hexdigest()),
    }
    assert len(history) == 4
    assert all(
        row.get("replaces_sha256") == (hashlib.sha256(old_pdf).hexdigest() if row["current"] else None)
        for row in history
    )
    with sqlite3.connect(tmp_path / "state.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM source_observation").fetchone() == (4,)


def test_legacy_archive_preserves_sources_without_treating_pagination_as_a_revision(tmp_path):
    record = Discovery().aggregate(DAY_ONE, DAY_ONE)[0]
    body = _pdf()

    class Listing(Discovery):
        title = "BCTC"
        page = 1

        def aggregate(self, first, through):
            return [replace(
                record, source_page_url=f"https://cafef.vn/source?page={self.page}",
                title=self.title, metadata={**record.metadata, "channel": "aggregate", "discovery_page": self.page},
            )]

    listing = Listing()
    transport = httpx.MockTransport(lambda _: httpx.Response(
        200, content=body, headers={"Content-Type": "application/pdf"},
    ))
    with httpx.Client(transport=transport) as client:
        _run(client, tmp_path, listing)
        with sqlite3.connect(tmp_path / "state.sqlite3") as db:
            db.execute("DROP TABLE source_observation")
            db.execute("DROP TABLE recheck_attempt")
        listing.page = 2
        _run(client, tmp_path, listing)
        with sqlite3.connect(tmp_path / "state.sqlite3") as db:
            assert db.execute("SELECT count(*) FROM source_observation").fetchone() == (0,)
        listing.title = "BCTC sua doi"
        _run(client, tmp_path, listing, recheck_budget=1, recheck_interval_days=0)

    with sqlite3.connect(tmp_path / "state.sqlite3") as db:
        observations = db.execute("SELECT observed_at, provenance FROM source_observation ORDER BY id").fetchall()
    assert [json.loads(provenance)["title"] for _, provenance in observations] == ["BCTC", "BCTC sua doi"]
    assert observations[0][0] is None and observations[1][0]
