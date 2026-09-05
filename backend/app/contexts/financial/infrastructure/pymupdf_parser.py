"""PyMuPDF baseline parser for page-level financial evidence."""

from __future__ import annotations

import hashlib
from pathlib import Path

from app.contexts.financial.application.parse_report import FinancialReportParse, ParsedPage
from app.contexts.financial.domain.reports import FinancialReport


class PyMuPDFReportParser:
    parser_name = "pymupdf"

    def parse(self, path: Path, report: FinancialReport) -> FinancialReportParse:
        del report
        payload = path.read_bytes()
        if not payload.startswith(b"%PDF-"):
            raise ValueError("financial parser accepts PDF artifacts only")
        try:
            import fitz
        except ImportError as exc:
            raise RuntimeError("install the ingestion dependency group to parse PDFs") from exc
        with fitz.open(stream=payload, filetype="pdf") as document:
            pages = tuple(
                ParsedPage(page_number=index + 1, text=page.get_text("text").strip())
                for index, page in enumerate(document)
            )
            version = getattr(fitz, "VersionBind", "unknown")
        return FinancialReportParse(
            parser_name=self.parser_name,
            parser_version=str(version),
            content_hash=hashlib.sha256(payload).hexdigest(),
            pages=pages,
        )
