from datetime import date

import httpx
import pytest
from app.contexts.ingestion.infrastructure.cafef_discovery import (
    CafeFDiscovery,
    DiscoveryError,
    _explicit_report_hints,
    _hints,
    _issuer_hints,
)
from app.contexts.ingestion.infrastructure.cafef_reference import cafef_disclosure_reference


@pytest.mark.parametrize(("label", "scope"), [
    ("công ty mẹ", "parent"), ("parent company", "parent"),
    ("riêng", "separate"), ("separate", "separate"),
])
def test_disclosure_scope_preserves_explicit_parent_identity(label, scope):
    title = f"BCTC quý 1/2025 {label}"
    assert _explicit_report_hints(title, "FPT")["report_scope"] == {scope}
    assert _hints(title, "report.pdf", "M")["report_scope"] == scope


@pytest.mark.parametrize(("filename", "scope"), [
    ("FPT_BaoCaoTaiChinhMe.pdf", "parent"),
    ("FPT_CongTyMe.pdf", "parent"),
    ("FPT_ParentCompany.pdf", "parent"),
    ("FPT_BaoCaoTaiChinhRieng.pdf", "separate"),
])
def test_attachment_scope_preserves_parent_and_detects_separate_conflicts(filename, scope):
    title = "BCTC quý 1/2025 công ty mẹ"
    hints = _issuer_hints("FPT", title, title, None, filename)
    assert hints["disclosure_scope"] == ("parent" if scope == "parent" else None)
    assert hints["metadata_conflicts"] == (None if scope == "parent" else "report_scope")


@pytest.mark.parametrize("report_type", ["M", "MS"])
def test_nonconsolidated_type_code_remains_compatible_with_explicit_scope(report_type):
    assert _hints("BCTC quý 1/2025", "report.pdf", report_type)["report_scope"] == "separate"
    assert _hints("BCTC quý 1/2025 riêng", "report.pdf", report_type)["report_scope"] == "separate"
    parent = _hints("BCTC quý 1/2025 công ty mẹ", "report.pdf", report_type)
    assert parent["report_scope"] == "parent"


def _row(key, timestamp, *, ticker="FPT", report_type="H", filename="report.pdf"):
    return {
        "Id": key,
        "Symbol": ticker,
        "Content": "Báo cáo tài chính hợp nhất quý 2 năm 2026",
        "FileName": filename,
        "LinkFile": "/Images/Uploaded/DuLieuDownload/BCTC/" + filename,
        "CreateDate": timestamp,
        "CompanyName": "Công ty Cổ phần FPT",
        "Year": 2026,
        "Quarter": 2,
        "ReportType": report_type,
    }


def _listing(count, *rows):
    return httpx.Response(200, json={"Success": True, "Data": {"Count": count, "BctcList": rows}})


def test_aggregate_splits_at_ceiling_and_handles_unordered_pages_and_extensionless_pdf():
    calls = []

    def respond(request):
        start = request.url.params["startdate"]
        end = request.url.params["enddate"]
        page = request.url.params["pageindex"]
        calls.append((start, end, page))
        if start != end:
            return _listing(300, _row("truncated", "2026-08-15T12:00:00+07:00"))
        if start == "2026-08-14":
            if page == "1":
                return _listing(2, _row("early", "2026-08-14T11:00:00+07:00"))
            return _listing(2, _row("late", "2026-08-14T20:00:00+07:00", filename="report"))
        return _listing(
            1,
            _row(
                "h1",
                "2026-08-15T10:00:00+07:00",
                report_type="HS",
                filename="FPT_BCTC_hop20nhat20ban20nien_2026.pdf",
            ),
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        records = CafeFDiscovery(client, page_size=1).aggregate(
            date(2026, 8, 14),
            date(2026, 8, 15),
        )

    assert len(calls) == 4
    assert [record.metadata["disclosure_id"] for record in records] == ["h1", "early", "late"]
    assert records[0].metadata["report_frequency"] == "semiannual"
    assert records[0].metadata["quarter"] is None
    assert records[0].metadata["discovery_url"] == records[0].source_page_url
    assert cafef_disclosure_reference(records[0].source_page_url, "FPT") is None
    assert records[-1].attachment_url.endswith("/BCTC/report")


def test_disclosure_source_uses_canonical_detail_url_for_exact_issuer():
    given = "https://www.cafef.vn/du-lieu/PMS-2968421/Bao-Cao-Ban-Nien.chn?ref=test#attachment"
    expected = "https://cafef.vn/du-lieu/pms-2968421/bao-cao-ban-nien.chn"
    assert cafef_disclosure_reference(given, "PMS") == (expected, "2968421")
    assert cafef_disclosure_reference(given, "FPT") is None
    assert cafef_disclosure_reference(
        "https://cafef.vn@unexpected.example/du-lieu/pms-2968421/bao-cao-ban-nien.chn", "PMS"
    ) is None


def test_aggregate_refuses_to_advance_on_repeated_page():
    def respond(request):
        return _listing(2, _row("repeated", "2026-08-14T12:00:00+07:00"))

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(DiscoveryError, match="repeated a row"):
            CafeFDiscovery(client, page_size=1).aggregate(date(2026, 8, 14), date(2026, 8, 14))


def test_scoped_aggregate_counts_untracked_zip_but_only_validates_tracked_attachments():
    timestamp = "2026-09-16T12:00:00+07:00"
    untracked = _row("untracked", timestamp, ticker="TCB", filename="TCB_20Q2_BCTC_HNSX.zip")
    untracked["LinkFile"] = "Images/Uploaded/DuLieuDownload/2020/TCB_20Q2_BCTC_HNSX.zip"
    tracked = _row("tracked", timestamp)
    pages = []

    def respond(request):
        page = request.url.params["pageindex"]
        pages.append(page)
        return _listing(2, untracked if page == "1" else tracked)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        discovery = CafeFDiscovery(client, page_size=1)
        day = date(2026, 9, 16)
        found = discovery.aggregate(day, day, tickers=frozenset({"PMS", "FPT", "PTX"}))
        assert [record.source_identity for record in found] == ["cafef:aggregate:FPT:tracked"]
        assert pages == ["1", "2"]
        with pytest.raises(DiscoveryError, match="Unexpected CafeF attachment URL"):
            discovery.aggregate(day, day, tickers=frozenset({"FPT", "TCB"}))


def test_temporary_failure_on_later_page_can_finish_in_same_scan(monkeypatch):
    waits = []
    monkeypatch.setattr(
        "app.contexts.ingestion.infrastructure.cafef_http.time.sleep", waits.append,
    )
    calls = []

    def respond(request):
        page = request.url.params["pageindex"]
        calls.append(page)
        if calls == ["1", "2"]:
            return httpx.Response(503, headers={"Retry-After": "2"})
        return _listing(2, _row(page, "2026-08-14T12:00:00+07:00"))

    day = date(2026, 8, 14)
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        found = CafeFDiscovery(client, page_size=1).aggregate(day, day)
    assert [result.metadata["disclosure_id"] for result in found] == ["1", "2"]
    assert calls == ["1", "2", "2"] and waits == [2]


@pytest.mark.parametrize("scoped", [False, True])
def test_single_day_ceiling_splits_by_cafef_board(monkeypatch, scoped):
    from app.contexts.ingestion.infrastructure import cafef_discovery

    monkeypatch.setattr(cafef_discovery, "_AGGREGATE_COUNT_LIMIT", 4)

    def respond(request):
        board = request.url.params["center"]
        if not board:
            return _listing(4)
        ticker = "FPT" if board == "1" else "TCB"
        row = {**_row(board, "2026-08-14T12:00:00+07:00", ticker=ticker), "TradeCenterId": int(board)}
        return _listing(1, row)

    day = date(2026, 8, 14)
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        records = CafeFDiscovery(client).aggregate(day, day, tickers=frozenset({"FPT"}) if scoped else None)
    assert {row.metadata["exchange_id"] for row in records} == ({1} if scoped else {1, 2, 8, 9})


def test_issuer_does_not_follow_redirect_to_untrusted_host():
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(302, headers={"Location": "https://other.example/files"})

    with httpx.Client(transport=httpx.MockTransport(respond), follow_redirects=True) as client:
        with pytest.raises(DiscoveryError, match="request failed"):
            CafeFDiscovery(client).issuer("PMS", date(2026, 10, 26), date(2026, 10, 26))

    assert [request.url.host for request in requests] == ["cafef.vn"]
