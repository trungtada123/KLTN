"""Financial-report records derived from verified raw artifacts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from app.contexts.ingestion.domain.artifacts import RawArtifact


@dataclass(frozen=True, slots=True)
class SourceDocument:
    source_type: str
    source_hash: str
    artifact_uri: str
    canonical_url: str | None
    published_at: datetime | None
    available_at: datetime | None
    availability_status: str


@dataclass(frozen=True, slots=True)
class FinancialReport:
    source_document: SourceDocument
    ticker: str
    report_frequency: str | None
    fiscal_year: int | None
    fiscal_quarter: int | None


def report_from_artifact(artifact: RawArtifact) -> FinancialReport:
    if not artifact.ticker:
        raise ValueError("financial report requires a ticker")
    document = SourceDocument(
        source_type="financial_report",
        source_hash=artifact.sha256,
        artifact_uri=artifact.storage_key,
        canonical_url=artifact.canonical_url,
        published_at=artifact.published_at,
        available_at=None,
        availability_status=artifact.availability_status,
    )
    return FinancialReport(
        source_document=document,
        ticker=artifact.ticker,
        report_frequency=artifact.report_frequency,
        fiscal_year=artifact.fiscal_year,
        fiscal_quarter=artifact.fiscal_quarter,
    )
