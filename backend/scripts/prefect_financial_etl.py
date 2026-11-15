"""Orchestrate a pinned CafeF report through the isolated financial QA pipeline."""

import argparse
import hashlib
import json
import re
import subprocess
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from prefect import flow, get_run_logger, task
from prefect.cache_policies import NO_CACHE
from prefect.runtime import flow_run
from pydantic import BaseModel, ConfigDict, PositiveInt

BACKEND = Path(__file__).resolve().parents[1]
SOURCE_MANIFEST = Path("workspace/finagent_v1_1/configs/pilot_source_manifest.json")


class Trial(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    qa_root: Path
    issuer_catalog: Path
    archive: Path
    base_bundle: Path
    backend_python: Path
    research_python: Path
    start: date
    end: date
    tickers: list[str]
    expected_pdf_sha256: str
    verify_command: list[str]
    mode: Literal["backfill", "incremental"] = "backfill"
    credential_env: Path | None = None
    parser_packages: Path | None = None
    prepared_receipt: Path | None = None
    review_file: Path | None = None
    ocr: str | None = None
    allow_faults: bool = False
    max_documents: PositiveInt = 20
    collection_timeout: PositiveInt = 360
    publication_timeout: PositiveInt = 1900
    index_timeout: PositiveInt = 300
    verification_timeout: PositiveInt = 900


def _read_json(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object in {path.name}")
    return value


def _save_json(path: Path, value: dict) -> None:
    temporary = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False,
        ) as stream:
            temporary = Path(stream.name)
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _isolated_path(root: Path, path: Path, *, existing: bool = False) -> Path:
    resolved = path.resolve(strict=existing)
    if resolved == root or not resolved.is_relative_to(root):
        raise ValueError("ETL output path must be inside the isolated QA directory")
    return resolved


def _trial(path: Path) -> Trial:
    config = Trial.model_validate(_read_json(path))
    if (
        not config.tickers or len(set(config.tickers)) != len(config.tickers)
        or any(not re.fullmatch(r"[A-Z0-9]{2,10}", ticker) for ticker in config.tickers)
        or config.start > config.end
        or not re.fullmatch(r"[a-f0-9]{64}", config.expected_pdf_sha256)
        or not config.verify_command or not Path(config.verify_command[0]).is_absolute()
    ):
        raise ValueError("Invalid pilot scope, SHA-256 or verification command")
    if not config.qa_root.is_absolute() or not config.archive.is_absolute():
        raise ValueError("Use absolute paths for the isolated QA directory and archive")
    root = config.qa_root.resolve()
    archive = _isolated_path(root, config.archive)
    for candidate in ("runs", "releases", "artifacts", "preparation", "etl.lock"):
        target = _isolated_path(root, root / candidate)
        if target == archive or archive.is_relative_to(target) or target.is_relative_to(archive):
            raise ValueError("Archive must be separate from run and publication output paths")
    for required in (config.issuer_catalog, config.backend_python, config.research_python):
        if not required.is_absolute() or not required.is_file():
            raise ValueError("Issuer catalog and Python executables must be absolute files")
    if not config.base_bundle.is_absolute() or not (config.base_bundle / SOURCE_MANIFEST).is_file():
        raise ValueError("Base bundle lacks its source manifest")
    bundle_manifest = _read_json(config.base_bundle / "BUNDLE_MANIFEST.json")
    if bundle_manifest.get("worker_input_accounting"):
        raise ValueError("Use the underlying catalog as the base before staging worker usage")
    return config.model_copy(update={"qa_root": root, "archive": archive})


@contextmanager
def _exclusive_run(root: Path):
    import fcntl

    root.mkdir(parents=True, exist_ok=True)
    with (root / "etl.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another financial ETL run owns this QA directory") from None
        yield


def _command(argv: list[str], *, timeout: int) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv, cwd=BACKEND, capture_output=True, text=True, encoding="utf-8", timeout=timeout,
        check=False,
    )


def _output(result: subprocess.CompletedProcess[str], stage: str) -> dict:
    try:
        output = json.loads(result.stdout)
    except ValueError:
        output = None
    if not isinstance(output, dict):
        raise RuntimeError(f"{stage} did not return a JSON receipt (exit {result.returncode})")
    return output


def _selected_rows(manifest: Path, config: Trial) -> list[dict]:
    rows = (json.loads(line) for line in manifest.read_text(encoding="utf-8").splitlines() if line)
    return [
        row for row in rows
        if row.get("current") is True and row.get("ticker") in config.tickers
        and row.get("sha256") == config.expected_pdf_sha256
    ]


@task(name="Download and verify CafeF PDF", cache_policy=NO_CACHE)
def collect_report(config: Trial, run_dir: Path) -> dict:
    logger = get_run_logger()
    logger.info(
        "Scanning CafeF for %s, %s through %s", ", ".join(config.tickers), config.start, config.end,
    )
    command = [
        str(config.backend_python), "-m", "scripts.download_financial_disclosures",
        "--issuers", str(config.issuer_catalog), "--archive", str(config.archive),
        "--start", str(config.start), "--end", str(config.end), "--mode", config.mode,
        "--max-documents", str(config.max_documents),
    ]
    for ticker in config.tickers:
        command.extend(("--ticker", ticker))
    if config.ocr:
        command.extend(("--ocr", config.ocr))
    result = _command(command, timeout=config.collection_timeout)
    output = _output(result, "CafeF collector")
    _save_json(run_dir / "collection.json", output)
    counts = output["counts"]
    logger.info(
        "CafeF collector exit %d, download attempts %d, reused %d, source issues %d",
        result.returncode, counts.get("downloads_attempted", 0), counts.get("reused", 0),
        len(output["problems"]),
    )
    manifest = config.archive / "manifest.jsonl"
    rows = _selected_rows(manifest, config)
    verified = [row for row in rows if row.get("verification") == row.get("status") == "verified"]
    if not verified and config.review_file and any(row.get("status") == "review" for row in rows):
        assessments = json.loads(config.review_file.read_text(encoding="utf-8"))
        selected = [
            item for item in assessments
            if item.get("sha256") == config.expected_pdf_sha256
            and item.get("ticker") in config.tickers
        ]
        if len(selected) != 1:
            raise ValueError("QA review must identify exactly the pinned CafeF PDF")
        review = run_dir / "review.json"
        review.write_text(json.dumps(selected, ensure_ascii=False), encoding="utf-8")
        applied = _command([
            str(config.backend_python), "-m", "scripts.download_financial_disclosures",
            "--archive", str(config.archive), "--apply-review", str(review),
        ], timeout=config.collection_timeout)
        if applied.returncode:
            raise RuntimeError(f"CafeF review failed (exit {applied.returncode})")
        _save_json(run_dir / "review-receipt.json", _output(applied, "CafeF review"))
        verified = [
            row for row in _selected_rows(manifest, config)
            if row.get("verification") == row.get("status") == "verified"
        ]
    if not verified:
        raise RuntimeError("The pinned CafeF PDF was not collected and verified")
    target = verified[0]
    file = _isolated_path(config.archive, config.archive / target["local_path"], existing=True)
    if _hash(file) != config.expected_pdf_sha256:
        raise ValueError("Collected CafeF PDF SHA-256 mismatch")
    logger.info("Verified %s CafeF PDF %s", target["ticker"], config.expected_pdf_sha256)
    return target


@task(name="OCR and publish QA catalog", cache_policy=NO_CACHE)
def publish_report(config: Trial, run_dir: Path, selected: dict) -> dict:
    logger = get_run_logger()
    logger.info(
        "Preparing catalog for %s (%s); OCR input: %s",
        selected["ticker"], selected["sha256"],
        "verified preparation receipt" if config.prepared_receipt else "run on a new PDF",
    )
    command = [
        str(config.backend_python), "-m", "scripts.publish_financial_report", "--source", "cafef",
        "--verified-manifest", str(config.archive / "manifest.jsonl"),
        "--workspace-root", str(config.archive),
        "--artifact-root", str(config.qa_root / "artifacts"),
        "--releases-root", str(config.qa_root / "releases"),
        "--base-bundle", str(config.base_bundle),
        "--research-python", str(config.research_python),
        "--preparation-root", str(config.qa_root / "preparation"),
        "--pdf-sha256", selected["sha256"],
    ]
    if config.prepared_receipt:
        command.extend(("--prepared-receipt", str(config.prepared_receipt)))
    else:
        command.append("--run-parser")
    for flag, path in (
        ("--credential-env", config.credential_env), ("--parser-packages", config.parser_packages),
    ):
        if path:
            command.extend((flag, str(path)))
    result = _command(command, timeout=config.publication_timeout)
    if result.returncode:
        failure = next((
            line.rsplit("(", 1)[1].split(")", 1)[0]
            for line in result.stderr.splitlines()
            if line.startswith("ValueError: source build failed (")
        ), "")
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9_ ]{0,60}", failure):
            raise RuntimeError(f"Catalog source build failed ({failure}); inspect preparation")
        raise RuntimeError(
            f"Catalog publication failed (exit {result.returncode}); inspect preparation receipts",
        )
    receipt = _output(result, "Catalog publication")
    _save_json(run_dir / "publication.json", receipt)
    if (
        receipt["status"] not in {"PUBLISHED", "REUSED"}
        or receipt["pdf_sha256"] != selected["sha256"]
    ):
        raise ValueError("Catalog publication did not confirm the pinned PDF")
    bundle = Path(receipt["bundle"]).resolve(strict=True)
    if receipt["status"] != "REUSED" or bundle != config.base_bundle.resolve():
        _isolated_path(config.qa_root / "releases", bundle, existing=True)
    logger.info(
        "%s %s, parser calls this run %d", receipt["status"], receipt["document_id"],
        receipt["parser_calls_this_run"],
    )
    return receipt


@task(name="Build exact cell index", cache_policy=NO_CACHE)
def build_exact_index(config: Trial, run_dir: Path, receipt: dict) -> Path:
    logger = get_run_logger()
    bundle = Path(receipt["bundle"]).resolve(strict=True)
    logger.info("Building exact index for catalog %s", bundle.name)
    path = run_dir / "exact-index.json"
    result = _command([
        str(config.research_python), "-B", str(BACKEND / "scripts/build_financial_exact_lookup.py"),
        str(bundle), str(path),
    ], timeout=config.index_timeout)
    if result.returncode or not path.is_file():
        raise RuntimeError(f"Exact index build failed (exit {result.returncode})")
    return path


def validate_index(bundle: Path, index_path: Path, document_id: str, expected_sha256: str) -> str:
    manifest_path = bundle / SOURCE_MANIFEST
    source_hash = _hash(manifest_path)
    index = _read_json(index_path)
    if index.get("source_manifest_sha256") != source_hash:
        raise ValueError("Catalog and exact index source manifest SHA-256 mismatch")
    documents = _read_json(manifest_path)["documents"]
    indexed = index["documents"]
    if documents.keys() != indexed.keys() or any(
        indexed[key].get("sha256") != row["pdf_sha256"] for key, row in documents.items()
    ):
        raise ValueError("Catalog and exact index document SHA-256 mismatch")
    selected = indexed.get(document_id)
    if not selected or selected["sha256"] != expected_sha256:
        raise ValueError("Exact index does not contain the pinned PDF")
    pdf = (bundle / selected["pdf"]).resolve(strict=True)
    if not pdf.is_relative_to(bundle) or _hash(pdf) != expected_sha256:
        raise ValueError("Catalog PDF SHA-256 mismatch")
    return source_hash


@task(name="Gate and verify real QA web answers", cache_policy=NO_CACHE)
def check_web(
    config: Trial, run_dir: Path, receipt: dict, index: Path, selected: dict, fault: str,
) -> dict:
    logger = get_run_logger()
    bundle = Path(receipt["bundle"]).resolve(strict=True)
    if fault == "wrong-index":
        corrupt = _read_json(index)
        corrupt["source_manifest_sha256"] = "0" * 64
        index = run_dir / "wrong-index.json"
        _save_json(index, corrupt)
        logger.info("QA fault injected into a copy of the exact index")
    source_hash = validate_index(bundle, index, receipt["document_id"], selected["sha256"])
    report = {
        "run_id": run_dir.name,
        "bundle": str(bundle),
        "document_id": receipt["document_id"],
        "ticker": selected["ticker"],
        "pdf_sha256": selected["sha256"],
        "source_manifest_sha256": source_hash,
        "exact_index": str(index),
        "exact_index_sha256": _hash(index),
        "publication_status": receipt["status"],
        "parser_calls_this_run": receipt["parser_calls_this_run"],
    }
    descriptor = run_dir / "release.json"
    _save_json(descriptor, report)
    logger.info("Catalog and exact index matched; testing isolated web for %s", selected["ticker"])
    command = [*config.verify_command, str(descriptor)]
    result = _command(command, timeout=config.verification_timeout)
    if result.returncode:
        raise RuntimeError(
            f"QA web check failed (exit {result.returncode}); see {run_dir / 'web-evidence.json'}",
        )
    verify = run_dir / "web-evidence.json"
    if not verify.is_file():
        raise RuntimeError("QA web verification command returned without evidence")
    evidence = _read_json(verify)
    keys = ("run_id", "document_id", "pdf_sha256", "source_manifest_sha256", "exact_index_sha256")
    if evidence.get("status") != "passed" or any(evidence.get(key) != report[key] for key in keys):
        raise ValueError("QA web evidence did not confirm this verified release")
    _save_json(config.qa_root / "last-verified.json", report)
    logger.info("QA web checks passed; verified evidence is in %s", verify)
    return report


@flow(name="financial-etl")
def financial_etl(config_path: str, fault: Literal["none", "wrong-index"] = "none") -> dict:
    config = _trial(Path(config_path))
    if fault != "none" and not config.allow_faults:
        raise ValueError("Fault injection is disabled by this QA configuration")
    with _exclusive_run(config.qa_root):
        run_dir = _isolated_path(config.qa_root, config.qa_root / "runs" / str(flow_run.id))
        run_dir.mkdir(parents=True)
        selected = collect_report(config, run_dir)
        receipt = publish_report(config, run_dir, selected)
        index = build_exact_index(config, run_dir, receipt)
        return check_web(config, run_dir, receipt, index, selected, fault)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("serve", "run"))
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--name", default="pilot")
    args = parser.parse_args()
    config_path = args.config.resolve(strict=True)
    _trial(config_path)
    if args.action == "serve":
        financial_etl.serve(
            name=args.name, parameters={"config_path": str(config_path)}, global_limit=1, limit=1,
        )
    else:
        financial_etl(str(config_path))


if __name__ == "__main__":
    main()
