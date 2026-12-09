"""Stage the measured-usage worker without changing the original research bundle."""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path
from tempfile import mkdtemp

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.contexts.financial.application.report_publication import (  # noqa: E402
    BUNDLE_MANIFEST,
    copy_pinned_bundle,
    file_hash,
    read_json,
    write_json,
)


def stage(base: Path, destination: Path, *, explicit_intent: bool = False) -> Path:
    base = base.resolve(strict=True)
    destination = destination.resolve()
    if destination.exists() or destination.is_relative_to(base):
        raise ValueError("Choose a new destination outside the current bundle")
    manifest = read_json(base / BUNDLE_MANIFEST)
    if manifest.get("worker_input_accounting"):
        raise ValueError("Use the underlying catalog as the base bundle")
    staging = Path(mkdtemp(prefix=".financial-usage-", dir=destination.parent))
    try:
        copy_pinned_bundle(base, staging, manifest)
        worker = staging / "integration/worker.py"
        previous = worker.with_name("worker_before_usage.py")
        worker.rename(previous)
        shutil.copyfile(Path(__file__).with_name("financial_worker_usage.py"), worker)
        changed = [worker, previous]
        if explicit_intent:
            extension = worker.with_name("financial_worker_explicit.py")
            shutil.copyfile(Path(__file__).with_name("financial_worker_explicit.py"), extension)
            client = worker.with_name("client.py")
            client_text = client.read_text(encoding="utf-8")
            anchor = "_METHODS = frozenset({'interpret',"
            if client_text.count(anchor) != 1 or client_text.count("    def resolve(") != 1:
                raise ValueError("Unsupported worker client for explicit intent")
            client_text = client_text.replace(
                anchor, "_METHODS = frozenset({'interpret_explicit', 'interpret',", 1,
            ).replace(
                "    def resolve(",
                "    def interpret_explicit(self, document_id, question):\n"
                "        return self._call('interpret_explicit', "
                "dict(document_id=document_id, question=question))\n\n"
                "    def resolve(", 1,
            )
            client.write_text(client_text, encoding="utf-8", newline="\n")
            protocol = worker.with_name("worker_base.py")
            protocol_text = protocol.read_text(encoding="utf-8")
            anchor = "    'interpret', 'resolve', 'answer',"
            if protocol_text.count(anchor) != 1:
                raise ValueError("Unsupported worker protocol for explicit intent")
            protocol.write_text(protocol_text.replace(
                anchor, "    'interpret_explicit', 'interpret', 'resolve', 'answer',", 1,
            ), encoding="utf-8", newline="\n")
            changed.extend((extension, client, protocol))
        records = {item["path"]: item for item in manifest["files"]}
        for path in changed:
            relative = path.relative_to(staging).as_posix()
            records[relative] = {
                "path": relative, "size_bytes": path.stat().st_size, "sha256": file_hash(path),
            }
        manifest["files"] = sorted(records.values(), key=lambda row: row["path"])
        manifest["files_count"] = len(records)
        manifest["total_payload_bytes"] = sum(row["size_bytes"] for row in records.values())
        manifest["parent_bundle_manifest_sha256"] = file_hash(base / BUNDLE_MANIFEST)
        manifest["worker_input_accounting"] = "provider_prompt_tokens_v1"
        if explicit_intent:
            manifest["worker_explicit_intent"] = "HOST_EXPLICIT_REPORT_REQUEST"
        (staging / BUNDLE_MANIFEST).unlink()
        write_json(staging / BUNDLE_MANIFEST, manifest)
        os.rename(staging, destination)
    finally:
        if (
            staging.is_dir() and not staging.is_symlink()
            and staging.resolve().parent == destination.parent
        ):
            shutil.rmtree(staging)
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--explicit-intent", action="store_true")
    args = parser.parse_args()
    print(stage(args.base, args.destination, explicit_intent=args.explicit_intent))
