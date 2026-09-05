"""Use case types for append-only baseline PDF parsing."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from app.contexts.financial.domain.reports import FinancialReport


@dataclass(frozen=True, slots=True)
class ParsedPage:
    page_number: int
    text: str


@dataclass(frozen=True, slots=True)
class FinancialReportParse:
    parser_name: str
    parser_version: str
    content_hash: str
    pages: tuple[ParsedPage, ...]


class FinancialReportParser(Protocol):
    def parse(self, path: Path, report: FinancialReport) -> FinancialReportParse: ...
