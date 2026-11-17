"""Apply verified source fixes to the acceptance checkout, preserving its private state."""

import argparse
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

repo = Path(__file__).resolve().parents[2]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--staging", type=Path, default=Path("artifacts/qa/etl-handoff/staging.json"))
args = parser.parse_args()
receipt = (repo / args.staging).resolve()
assert receipt.is_relative_to((repo / "artifacts/qa").resolve())
data = json.loads(receipt.read_text(encoding="utf-8"))
target = Path(data["checkout"]).resolve()
assert target.is_relative_to((repo / ".runtime").resolve())
hashes = {}
changed = []
names = (
    subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=repo,
    )
    .decode()
    .split("\0")
)
for name in sorted(set(filter(None, names))):
    source = (repo / name).resolve()
    assert source.is_relative_to(repo)
    if not source.is_file():
        continue
    relative = source.relative_to(repo)
    assert (
        relative.parts[0] not in {".runtime", "node_modules"}
        and relative.name != ".env"
    )
    assert relative.parts[0] != "artifacts" or relative.name in {
        "README.md",
        ".gitkeep",
    }
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    hashes[name] = digest
    if data["files"].get(name) != digest:
        destination = target / relative
        assert destination.resolve().is_relative_to(target)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        changed.append(name)
data.setdefault("initial_content_hash", data["content_hash"])
data["content_hash"] = hashlib.sha256(
    json.dumps(hashes, sort_keys=True).encode()
).hexdigest()
data["files"] = hashes
data["source_files"] = len(hashes)
data["last_source_changes"] = changed
receipt.write_text(json.dumps(data, indent=2), encoding="utf-8")
print(
    json.dumps(
        {
            "updated_source_files": len(changed),
            "content_hash": data["content_hash"],
            "private_configuration_preserved": True,
        }
    )
)
