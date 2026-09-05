"""Filesystem implementation for the P0a raw artifact store."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from app.contexts.ingestion.domain.artifacts import ArtifactValidationError, RawArtifact


class FilesystemRawArtifactStore:
    def __init__(self, root: Path) -> None:
        self._root = root.resolve()

    def put_verified_pdf(self, source_path: Path, artifact: RawArtifact) -> RawArtifact:
        payload = source_path.read_bytes()
        if hashlib.sha256(payload).hexdigest() != artifact.sha256:
            raise ArtifactValidationError("artifact changed before storage")
        target = self.resolve(artifact.storage_key)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            if hashlib.sha256(target.read_bytes()).hexdigest() != artifact.sha256:
                raise ArtifactValidationError(f"stored artifact is corrupt: {target}")
            return artifact
        temporary = target.with_suffix(".pdf.part")
        temporary.write_bytes(payload)
        os.replace(temporary, target)
        return artifact

    def resolve(self, storage_key: str) -> Path:
        candidate = (self._root / storage_key).resolve()
        try:
            candidate.relative_to(self._root)
        except ValueError as exc:
            raise ArtifactValidationError("storage key escapes artifact root") from exc
        return candidate
