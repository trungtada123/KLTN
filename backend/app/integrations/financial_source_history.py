"""Persist minimal, conversation-scoped PDF source pins across API restarts."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from app.integrations.financial_exact_lookup import pinned_pdf, source_preview


class FinancialSourceHistory:
    def __init__(self, path: Path, *, pdf_cache_dir: Path | None = None):
        self.path = path
        self.pdf_cache_dir = pdf_cache_dir
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # The stored file never contains conversation keys or generated answers.
        self.path.touch(mode=0o600, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as database, database:
            database.execute("""
                CREATE TABLE IF NOT EXISTS financial_source (
                    owner TEXT NOT NULL, turn_id TEXT NOT NULL, revision INTEGER NOT NULL,
                    document_id TEXT NOT NULL, pdf_root TEXT NOT NULL, pdf_path TEXT NOT NULL,
                    pdf_sha256 TEXT NOT NULL, sources TEXT NOT NULL,
                    PRIMARY KEY (owner, turn_id, revision)
                )
            """)

    def save(self, owner: str, turn_id: str, revision: int, document_id: str,
             pdf_root: Path, pdf: dict, sources: dict) -> None:
        with closing(sqlite3.connect(self.path)) as database, database:
            database.execute(
                "INSERT OR IGNORE INTO financial_source VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (owner, turn_id, revision, document_id, str(pdf_root), str(pdf["path"]),
                 pdf["sha256"], json.dumps(sources)),
            )

    def get(self, owner: str, turn_id: str, revision: int, source_id: str | None = None):
        with closing(sqlite3.connect(self.path)) as database:
            proof = database.execute(
                "SELECT pdf_root, pdf_path, pdf_sha256, sources FROM financial_source "
                "WHERE owner = ? AND turn_id = ? AND revision = ?",
                (owner, turn_id, revision),
            ).fetchone()
        if proof is None:
            return None
        root, path, sha256, sources = proof
        if source_id is None:
            return pinned_pdf(Path(root), Path(path), sha256, cache_dir=self.pdf_cache_dir)
        row = json.loads(sources).get(source_id)
        if row is None:
            return None
        data = pinned_pdf(Path(root), Path(path), sha256, cache_dir=self.pdf_cache_dir)
        return source_preview(data, row)
