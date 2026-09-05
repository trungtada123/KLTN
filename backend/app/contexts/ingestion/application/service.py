"""Application facade for source ingestion."""

from __future__ import annotations

from pathlib import Path

from app.contexts.ingestion.application.import_ssc_manifest import import_ssc_manifest
from app.contexts.ingestion.application.ports import RawArtifactStore
from app.contexts.ingestion.domain.artifacts import RawArtifact


class IngestionService:
    def import_ssc_run(
        self, manifest_path: Path, workspace_root: Path, store: RawArtifactStore
    ) -> list[RawArtifact]:
        return import_ssc_manifest(manifest_path, workspace_root, store)
