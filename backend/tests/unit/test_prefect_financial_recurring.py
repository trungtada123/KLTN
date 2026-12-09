import json
import logging
from contextlib import closing, nullcontext
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("prefect")

from scripts import prefect_financial_recurring as recurring  # noqa: E402
from scripts.verify_financial_etl_web import new_report_check  # noqa: E402


def config_for(root, **overrides):
    archive = root / "archive"
    archive.mkdir()
    return recurring.RecurringConfig.model_construct(
        qa_root=root,
        archive=archive,
        base_bundle=root / "base",
        **overrides,
    )


def manifest(config, *rows):
    (config.archive / "manifest.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in rows),
        encoding="utf-8",
    )


def disclosure(digest, **extra):
    return {
        "ticker": "FPT",
        "sha256": digest,
        "status": "verified",
        "verification": "verified",
        "current": True,
        "observed_at": "2026-11-15T20:00:00+07:00",
        **extra,
    }


def test_release_verification_rejects_a_build_missing_a_served_pdf(tmp_path, monkeypatch):
    reference = tmp_path / "release.json"
    config = config_for(tmp_path, reference_release=reference)
    bundle = tmp_path / "releases" / "new"
    for root in (config.base_bundle, bundle):
        source = root / recurring.SOURCE_MANIFEST
        source.parent.mkdir(parents=True)
        source.write_text(json.dumps({"documents": {"kept": {"pdf_sha256": "a" * 64}}}))
    monkeypatch.setattr(recurring, "_reference_catalog", lambda path: (
        "manifest-sha", {"missing": {"pdf_sha256": "b" * 64}},
    ))

    with pytest.raises(ValueError, match="lost a PDF from the serving release"):
        recurring.verify_release.fn(
            config, tmp_path, tmp_path / "index.json",
            {"bundle": str(bundle)}, {}, config.base_bundle,
        )


@pytest.mark.parametrize("fault", [None, "missing-inherited", "stale-preview"])
def test_minio_release_gate_uses_restored_pdfs(tmp_path, monkeypatch, fault):
    from botocore.exceptions import ClientError

    config = config_for(tmp_path, backend_python=Path("python"), web_case=Path("case.json"),
                        activate_command=["activate"])
    bundle = tmp_path / "releases" / "candidate"
    work = tmp_path / "runs" / "current"
    work.mkdir(parents=True)
    base_manifest = config.base_bundle / recurring.SOURCE_MANIFEST
    base_manifest.parent.mkdir(parents=True)
    source = bundle / recurring.SOURCE_MANIFEST
    source.parent.mkdir(parents=True)
    pdf_root = bundle / "assets" / "pdfs"
    pdf_root.mkdir(parents=True)
    source_rows, index_rows, stored = {}, {}, {}
    for document in ("prior", "revised"):
        pdf = pdf_root / f"{document}.pdf"
        pdf.write_bytes(f"%PDF-1.7\n{document}\n%%EOF\n".encode())
        sha256 = recurring._hash(pdf)
        source_rows[document] = {"document_id": document, "pdf_sha256": sha256}
        index_rows[document] = {"sha256": sha256, "pdf": f"assets/pdfs/{document}.pdf"}
        stored[f"bctc/pdfs/{sha256}.pdf"] = pdf.read_bytes()
    recurring._save_json(source, {"documents": source_rows})
    recurring._save_json(base_manifest, {"documents": {"prior": source_rows["prior"]}})
    recurring._save_json(bundle / "BUNDLE_MANIFEST.json", {
        "files": [
            {"path": path.relative_to(bundle).as_posix(), "sha256": recurring._hash(path),
             "size_bytes": path.stat().st_size}
            for path in (source, *pdf_root.iterdir())
        ],
    })
    exact_index = work / "exact-index.json"
    recurring._save_json(exact_index, {
        "source_manifest_sha256": recurring._hash(source), "documents": index_rows,
    })
    prior_key = f"bctc/pdfs/{source_rows['prior']['pdf_sha256']}.pdf"
    if fault == "missing-inherited":
        del stored[prior_key]

    requests = []

    def get_object(*, Bucket, Key):
        assert Bucket == "financial-test"
        requests.append(Key)
        if Key not in stored:
            raise ClientError(
                {"ResponseMetadata": {"HTTPStatusCode": 404}, "Error": {"Code": "NoSuchKey"}},
                "GetObject",
            )
        return {"Body": BytesIO(stored[Key]), "ContentLength": len(stored[Key])}

    store = recurring.MinioPdfStore(
        SimpleNamespace(get_object=get_object), "financial-test", read_only=True,
    )

    def from_env(*, read_only=False):
        assert read_only, "verify must not open MinIO with writing credentials"
        return store

    monkeypatch.setattr(recurring.MinioPdfStore, "from_env", from_env)
    monkeypatch.setattr(recurring, "get_run_logger", lambda: logging.getLogger("test"))
    previewed = []

    def preview(argv, *, timeout):
        assert fault != "missing-inherited"
        descriptor = recurring._read_json(Path(argv[-1]))
        restored = Path(descriptor["bundle"])
        assert restored != bundle
        assert (tmp_path / "releases") in restored.parents
        for row in index_rows.values():
            assert recurring._hash(restored / row["pdf"]) == row["sha256"]
        previewed.append(restored)
        evidence = {
            **{key: descriptor[key] for key in (
                "run_id", "document_id", "pdf_sha256", "source_manifest_sha256",
                "exact_index_sha256",
            )},
            "status": "passed",
            "bundle": str(bundle if fault == "stale-preview" else restored),
            "pdf_inventory_sha256": descriptor["pdf_storage"]["inventory_sha256"],
        }
        recurring._save_json(work / "web-evidence.json", evidence)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(recurring, "_command", preview)
    receipt = {"bundle": str(bundle), "document_id": "revised", "status": "PUBLISHED",
               "parser_calls_this_run": 0}
    row = disclosure(source_rows["revised"]["pdf_sha256"])
    pointer = tmp_path / "last-verified.json"
    if fault:
        recurring._save_json(pointer, {"previous": "unchanged"})
        expected = (OSError, "Could not read financial PDF") if fault == "missing-inherited" else (
            ValueError, "must attest the restored MinIO bundle",
        )
        with pytest.raises(expected[0], match=expected[1]):
            recurring.verify_release.fn(config, work, exact_index, receipt, row, config.base_bundle)
        assert recurring._read_json(pointer) == {"previous": "unchanged"}
        if fault == "missing-inherited":
            assert requests == [prior_key]
            assert not previewed
            assert recurring._read_json(work / "minio-restore.json")["status"] == "failed"
        return

    release = recurring.verify_release.fn(
        config, work, exact_index, receipt, row, config.base_bundle,
    )
    assert len(previewed) == 1 and release["bundle"] == str(previewed[0])
    assert recurring._read_json(pointer) == release
    assert set(requests) == stored.keys()
    recurring._require_minio_verified_candidate(config, release)
    inventory = Path(release["pdf_storage"]["inventory"])
    assert {row["document_id"] for row in recurring._read_json(inventory)["documents"]} == {
        "prior", "revised",
    }
    inventory.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="MinIO proof hash mismatch"):
        recurring._require_minio_verified_candidate(config, release)


def test_manifest_sync_deduplicates_preserves_served_and_holds_review(tmp_path):
    config = config_for(tmp_path)
    a, b, c = (letter * 64 for letter in "abc")
    manifest(config, disclosure(a), disclosure(a, channel="issuer"), disclosure(b))
    with closing(recurring.open_state(tmp_path)) as db:
        assert recurring.sync_jobs(db, config) == 2
        assert recurring.sync_jobs(db, config) == 0
        jobs = {
            row["sha256"]: row for row in recurring.next_jobs(db, datetime.now(recurring.VIETNAM))
        }
        recurring.checkpoint(db, jobs[a], "served")
        recurring.checkpoint(db, jobs[b], "ocr_submitted")
        manifest(
            config, disclosure(b) | {"status": "review", "verification": "review"}, disclosure(c)
        )
        assert recurring.sync_jobs(db, config) == 1
        assert dict(db.execute("SELECT sha256, stage FROM job")) == {
            a: "served",
            b: "waiting_review",
            c: "ready",
        }
        manifest(config, disclosure(c))
        recurring.sync_jobs(db, config)
        assert dict(db.execute("SELECT sha256, stage FROM job")) == {
            a: "served",
            b: "superseded",
            c: "ready",
        }


def test_manifest_sync_links_only_one_current_disclosure_of_exact_pdf(tmp_path):
    config = config_for(tmp_path)
    aggregate = "https://cafef.vn/du-lieu/ajax/ajaxcongbothongtin.ashx?symbol=FPT"
    detail = "https://cafef.vn/du-lieu/fpt-1234/bao-cao-tai-chinh.chn"
    other = "https://cafef.vn/du-lieu/fpt-5678/bao-cao-tai-chinh.chn"
    verified = disclosure("a" * 64, source_page_url=aggregate, metadata={"channel": "aggregate"})
    held = disclosure(
        "a" * 64,
        status="review",
        verification="review",
        source_page_url=detail,
        metadata={"channel": "issuer", "disclosure_id": "1234"},
    )
    historical = {
        **held, "source_page_url": other, "current": False,
        "metadata": {"channel": "issuer", "disclosure_id": "5678"},
    }
    wrong_ticker = {
        **held, "ticker": "PMS",
        "source_page_url": "https://cafef.vn/du-lieu/pms-1234/bao-cao-tai-chinh.chn",
    }
    wrong_digest = {**held, "sha256": "b" * 64}
    manifest(config, verified, historical, wrong_ticker, wrong_digest, held)
    with closing(recurring.open_state(tmp_path)) as db:
        recurring.sync_jobs(db, config)
        record, stage = db.execute(
            "SELECT record, stage FROM job WHERE ticker=? AND sha256=?", ("FPT", "a" * 64)
        ).fetchone()
        assert stage == "ready"
        assert json.loads(record) == {**verified, "disclosure_page_url": detail}
        manifest(config, verified, {**historical, "current": True}, held)
        recurring.sync_jobs(db, config)
        record = db.execute(
            "SELECT record FROM job WHERE ticker=? AND sha256=?", ("FPT", "a" * 64)
        ).fetchone()[0]
        assert json.loads(record) == verified


def test_manifest_sync_reuses_only_exact_company_and_pdf_from_pinned_catalog(tmp_path):
    reference = tmp_path / "reference.json"
    config = config_for(tmp_path, reference_release=reference)
    digest, different_pdf = "a" * 64, "b" * 64
    catalog = {
        "document_id": "ptx-existing",
        "pdf_sha256": digest,
        "disclosure": {
            "ticker": "PTX", "report_scope": "combined", "fiscal_year": 2026,
            "fiscal_quarter": 3, "report_frequency": "quarterly", "period_end": "2026-09-30",
            "canonical_url": "https://cafef.vn/du-lieu/ptx-1234/cong-bo.chn",
            "identity_evidence": {"scope": {"value": "combined", "page": 9}},
        },
    }
    bundle = tmp_path / "reference"
    source = bundle / recurring.SOURCE_MANIFEST
    source.parent.mkdir(parents=True)
    source.write_text(json.dumps({"documents": {"ptx-existing": catalog}}))
    source_hash = recurring._hash(source)
    index = tmp_path / "index.json"
    index.write_text(json.dumps({
        "source_manifest_sha256": source_hash, "documents": {"ptx-existing": {"sha256": digest}},
    }))
    reference.write_text(json.dumps({
        "bundle": "reference", "exact_index": "index.json",
        "source_manifest_sha256": source_hash, "exact_index_sha256": recurring._hash(index),
    }))
    held = disclosure(digest, ticker="PTX", status="review", verification="review")
    manifest(config, held, {**held, "ticker": "FPT"}, {**held, "sha256": different_pdf})
    with closing(recurring.open_state(tmp_path)) as db:
        recurring.sync_jobs(db, config)
        assert [tuple(row) for row in db.execute(
            "SELECT ticker, sha256, stage FROM job ORDER BY ticker, sha256",
        )] == [
            ("FPT", digest, "waiting_review"), ("PTX", digest, "already_in_catalog"),
            ("PTX", different_pdf, "waiting_review"),
        ]
        saved = db.execute("SELECT record FROM job WHERE stage='already_in_catalog'").fetchone()[0]
        record = json.loads(saved)
        assert record["identity_evidence"]["scope"] == {"value": "combined", "page": 9}
        assert record["verification"] == "review"
        assert record["matched_catalog"] == "approved"
        assert record["catalog_manifest_sha256"] == source_hash
        assert recurring.next_jobs(db, datetime.now(recurring.VIETNAM)) == []
        index.write_text("{}")
        with pytest.raises(ValueError, match="SHA-256 pins"):
            recurring.sync_jobs(db, config)
        recurring.sync_jobs(db, config.model_copy(update={"reference_release": None}))
        assert db.execute("SELECT COUNT(*) FROM job WHERE stage='waiting_review'").fetchone()[0] == 3


@pytest.mark.parametrize("first_fails", [False, True])
def test_each_pdf_uses_the_last_verified_base(tmp_path, monkeypatch, first_fails):
    config = config_for(tmp_path, max_new_ocr=2)
    a, b = "a" * 64, "b" * 64
    manifest(config, disclosure(a), disclosure(b))
    base = config.base_bundle
    seen = []
    receipts = set()

    def store(bundle, documents):
        target = bundle / recurring.SOURCE_MANIFEST
        target.parent.mkdir(parents=True)
        target.write_text(json.dumps({"documents": documents}), encoding="utf-8")

    store(base, {"old": {"pdf_sha256": "old"}})
    monkeypatch.setattr(recurring, "accepted_bundle", lambda config: base)

    def publish(config, work, bundle, row, allow_ocr):
        digest = row["sha256"]
        seen.append((digest, bundle, allow_ocr))
        calls = int(digest not in receipts)
        receipts.add(digest)
        return {"parser_calls_this_run": calls, "status": "PUBLISHED"}

    def verify(config, work, index, receipt, row, current):
        nonlocal base
        digest = row["sha256"]
        if first_fails and digest == a and current == config.base_bundle:
            raise RuntimeError("simulated transient QA outage")
        documents = recurring._read_json(current / recurring.SOURCE_MANIFEST)["documents"]
        base = tmp_path / ("release-" + digest)
        store(base, documents | {digest: {"pdf_sha256": digest}})
        return {"document_id": digest, "source_manifest_sha256": digest}

    monkeypatch.setattr(recurring, "publish", publish)

    def build_index(config, work, receipt):
        index = work / "index.json"
        index.write_text("{}", encoding="utf-8")
        return index

    monkeypatch.setattr(recurring, "build_exact_index", build_index)
    monkeypatch.setattr(recurring, "verify_release", verify)
    now = datetime.now(recurring.VIETNAM)
    with closing(recurring.open_state(tmp_path)) as db:
        recurring.sync_jobs(db, config)
        moments = (now, now + timedelta(hours=1)) if first_fails else (now,)
        for number, moment in enumerate(moments, 1):
            work = tmp_path / str(number)
            work.mkdir()
            summary = {
                "ocr_budget_used": 0,
                "parser_calls_from_receipts": 0,
                "errors": [],
                "verified": [],
            }
            recurring.process_jobs(config, db, work, moment, summary)
            assert summary["parser_calls_from_receipts"] == (2 if number == 1 else 0)
        assert dict(db.execute("SELECT sha256, stage FROM job")) == {a: "verified", b: "verified"}
    assert seen[0] == (a, config.base_bundle, True)
    if first_fails:
        assert seen[1:] == [(b, config.base_bundle, True), (a, tmp_path / ("release-" + b), True)]
    else:
        assert seen[1:] == [(b, tmp_path / ("release-" + a), True)]
    assert set(recurring._read_json(base / recurring.SOURCE_MANIFEST)["documents"]) == {"old", a, b}


def test_inaccessible_saved_job_keeps_reason_and_allows_other_publications(tmp_path, monkeypatch):
    config = config_for(tmp_path, max_new_ocr=1)
    saved, fresh = "a" * 64, "b" * 64
    manifest(config, disclosure(saved), disclosure(fresh, ticker="PTX"))
    base = config.base_bundle / recurring.SOURCE_MANIFEST
    base.parent.mkdir(parents=True)
    base.write_text('{"documents":{}}')
    requests = []

    def publish(config, work, bundle, row, allow_ocr):
        digest = row["sha256"]
        requests.append((digest, allow_ocr))
        if digest == saved:
            return {
                "parser_calls_this_run": 0,
                "status": "OCR_PENDING",
                "code": "PARSER_SAVED_JOB_HTTP_404",
            }
        return {"parser_calls_this_run": 1, "status": "PUBLISHED"}

    def build_index(config, work, receipt):
        index = work / "exact-index.json"
        index.touch()
        return index

    monkeypatch.setattr(recurring, "publish", publish)
    monkeypatch.setattr(recurring, "build_exact_index", build_index)
    monkeypatch.setattr(
        recurring, "verify_release",
        lambda *args: {"document_id": "ptx", "source_manifest_sha256": "verified"},
    )
    now = datetime.now(recurring.VIETNAM)
    summary = {"ocr_budget_used": 0, "parser_calls_from_receipts": 0, "errors": [], "verified": []}
    with closing(recurring.open_state(tmp_path)) as db:
        recurring.sync_jobs(db, config)
        recurring.checkpoint(db, recurring.next_jobs(db, now)[0], "ocr_submitted")
        recurring.process_jobs(config, db, tmp_path, now, summary)
        assert dict(db.execute("SELECT sha256, stage FROM job")) == {
            saved: "ocr_submitted", fresh: "verified",
        }
        row = db.execute("SELECT reason, retry_after FROM job WHERE sha256=?", (saved,)).fetchone()
        assert row["reason"] == "OCR_PENDING: PARSER_SAVED_JOB_HTTP_404"
        assert datetime.fromisoformat(row["retry_after"]) > now
    assert requests == [(saved, True), (fresh, True)]
    assert summary["parser_calls_from_receipts"] == summary["ocr_budget_used"] == 1
    assert summary["verified"] == [{"ticker": "PTX", "sha256": fresh, "document_id": "ptx"}]
    assert summary["errors"] == []


def test_same_release_reuses_index_after_web_interruption(tmp_path, monkeypatch):
    config = config_for(tmp_path, max_new_ocr=0)
    digest = "b" * 64
    manifest(config, disclosure(digest))
    base_manifest = config.base_bundle / recurring.SOURCE_MANIFEST
    base_manifest.parent.mkdir(parents=True)
    base_manifest.write_text('{"documents":{}}')
    old_run = tmp_path / "runs" / "old"
    old_run.mkdir(parents=True)
    index = old_run / "exact-index.json"
    index.touch()
    receipt = {
        "status": "REUSED",
        "bundle": str(config.base_bundle),
        "parser_calls_this_run": 0,
        "document_id": "doc",
    }
    monkeypatch.setattr(recurring, "publish", lambda *args: receipt)
    monkeypatch.setattr(
        recurring,
        "build_exact_index",
        lambda *args: pytest.fail("verified candidate index was rebuilt"),
    )
    checks = []

    def validate(bundle, path, document, sha256):
        checks.append((bundle, path, document, sha256))

    def verify(config, work, saved_index, receipt, row, base):
        assert saved_index == index
        return {"document_id": "doc", "source_manifest_sha256": "verified"}

    monkeypatch.setattr(recurring, "validate_index", validate)
    monkeypatch.setattr(recurring, "verify_release", verify)
    now = datetime.now(recurring.VIETNAM)
    summary = {"ocr_budget_used": 0, "parser_calls_from_receipts": 0, "errors": [], "verified": []}
    with closing(recurring.open_state(tmp_path)) as db:
        recurring.sync_jobs(db, config)
        recurring.checkpoint(
            db,
            recurring.next_jobs(db, now)[0],
            "indexed",
            release=json.dumps(
                {
                    "path": str(index),
                    "sha256": recurring._hash(index),
                }
            ),
        )
        recurring.process_jobs(config, db, tmp_path, now, summary)
        assert db.execute("SELECT stage FROM job").fetchone()[0] == "verified"
    assert checks == [(config.base_bundle, index, "doc", digest)]
    assert summary["parser_calls_from_receipts"] == 0


def test_capacity_and_shared_lock(tmp_path, monkeypatch):
    config = config_for(tmp_path, catalog_capacity=1)
    digest = "c" * 64
    manifest(config, disclosure(digest))
    target = config.base_bundle / recurring.SOURCE_MANIFEST
    target.parent.mkdir(parents=True)
    target.write_text('{"documents":{"old":{"pdf_sha256":"old"}}}')
    monkeypatch.setattr(
        recurring, "publish", lambda *args: pytest.fail("capacity should precede OCR")
    )
    with recurring._exclusive_run(tmp_path), closing(recurring.open_state(tmp_path)) as db:
        with pytest.raises(RuntimeError, match="Another financial ETL run"):
            with recurring._exclusive_run(tmp_path):
                pytest.fail("same root admitted a second writer")
        recurring.sync_jobs(db, config)
        recurring.process_jobs(config, db, tmp_path, datetime.now(recurring.VIETNAM), {})
        assert db.execute("SELECT stage FROM job").fetchone()[0] == "pending_capacity"


def test_dynamic_web_sample_keeps_exact_scope_period_and_cell():
    metadata = {
        "ticker": "FPT",
        "report_frequency": "semiannual",
        "report_scope": "consolidated",
        "fiscal_year": 2026,
        "fiscal_quarter": None,
        "period_end": "2026-06-30",
    }
    row = {
        "label": "Tổng tài sản",
        "code": "270",
        "unit": "million_vnd",
        "day": "2026-06-30",
        "scope": "consolidated",
        "quote": "1.037.645",
        "source_id": "cell",
        "table_id": "table-1",
        "box": {"xmin": 0.2, "ymin": 0.5, "xmax": 0.5, "ymax": 0.7},
        "row": 9,
        "col": 3,
        "page": 6,
    }
    check = new_report_check(metadata, [row | {"day": "2025-12-31"}, row])
    assert "BCTC hợp nhất FPT bán niên 2026" in check["question"]
    assert check["exact"]["value"] == "1037645"
    assert check["exact"]["scope"] == "consolidated"
    assert check["page"] == 6 and check["exact"]["col"] == 3


def stage_serving_receipt(tmp_path, config):
    target = config.base_bundle / recurring.SOURCE_MANIFEST
    target.parent.mkdir(parents=True)
    pdf_sha = "a" * 64
    target.write_text(json.dumps({"documents": {"new": {"pdf_sha256": pdf_sha}}}))
    release = {
        "bundle": str(config.base_bundle), "source_manifest_sha256": "b" * 64,
        "exact_index_sha256": "c" * 64,
    }
    (tmp_path / "last-verified.json").write_text(json.dumps(release))
    identity = recurring.make_serving_identity(
        release["source_manifest_sha256"], release["exact_index_sha256"], {"new": pdf_sha},
    )
    served = {
        "catalog_release": {**identity, "serving_instance": "instance-42"},
        "worker_startup": "ready", "documents": [{"document_id": "new", "sha256": pdf_sha}],
    }

    def receipt(instance="instance-42"):
        config.serving_state.write_text(json.dumps({"serving_receipt": {
            "status": "serving_confirmed", "identity": identity, "serving_instance": instance,
            "confirmed_at": datetime.now(recurring.VIETNAM).isoformat(),
            "smoke": {"status": "passed"},
        }}))

    return release, served, receipt


def test_serving_confirmation_honors_out_of_band_rollback(tmp_path, monkeypatch):
    config = config_for(
        tmp_path, activate_command=["/manage", "activate"],
        serving_state=tmp_path / "selected.json",
    )
    release, served, receipt = stage_serving_receipt(tmp_path, config)
    active = {"catalog_release": {"source_manifest_sha256": "previous-catalog"}, "documents": []}
    from httpx import Request, Response

    def catalog(url, **kwargs):
        return Response(200, json=active, request=Request("GET", url))

    with closing(recurring.open_state(tmp_path)) as db:
        recurring.set_state(db, "activated_manifest", release["source_manifest_sha256"])
        monkeypatch.setattr(recurring.httpx, "get", catalog)
        monkeypatch.setattr(
            recurring, "_command", lambda *args, **kwargs: pytest.fail("rollback was overwritten")
        )
        with pytest.raises(ValueError, match="changed outside recurring"):
            recurring.activate(config, db, {})
        active.update(served)
        requests = []

        def reconcile(argv, **kwargs):
            requests.append(argv)
            receipt()
            return SimpleNamespace(returncode=0)

        monkeypatch.setattr(recurring, "_command", reconcile)
        summary = {}
        recurring.activate(config, db, summary)
        assert requests == [[*config.activate_command, str(tmp_path / "last-verified.json")]]
        assert summary["served_manifest"] == release["source_manifest_sha256"]


def test_stopped_main_web_recovers_the_selected_release(tmp_path, monkeypatch):
    from httpx import ConnectError, Request, Response

    config = config_for(
        tmp_path, activate_command=["/manage", "activate"], main_start_command=["/manage", "start"],
        serving_state=tmp_path / "selected.json",
    )
    release, served, receipt = stage_serving_receipt(tmp_path, config)
    started = []

    def catalog(url, **kwargs):
        request = Request("GET", url)
        if not started:
            raise ConnectError("test connection refused", request=request)
        return Response(
            200,
            request=request,
            json=served,
        )

    def command(argv, **kwargs):
        started.append(argv)
        if argv[:2] == config.activate_command:
            receipt("wrong-instance")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(recurring.httpx, "get", catalog)
    monkeypatch.setattr(recurring, "_command", command)
    with closing(recurring.open_state(tmp_path)) as db:
        summary = {}
        with pytest.raises(ValueError, match="no fresh serving smoke receipt"):
            recurring.activate(config, db, summary)
        assert started == [
            config.main_start_command,
            [*config.activate_command, str(tmp_path / "last-verified.json")],
        ]
        assert recurring.get_state(db, "activated_manifest") is None
        monkeypatch.setattr(recurring, "_command", lambda *a, **k: receipt()
                            or SimpleNamespace(returncode=0))
        recurring.activate(config, db, summary)
        assert summary["served_manifest"] == release["source_manifest_sha256"]


def test_empty_day_and_multiple_missed_runs_share_discovery(tmp_path, monkeypatch):
    config = config_for(tmp_path)
    now = datetime.now(recurring.VIETNAM)
    ctx = SimpleNamespace(id="catchup-1", scheduled_start_time=now - timedelta(days=10))
    scans = []

    def collect(config, path, day, audit):
        scans.append((day, audit))
        return {
            "counts": {},
            "problems": {},
            "discovery": {"complete": True, "audit_complete": True},
        }

    monkeypatch.setattr(recurring, "read_config", lambda _: config)
    monkeypatch.setattr(recurring, "get_run_logger", lambda: logging.getLogger(__name__))
    monkeypatch.setattr(recurring, "flow_run", ctx)
    monkeypatch.setattr(recurring, "collect", collect)
    first = recurring.recurring_etl.fn("config.json")
    assert first["status"] == "no_new_reports"
    assert first["parser_calls_from_receipts"] == 0
    ctx.id = "catchup-2"
    ctx.scheduled_start_time += timedelta(days=1)
    second = recurring.recurring_etl.fn("config.json")
    assert second["status"] == "coalesced"
    assert len(scans) == 1


def test_failed_catchup_retries_same_run_without_losing_original_summary(tmp_path, monkeypatch):
    config = config_for(tmp_path)
    now = datetime.now(recurring.VIETNAM)
    ctx = SimpleNamespace(id="missed-run", scheduled_start_time=now - timedelta(days=2))
    scans = []

    def collect(config, path, day, audit):
        scans.append(path)
        return {"discovery": {"complete": True, "audit_complete": True}}

    def sync_jobs(db, config):
        if len(scans) == 1:
            raise RuntimeError("interrupted after collection")
        return 0

    monkeypatch.setattr(recurring, "read_config", lambda _: config)
    monkeypatch.setattr(recurring, "get_run_logger", lambda: logging.getLogger(__name__))
    monkeypatch.setattr(recurring, "flow_run", ctx)
    monkeypatch.setattr(recurring, "collect", collect)
    monkeypatch.setattr(recurring, "sync_jobs", sync_jobs)
    with pytest.raises(RuntimeError, match="interrupted after collection"):
        recurring.recurring_etl.fn("config.json")
    result = recurring.recurring_etl.fn("config.json")
    assert result["status"] == "no_new_reports"
    assert len(scans) == 2 and scans[1].parent == scans[0]
    assert recurring._read_json(scans[0] / "summary.json")["status"] == "incomplete"
    assert recurring._read_json(scans[1] / "summary.json")["status"] == "no_new_reports"


@pytest.mark.parametrize("local_ocr", [False, True])
def test_manual_scan_skips_paid_ocr_and_publication(tmp_path, monkeypatch, local_ocr):
    config = config_for(
        tmp_path, profile="pilot_extended", ocr="/usr/bin/tesseract",
        scan_local_identity_ocr=local_ocr,
        activate_command=["/not-used"],
    )
    now = datetime.now(recurring.VIETNAM)
    ctx = SimpleNamespace(id="manual-scan", scheduled_start_time=now)
    manifest(config, disclosure("a" * 64, status="review", verification="review"))

    def collect(scan_config, path, day, audit):
        assert scan_config.ocr == ("/usr/bin/tesseract" if local_ocr else None)
        assert scan_config.tickers == ("PMS", "FPT", "PTX", "HPG", "VCB", "SSI", "BID", "ACB")
        return {"discovery": {"complete": True}}

    def forbidden(*args, **kwargs):
        raise AssertionError("source-only scan must not run this step")

    monkeypatch.setattr(recurring, "read_config", lambda _: config)
    monkeypatch.setattr(recurring, "get_run_logger", lambda: logging.getLogger(__name__))
    monkeypatch.setattr(recurring, "flow_run", ctx)
    monkeypatch.setattr(recurring, "collect", collect)
    monkeypatch.setattr(recurring, "process_jobs", forbidden)
    monkeypatch.setattr(recurring, "activate", forbidden)
    result = recurring.recurring_etl.fn("config.json", scan_only=True)
    assert result["status"] == "work_pending"
    assert result["queue"] == {"waiting_review": 1}
    assert result["scan_only"] and result["ocr_budget_used"] == 0
    assert result["run_finished_at"]
    assert recurring._read_json(tmp_path / "latest.json")["pending_pdfs"][0]["ticker"] == "FPT"
    with closing(recurring.open_state(tmp_path)) as db:
        assert recurring.get_state(db, "last_completed_pipeline") is None


def test_bootstrap_schedule_preserves_existing_prefect_schedule(monkeypatch):
    deployment = SimpleNamespace(schedules=[{"active": False, "cron": "17 21 * * *"}])
    client = SimpleNamespace(read_deployment_by_name=lambda _: deployment)
    monkeypatch.setattr(recurring, "get_client", lambda **_: nullcontext(client))
    assert recurring.initial_schedules("daily", True) is None
    deployment.schedules.clear()
    started = recurring.initial_schedules("daily", True)
    assert started and started[0].cron == "0 20 * * *"
    assert recurring.initial_schedules("daily", False) is None
