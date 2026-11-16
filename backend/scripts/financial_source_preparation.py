"""Resume pinned LandingAI work independently of a catalog build."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from app.contexts.financial.application.report_publication import file_hash, read_json

PREPARED = "SOURCES_PREPARED_FOR_STRUCTURAL_VALIDATION"
SOURCE_ROLES = ("chunks", "registry", "tables", "document_manifest")


class PreparationError(ValueError):
    def __init__(self, status: str, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


def _write_checkpoint(path: Path, payload: dict) -> bool:
    """Write an immutable checkpoint and let only one concurrent writer win."""
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump(payload, file, ensure_ascii=False, allow_nan=False)
            file.flush()
            os.fsync(file.fileno())
        except BaseException:
            file.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.link(temporary, path)
        if os.name == "posix":
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        return True
    except FileExistsError:
        return False
    finally:
        temporary.unlink(missing_ok=True)


def checked_preparation_receipt(path: Path, digest: str, frozen_hash: str) -> dict:
    """Accept a receipt tied to the exact PDF and the approved parser package."""
    receipt = read_json(path)
    if (
        path.is_symlink()
        or path.parent.is_symlink()
        or receipt.get("status") != PREPARED
        or receipt.get("pdf_sha256") != digest
        or receipt.get("frozen_package_manifest_sha256") != frozen_hash
        or Path(receipt.get("attempt", "")) != path.parent
    ):
        raise PreparationError("PREPARATION_REVIEW", "PREPARED_RECEIPT_IDENTITY_MISMATCH")
    try:
        for role in SOURCE_ROLES:
            source = Path(receipt["paths"][f"{role}_path"])
            if (
                not source.is_file()
                or not source.resolve().is_relative_to(path.parent.resolve())
                or source.is_symlink()
                or file_hash(source) != receipt["output_pins"].get(source.name)
            ):
                raise PreparationError("PREPARATION_REVIEW", "PREPARED_RECEIPT_SOURCE_MISMATCH")
    except (KeyError, TypeError, OSError, AttributeError):
        raise PreparationError("PREPARATION_REVIEW", "PREPARED_RECEIPT_SOURCE_MISMATCH") from None
    return receipt


class ParserCheckpoint:
    def __init__(
        self, directory: Path, identity: dict, secret: str, mode: str, progress: dict,
        *, poll_seconds: float, allow_submit: bool, client_factory=None, response_type=None,
    ) -> None:
        self.directory = directory
        self.identity = identity
        self.secret = secret
        self.mode = mode
        self.progress = progress
        self.poll_seconds = poll_seconds
        self.allow_submit = allow_submit
        self.client_factory = client_factory
        self.response_type = response_type
        self.failure: PreparationError | None = None
        self.v2 = self

    def _read(self, name: str) -> dict | None:
        path = self.directory / name
        if not path.is_file():
            return None
        if path.is_symlink():
            raise PreparationError("PREPARATION_REVIEW", "PARSER_CHECKPOINT_SYMLINK")
        try:
            payload = read_json(path)
        except (OSError, ValueError):
            raise PreparationError("PREPARATION_REVIEW", "PARSER_CHECKPOINT_UNREADABLE") from None
        if payload.get("identity") != self.identity:
            raise PreparationError("PREPARATION_REVIEW", "PARSER_CHECKPOINT_IDENTITY_MISMATCH")
        return payload

    def _record(self, name: str, **payload) -> bool:
        return _write_checkpoint(self.directory / name, {"identity": self.identity, **payload})

    def _persist_response(self, response):
        payload = response.model_dump(mode="json")
        if self.secret in json.dumps(payload, ensure_ascii=False):
            raise PreparationError("PREPARATION_REVIEW", "SECRET_IN_PARSER_RESPONSE_REFUSED")
        self._record("response.json", result=payload)
        return response

    def _submission_name(self) -> str:
        number = 0
        while True:
            name = "submission.json" if number == 0 else f"submission-{number}.json"
            if self._read(name) is None:
                return name
            rejection = self._read(f"{name}.rejected")
            if not rejection or rejection.get("http_status") != 402:
                raise PreparationError(
                    "OCR_SUBMISSION_UNKNOWN", "PARSER_SUBMISSION_NEEDS_RECONCILIATION"
                )
            number += 1

    def parse(self, **options):
        try:
            return self._parse(**options)
        except PreparationError as exc:
            self.failure = exc
            raise
        except Exception as error:
            status = getattr(error, "status_code", None)
            if status == 402:
                self.failure = PreparationError("OCR_PROVIDER_BILLING", "PARSER_HTTP_402")
            elif self.progress.get("parser_job_id"):
                code = (
                    f"PARSER_SAVED_JOB_HTTP_{status}"
                    if status in (403, 404)
                    else "PARSER_JOB_READ_INTERRUPTED"
                )
                self.failure = PreparationError("OCR_PENDING", code)
            elif (self.directory / "submission.json").is_file():
                self.failure = PreparationError(
                    "OCR_SUBMISSION_UNKNOWN", "PARSER_SUBMISSION_NEEDS_RECONCILIATION"
                )
            else:
                self.failure = PreparationError(
                    "PREPARATION_REVIEW", "PARSER_CHECKPOINT_UNAVAILABLE"
                )
            raise self.failure from None

    def _parse(self, **options):
        client_factory, response_type = self.client_factory, self.response_type
        if client_factory is None:
            from landingai_ade import LandingAIADE
            client_factory = LandingAIADE
        if response_type is None:
            from landingai_ade.types.v2.parse_response import V2ParseResponse
            response_type = V2ParseResponse

        cached = self._read("response.json")
        if cached is not None:
            return response_type.model_validate(cached["result"])
        saved_job = self._read("job.json")
        if saved_job:
            self.progress["parser_job_id"] = saved_job["job_id"]
        else:
            submission = self._submission_name()
            if not self.allow_submit:
                raise PreparationError("OCR_BUDGET", "PARSER_NEW_REQUEST_NOT_ALLOWED")

        client = client_factory(
            apikey=self.secret, max_retries=0,
            timeout=90 if saved_job or self.mode == "standard" else 480,
        )
        if not saved_job:
            if not self._record(
                submission, mode=self.mode, started_at=datetime.now(UTC).isoformat(),
            ):
                raise PreparationError(
                    "OCR_SUBMISSION_UNKNOWN", "PARSER_SUBMISSION_ALREADY_CLAIMED"
                )
            self.progress["parser_calls_this_run"] = 1
            try:
                if self.mode == "sync":
                    return self._persist_response(client.v2.parse(**options))
                job = client.v2.parse_jobs.create(**options, service_tier="standard")
            except Exception as error:
                if getattr(error, "status_code", None) == 402:
                    # A provider rejection is different from a lost response.
                    # Keep the attempt and allow a fresh claim after billing recovers.
                    self._record(f"{submission}.rejected", http_status=402)
                raise
            if not job.job_id or self.secret in job.job_id:
                raise PreparationError("OCR_SUBMISSION_UNKNOWN", "PARSER_JOB_ID_UNAVAILABLE")
            self._record("job.json", job_id=job.job_id)
            self.progress["parser_job_id"] = job.job_id
        else:
            job = client.v2.parse_jobs.get(saved_job["job_id"])

        if not job.is_terminal and self.poll_seconds > 0:
            job = client.v2.parse_jobs.wait(
                job.job_id, timeout=self.poll_seconds, poll_interval=12, raise_on_failure=False,
            )
        if job.job_id != self.progress["parser_job_id"]:
            raise PreparationError("PREPARATION_REVIEW", "PARSER_JOB_IDENTITY_MISMATCH")
        if not job.is_terminal:
            raise PreparationError("OCR_PENDING", "PARSER_JOB_IN_PROGRESS")
        if job.status.value != "completed" or not job.result:
            raise PreparationError("PREPARATION_REVIEW", "PARSER_JOB_TERMINAL_WITHOUT_RESULT")
        return self._persist_response(job.result)


def resume_preparation(
    request: dict, project_root: Path, progress: dict, *, secret: str | None,
    prepare_sources, inspect_pdf, frozen_manifest_sha256: str,
) -> dict:
    digest = request["pdf_sha256"]
    directory = Path(request["preparation_root"]) / "recurring-v1" / digest / frozen_manifest_sha256
    if directory.is_symlink() or any(parent.is_symlink() for parent in directory.parents):
        raise PreparationError("PREPARATION_REVIEW", "PARSER_CHECKPOINT_SYMLINK")
    directory.mkdir(parents=True, exist_ok=True)
    progress["parser_checkpoint"] = str(directory)

    # The sealed preparation step writes the receipt last. If it finished
    # before the publisher stopped, verify and recover it from the attempt.
    receipts = sorted(directory.glob("attempt_*/preparation_receipt.json"), reverse=True)
    for path in receipts:
        if path.is_symlink() or path.parent.is_symlink():
            raise PreparationError("PREPARATION_REVIEW", "PARSER_CHECKPOINT_SYMLINK")
        try:
            previous = read_json(path)
        except (OSError, ValueError):
            # The sealed stage writes directly to this path. A killed write
            # can be rebuilt from the immutable response or remote job.
            continue
        if previous.get("status") == PREPARED:
            parsed = checked_preparation_receipt(path, digest, frozen_manifest_sha256)
            progress["source_preparation_receipt"] = str(path)
            return parsed

    pdf = Path(request["pdf"])
    identity = inspect_pdf(pdf)
    if identity["pdf_sha256"] != digest:
        raise PreparationError("PREPARATION_REVIEW", "PDF_EXPECTED_HASH_DRIFT")
    if not secret:
        raise PreparationError("PREPARATION_REVIEW", "LANDINGAI_SECRET_REQUIRED")
    mode = "standard" if identity["page_count"] >= request["standard_min_pages"] else "sync"
    checkpoint = ParserCheckpoint(
        directory, {"pdf_sha256": digest, "frozen_package_manifest_sha256": frozen_manifest_sha256},
        secret, mode, progress, poll_seconds=request["parser_poll_seconds"],
        allow_submit=not request.get("reuse_preparation_only", False),
    )
    parsed = prepare_sources(
        pdf, project_root=project_root, output_root=directory, expected_pdf_sha256=digest,
        run_parser=True, secret=secret, client_factory=lambda **kwargs: checkpoint,
    )
    receipt = Path(parsed["attempt"]) / "preparation_receipt.json"
    if parsed["status"] != PREPARED:
        if checkpoint.failure:
            raise checkpoint.failure
        raise PreparationError("PREPARATION_REVIEW", parsed.get("error_code") or parsed["status"])
    progress["source_preparation_receipt"] = str(receipt)
    return checked_preparation_receipt(receipt, digest, frozen_manifest_sha256)
