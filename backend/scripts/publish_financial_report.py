"""Publish one downloaded disclosure as a new local financial QA bundle."""

from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.contexts.financial.application.report_publication import (  # noqa: E402
    DEFAULT_CATALOG_LIMIT,
    CatalogCapacityError,
    publish_report_version,
    read_json,
    write_json,
)
from app.contexts.ingestion.infrastructure.financial_pdf_store import MinioPdfStore  # noqa: E402


class SourceBuildFailure(ValueError):
    def __init__(self, result: dict) -> None:
        self.result = result
        super().__init__("financial report source build failed")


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
    parser.add_argument("--resume-preparation", action="store_true")
    parser.add_argument("--reuse-preparation-only", action="store_true")
    parser.add_argument("--standard-min-pages", type=int, default=30)
    parser.add_argument("--parser-poll-seconds", type=float, default=120)
    parser.add_argument("--build-timeout-seconds", type=float, default=1800)
    parser.add_argument("--catalog-limit", type=int, default=DEFAULT_CATALOG_LIMIT)
    parser.add_argument("--parser-packages", type=Path)
    parser.add_argument("--credential-env", type=Path)
    args = parser.parse_args()
    if args.resume_preparation and not args.run_parser:
        parser.error("--resume-preparation requires --run-parser")
    if args.reuse_preparation_only and not args.resume_preparation:
        parser.error("--reuse-preparation-only requires --resume-preparation")
    if args.catalog_limit < 1 or args.standard_min_pages < 1:
        parser.error("catalog limit and Standard page threshold must be positive")
    if not math.isfinite(args.parser_poll_seconds) or args.parser_poll_seconds < 0:
        parser.error("parser poll seconds must be finite and non-negative")
    if not math.isfinite(args.build_timeout_seconds) or args.build_timeout_seconds <= 0:
        parser.error("build timeout must be finite and positive")

    build_result: dict | None = None
    prepared_receipt = args.prepared_receipt
    cpu_retry = False
    earlier_parser_calls = 0
    build_deadline = monotonic() + args.build_timeout_seconds

    def build(staging: Path, pdf: Path, digest: str, metadata: dict) -> dict:
        nonlocal build_result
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
                    "run_parser": args.run_parser and not cpu_retry,
                    "resume_preparation": args.resume_preparation and not cpu_retry,
                    "reuse_preparation_only": args.reuse_preparation_only and not cpu_retry,
                    "standard_min_pages": args.standard_min_pages,
                    "parser_poll_seconds": args.parser_poll_seconds,
                    "catalog_limit": args.catalog_limit,
                    "preparation_root": str(args.preparation_root.resolve()),
                    **(
                        {"prepared_receipt": str(prepared_receipt.resolve())}
                        if prepared_receipt else {}
                    ),
                    **{
                        name: str(value.resolve())
                        for name in ("credential_env", "parser_packages")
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
            if cpu_retry:
                env["CUDA_VISIBLE_DEVICES"] = "-1"
            attempt_metadata = {"embedding_retry_from": "cuda"} if cpu_retry else {}
            command = [
                str(args.research_python.absolute()),
                "-I",
                "-B",
                str(script),
                str(request),
                str(output),
            ]
            interrupted_calls = (
                None if args.run_parser and not args.reuse_preparation_only and not cpu_retry
                else earlier_parser_calls
            )
            try:
                result = subprocess.run(
                    command,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=max(0, build_deadline - monotonic()),
                    check=False,
                )
            except subprocess.TimeoutExpired:
                raise SourceBuildFailure({
                    "status": "BUILD_TIMEOUT",
                    "parser_calls_this_run": interrupted_calls,
                    **attempt_metadata,
                }) from None
            if not output.is_file():
                raise SourceBuildFailure({
                    "status": "BUILD_FAILED",
                    "parser_calls_this_run": interrupted_calls,
                    **attempt_metadata,
                })
            build_result = read_json(output)
            if cpu_retry:
                build_result["embedding_retry_from"] = "cuda"
                build_result["parser_calls_this_run"] = earlier_parser_calls
                if "parser_calls" in build_result:
                    build_result["parser_calls"] = earlier_parser_calls
            if result.returncode:
                raise SourceBuildFailure(build_result)
            return build_result

    def publish() -> dict:
        store = MinioPdfStore.from_env()
        return publish_report_version(
            source=args.source,
            verified_manifest=args.verified_manifest,
            workspace_root=args.workspace_root,
            artifact_root=args.artifact_root,
            base_bundle=args.base_bundle,
            releases_root=args.releases_root,
            pdf_sha256=args.pdf_sha256,
            build=build,
            catalog_limit=args.catalog_limit,
            on_verified_pdf=store.put if store is not None else None,
        )

    try:
        try:
            receipt = publish()
        except SourceBuildFailure as failure:
            failed = failure.result
            saved_receipt = failed.get("source_preparation_receipt")
            parser_calls = failed.get("parser_calls_this_run")
            if (
                not (args.resume_preparation or prepared_receipt)
                or failed.get("code") != "EMBEDDING_CUDA_OUT_OF_MEMORY"
                or not isinstance(saved_receipt, str)
                or type(parser_calls) is not int
            ):
                raise
            # The first attempt discarded its staging directory. Use a fresh
            # publication and verify the saved OCR receipt with parsing disabled.
            cpu_retry = True
            prepared_receipt = Path(saved_receipt)
            earlier_parser_calls = parser_calls
            receipt = publish()
    except CatalogCapacityError as exc:
        print(json.dumps({
            "status": "PENDING_CAPACITY",
            "catalog_documents": exc.count,
            "catalog_limit": exc.limit,
            "pdf_sha256": args.pdf_sha256,
            "parser_calls_this_run": 0,
        }))
        raise SystemExit(1) from None
    except SourceBuildFailure as exc:
        print(json.dumps({**exc.result, "pdf_sha256": args.pdf_sha256}))
        raise SystemExit(1) from None
    except (OSError, ValueError) as exc:
        if build_result is None:
            raise
        print(json.dumps({
            "status": "PUBLISH_FAILED",
            "type": type(exc).__name__,
            "pdf_sha256": args.pdf_sha256,
            **{
                key: build_result[key]
                for key in ("parser_calls_this_run", "source_preparation_receipt", "parser_job_id")
                if key in build_result
            },
        }))
        raise SystemExit(1) from None
    receipt["parser_calls_this_run"] = (
        build_result["parser_calls_this_run"] if build_result else earlier_parser_calls
    )
    print(json.dumps(receipt, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
