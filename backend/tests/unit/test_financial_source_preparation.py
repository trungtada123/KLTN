import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.contexts.financial.application.report_publication import file_hash, write_json
from scripts.financial_source_preparation import (
    PREPARED,
    SOURCE_ROLES,
    ParserCheckpoint,
    PreparationError,
    resume_preparation,
)

DIGEST = "a" * 64
FROZEN_HASH = "b" * 64


class ParseResponse:
    def model_dump(self, *, mode):
        assert mode == "json"
        return {"structure": {"type": "document"}}

    @classmethod
    def model_validate(cls, data):
        assert data == {"structure": {"type": "document"}}
        return cls()


@pytest.fixture
def checkpoints(tmp_path):
    calls = []
    pending = SimpleNamespace(job_id="job_1", is_terminal=False)
    complete = SimpleNamespace(
        job_id="job_1", is_terminal=True, status=SimpleNamespace(value="completed"),
        result=ParseResponse(),
    )

    def submit(**options):
        assert options["service_tier"] == "standard"
        calls.append("submit")
        return pending

    def lookup(job_id):
        assert job_id == "job_1"
        calls.append("lookup")
        return complete

    def factory(*, progress, allow_submit=True, mode="standard", create=submit, get=lookup):
        def client(**options):
            assert options["max_retries"] == 0
            return SimpleNamespace(v2=SimpleNamespace(
                parse_jobs=SimpleNamespace(create=create, get=get),
                parse=lambda **kwargs: ParseResponse(),
            ))

        return ParserCheckpoint(
            tmp_path, {"pdf_sha256": DIGEST}, "test-secret", mode, progress,
            poll_seconds=0, allow_submit=allow_submit, client_factory=client,
            response_type=ParseResponse,
        )
    return factory, calls


def test_standard_job_resumes_under_budget_without_sending_again(checkpoints):
    factory, calls = checkpoints
    progress = {"parser_calls_this_run": 0}
    with pytest.raises(PreparationError) as pending:
        factory(progress=progress).parse()
    assert pending.value.status == "OCR_PENDING"
    assert progress == {"parser_calls_this_run": 1, "parser_job_id": "job_1"}

    progress = {"parser_calls_this_run": 0}
    response = factory(progress=progress, allow_submit=False, mode="sync").parse()
    assert isinstance(response, ParseResponse)
    assert progress == {"parser_calls_this_run": 0, "parser_job_id": "job_1"}
    assert calls == ["submit", "lookup"]

    assert isinstance(factory(progress={}, allow_submit=False).parse(), ParseResponse)
    assert calls == ["submit", "lookup"]


@pytest.mark.parametrize("http_status", [403, 404])
def test_inaccessible_saved_job_reports_status_without_submitting(
    checkpoints, tmp_path, http_status,
):
    factory, calls = checkpoints
    with pytest.raises(PreparationError, match="PARSER_JOB_IN_PROGRESS"):
        factory(progress={}).parse()
    saved_job = tmp_path / "job.json"
    original_job = saved_job.read_bytes()

    class AccessError(Exception):
        status_code = http_status

    def inaccessible(job_id):
        assert job_id == "job_1"
        calls.append("lookup")
        raise AccessError

    progress = {"parser_calls_this_run": 0}
    with pytest.raises(PreparationError) as pending:
        factory(progress=progress, get=inaccessible).parse()
    assert pending.value.status == "OCR_PENDING"
    assert pending.value.code == f"PARSER_SAVED_JOB_HTTP_{http_status}"
    assert progress == {"parser_calls_this_run": 0, "parser_job_id": "job_1"}
    assert saved_job.read_bytes() == original_job
    assert calls == ["submit", "lookup"]


def test_unknown_submit_result_never_resends_and_counts_attempt(checkpoints):
    factory, calls = checkpoints

    def lost_response(**options):
        calls.append("submit")
        raise TimeoutError

    progress = {"parser_calls_this_run": 0}
    with pytest.raises(PreparationError) as timed_out:
        factory(progress=progress, create=lost_response).parse()
    assert timed_out.value.status == "OCR_SUBMISSION_UNKNOWN"
    assert progress["parser_calls_this_run"] == 1

    previous = {"parser_calls_this_run": 0}
    with pytest.raises(PreparationError) as retried:
        factory(progress=previous).parse()
    assert retried.value.status == "OCR_SUBMISSION_UNKNOWN"
    assert previous["parser_calls_this_run"] == 0
    assert calls == ["submit"]


def test_definitive_billing_rejection_records_a_new_claim_when_provider_recovers(
    checkpoints, tmp_path,
):
    factory, calls = checkpoints

    class BillingError(Exception):
        status_code = 402

    def rejected(**options):
        calls.append("rejected")
        raise BillingError

    with pytest.raises(PreparationError) as billing:
        factory(progress={}, create=rejected).parse()
    assert billing.value.status == "OCR_PROVIDER_BILLING"
    assert (tmp_path / "submission.json.rejected").exists()
    with pytest.raises(PreparationError) as pending:
        factory(progress={}).parse()
    assert pending.value.status == "OCR_PENDING"
    assert (tmp_path / "submission-1.json").exists()
    assert calls == ["rejected", "submit"]


def test_exhausted_budget_does_not_submit_or_claim(checkpoints, tmp_path):
    factory, calls = checkpoints
    with pytest.raises(PreparationError) as limited:
        factory(progress={}, allow_submit=False).parse()
    assert limited.value.status == "OCR_BUDGET"
    assert calls == []
    assert not (tmp_path / "submission.json").exists()


def test_completed_sync_response_survives_preparation_restart(checkpoints):
    factory, calls = checkpoints
    progress = {"parser_calls_this_run": 0}
    assert isinstance(factory(progress=progress, mode="sync").parse(), ParseResponse)
    assert progress["parser_calls_this_run"] == 1
    retry = {"parser_calls_this_run": 0}
    response = factory(progress=retry, mode="sync", allow_submit=False).parse()
    assert isinstance(response, ParseResponse)
    assert retry["parser_calls_this_run"] == 0
    assert calls == []


def test_checked_receipt_recovers_after_index_failure_without_credentials(tmp_path):
    request = {
        "pdf": str(tmp_path / "report.pdf"), "pdf_sha256": DIGEST,
        "preparation_root": str(tmp_path / "preparation"), "standard_min_pages": 30,
        "parser_poll_seconds": 0,
    }

    def prepare(pdf, *, output_root, client_factory, **options):
        assert client_factory().mode == "standard"
        attempt = output_root / "attempt_fixture"
        attempt.mkdir()
        sources, pins = {}, {}
        for role in SOURCE_ROLES:
            path = attempt / f"{role}.json"
            write_json(path, {})
            sources[f"{role}_path"] = str(path)
            pins[path.name] = file_hash(path)
        receipt = {
            "status": PREPARED, "attempt": str(attempt), "pdf_sha256": DIGEST,
            "frozen_package_manifest_sha256": FROZEN_HASH, "paths": sources,
            "output_pins": pins,
        }
        write_json(attempt / "preparation_receipt.json", receipt)
        return receipt

    kwargs = {
        "prepare_sources": prepare,
        "inspect_pdf": lambda path: {"pdf_sha256": DIGEST, "page_count": 53},
        "frozen_manifest_sha256": FROZEN_HASH,
    }
    first = {}
    parsed = resume_preparation(
        request, tmp_path / "first_base", first, secret="test-secret", **kwargs
    )
    kwargs["prepare_sources"] = lambda *a, **kw: pytest.fail("receipt recovery prepared again")
    kwargs["inspect_pdf"] = lambda path: pytest.fail("receipt recovery reached parser setup")
    retry = {"parser_calls_this_run": 0}
    resumed = resume_preparation(request, tmp_path / "new_base", retry, secret=None, **kwargs)
    assert resumed == parsed
    assert retry["source_preparation_receipt"] == first["source_preparation_receipt"]
    assert retry["parser_calls_this_run"] == 0

    Path(parsed["paths"]["chunks_path"]).write_text(json.dumps({"changed": True}), encoding="utf8")
    with pytest.raises(PreparationError, match="SOURCE_MISMATCH"):
        resume_preparation(request, tmp_path / "new_base", {}, secret=None, **kwargs)
