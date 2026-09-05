from datetime import UTC, datetime

from app.contexts.financial.domain.reports import report_from_artifact
from app.contexts.ingestion.domain.artifacts import RawArtifact


def test_verified_artifact_maps_to_financial_report_without_available_at() -> None:
    artifact = RawArtifact(
        source="ssc",
        source_identity="SSC|FPT|Q2|2026",
        sha256="a" * 64,
        content_type="application/pdf",
        file_size=42,
        storage_key="raw/financial/ssc/" + "a" * 64 + ".pdf",
        retrieved_at=datetime(2026, 8, 29, tzinfo=UTC),
        canonical_url="https://example.test/ssc",
        published_at=datetime(2026, 7, 30, tzinfo=UTC),
        ticker="FPT",
        report_frequency="quarterly",
        fiscal_year=2026,
        fiscal_quarter=2,
        availability_status="needs_policy",
    )

    report = report_from_artifact(artifact)

    assert report.ticker == "FPT"
    assert report.source_document.available_at is None
    assert report.source_document.artifact_uri == artifact.storage_key
