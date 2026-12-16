"""Check publishable v1.1 artifacts for current configured secret literals."""

import argparse
from datetime import datetime, timezone
import os
from pathlib import Path

from dotenv import dotenv_values

from finagent_v11.storage import ROOT, read_json, write_json


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(ROOT):
        raise ValueError("privacy output must belong to v1.1")
    private_values = dotenv_values(ROOT.parent / "finagent_final/.env")
    cloud_key = os.environ.get("GEMINI_API_KEY") or private_values.get("GEMINI_API_KEY")
    parser_key = os.environ.get("LANDINGAI_API_KEY") or private_values.get("LANDINGAI_API_KEY")
    demo = read_json(ROOT / ".runtime_cache/demo_access.json")
    demo_key = demo["api_key"]
    if not cloud_key or not demo_key:
        raise ValueError("configured secrets unavailable for privacy verification")
    keys = [cloud_key.encode(), demo_key.encode()]
    if parser_key:
        keys.append(parser_key.encode())
    if demo.get("reviewer_api_key"):
        keys.append(demo["reviewer_api_key"].encode())
    files, failures = [], []
    allowed_suffixes = {".py", ".ps1", ".json", ".jsonl", ".csv", ".md", ".xml", ".toml", ".lock", ".in", ".js", ".cjs", ".css", ".html"}
    for directory in ("src", "scripts", "configs", "docs", "tests", "examples", "datasets", "static", "runs", "data"):
        for path in sorted((ROOT / directory).rglob("*")):
            if (not path.is_file() or path.is_symlink() or path.suffix not in allowed_suffixes
                    or "__pycache__" in path.parts or path.name == ".env"):
                continue
            data = path.read_bytes()
            files.append(str(path.relative_to(ROOT)))
            if any(key in data for key in keys):
                failures.append(str(path.relative_to(ROOT)))
    output.parent.mkdir(parents=True, exist_ok=True)
    report = {"status": "PASS_CONFIGURED_SECRET_LITERAL_SCAN" if not failures else "FAIL_SECRET_LITERAL_SCAN",
              "files_scanned": len(files), "matched_paths": failures,
              "scope": "Publishable v1.1 sources/configs/tests/reports/runs/data, currently configured Gemini, LandingAI and local demo keys only",
              "excluded_private_paths": [".runtime_cache", ".venv", "finagent_final/.env"],
              "secret_values_persisted": False, "secret_hashes_persisted": False,
              "not_a_general_dlp_or_filesystem_acl_guarantee": True,
              "gold_original_content_reads": 0, "fpt_content_reads": 0, "gemini_calls": 0,
              "timestamp": datetime.now(timezone.utc).isoformat()}
    write_json(output, report)
    print(report["status"], "files=" + str(len(files)))
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
