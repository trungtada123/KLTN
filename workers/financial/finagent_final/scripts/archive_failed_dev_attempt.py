"""Preserve a failed pre-heldout DEV attempt byte-exact, never delete results."""

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time


ROOT = Path(__file__).resolve().parents[1]


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def main():
    source = ROOT / "runs/dev_regression"
    assert source.is_dir() and source.resolve().is_relative_to(ROOT)
    assert not (ROOT / "runs/acb_heldout/predictions/prediction_manifest.json").exists(), "No debugging source after heldout predictions"
    failure = json.loads((source / "pipeline_failure.json").read_bytes())
    assert failure["stage"] == "dev_regression" and failure["status"] == "PIPELINE_INCOMPLETE"
    assert not (source / "prediction_manifest.json").exists()
    paths = [path for path in source.rglob("*") if path.is_file()]
    assert all(not path.is_symlink() and path.resolve().is_relative_to(source.resolve()) for path in paths)
    before = {path.relative_to(source).as_posix(): {"sha256": digest(path), "size_bytes": path.stat().st_size} for path in paths}
    parent = ROOT / "runs/dev_regression_attempts"
    parent.mkdir(exist_ok=True)
    target = parent / ("failed_" + failure["error_type"] + "_" + str(time.time_ns()))
    assert not target.exists() and target.resolve().is_relative_to(ROOT)
    source.rename(target)
    assert not source.exists()
    assert all(digest(target / name) == item["sha256"] and (target / name).stat().st_size == item["size_bytes"] for name, item in before.items())
    receipt = {"classification": "FAILED_DEV_ATTEMPT_ARCHIVED_BEFORE_HELDOUT", "error_type": failure["error_type"],
               "files_byte_exact": True, "entries": before, "timestamp": datetime.now(timezone.utc).isoformat()}
    with (target / "archive_receipt.json").open("x", encoding="utf-8") as stream:
        json.dump(receipt, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(target)


if __name__ == "__main__":
    main()
