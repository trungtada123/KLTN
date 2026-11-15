import importlib
import json
import logging
from types import SimpleNamespace

import pytest

pytest.importorskip("prefect")
etl = importlib.import_module("scripts.prefect_financial_etl")


@pytest.fixture
def staged_pdf(tmp_path):
    bundle = tmp_path / "bundle"
    manifest = bundle / etl.SOURCE_MANIFEST
    manifest.parent.mkdir(parents=True)
    pdf = bundle / "report.pdf"
    pdf.write_bytes(b"%PDF-1.7 staged financial report")
    digest = etl._hash(pdf)
    entries = {"report": {"pdf_sha256": digest}}
    manifest.write_text(json.dumps({"documents": entries}), encoding="utf-8")
    index = tmp_path / "lookup.json"
    index.write_text(json.dumps({
        "source_manifest_sha256": etl._hash(manifest),
        "documents": {"report": {"sha256": digest, "pdf": "report.pdf"}},
    }), encoding="utf-8")
    return bundle, index, digest


def test_gate_checks_manifest_and_actual_selected_pdf(staged_pdf):
    bundle, index, digest = staged_pdf
    assert etl.validate_index(bundle, index, "report", digest) == etl._hash(
        bundle / etl.SOURCE_MANIFEST,
    )
    (bundle / "report.pdf").write_bytes(b"bytes changed")
    with pytest.raises(ValueError, match="Catalog PDF SHA-256 mismatch"):
        etl.validate_index(bundle, index, "report", digest)


def test_wrong_index_cannot_call_web_or_replace_verified_release(tmp_path, monkeypatch, staged_pdf):
    bundle, index, digest = staged_pdf
    qa = tmp_path / "qa"
    run = qa / "runs" / "fault-test"
    run.mkdir(parents=True)
    accepted = qa / "last-verified.json"
    accepted.write_text('{"run_id":"last good release"}\n', encoding="utf-8")
    monkeypatch.setattr(etl, "get_run_logger", logging.getLogger)
    monkeypatch.setattr(etl, "_command", lambda *args, **kwargs: pytest.fail("web was invoked"))
    receipt = {"bundle": str(bundle), "document_id": "report", "status": "REUSED"}
    selected = {"sha256": digest, "ticker": "PMS"}
    with pytest.raises(ValueError, match="source manifest SHA-256 mismatch"):
        etl.check_web.fn(SimpleNamespace(qa_root=qa), run, receipt, index, selected, "wrong-index")
    assert not (run / "release.json").exists()
    assert json.loads(accepted.read_text(encoding="utf-8")) == {"run_id": "last good release"}
    assert etl.validate_index(bundle, index, "report", digest)


def test_trial_lock_blocks_second_runner(tmp_path):
    pytest.importorskip("fcntl")
    with etl._exclusive_run(tmp_path):
        with pytest.raises(RuntimeError, match="Another financial ETL run owns this QA directory"):
            with etl._exclusive_run(tmp_path):
                pytest.fail("concurrent financial ETL run acquired the same QA directory")
    with etl._exclusive_run(tmp_path):
        assert (tmp_path / "etl.lock").exists()


def test_prefect_accepts_deployment_parameters_for_the_qa_fault():
    parameters = {"config_path": "/tmp/bctc-config.json", "fault": "wrong-index"}
    assert etl.financial_etl.validate_parameters(parameters) == parameters
