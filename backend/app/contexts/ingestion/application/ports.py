"""Ports owned by the ingestion context."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from app.contexts.ingestion.domain.artifacts import RawArtifact


class RawArtifactStore(Protocol):
    def put_verified_pdf(self, source_path: Path, artifact: RawArtifact) -> RawArtifact: ...

    def resolve(self, storage_key: str) -> Path: ...
