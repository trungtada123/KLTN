import json
from pathlib import Path
from shutil import copyfile

import pytest
from app.contexts.financial.application.report_publication import (
    BUNDLE_MANIFEST,
    SOURCE_MANIFEST,
    file_hash,
    publish_report_version,
    read_json,
    write_json,
)
from app.contexts.ingestion.application.import_ssc_manifest import (
    ManifestImportError,
    import_ssc_manifest,
)
from app.contexts.ingestion.infrastructure.filesystem_store import FilesystemRawArtifactStore

NEW_PDF = b"%PDF-1.4\n1 0 obj <</Type /Catalog>> endobj\n%%EOF\n"


@pytest.fixture
def release_case(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    pdf = workspace / "incoming.pdf"
    pdf.write_bytes(NEW_PDF)
    sha = file_hash(pdf)
    record = {
        "source": "SSC",
        "source_identity": "s1",
        "ticker": "SHS",
        "fiscal_year": 2025,
        "report_frequency": "semiannual",
        "report_scope": "separate",
        "download_status": "success",
        "file_size": len(NEW_PDF),
        "sha256": sha,
        "local_path": pdf.name,
        "retrieved_at": "2026-10-01T00:00:00Z",
    }
    manifest = workspace / "intake.jsonl"
    manifest.write_text(json.dumps(record) + "\n", encoding="utf-8")
    base = tmp_path / "base"
    source_manifest = base / SOURCE_MANIFEST
    source_manifest.parent.mkdir(parents=True)
    write_json(source_manifest, {"documents": {"old": {"pdf_sha256": "0" * 64}}})
    write_json(
        base / BUNDLE_MANIFEST,
        {
            "files": [
                {
                    "path": SOURCE_MANIFEST.as_posix(),
                    "sha256": file_hash(source_manifest),
                    "size_bytes": source_manifest.stat().st_size,
                }
            ]
        },
    )
    return record, {
        "source": "ssc",
        "verified_manifest": manifest,
        "workspace_root": workspace,
        "artifact_root": tmp_path / "artifacts",
        "base_bundle": base,
        "releases_root": tmp_path / "releases",
        "pdf_sha256": sha,
    }


def build_fixture(staging: Path, pdf: Path, digest: str, disclosure: dict) -> dict:
    assert pdf.read_bytes() == NEW_PDF
    assert file_hash(pdf) == digest
    assert disclosure["ticker"] == "SHS"
    assert disclosure["available_at"] is None
    manifest_path = staging / SOURCE_MANIFEST
    data = read_json(manifest_path)
    data["documents"]["new"] = {"pdf_sha256": digest, "disclosure": disclosure}
    manifest_path.unlink()
    write_json(manifest_path, data)
    vector = staging / "index"
    copyfile(pdf, vector)
    bundle = staging / BUNDLE_MANIFEST
    bundle.unlink()
    write_json(
        bundle,
        {
            "files": [
                {
                    "path": path.relative_to(staging).as_posix(),
                    "sha256": file_hash(path),
                    "size_bytes": path.stat().st_size,
                }
                for path in (manifest_path, vector)
            ]
        },
    )
    return {"status": "INDEX_READY", "document_id": "new"}


def test_successful_publication_and_reimport(release_case):
    _, params = release_case
    initial = file_hash(params["base_bundle"] / SOURCE_MANIFEST)
    outcome = publish_report_version(**params, build=build_fixture)
    duplicate = publish_report_version(**params, build=lambda *args: pytest.fail("reindexed"))
    assert outcome["status"] == "PUBLISHED"
    assert duplicate["status"] == "REUSED"
    assert outcome["bundle"] == duplicate["bundle"]
    assert file_hash(params["base_bundle"] / SOURCE_MANIFEST) == initial
    assert set(read_json(Path(outcome["bundle"]) / SOURCE_MANIFEST)["documents"]) == {"old", "new"}
    already_selected = publish_report_version(
        **{**params, "base_bundle": Path(outcome["bundle"])},
        build=lambda *args: pytest.fail("reindexed"),
    )
    assert already_selected["status"] == "REUSED"
    assert already_selected["bundle"] == outcome["bundle"]


def test_failed_preparation_preserves_ready_release(release_case):
    _, params = release_case
    initial = file_hash(params["base_bundle"] / SOURCE_MANIFEST)
    with pytest.raises(ValueError, match="index verification"):
        publish_report_version(**params, build=lambda *args: {"status": "FAILED"})
    assert list(params["releases_root"].iterdir()) == []
    assert file_hash(params["base_bundle"] / SOURCE_MANIFEST) == initial
    assert (params["artifact_root"] / f"raw/financial/ssc/{params['pdf_sha256']}.pdf").is_file()


def test_publication_requires_base_without_demo_worker_overlay(release_case):
    _, params = release_case
    bundle_manifest = params["base_bundle"] / BUNDLE_MANIFEST
    manifest = read_json(bundle_manifest)
    bundle_manifest.unlink()
    manifest["worker_input_accounting"] = "provider_prompt_tokens_v1"
    write_json(bundle_manifest, manifest)
    with pytest.raises(ValueError, match="underlying catalog"):
        publish_report_version(**params, build=lambda *args: pytest.fail("unexpected build"))


def test_reimport_refuses_changed_index(release_case):
    _, params = release_case
    outcome = publish_report_version(**params, build=build_fixture)
    (Path(outcome["bundle"]) / "index").write_bytes(b"unexpected data")
    with pytest.raises(ValueError, match="release content changed"):
        publish_report_version(**params, build=lambda *args: pytest.fail("reindexed"))


def test_hnx_artifact_is_kept_separate_from_ssc(release_case):
    record, params = release_case
    record.update(
        source="hnx",
        source_page_url="https://www.hnx.vn/report/1",
        attachment_url="https://owa.hnx.vn/report/1.pdf",
    )
    path = params["verified_manifest"]
    path.write_text(json.dumps(record) + "\n", encoding="utf-8")
    with pytest.raises(ManifestImportError, match="source mismatch"):
        import_ssc_manifest(
            path, params["workspace_root"], FilesystemRawArtifactStore(params["artifact_root"])
        )
    outcome = publish_report_version(**{**params, "source": "hnx"}, build=build_fixture)
    assert outcome["disclosure"]["source"] == "hnx"
    assert (params["artifact_root"] / f"raw/financial/hnx/{params['pdf_sha256']}.pdf").is_file()


@pytest.fixture
def cafef_case(release_case):
    record, params = release_case
    record.pop("download_status")
    record.pop("source")
    record.update(
        current=True,
        status="verified",
        verification="verified",
        source_page_url="https://cafef.vn/du-lieu/shs/report.chn",
        attachment_url="https://cafefnew.mediacdn.vn/reports/shs.pdf",
        download_url="https://cafef1.mediacdn.vn/reports/shs.pdf",
        downloaded_at=record.pop("retrieved_at"),
        observed_at="2025-08-01T00:00:00+07:00",
        period_end="2025-06-30",
    )
    return record, {**params, "source": "cafef"}


def write_rows(path: Path, *rows: dict) -> None:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def test_cafef_manifest_publishes_and_reuses_same_pdf(cafef_case):
    record, params = cafef_case
    write_rows(params["verified_manifest"], record, {**record, "source_identity": "alternate"})
    outcome = publish_report_version(**params, build=build_fixture)
    duplicate = publish_report_version(**params, build=lambda *args: pytest.fail("reindexed"))
    assert outcome["status"] == "PUBLISHED"
    assert duplicate["status"] == "REUSED"
    assert duplicate["bundle"] == outcome["bundle"]
    assert outcome["disclosure"]["source"] == "cafef"
    assert outcome["disclosure"]["attachment_url"] == record["download_url"]
    assert outcome["disclosure"]["observed_at"] == record["observed_at"]
    assert (params["artifact_root"] / f"raw/financial/cafef/{params['pdf_sha256']}.pdf").is_file()


@pytest.mark.parametrize("facts", [{"current": False}, {"verification": "review"}])
def test_cafef_holds_unverified_and_historical_rows(cafef_case, facts):
    record, params = cafef_case
    write_rows(params["verified_manifest"], {**record, **facts})
    with pytest.raises(ValueError, match="current verified PDF"):
        publish_report_version(**params, build=lambda *args: pytest.fail("unexpected build"))


def test_cafef_rejects_conflicting_periods_for_same_pdf(cafef_case):
    record, params = cafef_case
    alternate = {
        **record, "source_identity": "q2", "report_frequency": "quarterly", "fiscal_quarter": 2,
    }
    write_rows(params["verified_manifest"], record, alternate)
    with pytest.raises(ValueError, match="disagree on verified report metadata"):
        publish_report_version(**params, build=lambda *args: pytest.fail("unexpected build"))


def test_cafef_rechecks_bytes_when_handing_off(cafef_case):
    record, params = cafef_case
    write_rows(params["verified_manifest"], record)
    path = params["workspace_root"] / record["local_path"]
    path.write_bytes(NEW_PDF.replace(b"Catalog", b"Another"))
    with pytest.raises(ValueError, match="artifact checksum mismatch"):
        publish_report_version(**params, build=lambda *args: pytest.fail("unexpected build"))
