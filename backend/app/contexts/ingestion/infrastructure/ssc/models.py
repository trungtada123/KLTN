from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(slots=True)
class ReportMetadata:
    source: str
    ticker: str
    company_name: str | None
    title: str
    report_type: str | None
    report_type_raw: str | None
    report_scope: str
    report_frequency: str
    fiscal_year: int | None
    fiscal_quarter: int | None
    period_end: str | None
    published_at: str | None
    retrieved_at: str | None
    available_at: str | None
    availability_status: str
    source_page_url: str
    attachment_url: str
    original_filename: str | None = None
    local_path: str | None = None
    content_type: str | None = None
    file_size: int | None = None
    sha256: str | None = None
    download_status: str = "discovered"
    parser_status: str | None = None
    raw_metadata: dict[str, Any] = field(default_factory=dict)
    source_identity: str = ""
    row_key: str = ""
    download_component_id: str = ""

    def to_dict(self, *, include_internal: bool = False) -> dict[str, Any]:
        result = asdict(self)
        if not include_internal:
            result.pop("row_key", None)
            result.pop("download_component_id", None)
        return result


@dataclass(slots=True)
class DownloadedPayload:
    report: ReportMetadata
    content: bytes
    original_filename: str
    response_content_type: str | None
    response_content_length: int | None
    http_status: int


@dataclass(slots=True)
class DownloadResult:
    metadata: dict[str, Any]
    local_path: str
    sha256: str
    content_type: str
    file_size: int
    download_status: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
