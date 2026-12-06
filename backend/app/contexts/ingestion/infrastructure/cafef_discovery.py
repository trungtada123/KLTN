"""Discover CafeF financial disclosures without downloading their attachments."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

import httpx
from lxml import etree, html

from .cafef_http import retry_get
from .cafef_reference import cafef_disclosure_reference

CAFEF = "https://cafef.vn"
CAFEF_CDN = "https://cafefnew.mediacdn.vn"
CAFEF_PDF_HOSTS = frozenset({"cafefnew.mediacdn.vn", "cafef1.mediacdn.vn"})
_LOCAL_TIME = ZoneInfo("Asia/Ho_Chi_Minh")
_TICKER = re.compile(r"[A-Z0-9]{2,12}")
_ISSUER_PAGE_SIZE = 30
# The unfiltered public list reports 300 even when narrower queries return more in total.
_AGGREGATE_COUNT_LIMIT = 300
_AGGREGATE_BOARDS = (1, 2, 8, 9)


class DiscoveryError(RuntimeError):
    """The source could not be read through the end of the requested window."""


@dataclass(frozen=True, slots=True)
class DiscoveryRecord:
    ticker: str
    source_identity: str
    source_page_url: str
    attachment_url: str
    original_filename: str
    title: str
    observed_at: datetime
    metadata: dict[str, str | int | bool | None]
    company_name: str | None = None


def checked_pdf_url(url: str) -> str:
    """Accept only public HTTPS attachments on CafeF's two observed CDN hosts."""
    parts = urlsplit(url)
    path = parts.path.casefold()
    if (
        parts.scheme != "https"
        or parts.netloc.casefold() not in CAFEF_PDF_HOSTS
        or not (path.endswith(".pdf") or path.startswith("/images/uploaded/dulieudownload/bctc/"))
        or parts.fragment
    ):
        raise DiscoveryError("Unexpected CafeF attachment URL")
    return url


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFD", text.casefold().replace("đ", "d"))
    return "".join(char for char in text if not unicodedata.combining(char))


def _timestamp(value: object) -> datetime:
    if not isinstance(value, str):
        raise DiscoveryError("CafeF list entry is missing its date")
    try:
        if marker := re.fullmatch(r"/Date\((\d+)\)/", value):
            return datetime.fromtimestamp(int(marker[1]) / 1000, UTC).astimezone(_LOCAL_TIME)
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if timestamp.utcoffset() is not None:
            return timestamp.astimezone(_LOCAL_TIME)
    except (ValueError, OverflowError, OSError):
        pass
    raise DiscoveryError("Unrecognized CafeF list date")


def _hints(
    title: str,
    filename: str,
    report_type: str | None = None,
    *,
    year: int | None = None,
    quarter: int | None = None,
) -> dict[str, str | int | bool | None]:
    heading = _fold(title)
    packed = re.sub(r"[^a-z0-9]", "", heading + " " + _fold(filename))
    filename_words = _fold(filename)
    filename_words = re.sub(r"(?<=[a-z])20(?=[a-z])", " ", filename_words)
    cues = heading + " " + re.sub(r"[^a-z0-9]+", " ", filename_words)
    reviewed = any(word in cues for word in ("soat xet", "reviewed")) or (
        bool(report_type) and report_type.endswith("S")
    )
    semiannual = any(
        word in cues for word in ("ban nien", "sau thang", "6 thang", "semiannual", "half year")
    )
    semiannual = semiannual or "bannien" in packed
    q = re.search(r"(?:\bquy\s*|\bq)([1-4])\b", cues)
    y = re.search(r"\b(20\d{2})\b", heading)
    quarter = quarter if quarter in (1, 2, 3, 4) else int(q[1]) if q else None
    if semiannual:
        frequency = "semiannual"
        quarter = None
    elif quarter is not None or re.search(r"\bquy (?:iv|iii|ii|i)\b", heading):
        frequency = "quarterly"
    elif re.search(r"\bnam\s+20\d{2}\b", heading) or "annual" in cues:
        frequency = "annual"
    else:
        frequency = None
    if "tong hop" in cues or "tonghop" in packed:
        scope = "combined"
    elif (report_type and report_type.startswith("H")) or "hop nhat" in cues or "hopnhat" in packed:
        scope = "consolidated"
    elif any(word in cues for word in ("cong ty me", "parent company")) or any(
        word in packed for word in ("congtyme", "baocaotaichinhme", "parentcompany")
    ):
        scope = "parent"
    # M/MS is a non-consolidated feed category, also used for separate reports.
    # Only an explicit parent-company label establishes the narrower identity.
    elif (report_type and report_type.startswith("M")) or "rieng" in cues:
        scope = "separate"
    else:
        scope = None
    return {
        "report_type": report_type,
        "year": year if year is not None else int(y[1]) if y else None,
        "quarter": quarter,
        "report_frequency": frequency,
        "report_scope": scope,
        **({"report_scope_from_type": True} if (
            scope == "separate" and report_type in {"M", "MS"}
            and not re.search(r"\b(?:rieng|separate)\b", cues)
            and "baocaotaichinhrieng" not in packed
        ) else {}),
        "reviewed": reviewed,
        "correction": any(word in heading for word in ("dinh chinh", "dieu chinh", "thay the")),
    }


_REPORT_TITLE = re.compile(
    r"^(?:(?:cbtt|cong bo thong tin|cong bo|dinh chinh|dieu chinh|thay the)"
    r"(?: ve)?[ :.-]+)*(?:bao cao tai chinh|bctc)\b"
)
_QUARTER_NUMBERS = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "1": 1, "2": 2, "3": 3, "4": 4}
_PERIOD_SCOPE = r"hop nhat|tong hop|cong ty me|rieng(?: le)?"
_PERIOD_YEAR = (
    rf"(?:\s+(?:{_PERIOD_SCOPE}))?(?:\s*(?:[/.-]|nam)\s*|\s+)"
    r"(20\d{2})(?!\s*[-–]\s*\d)\b"
)
_QUARTER_PERIOD = re.compile(rf"\b(?:quy\s*|q\s*)(iv|iii|ii|i|[1-4])\b{_PERIOD_YEAR}")
_HALF_YEAR_PERIOD = re.compile(
    rf"\b(?:ban nien|(?:6|sau) thang dau(?: nam)?)\b{_PERIOD_YEAR}"
)
_ANNUAL_PERIOD = re.compile(
    rf"^\s*(?:(?:{_PERIOD_SCOPE}|da kiem toan|kiem toan|cho)\s+)*"
    r"nam(?: tai chinh)?\s+(20\d{2})(?!\s*[-–]\s*\d)\b"
)
_SCOPE_PATTERNS = {
    "consolidated": r"\b(?:hop nhat|consolidated)\b",
    "combined": r"\b(?:tong hop|combined)\b",
    "parent": r"\b(?:cong ty me|parent company)\b",
    "separate": r"\b(?:rieng|separate)\b",
}
_ATTACHMENT_SCOPES = {
    "consolidated": r"\b(?:baocaotaichinhhopnhat|consolidatedfinancialstatements)\b",
    "combined": r"\b(?:baocaotaichinhtonghop|combinedfinancialstatements)\b",
    "parent": r"\b(?:baocaotaichinhme|congtyme|parentcompany)\b",
    "separate": r"\bbaocaotaichinhrieng\b",
}
_PARTS = (
    ("thuyetminh", "notestofinancialstatements"),
    ("baocaoketquahoatdongkinhdoanh", "incomestatement"),
    ("baocaoluuchuyentiente", "cashflowstatement"),
    ("bangcandoiketoan", "bangcandoi", "balancesheet"),
)


def _detail_text(disclosure: html.HtmlElement, xpath: str) -> str | None:
    nodes = disclosure.xpath(xpath)
    return (" ".join(nodes[0].text_content().split()) or None) if len(nodes) == 1 else None


def _explicit_report_hints(text: str, ticker: str) -> dict[str, set[str | int]]:
    """Read identity claims that can be quoted from a single disclosure heading."""
    heading = re.sub(rf"^{ticker}\s*:\s*", "", _fold(text), flags=re.IGNORECASE)
    if not (title := _REPORT_TITLE.match(heading)):
        return {}
    heading = heading[title.end():]
    quarters = _QUARTER_PERIOD.findall(heading)
    half_years = _HALF_YEAR_PERIOD.findall(heading)
    annual = _ANNUAL_PERIOD.match(heading)
    frequencies: set[str | int] = set()
    years: set[str | int] = {int(year) for _, year in quarters} | {int(year) for year in half_years}
    if quarters:
        frequencies.add("quarterly")
    if half_years:
        frequencies.add("semiannual")
    if annual:
        frequencies.add("annual")
        years.add(int(annual[1]))
    scope: set[str | int] = set() if re.search(r"\b(?:khong|chua)\b", heading) else {
        value for value, pattern in _SCOPE_PATTERNS.items() if re.search(pattern, heading)
    }
    return {
        "year": years,
        "quarter": {_QUARTER_NUMBERS[quarter] for quarter, _ in quarters},
        "report_frequency": frequencies,
        "report_scope": scope,
    }


def _issuer_hints(
    ticker: str, listing_title: str, detail_title: str | None,
    description_heading: str | None, filename: str,
) -> dict[str, str | int | bool | None]:
    hints = _hints(listing_title, filename)
    title_facts = _explicit_report_hints(detail_title or "", ticker)
    description_facts = {}
    if description_heading and len(description_heading) <= 180 and not re.search(
        r"[.!?;](?:\s|$)|\b(?:kem|tham chieu|doi chieu|cung ky)\b", _fold(description_heading),
    ):
        description_facts = _explicit_report_hints(description_heading, ticker)
    listing_facts = _explicit_report_hints(listing_title, ticker)
    filename_words = re.sub(r"[^a-z0-9]+", " ", _fold(filename))
    filename_facts = _explicit_report_hints(f"BCTC {filename_words}", ticker)
    filename_facts["report_scope"].update(
        scope for scope, pattern in _ATTACHMENT_SCOPES.items() if re.search(pattern, filename_words)
    )
    conflicts = []
    for field, key in (
        ("year", "disclosure_year"), ("quarter", "disclosure_quarter"),
        ("report_frequency", "disclosure_frequency"), ("report_scope", "disclosure_scope"),
    ):
        direct = title_facts.get(field, set()) | description_facts.get(field, set())
        other = listing_facts.get(field, set()) | filename_facts.get(field, set())
        if len(direct | other) > 1:
            conflicts.append(field)
            hints[field] = None
            hints[key] = None
        else:
            hints[key] = next(iter(direct), None)
            if direct:
                hints[field] = hints[key]
    if hints["disclosure_frequency"] in {"semiannual", "annual"} and "quarter" not in conflicts:
        hints["quarter"] = None
    hints["metadata_conflicts"] = ",".join(conflicts) or None
    return hints


def _attachment_labels(filename: str) -> tuple[str | None, str]:
    normalized = _fold(filename)
    language = next(
        (
            lang.lower()
            for lang in ("VI", "EN")
            if re.search(rf"\b{lang.lower()}\b", normalized.replace("_", " "))
        ),
        None,
    )
    packed = re.sub(r"[^a-z0-9]", "", normalized)
    if any(token in packed for token in ("congbothongtin", "disclosure")):
        role = "scope_notice"
    elif any(
        token in packed for token in ("giaitrinh", "explanation", "explaination", "explannation")
    ):
        role = "supporting"
    elif any(token in packed for group in _PARTS for token in group):
        role = "component"
    elif any(token in packed for token in ("baocaotaichinh", "financialstatements", "bctc")):
        role = "statement"
    else:
        role = "unclassified"
    return language, role


class CafeFDiscovery:
    """Read the public aggregate list and supplementary issuer disclosure pages."""

    def __init__(self, client: httpx.Client, *, page_size: int = 30, max_pages: int = 30):
        if not 1 <= page_size <= 100 or max_pages < 1:
            raise ValueError("Invalid CafeF pagination limits")
        self.client = client
        self.page_size = page_size
        self.max_pages = max_pages

    def _get(self, url: str) -> httpx.Response:
        def request():
            response = self.client.get(url, follow_redirects=False)
            response.raise_for_status()
            return response

        try:
            return retry_get(request)
        except httpx.HTTPError as error:
            detail = (
                f"HTTP {error.response.status_code}"
                if isinstance(error, httpx.HTTPStatusError) else type(error).__name__
            )
            raise DiscoveryError(f"CafeF request failed for {url} ({detail})") from error

    def _html(self, url: str) -> html.HtmlElement:
        try:
            return html.fromstring(self._get(url).content.decode("utf-8"))
        except (ValueError, etree.LxmlError) as error:
            raise DiscoveryError(f"Malformed CafeF page at {url}") from error

    def aggregate(
        self, start: date, end: date, *, ticker: str | None = None,
        tickers: frozenset[str] | None = None,
    ) -> list[DiscoveryRecord]:
        if start > end or (ticker is not None and not _TICKER.fullmatch(ticker)):
            raise ValueError("Invalid CafeF aggregate issuer or date range")
        if tickers is not None and (ticker is not None or not tickers
                                    or not all(_TICKER.fullmatch(code) for code in tickers)):
            raise ValueError("Invalid CafeF aggregate issuer scope")
        rows = self._aggregate_window(start, end, ticker, tickers)
        return [record for record in rows.values() if record is not None]

    def _aggregate_window(
        self, start: date, end: date, ticker: str | None, tickers: frozenset[str] | None,
        *, board: int | None = None,
    ) -> dict[str, DiscoveryRecord | None]:
        records: dict[str, tuple[datetime, DiscoveryRecord | None]] = {}
        expected_count = None
        for page in range(1, self.max_pages + 1):
            url = (
                f"{CAFEF}/du-lieu/ajax/ajaxcongbothongtin.ashx"
                f"?symbol={ticker or ''}&pageindex={page}"
                f"&pagesize={self.page_size}&reporttype=&startdate={start}&enddate={end}"
                f"&center={board if board is not None else ''}"
            )
            payload = self._get(url)
            try:
                result = payload.json()
                data = result["Data"]
                rows, count = data["BctcList"], data["Count"]
            except (ValueError, TypeError, KeyError) as error:
                raise DiscoveryError("Malformed CafeF aggregate response") from error
            if (
                result.get("Success") is not True
                or type(count) is not int
                or count < 0
                or not isinstance(rows, list)
            ):
                raise DiscoveryError("CafeF aggregate did not confirm its report count")
            if page == 1 and count >= _AGGREGATE_COUNT_LIMIT:
                if start == end:
                    if board is not None:
                        raise DiscoveryError(
                            f"CafeF aggregate count ceiling reached on {start}, board {board}"
                        )
                    partitioned = {}
                    for code in _AGGREGATE_BOARDS:
                        for key, record in self._aggregate_window(
                            start, end, ticker, tickers, board=code,
                        ).items():
                            if key in partitioned:
                                raise DiscoveryError("CafeF repeated a disclosure across boards")
                            partitioned[key] = record
                    if len(partitioned) < count:
                        raise DiscoveryError(
                            f"CafeF board partitions do not cover the reported count on {start}"
                        )
                    return partitioned
                midpoint = start + (end - start) // 2
                earlier = self._aggregate_window(start, midpoint, ticker, tickers, board=board)
                later = self._aggregate_window(
                    midpoint + timedelta(days=1), end, ticker, tickers, board=board,
                )
                if earlier.keys() & later.keys():
                    raise DiscoveryError("CafeF repeated disclosures across split date windows")
                return {**later, **earlier}
            if page == 1:
                expected_count = count
            if count != expected_count:
                raise DiscoveryError("CafeF aggregate count changed while paging")
            if len(rows) > self.page_size or len(records) + len(rows) > count:
                raise DiscoveryError("CafeF aggregate exceeded its reported count")
            for row in rows:
                code, key, seen_at = self._aggregate_identity(row)
                identity = f"cafef:aggregate:{code}:{key}"
                if identity in records or (ticker is not None and code != ticker):
                    raise DiscoveryError("CafeF aggregate changed issuer or repeated a row")
                exchange = row.get("TradeCenterId")
                if board is not None and (type(exchange) is not int or exchange != board):
                    raise DiscoveryError(f"CafeF returned a report outside board {board}")
                record = None
                if start <= seen_at.date() <= end and (tickers is None or code in tickers):
                    record = self._aggregate_record(row, url, page, code, key, seen_at)
                records[identity] = seen_at, record
            if len(records) == count:
                # The filtered endpoint can still return out-of-window rows.
                # Validate source pagination before narrowing to the accepted dates.
                return {
                    key: record for key, (seen_at, record) in records.items()
                    if start <= seen_at.date() <= end
                }
            if len(rows) < self.page_size:
                break
        raise DiscoveryError(f"CafeF aggregate did not finish the scan for {start} to {end}")

    @staticmethod
    def _aggregate_identity(row: object) -> tuple[str, str, datetime]:
        if not isinstance(row, dict):
            raise DiscoveryError("CafeF aggregate contains a malformed entry")
        ticker, key = row.get("Symbol"), row.get("Id")
        if (not isinstance(ticker, str) or not _TICKER.fullmatch(ticker.upper())
                or not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key)):
            raise DiscoveryError("Invalid issuer or identity in CafeF aggregate record")
        return ticker.upper(), key, _timestamp(row.get("CreateDate"))

    @staticmethod
    def _aggregate_record(row, url, page, ticker, key, seen_at) -> DiscoveryRecord:
        link, title, filename = (row.get(field) for field in ("LinkFile", "Content", "FileName"))
        if not all(isinstance(value, str) and value.strip() for value in (link, title, filename)):
            raise DiscoveryError("CafeF aggregate entry is missing its disclosure attachment")
        report_type = row.get("ReportType") if isinstance(row.get("ReportType"), str) else None
        year = (
            row.get("Year")
            if type(row.get("Year")) is int and 1900 <= row["Year"] <= 2100
            else None
        )
        quarter = row.get("Quarter") if type(row.get("Quarter")) is int else None
        return DiscoveryRecord(
            ticker=ticker,
            source_identity=f"cafef:aggregate:{ticker}:{key}",
            source_page_url=url,
            attachment_url=checked_pdf_url(urljoin(CAFEF_CDN, link)),
            original_filename=filename,
            title=title,
            observed_at=seen_at,
            company_name=row.get("CompanyName")
            if isinstance(row.get("CompanyName"), str)
            else None,
            metadata={
                **_hints(title, filename, report_type, year=year, quarter=quarter),
                "channel": "aggregate",
                "disclosure_id": key,
                "discovery_page": page,
                "discovery_url": url,
                "exchange_id": row.get("TradeCenterId")
                if type(row.get("TradeCenterId")) is int
                else None,
                "language": _attachment_labels(filename)[0],
                "attachment_role": "statement",
            },
        )

    def issuer(self, ticker: str, start: date, end: date) -> list[DiscoveryRecord]:
        if not _TICKER.fullmatch(ticker) or start > end:
            raise ValueError("Invalid CafeF issuer or date range")
        feed = f"{CAFEF}/du-lieu/tin-doanh-nghiep/{ticker.lower()}/event.chn"
        records = []
        seen = set()
        last_time = None
        for page in range(1, self.max_pages + 1):
            url = (
                feed
                if page == 1
                else (
                    f"{CAFEF}/du-lieu/Ajax/Events_RelatedNews_New.aspx"
                    f"?symbol={ticker}&floorID=0&configID=0&PageIndex={page}&PageSize={_ISSUER_PAGE_SIZE}&Type=2"
                )
            )
            listing = self._html(url).xpath('//*[@id="divEvents"]/ul')
            if len(listing) != 1:
                raise DiscoveryError(f"CafeF issuer {ticker} page {page} is missing its news list")
            items = listing[0].xpath("./li")
            if len(items) > _ISSUER_PAGE_SIZE:
                raise DiscoveryError(f"CafeF issuer {ticker} exceeded its page size")
            for item in items:
                anchor = item.xpath(
                    './a[contains(concat(" ", normalize-space(@class), " "), " docnhanhTitle ")]'
                )
                stamp = item.xpath('string(./span[@class="timeTitle"])').strip()
                if len(anchor) != 1 or not (link := anchor[0].get("href")):
                    raise DiscoveryError(f"CafeF issuer {ticker} has a malformed news entry")
                try:
                    seen_at = datetime.strptime(stamp, "%d/%m/%Y %H:%M").replace(tzinfo=_LOCAL_TIME)
                except ValueError as error:
                    raise DiscoveryError(
                        f"CafeF issuer {ticker} has an unrecognized news date"
                    ) from error
                key = urlsplit(urljoin(CAFEF, link)).path
                if key in seen or (last_time is not None and seen_at > last_time):
                    raise DiscoveryError(
                        f"CafeF issuer {ticker} changed order or repeated a news entry"
                    )
                seen.add(key)
                last_time = seen_at
                if not start <= seen_at.date() <= end:
                    continue
                title = " ".join(anchor[0].text_content().split())
                label = re.sub(rf"^{ticker}:\s*", "", title, flags=re.IGNORECASE)
                if _REPORT_TITLE.match(_fold(label)):
                    records.extend(self._disclosure(ticker, title, link, seen_at, url, page))
            if len(items) < _ISSUER_PAGE_SIZE or (
                last_time is not None and last_time.date() < start
            ):
                return records
        raise DiscoveryError(f"CafeF issuer {ticker} did not finish the scan for {start} to {end}")

    def _disclosure(
        self,
        ticker: str,
        title: str,
        link: str,
        observed_at: datetime,
        discovery_url: str,
        page: int,
    ) -> list[DiscoveryRecord]:
        reference = cafef_disclosure_reference(urljoin(CAFEF, link), ticker)
        if reference is None:
            raise DiscoveryError(f"Unexpected financial disclosure URL for {ticker}")
        # The issuer list emits mixed-case paths which redirect to lowercase.
        url, disclosure_id = reference
        disclosure = self._html(url)
        detail_title = _detail_text(
            disclosure, '//*[@id="newscontent"]//div[contains(@class,"Box-TieuDe")]',
        )
        body = '//*[@id="newscontent"]//div[contains(@class,"Box-Noidung")]'
        description = _detail_text(disclosure, body)
        description_heading = _detail_text(
            disclosure, body + '[not(.//br) and count(.//p | .//div) <= 1]',
        )
        company = _detail_text(disclosure, '//*[@id="namebox"]/h1')
        detail_ticker = _detail_text(disclosure, '//span[contains(@id,"NewsContent1_lblSymbol")]')
        origin = _detail_text(disclosure, '//*[@id="newscontent"]//*[@id="originSource"]//a')
        exchange = None
        if company and (market := re.search(r"\s*\((HOSE|HSX|HNX|UPCOM)\)$", company, re.I)):
            company, exchange = company[:market.start()], market[1].upper()
        attachments = {}
        for anchor in disclosure.xpath('//div[contains(@class,"divLstFileAttach")]//a[@href]'):
            filename = anchor.text_content().strip()
            href = urljoin(CAFEF_CDN, anchor.get("href"))
            if not filename.casefold().endswith(".pdf") or not urlsplit(
                href
            ).path.casefold().endswith(".pdf"):
                continue
            href = checked_pdf_url(href)
            language, role = _attachment_labels(filename)
            attachments.setdefault(href, (filename, language, role))
        if not attachments:
            raise DiscoveryError(
                f"CafeF financial disclosure has no usable PDF attachment at {url}"
            )
        supporting = json.dumps(
            [
                {"url": href, "filename": filename, "language": language, "role": role}
                for href, (filename, language, role) in attachments.items()
                if role in {"supporting", "scope_notice"}
            ],
            ensure_ascii=False,
        )
        vietnamese = {
            key
            for key, (_, language, role) in attachments.items()
            if language != "en" and role in {"statement", "component", "unclassified"}
        }
        selected = vietnamese or {
            key
            for key, (_, _, role) in attachments.items()
            if role not in {"supporting", "scope_notice"}
        }
        # Preserve a correction containing only a cover notice as reviewable evidence.
        selected = selected or attachments.keys()
        records = []
        for href, (filename, language, role) in attachments.items():
            if href not in selected:
                continue
            # Keep the same identity when a CDN cache-buster changes.
            identity_href = urlsplit(href)
            reference = (identity_href.netloc + identity_href.path).encode()
            attachment_id = hashlib.sha256(reference).hexdigest()[:16]
            hints = _issuer_hints(ticker, title, detail_title, description_heading, filename)
            if detail_ticker and detail_ticker.upper() != ticker:
                conflicts = hints["metadata_conflicts"]
                hints["metadata_conflicts"] = f"{conflicts},ticker" if conflicts else "ticker"
            records.append(
                DiscoveryRecord(
                    ticker=ticker,
                    source_identity=f"cafef:issuer:{ticker}:{disclosure_id}:{attachment_id}",
                    source_page_url=url,
                    attachment_url=href,
                    original_filename=filename,
                    title=title,
                    observed_at=observed_at,
                    company_name=company,
                    metadata={
                        **hints,
                        "channel": "issuer",
                        "disclosure_id": disclosure_id,
                        "discovery_page": page,
                        "discovery_url": discovery_url,
                        "listing_title": title,
                        "disclosure_title": detail_title,
                        "disclosure_description": description,
                        "disclosure_company_name": company,
                        "disclosure_exchange": exchange,
                        "disclosure_origin": origin,
                        "disclosure_ticker": detail_ticker,
                        "disclosure_statement_count": len(selected),
                        "language": language,
                        "attachment_role": role,
                        "attachment_count": len(attachments),
                        "supporting_attachments_json": supporting,
                    },
                )
            )
        return records
