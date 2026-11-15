from datetime import date

import httpx
import pytest
from app.contexts.ingestion.infrastructure.cafef_discovery import CafeFDiscovery, DiscoveryError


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
    assert records[-1].attachment_url.endswith("/BCTC/report")


def test_aggregate_refuses_to_advance_on_repeated_page():
    def respond(request):
        return _listing(2, _row("repeated", "2026-08-14T12:00:00+07:00"))

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(DiscoveryError, match="repeated a row"):
            CafeFDiscovery(client, page_size=1).aggregate(date(2026, 8, 14), date(2026, 8, 14))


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


def test_single_day_ceiling_splits_by_cafef_board(monkeypatch):
    from app.contexts.ingestion.infrastructure import cafef_discovery

    monkeypatch.setattr(cafef_discovery, "_AGGREGATE_COUNT_LIMIT", 4)

    def respond(request):
        board = request.url.params["center"]
        if not board:
            return _listing(4)
        row = {**_row(board, "2026-08-14T12:00:00+07:00"), "TradeCenterId": int(board)}
        return _listing(1, row)

    day = date(2026, 8, 14)
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        records = CafeFDiscovery(client).aggregate(day, day)
    assert {row.metadata["exchange_id"] for row in records} == {1, 2, 8, 9}


def test_issuer_does_not_follow_redirect_to_untrusted_host():
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(302, headers={"Location": "https://other.example/files"})

    with httpx.Client(transport=httpx.MockTransport(respond), follow_redirects=True) as client:
        with pytest.raises(DiscoveryError, match="request failed"):
            CafeFDiscovery(client).issuer("PMS", date(2026, 10, 26), date(2026, 10, 26))

    assert [request.url.host for request in requests] == ["cafef.vn"]
