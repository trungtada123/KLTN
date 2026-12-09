"""Sync or recover pinned financial releases and historical PDFs through MinIO."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from pathlib import Path

from app.contexts.ingestion.infrastructure.financial_pdf_store import (
    MinioPdfStore,
    collect_pdf_manifest,
)


def _write_receipt(directory: Path, name: str, value: object) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / name).open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def _release(path: Path) -> tuple[Path, Path, dict]:
    descriptor = json.loads(path.read_text(encoding="utf-8"))
    bundle = path.parent / descriptor["bundle"]
    index = path.parent / descriptor["exact_index"]
    inventory = collect_pdf_manifest(bundle, index)
    for field in ("source_manifest_sha256", "exact_index_sha256"):
        if inventory[field] != descriptor[field]:
            raise ValueError(f"Financial release descriptor differs from {field}")
    return bundle, index, inventory


def _cache_pdf(store: MinioPdfStore, cache: Path, sha256: str) -> dict:
    destination = cache / f"{sha256}.pdf"
    if destination.is_file() and not destination.is_symlink():
        with destination.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() == sha256:
                return {"sha256": sha256, "cache": "verified"}
    return {**store.get(sha256, destination), "cache": "hydrated"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact-dir", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("sync", "restore", "hydrate-cache"):
        command = commands.add_parser(name)
        command.add_argument("--release", type=Path, action="append", required=True)
        if name in ("restore", "hydrate-cache"):
            command.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "restore" and len(args.release) != 1:
        parser.error("restore requires one release")
    artifact_dir = args.artifact_dir.resolve()
    if args.command == "restore" and artifact_dir.is_relative_to(args.output.resolve()):
        parser.error("artifact directory must be outside the empty release staging directory")
    store = MinioPdfStore.from_env(read_only=args.command != "sync")
    if store is None:
        parser.error("financial PDF store is not configured")
    cached: set[str] = set()
    for number, descriptor in enumerate(args.release, start=1):
        bundle, index, inventory = _release(descriptor.resolve(strict=True))
        _write_receipt(artifact_dir, f"pdf-inventory-{number}.json", inventory)
        if args.command == "sync":
            _, receipts = store.sync_release(bundle, index)
        elif args.command == "hydrate-cache":
            cache = args.output.resolve()
            receipts = []
            for row in inventory["documents"]:
                sha256 = row["sha256"]
                if sha256 not in cached:
                    receipts.append(_cache_pdf(store, cache, sha256))
                    cached.add(sha256)
        else:
            _, _, receipts = store.restore_release(bundle, index, args.output)
            restored_index = args.output / "exact-lookup.json"
            shutil.copyfile(index, restored_index)
            _write_receipt(
                args.output,
                "release.json",
                {
                    "bundle": "bundle",
                    "exact_index": "exact-lookup.json",
                    "source_manifest_sha256": inventory["source_manifest_sha256"],
                    "exact_index_sha256": inventory["exact_index_sha256"],
                },
            )
        _write_receipt(artifact_dir, f"{args.command}-receipts-{number}.json", receipts)


if __name__ == "__main__":
    main()
