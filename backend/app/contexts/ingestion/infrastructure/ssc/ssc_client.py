from __future__ import annotations

import hashlib
import json
import logging
import random
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlencode, urlsplit
from xml.etree import ElementTree as ET

import httpx
from bs4 import BeautifulSoup

from .download import DownloadValidationError, validate_pdf
from .download import save_raw_artifact as persist_raw_artifact
from .models import DownloadedPayload, DownloadResult, ReportMetadata

LOGGER = logging.getLogger(__name__)
BASE_URL = "https://congbothongtin.ssc.gov.vn/faces/NewsSearch"
PROJECT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36 "
    "FinAgent-SSC-ETL-Research/0.1"
)

# These component ids were observed in the rendered SSC page on 2026-08-28.
# Session/window/view-state values are always parsed dynamically.
FORM_ID = "f1"
TICKER_INPUT_ID = "pt9:it8112"
SEARCH_BUTTON_ID = "pt9:b1"
RESULT_TABLE_ID = "pt9:t1"
VIEW_STATE_ID = "javax.faces.ViewState"

LOOPBACK_RE = re.compile(
    r"AdfLoopbackUtils\.runLoopback\(\s*11,\s*'_afrLoop',\s*'(?P<loop>\d+)',"
    r"\s*'_afrWindowMode',\s*'Adf-Window-Id',\s*'_afrPage',\s*'(?P<page>[^']*)',"
    r"\s*'(?P<window>[^']*)',\s*'(?P<suffix>[^']*)',"
)
PAGE_STATE_RE = re.compile(r'AdfPage\.PAGE\.setPageStateId\("(?P<id>\d+)"\)')
YEAR_RE = re.compile(r"(?<!\d)(20\d{2})(?!\d)")
QUARTER_RE = re.compile(r"\bqu[ýy]\s*([1-4])\b", re.IGNORECASE)
TOTAL_RE = re.compile(r"Tổng\s+số\s+tin\s*:\s*(\d+)", re.IGNORECASE)
DOWNLOAD_COMPONENT_RE = re.compile(r":cil4z$")
RETRYABLE_STATUSES = {429, 500, 502, 503, 504}


class SSCError(RuntimeError):
    """Base error for the SSC spike."""


class SSCBlockedError(SSCError):
    """Raised for access-control responses that must not be retried."""


class SSCProtocolError(SSCError):
    """Raised when the internal ADF page shape changes."""


@dataclass(slots=True)
class _ADFState:
    window_id: str
    page_id: str
    view_state: str
    form_values: dict[str, str]


class SSCSourceAdapter:
    """Small stateful source adapter for the public SSC disclosure page."""

    def __init__(
        self,
        *,
        data_root: Path,
        manifest_path: Path,
        workspace_root: Path,
        delay_min: float = 1.25,
        delay_max: float = 1.75,
        max_retries: int = 4,
        max_pages: int = 3,
        timeout_seconds: float = 45.0,
    ) -> None:
        if delay_min < 0 or delay_max < delay_min:
            raise ValueError("invalid request delay range")
        if max_retries < 0:
            raise ValueError("max_retries must be non-negative")
        if max_pages < 1:
            raise ValueError("max_pages must be at least 1")
        self.data_root = Path(data_root)
        self.manifest_path = Path(manifest_path)
        self.workspace_root = Path(workspace_root)
        self.delay_min = delay_min
        self.delay_max = delay_max
        self.max_retries = max_retries
        self.max_pages = max_pages
        self.timeout_seconds = timeout_seconds
        self._client = self._new_client()
        self._last_request_at: float | None = None
        self._state: _ADFState | None = None
        self._last_total_count: int | None = None
        self.request_trace: list[dict[str, Any]] = []
        self.ui_controls: dict[str, Any] = {}
        self.last_search_audit: dict[str, Any] = {}
        self._discovered_identity_pages: dict[str, int] = {}
        self._discovery_ticker: str | None = None
        self._active_result_page: int | None = None
        self._active_page_reports: dict[str, ReportMetadata] = {}

    def _new_client(self) -> httpx.Client:
        return httpx.Client(
            headers={"User-Agent": PROJECT_USER_AGENT},
            timeout=httpx.Timeout(self.timeout_seconds),
            follow_redirects=False,
        )

    def __enter__(self) -> SSCSourceAdapter:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def _reset_session(self) -> None:
        self._client.close()
        self._client = self._new_client()
        self._state = None

    def _respect_rate_limit(self) -> None:
        if self._last_request_at is not None:
            target_delay = random.uniform(self.delay_min, self.delay_max)
            remaining = target_delay - (time.monotonic() - self._last_request_at)
            if remaining > 0:
                time.sleep(remaining)

    @staticmethod
    def _safe_endpoint(url: str) -> str:
        parsed = urlsplit(url)
        path = re.sub(r";jsessionid=[^/?;]*", "", parsed.path, flags=re.IGNORECASE)
        return f"{parsed.scheme}://{parsed.netloc}{path}"

    @staticmethod
    def _looks_blocked(response: httpx.Response) -> bool:
        content_type = response.headers.get("content-type", "").lower()
        if not any(token in content_type for token in ("text", "html", "xml")):
            return False
        sample = response.content[:200_000].decode("utf-8", "ignore").casefold()
        return any(
            marker in sample
            for marker in (
                "captcha",
                "access denied",
                "truy cập bị từ chối",
                "đăng nhập để tiếp tục",
                'type="password"',
                "type='password'",
            )
        )

    def _request(
        self,
        method: str,
        url: str,
        *,
        phase: str,
        **kwargs: Any,
    ) -> httpx.Response:
        safe_url = self._safe_endpoint(url)
        for attempt in range(self.max_retries + 1):
            self._respect_rate_limit()
            started = time.monotonic()
            LOGGER.info(
                "request start phase=%s method=%s endpoint=%s attempt=%d",
                phase,
                method,
                safe_url,
                attempt + 1,
            )
            try:
                response = self._client.request(method, url, **kwargs)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                self._last_request_at = time.monotonic()
                elapsed = time.monotonic() - started
                backoff = 2**attempt if attempt < self.max_retries else None
                self.request_trace.append(
                    {
                        "observed_at": datetime.now(UTC).isoformat(),
                        "phase": phase,
                        "method": method,
                        "endpoint": safe_url,
                        "query_parameter_names": sorted(
                            set(parse_qs(urlsplit(url).query)) | set(kwargs.get("params", {}))
                        ),
                        "body": {},
                        "request_header_names": [],
                        "cookie_names": sorted(self._client.cookies.keys()),
                        "status": None,
                        "content_type": None,
                        "content_length": None,
                        "content_disposition": None,
                        "response_bytes": 0,
                        "runtime_seconds": round(elapsed, 3),
                        "redirect_count": 0,
                        "attempt": attempt + 1,
                        "error_type": type(exc).__name__,
                        "backoff_seconds": backoff,
                    }
                )
                if attempt >= self.max_retries:
                    raise SSCError(
                        f"{phase} failed after {attempt + 1} attempts: {type(exc).__name__}"
                    ) from exc
                LOGGER.warning(
                    "request retry phase=%s reason=%s runtime=%.3fs backoff=%ss",
                    phase,
                    type(exc).__name__,
                    elapsed,
                    backoff,
                )
                time.sleep(backoff)
                continue
            self._last_request_at = time.monotonic()
            elapsed = time.monotonic() - started
            LOGGER.info(
                "request end phase=%s status=%d runtime=%.3fs bytes=%d",
                phase,
                response.status_code,
                elapsed,
                len(response.content),
            )
            body = kwargs.get("data", {})
            safe_body = {
                key: (
                    value
                    if key == "event"
                    or key.startswith("event.")
                    or key
                    in {
                        TICKER_INPUT_ID,
                        "oracle.adf.view.rich.PROCESS",
                        "oracle.adf.view.rich.RENDER",
                        "oracle.adf.view.rich.DELTAS",
                    }
                    else "<redacted>"
                )
                for key, value in body.items()
            }
            query_keys = sorted(set(parse_qs(urlsplit(url).query)) | set(kwargs.get("params", {})))
            self.request_trace.append(
                {
                    "observed_at": datetime.now(UTC).isoformat(),
                    "phase": phase,
                    "method": method,
                    "endpoint": safe_url,
                    "query_parameter_names": query_keys,
                    "body": safe_body,
                    "request_header_names": sorted(response.request.headers.keys()),
                    "cookie_names": sorted(self._client.cookies.keys()),
                    "status": response.status_code,
                    "content_type": response.headers.get("content-type"),
                    "content_length": response.headers.get("content-length"),
                    "content_disposition": response.headers.get("content-disposition"),
                    "response_bytes": len(response.content),
                    "runtime_seconds": round(elapsed, 3),
                    "redirect_count": len(response.history),
                    "attempt": attempt + 1,
                }
            )
            if response.status_code in {401, 403} or self._looks_blocked(response):
                raise SSCBlockedError(
                    f"SSC blocked the {phase} request; no further retries were made"
                )
            if 300 <= response.status_code < 400:
                raise SSCProtocolError(
                    f"{phase}: unexpected redirect; stop and inspect the public flow"
                )
            if response.status_code in RETRYABLE_STATUSES:
                if attempt >= self.max_retries:
                    raise SSCError(
                        f"{phase}: HTTP {response.status_code} after {attempt + 1} attempts"
                    )
                retry_after = response.headers.get("retry-after")
                try:
                    backoff = max(float(retry_after), 2**attempt) if retry_after else 2**attempt
                except ValueError:
                    try:
                        retry_date = parsedate_to_datetime(retry_after)
                        backoff = max(
                            (retry_date - datetime.now(UTC)).total_seconds(), 2**attempt
                        )
                    except (TypeError, ValueError, OverflowError):
                        backoff = 2**attempt
                if backoff > 60:
                    raise SSCError(
                        f"{phase}: SSC requested a cooldown over 60 seconds; retry later"
                    )
                LOGGER.warning(
                    "request retry phase=%s status=%d backoff=%ss",
                    phase,
                    response.status_code,
                    backoff,
                )
                time.sleep(backoff)
                continue
            if not 200 <= response.status_code < 300:
                raise SSCError(f"{phase}: HTTP {response.status_code}")
            return response
        raise AssertionError("retry loop ended unexpectedly")

    @staticmethod
    def _successful_controls(html: str) -> dict[str, str]:
        soup = BeautifulSoup(html, "lxml")
        form = soup.find("form", id=FORM_ID)
        if form is None:
            raise SSCProtocolError(f"SSC page omitted form {FORM_ID!r}")
        values: dict[str, str] = {}
        for element in form.find_all(["input", "select", "textarea"]):
            name = element.get("name")
            if not name or element.has_attr("disabled"):
                continue
            if element.name == "input":
                input_type = (element.get("type") or "text").lower()
                if input_type in {"submit", "button", "image", "file", "reset"}:
                    continue
                if input_type in {"checkbox", "radio"} and not element.has_attr("checked"):
                    continue
                values[name] = element.get("value", "")
            elif element.name == "select":
                option = element.find("option", selected=True) or element.find("option")
                values[name] = option.get("value", "") if option else ""
            else:
                values[name] = element.get_text()
        return values

    @staticmethod
    def _page_id(text: str, default: str | None = None) -> str:
        matches = list(PAGE_STATE_RE.finditer(text))
        if matches:
            return matches[-1].group("id")
        if default is not None:
            return default
        raise SSCProtocolError("ADF response omitted its page state id")

    @staticmethod
    def _partial_update(xml_text: str, update_id: str) -> str:
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError as exc:
            raise SSCProtocolError("ADF response was not valid partial-response XML") from exc
        for node in root.iter():
            if node.tag.endswith("update") and node.attrib.get("id") == update_id:
                return node.text or ""
        raise SSCProtocolError(f"ADF response omitted update {update_id!r}")

    @staticmethod
    def _event_xml(event_type: str, properties: dict[str, str] | None = None) -> str:
        parts = [
            '<m xmlns="http://oracle.com/richClient/comm">',
            f'<k v="type"><s>{event_type}</s></k>',
        ]
        for key, value in (properties or {}).items():
            parts.append(f'<k v="{key}"><s>{value}</s></k>')
        parts.append("</m>")
        return "".join(parts)

    def _post_url(self) -> str:
        if self._state is None:
            raise SSCProtocolError("ADF session is not initialized")
        query = urlencode(
            {
                "Adf-Window-Id": self._state.window_id,
                "Adf-Page-Id": self._state.page_id,
            }
        )
        return f"{BASE_URL}?{query}"

    def _bootstrap(self) -> None:
        response = self._request("GET", BASE_URL, phase="bootstrap")
        match = LOOPBACK_RE.search(response.text)
        if match is None:
            raise SSCProtocolError("SSC bootstrap omitted the ADF loopback parameters")
        query = {
            "_afrLoop": match.group("loop"),
            "_afrWindowMode": "2",
            "Adf-Window-Id": match.group("window"),
            "_afrFS": "16",
            "_afrMT": "screen",
            "_afrMFW": "1280",
            "_afrMFH": "720",
            "_afrMFDW": "1536",
            "_afrMFDH": "864",
            "_afrMFC": "8",
            "_afrMFCI": "0",
            "_afrMFM": "0",
            "_afrMFR": "120",
            "_afrMFG": "0",
            "_afrMFS": "0",
            "_afrMFO": "0",
        }
        full_response = self._request(
            "GET",
            f"{BASE_URL}{match.group('suffix')}",
            phase="loopback",
            params=query,
        )
        values = self._successful_controls(full_response.text)
        soup = BeautifulSoup(full_response.text, "lxml")
        self.ui_controls = {
            "report_options": [
                {"value": element.get("value"), "label": element.get("_adftrueval")}
                for element in soup.select('input[name="pt9:smc2"]')
            ],
            "year_options": [
                element.get_text() for element in soup.select('select[name="pt9:soc1"] option')
            ],
            "quarter_options": [
                element.get_text() for element in soup.select('select[name="pt9:soc2"] option')
            ],
        }
        try:
            self._state = _ADFState(
                window_id=values["Adf-Window-Id"],
                page_id=self._page_id(full_response.text),
                view_state=values[VIEW_STATE_ID],
                form_values=values,
            )
        except KeyError as exc:
            raise SSCProtocolError(f"SSC page omitted hidden field {exc.args[0]!r}") from exc
        LOGGER.info(
            "ADF session initialized cookie_names=%s hidden_fields=%s",
            sorted(self._client.cookies.keys()),
            ["Adf-Window-Id", VIEW_STATE_ID],
        )

    def _base_post_data(self) -> dict[str, str]:
        if self._state is None:
            raise SSCProtocolError("ADF session is not initialized")
        data = dict(self._state.form_values)
        data.update(
            {
                "Adf-Window-Id": self._state.window_id,
                "Adf-Page-Id": self._state.page_id,
                VIEW_STATE_ID: self._state.view_state,
            }
        )
        return data

    def _update_state_from_partial(self, xml_text: str) -> None:
        if self._state is None:
            raise SSCProtocolError("ADF session is not initialized")
        self._state.page_id = self._page_id(xml_text, self._state.page_id)
        self._state.view_state = self._partial_update(xml_text, VIEW_STATE_ID)
        self._state.form_values["Adf-Page-Id"] = self._state.page_id
        self._state.form_values[VIEW_STATE_ID] = self._state.view_state

    def _begin_search(self, ticker: str, native_report_label: str | None = None) -> str:
        self._reset_session()
        self._bootstrap()
        data = self._base_post_data()
        if native_report_label is not None:
            options = [
                item
                for item in self.ui_controls["report_options"]
                if item["label"] == native_report_label
            ]
            if len(options) != 1:
                raise ValueError("native report label not found uniquely in the current SSC form")
            data["pt9:smc2"] = options[0]["value"]
        data.update(
            {
                TICKER_INPUT_ID: ticker,
                "event": SEARCH_BUTTON_ID,
                f"event.{SEARCH_BUTTON_ID}": self._event_xml("action"),
                "oracle.adf.view.rich.PROCESS": FORM_ID,
            }
        )
        response = self._request(
            "POST",
            self._post_url(),
            phase="search",
            data=data,
            headers={"Adf-Rich-Message": "true"},
        )
        table_html = self._partial_update(response.text, RESULT_TABLE_ID)
        self._update_state_from_partial(response.text)
        assert self._state is not None
        self._state.form_values[TICKER_INPUT_ID] = ticker
        if native_report_label is not None:
            self._state.form_values["pt9:smc2"] = data["pt9:smc2"]
        total_text = BeautifulSoup(table_html, "lxml").get_text(" ", strip=True)
        total = re.search(r"of\s+(\d+)\s+items", total_text, re.IGNORECASE)
        self._last_total_count = int(total.group(1)) if total else None
        return table_html

    def _change_page(self, *, old_first: int, rows: int) -> str:
        properties = {
            "oldStart": str(old_first),
            "oldEnd": str(old_first + rows - 1),
            "newStart": str(old_first + rows),
            "newEnd": str(old_first + (2 * rows) - 1),
        }
        data = self._base_post_data()
        data.update(
            {
                "event": RESULT_TABLE_ID,
                f"event.{RESULT_TABLE_ID}": self._event_xml("rangeChange", properties),
                "oracle.adf.view.rich.PROCESS": RESULT_TABLE_ID,
                "oracle.adf.view.rich.RENDER": RESULT_TABLE_ID,
            }
        )
        response = self._request(
            "POST",
            self._post_url(),
            phase="paginate",
            data=data,
            headers={"Adf-Rich-Message": "true"},
        )
        table_html = self._partial_update(response.text, RESULT_TABLE_ID)
        self._update_state_from_partial(response.text)
        return table_html

    @staticmethod
    def _normalize_scope(raw_label: str, title: str) -> str:
        for text in (raw_label.casefold(), title.casefold()):
            scopes = set()
            if "hợp nhất" in text:
                scopes.add("consolidated")
            if re.search(r"\bmẹ\b", text):
                scopes.add("parent")
            if "riêng" in text:
                scopes.add("separate")
            if len(scopes) == 1:
                return scopes.pop()
            if len(scopes) > 1:
                return "unknown"
        return "unknown"

    @staticmethod
    def _normalize_frequency(raw_label: str, title: str) -> str:
        combined = f"{raw_label} {title}".casefold()
        if "bán niên" in combined:
            return "semiannual"
        if "quý" in combined or re.search(r"\bQ(?:[1-4]|IV|III|II|I)\b", combined, re.IGNORECASE):
            return "quarterly"
        if re.search(r"\bnăm\b", raw_label.casefold()) or re.search(r"\bnăm\s+20\d{2}\b", combined):
            return "annual"
        return "unknown"

    @staticmethod
    def _parse_quarter(text: str, frequency: str) -> int | None:
        if frequency != "quarterly":
            return None
        explicit = [int(match.group(1)) for match in QUARTER_RE.finditer(text)]
        explicit.extend(int(value) for value in re.findall(r"\bQ([1-4])\b", text, re.IGNORECASE))
        roman_map = {"I": 1, "II": 2, "III": 3, "IV": 4}
        explicit.extend(
            roman_map[value.upper()]
            for value in re.findall(r"\bqu[ýy]\s+(IV|III|II|I)\b", text, re.IGNORECASE)
        )
        explicit.extend(
            roman_map[value.upper()]
            for value in re.findall(r"\bQ(IV|III|II|I)\b", text, re.IGNORECASE)
        )
        values = set(explicit)
        return values.pop() if len(values) == 1 else None

    @staticmethod
    def _parse_published(value: str) -> str | None:
        try:
            return datetime.strptime(value.strip(), "%d/%m/%Y").date().isoformat()
        except ValueError:
            return None

    def _parse_rows(self, table_html: str, ticker: str) -> list[ReportMetadata]:
        soup = BeautifulSoup(table_html, "lxml")
        reports: list[ReportMetadata] = []
        for row in soup.find_all("tr"):
            row_key = row.get("_afrrk")
            if row_key is None:
                continue
            cells = [cell.get_text(" ", strip=True) for cell in row.find_all("td", recursive=False)]
            if len(cells) < 7:
                continue
            download_link = row.find("a", id=DOWNLOAD_COMPONENT_RE)
            if download_link is None or not download_link.get("id"):
                continue
            exchange, row_ticker, raw_type, company, title, published_raw = cells[1:7]
            if row_ticker.upper() != ticker:
                raise SSCProtocolError(
                    "search result contained another ticker; refusing unfiltered results"
                )
            combined = f"{raw_type} {title}"
            explicit_years = {int(value) for value in YEAR_RE.findall(combined)}
            fiscal_year = explicit_years.pop() if len(explicit_years) == 1 else None
            frequency = self._normalize_frequency(raw_type, title)
            fiscal_quarter = self._parse_quarter(combined, frequency)
            published_at = self._parse_published(published_raw)
            source_identity = "|".join(
                ["SSC", row_ticker.upper(), raw_type, title, published_at or published_raw]
            )
            reports.append(
                ReportMetadata(
                    source="SSC",
                    ticker=row_ticker.upper() or ticker,
                    company_name=company or None,
                    title=title,
                    report_type=raw_type or None,
                    report_type_raw=raw_type or None,
                    report_scope=self._normalize_scope(raw_type, title),
                    report_frequency=frequency,
                    fiscal_year=fiscal_year,
                    fiscal_quarter=fiscal_quarter,
                    period_end=None,
                    published_at=published_at,
                    retrieved_at=None,
                    available_at=None,
                    availability_status="needs_policy",
                    source_page_url=BASE_URL,
                    # The file is returned by a session-bound POST to this endpoint;
                    # there is no reusable static file URL in the result table.
                    attachment_url=BASE_URL,
                    raw_metadata={
                        "exchange_raw": exchange,
                        "published_at_raw": published_raw,
                        "published_at_precision": "date_only",
                        "report_type_raw": raw_type,
                        "result_position_raw": cells[0],
                        "attachment_request": {
                            "method": "POST",
                            "endpoint_kind": "internal_adf_form_action",
                            "session_bound": True,
                            "component_id_observed": download_link["id"],
                        },
                        "search_total_count": self._last_total_count,
                        "identity_strategy": (
                            "ticker+raw_type+title+published_date; not an SSC-issued id"
                        ),
                    },
                    source_identity=source_identity,
                    row_key=str(row_key),
                    download_component_id=download_link["id"],
                )
            )
        return reports

    @staticmethod
    def _page_count(table_html: str) -> int:
        soup = BeautifulSoup(table_html, "lxml")
        pages = [1]
        for link in soup.find_all("a", title=re.compile(r"Go To Page \d+")):
            match = re.search(r"(\d+)$", link.get("title", ""))
            if match:
                pages.append(int(match.group(1)))
        return max(pages)

    @staticmethod
    def _matches_filters(
        report: ReportMetadata,
        *,
        fiscal_year: int | None,
        fiscal_quarter: int | None,
        report_type: str | None,
    ) -> bool:
        if fiscal_year is not None and report.fiscal_year != fiscal_year:
            return False
        if fiscal_quarter is not None and report.fiscal_quarter != fiscal_quarter:
            return False
        if report_type:
            requested = report_type.strip().casefold()
            if requested in {"consolidated", "separate", "parent", "unknown"}:
                return report.report_scope == requested
            raw = f"{report.report_type_raw or ''} {report.title}".casefold()
            if requested not in raw:
                return False
        return True

    @staticmethod
    def _validate_ticker(ticker: str) -> str:
        normalized = ticker.strip().upper()
        if not re.fullmatch(r"[A-Z0-9._-]{1,20}", normalized):
            raise ValueError(f"invalid ticker {ticker!r}")
        return normalized

    def search_reports(
        self,
        *,
        ticker: str,
        fiscal_year: int | None = None,
        fiscal_quarter: int | None = None,
        report_type: str | None = None,
        native_report_label: str | None = None,
        require_complete: bool = False,
    ) -> list[ReportMetadata]:
        ticker = self._validate_ticker(ticker)
        LOGGER.info(
            "search criteria ticker=%s fiscal_year=%s fiscal_quarter=%s report_type=%s",
            ticker,
            fiscal_year,
            fiscal_quarter,
            report_type,
        )
        table_html = self._begin_search(ticker, native_report_label=native_report_label)
        self._discovered_identity_pages = {}
        self._discovery_ticker = ticker
        self._active_result_page = 1
        expected_pages = self._page_count(table_html)
        page_count = min(expected_pages, self.max_pages)
        if expected_pages > self.max_pages:
            LOGGER.warning(
                "search truncated at max_pages=%d; older reports may be absent", self.max_pages
            )
        found: list[ReportMetadata] = []
        seen: set[str] = set()
        raw_row_count = 0
        parsed_count = 0
        duplicate_identities = 0
        positions: list[int] = []
        rows = 15
        for page_number in range(1, page_count + 1):
            if page_number > 1:
                table_html = self._change_page(
                    old_first=(page_number - 2) * rows,
                    rows=rows,
                )
                self._active_result_page = page_number
            page_soup = BeautifulSoup(table_html, "lxml")
            raw_row_count += len(page_soup.select("tr[_afrrk]"))
            parsed_reports = self._parse_rows(table_html, ticker)
            self._active_page_reports = {item.source_identity: item for item in parsed_reports}
            parsed_count += len(parsed_reports)
            for report in parsed_reports:
                self._discovered_identity_pages[report.source_identity] = page_number
                try:
                    positions.append(int(report.raw_metadata["result_position_raw"]))
                except (KeyError, ValueError, TypeError):
                    positions.append(-1)
                if report.source_identity in seen:
                    duplicate_identities += 1
                    continue
                seen.add(report.source_identity)
                if self._matches_filters(
                    report,
                    fiscal_year=fiscal_year,
                    fiscal_quarter=fiscal_quarter,
                    report_type=report_type,
                ):
                    found.append(report)
        total = self._last_total_count
        if total is not None:
            proven_total = total
            completeness_basis = "portal_total"
        elif expected_pages == page_count == 1 and raw_row_count < rows:
            # ADF omits "of N items" on short single-page results.  Because the
            # parsed table update is present, there is no paginator, and the page
            # is shorter than its configured range, this is an observable EOF.
            proven_total = raw_row_count
            completeness_basis = "short_single_page_eof"
        else:
            proven_total = None
            completeness_basis = "unproven"
        expected_positions = list(range(1, proven_total + 1)) if proven_total is not None else None
        self.last_search_audit = {
            "ticker": ticker,
            "portal_total": total,
            "proven_total": proven_total,
            "completeness_basis": completeness_basis,
            "expected_pages": expected_pages,
            "pages_visited": page_count,
            "raw_rows_seen": raw_row_count,
            "parsed_rows": parsed_count,
            "unique_identities": len(seen),
            "duplicate_identities": duplicate_identities,
            "unparsed_rows": raw_row_count - parsed_count,
            "positions": positions,
            "matched_reports": len(found),
            "complete": (
                proven_total is not None
                and page_count == expected_pages
                and raw_row_count == parsed_count == len(seen) == proven_total
                and duplicate_identities == 0
                and sorted(positions) == expected_positions
            ),
        }
        if require_complete and not self.last_search_audit["complete"]:
            raise SSCProtocolError(
                "discovery coverage could not be proven: " + json.dumps(self.last_search_audit)
            )
        LOGGER.info(
            "search complete ticker=%s portal_total=%s matched=%d pages=%d",
            ticker,
            self._last_total_count,
            len(found),
            page_count,
        )
        return found

    def get_report_metadata(self, report: ReportMetadata) -> dict[str, Any]:
        return report.to_dict()

    def _locate_report(self, report: ReportMetadata) -> ReportMetadata:
        table_html = self._begin_search(report.ticker)
        self._active_result_page = 1
        page_count = min(self._page_count(table_html), self.max_pages)
        rows = 15
        for page_number in range(1, page_count + 1):
            if page_number > 1:
                table_html = self._change_page(
                    old_first=(page_number - 2) * rows,
                    rows=rows,
                )
                self._active_result_page = page_number
            current_reports = self._parse_rows(table_html, report.ticker)
            self._active_page_reports = {item.source_identity: item for item in current_reports}
            for current in current_reports:
                if current.source_identity == report.source_identity:
                    return current
        raise SSCProtocolError(
            f"report was no longer present in the searched result pages: {report.source_identity}"
        )

    def _locate_discovered_report(self, report: ReportMetadata) -> ReportMetadata:
        """Resolve a previously discovered row while reusing one live ADF session."""
        target_page = self._discovered_identity_pages.get(report.source_identity)
        if (
            target_page is None
            or self._discovery_ticker != report.ticker
            or self._state is None
            or self._active_result_page is None
        ):
            return self._locate_report(report)
        table_html: str | None = None
        if self._active_result_page > target_page:
            table_html = self._begin_search(report.ticker)
            self._active_result_page = 1
        while self._active_result_page < target_page:
            table_html = self._change_page(
                old_first=(self._active_result_page - 1) * 15,
                rows=15,
            )
            self._active_result_page += 1
        if table_html is not None:
            current_reports = self._parse_rows(table_html, report.ticker)
            self._active_page_reports = {item.source_identity: item for item in current_reports}
        current = self._active_page_reports.get(report.source_identity)
        if current is not None:
            return current
        if table_html is not None:
            raise SSCProtocolError(
                "previously discovered report was absent from its expected active page: "
                + report.source_identity
            )
        raise SSCProtocolError(
            "active ADF page did not retain the previously discovered report: "
            + report.source_identity
        )

    def _select_row(self, report: ReportMetadata) -> None:
        delta = f"{{{RESULT_TABLE_ID}={{selectedRowKeys={report.row_key}}}}}"
        data = self._base_post_data()
        data.update(
            {
                "oracle.adf.view.rich.DELTAS": delta,
                "event": RESULT_TABLE_ID,
                f"event.{RESULT_TABLE_ID}": self._event_xml("selection"),
                "oracle.adf.view.rich.PROCESS": RESULT_TABLE_ID,
            }
        )
        response = self._request(
            "POST",
            self._post_url(),
            phase="select_attachment_row",
            data=data,
            headers={"Adf-Rich-Message": "true"},
        )
        self._update_state_from_partial(response.text)

    @staticmethod
    def _filename_from_disposition(value: str | None, fallback: str) -> str:
        if value:
            match = re.search(r"filename\*=utf-8''(?P<encoded>[^;]+)", value, re.IGNORECASE)
            if match:
                return Path(unquote(match.group("encoded"))).name
            match = re.search(r'filename="?(?P<name>[^";]+)', value, re.IGNORECASE)
            if match:
                return Path(match.group("name").strip()).name
        return fallback

    def _download_payload(self, report: ReportMetadata) -> DownloadedPayload:
        current = self._locate_discovered_report(report)
        self._select_row(current)
        delta = f"{{{RESULT_TABLE_ID}={{selectedRowKeys={current.row_key}}}}}"
        data = self._base_post_data()
        data.update(
            {
                "oracle.adf.view.rich.DELTAS": delta,
                "event": current.download_component_id,
                f"event.{current.download_component_id}": self._event_xml("action"),
                "oracle.adf.view.rich.PROCESS": FORM_ID,
            }
        )
        response = self._request(
            "POST",
            self._post_url(),
            phase="download_attachment",
            data=data,
            headers={"Accept-Encoding": "identity"},
        )
        fallback = f"SSC_{current.ticker}_{current.published_at or 'unknown'}.pdf"
        original_filename = self._filename_from_disposition(
            response.headers.get("content-disposition"), fallback
        )
        length_header = response.headers.get("content-length")
        try:
            response_length = int(length_header) if length_header is not None else None
        except ValueError as exc:
            raise SSCProtocolError("attachment Content-Length was not an integer") from exc
        return DownloadedPayload(
            report=current,
            content=response.content,
            original_filename=original_filename,
            response_content_type=response.headers.get("content-type"),
            response_content_length=response_length,
            http_status=response.status_code,
        )

    def save_raw_artifact(self, payload: DownloadedPayload) -> DownloadResult:
        return persist_raw_artifact(
            payload,
            data_root=self.data_root,
            manifest_path=self.manifest_path,
            workspace_root=self.workspace_root,
        )

    def _cached_result(self, report: ReportMetadata) -> DownloadResult | None:
        if not self.manifest_path.exists():
            return None
        records = [
            json.loads(line)
            for line in self.manifest_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        for metadata in reversed(records):
            if metadata.get("source_identity") != report.source_identity:
                continue
            path = Path(metadata["local_path"])
            if not path.is_absolute():
                path = self.workspace_root / path
            if not path.is_file():
                continue
            content = path.read_bytes()
            if (
                not content.startswith(b"%PDF-")
                or b"%%EOF" not in content[-2048:]
                or hashlib.sha256(content).hexdigest() != metadata["sha256"]
            ):
                raise SSCError(
                    f"cached raw artifact is corrupt: {path}; investigate before retrying"
                )
            if len(content) != metadata["file_size"]:
                raise SSCError(f"cached artifact size mismatch: {path}")
            LOGGER.info(
                "artifact skipped_cached ticker=%s bytes=%s sha256=%s",
                report.ticker,
                len(content),
                metadata["sha256"],
            )
            return DownloadResult(
                metadata=metadata,
                local_path=metadata["local_path"],
                sha256=metadata["sha256"],
                content_type=metadata["content_type"],
                file_size=metadata["file_size"],
                download_status="skipped_cached",
            )
        return None

    def download_report(self, report: ReportMetadata, *, refresh: bool = False) -> DownloadResult:
        if not refresh:
            cached = self._cached_result(report)
            if cached is not None:
                return cached
        LOGGER.info(
            "download start ticker=%s endpoint_domain=%s title=%s",
            report.ticker,
            urlsplit(report.attachment_url).netloc,
            report.title,
        )
        for validation_attempt in range(self.max_retries + 1):
            try:
                payload = self._download_payload(report)
                validate_pdf(payload)
                return self.save_raw_artifact(payload)
            except DownloadValidationError as exc:
                if validation_attempt >= self.max_retries:
                    LOGGER.error(
                        "download_status=DOWNLOAD_FAILED ticker=%s error=%s",
                        report.ticker,
                        type(exc).__name__,
                    )
                    raise
                LOGGER.warning(
                    "invalid attachment response; restarting ADF flow ticker=%s "
                    "validation_attempt=%d/%d error=%s",
                    report.ticker,
                    validation_attempt + 1,
                    self.max_retries,
                    str(exc),
                )
                self._reset_session()
            except SSCError as exc:
                LOGGER.error(
                    "download_status=DOWNLOAD_FAILED ticker=%s error=%s",
                    report.ticker,
                    type(exc).__name__,
                )
                raise
        raise AssertionError("unreachable validation retry state")
