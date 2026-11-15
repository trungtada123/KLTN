"""Publish one downloaded disclosure as a new local financial QA bundle."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.contexts.financial.application.report_publication import (  # noqa: E402
    publish_report_version,
    read_json,
    write_json,
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=("ssc", "hnx", "cafef"), default="ssc")
    for name in (
        "verified-manifest",
        "workspace-root",
        "artifact-root",
        "base-bundle",
        "releases-root",
        "research-python",
        "preparation-root",
    ):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--pdf-sha256", required=True)
    preparation = parser.add_mutually_exclusive_group()
    preparation.add_argument("--prepared-receipt", type=Path)
    preparation.add_argument("--run-parser", action="store_true")
    parser.add_argument("--parser-packages", type=Path)
    parser.add_argument("--credential-env", type=Path)
    args = parser.parse_args()

    def build(staging: Path, pdf: Path, digest: str, metadata: dict) -> dict:
        if not (args.run_parser or args.prepared_receipt):
            raise ValueError("new PDF requires --run-parser or a verified preparation receipt")
        script = Path(__file__).with_name("build_financial_catalog.py").resolve()
        with TemporaryDirectory() as folder:
            request, output = (Path(folder) / name for name in ("input.json", "output.json"))
            write_json(
                request,
                {
                    "staging": str(staging),
                    "pdf": str(pdf),
                    "pdf_sha256": digest,
                    "metadata": metadata,
                    "run_parser": args.run_parser,
                    "preparation_root": str(args.preparation_root.resolve()),
                    **{
                        name: str(value.resolve())
                        for name in ("prepared_receipt", "credential_env", "parser_packages")
                        if (value := getattr(args, name))
                    },
                },
            )
            env = {
                **os.environ,
                "HF_HUB_OFFLINE": "1",
                "TRANSFORMERS_OFFLINE": "1",
                "TOKENIZERS_PARALLELISM": "false",
            }
            command = [
                str(args.research_python.absolute()),
                "-I",
                "-B",
                str(script),
                str(request),
                str(output),
            ]
            result = subprocess.run(
                command,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=1800,
                check=False,
            )
            if result.returncode or not output.is_file():
                failure = read_json(output) if output.is_file() else {}
                cause = failure.get("type", "worker failure")
                raise ValueError(f"source build failed ({cause}); see preparation receipts")
            return read_json(output)

    receipt = publish_report_version(
        source=args.source,
        verified_manifest=args.verified_manifest,
        workspace_root=args.workspace_root,
        artifact_root=args.artifact_root,
        base_bundle=args.base_bundle,
        releases_root=args.releases_root,
        pdf_sha256=args.pdf_sha256,
        build=build,
    )
    receipt["parser_calls_this_run"] = (
        0 if receipt["status"] == "REUSED" else receipt["index"]["parser_calls"]
    )
    print(json.dumps(receipt, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
