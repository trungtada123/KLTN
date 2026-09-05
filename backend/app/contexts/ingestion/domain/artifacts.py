"""Immutable raw artifact contracts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


class ArtifactValidationError(ValueError):
    """Raised when a raw artifact cannot enter the pipeline."""


@dataclass(frozen=True, slots=True)
class RawArtifact:
    source: str
    source_identity: str
    sha256: str
    content_type: str
    file_size: int
    storage_key: str
    retrieved_at: datetime
    canonical_url: str | None
    published_at: datetime | None
    ticker: str | None
    report_frequency: str | None
    fiscal_year: int | None
    fiscal_quarter: int | None
    availability_status: str

    def __post_init__(self) -> None:
        if not self.source or not self.source_identity:
            raise ArtifactValidationError("source and source_identity are required")
        allowed = "0123456789abcdef"
        if len(self.sha256) != 64 or any(char not in allowed for char in self.sha256):
            raise ArtifactValidationError("sha256 must be a lowercase SHA-256 digest")
        if self.content_type != "application/pdf":
            raise ArtifactValidationError("only verified PDF artifacts are accepted")
        if self.file_size <= 0:
            raise ArtifactValidationError("artifact must not be empty")
        if self.availability_status not in {"needs_policy", "verified"}:
            raise ArtifactValidationError("unknown availability status")
