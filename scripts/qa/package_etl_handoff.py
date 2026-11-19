"""Package verified source and public measurements, never the configured test checkout."""

import hashlib
import json
import re
import zipfile
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy.engine import make_url

repo = Path(__file__).resolve().parents[2]
output = repo / "artifacts/qa/etl-handoff"
stage = json.loads((output / "staging.json").read_text(encoding="utf-8"))
acceptance = json.loads((output / "acceptance.json").read_text(encoding="utf-8"))
assert acceptance["source_content_hash"] == stage["content_hash"]
assert (
    acceptance["postgres_test_count"] >= 28 and acceptance["browser_check_count"] >= 23
)
private = dotenv_values(repo / ".env", interpolate=False)
secrets = [
    str(value).encode()
    for key, value in private.items()
    if value
    and len(str(value)) >= 16
    and re.search(r"(?:^|_)(?:KEY|SECRET|TOKEN|PASSWORD)(?:_|$)|^DATABASE_URL$", key)
]
password = make_url(private["DATABASE_URL"]).password
if password and len(password) >= 16:
    secrets.append(password.encode())


def check(relative, content):
    assert relative.name != "machine.json"
    assert not relative.name.startswith(".env") or relative.name == ".env.example"
    assert not set(relative.parts) & {".runtime", "node_modules", ".venv", ".git"}
    assert relative.suffix not in {".db", ".sqlite", ".dump"}
    if any(secret in content for secret in secrets):
        raise ValueError(
            "Private credential found in package candidate: " + relative.as_posix()
        )


archive = output / "FinAgent-Stock-ETL-handoff-20261114.zip"
temporary = archive.with_suffix(".zip.partial")
entries = {}
with zipfile.ZipFile(
    temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
) as bundle:
    for name, digest in sorted(stage["files"].items()):
        source = (repo / name).resolve()
        assert source.is_relative_to(repo)
        content = source.read_bytes()
        assert hashlib.sha256(content).hexdigest() == digest, (
            "Source changed after verification: " + name
        )
        relative = Path(name)
        check(relative, content)
        bundle.writestr("FinAgent/" + relative.as_posix(), content)
        entries[relative.as_posix()] = digest
    for name in (
        "acceptance.json",
        "cold-load.json",
        "clean-isolation.json",
        "missing-credentials.json",
        "setup-idempotency.json",
        "clean-supervision.json",
        "clean-browser.json",
        "controlled-socket-postgresql.json",
        "controlled-burst-postgresql.json",
        "browser-refresh.json",
        "portable-check.json",
    ):
        relative = Path("artifacts/qa/etl-handoff") / name
        content = (output / name).read_bytes()
        check(relative, content)
        bundle.writestr("FinAgent/" + relative.as_posix(), content)
        entries[relative.as_posix()] = hashlib.sha256(content).hexdigest()
    manifest = {
        "source_content_hash": stage["content_hash"],
        "source_files": len(stage["files"]),
        "entries": entries,
        "private_config_database_dependencies_included": False,
        "start": "Run Setup.ps1, enter your SSI API Key/Secret in .env, then Start.ps1. Read README.md.",
    }
    bundle.writestr("FinAgent/HANDOFF_MANIFEST.json", json.dumps(manifest, indent=2))
with zipfile.ZipFile(temporary) as bundle:
    assert bundle.testzip() is None
    for name, digest in entries.items():
        assert hashlib.sha256(bundle.read("FinAgent/" + name)).hexdigest() == digest
temporary.replace(archive)
receipt = {
    "archive": archive.name,
    "bytes": archive.stat().st_size,
    "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
    "source_files": len(stage["files"]),
    "verified_entries": len(entries),
    "credentials_scanned": True,
    "configured_checkout_packaged": False,
}
(output / "package.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
print(json.dumps(receipt))
