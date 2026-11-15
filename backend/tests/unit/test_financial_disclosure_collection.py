import hashlib
import json
import sys
from datetime import date, datetime
from zoneinfo import ZoneInfo

import httpx
import pymupdf
import pytest
from app.contexts.ingestion.infrastructure.cafef_discovery import DiscoveryError, DiscoveryRecord
from app.contexts.ingestion.infrastructure.cafef_pdf import _read_identity
from scripts import download_financial_disclosures
from scripts.download_financial_disclosures import _download, run_collection

DAY_ONE = date(2026, 10, 20)
DAY_TWO = date(2026, 10, 21)
VIETNAM = ZoneInfo("Asia/Ho_Chi_Minh")
PDF_URL = "https://cafef1.mediacdn.vn/download/report.pdf"
ISSUERS = {"AAA": {"ticker": "AAA", "company_name": "Cong ty co phan Sao Mai", "exchange": "HOSE"}}


def _pdf():
    with pymupdf.open() as document:
        p = document.new_page()
        p.insert_text((36, 55), "Cong ty co phan Sao Mai")
        p.insert_text((36, 75), "Bao cao tai chinh hop nhat quy III nam 2026")
        return document.tobytes()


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


def _run(client, directory, discovery, end=DAY_ONE, *, start=DAY_ONE, recheck=False):
    return run_collection(
        client, directory, ISSUERS, start=start, end=end, mode="incremental",
        max_documents=10, max_bytes=1024 * 1024, ocr=None, overlap=3, discovery=discovery,
        retry_delay=0, recheck=recheck,
    )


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
