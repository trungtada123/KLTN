"""Verify a staged ETL release through the real financial chat and PDF endpoints."""

import argparse
import base64
import hashlib
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import time
import unicodedata
from datetime import date
from pathlib import Path

import httpx

MANIFEST = "workspace/finagent_v1_1/configs/pilot_source_manifest.json"
MARKER_ENV = "ASTROFI_ETL_PREVIEW_MARKER"
PLANNER_RETRY_WARNINGS = {
    "ai_query_planner_rate_limited",
    "ai_query_planner_unavailable",
    "ai_query_plan_invalid",
}


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def digest(value):
    return hashlib.sha256(value).hexdigest()


def validate_pair(release):
    bundle = Path(release["bundle"]).resolve(strict=True)
    index = Path(release["exact_index"]).resolve(strict=True)
    raw_manifest = (bundle / MANIFEST).read_bytes()
    raw_index = index.read_bytes()
    expected_documents = {
        document_id: item["pdf_sha256"]
        for document_id, item in json.loads(raw_manifest)["documents"].items()
    }
    lookup = json.loads(raw_index)
    indexed_documents = {
        document_id: item["sha256"] for document_id, item in lookup["documents"].items()
    }
    manifest_hash = digest(raw_manifest)
    if (
        manifest_hash != release["source_manifest_sha256"]
        or manifest_hash != lookup["source_manifest_sha256"]
        or digest(raw_index) != release["exact_index_sha256"]
        or indexed_documents != expected_documents
        or expected_documents.get(release["document_id"]) != release["pdf_sha256"]
    ):
        raise ValueError("RELEASE_INDEX_MISMATCH: staged catalog and exact index must match")
    return bundle, index, expected_documents


def owned_preview(record):
    try:
        environment = Path(f"/proc/{record['pid']}/environ").read_bytes().split(b"\0")
    except OSError:
        return False
    return f"{MARKER_ENV}={record['marker']}".encode() in environment


def stop_preview(record):
    if not owned_preview(record):
        return
    try:
        os.killpg(record["pid"], signal.SIGTERM)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + 15
    while owned_preview(record) and time.monotonic() < deadline:
        time.sleep(0.25)
    if owned_preview(record):
        raise RuntimeError("The isolated preview did not shut down")


def start_preview(case, release, bundle, index):
    port = case["port"]
    if type(port) is not int or not 1024 <= port <= 65535 or port in {18766, 18767}:
        raise ValueError("Choose a valid isolated preview port outside the serving instance")
    root = Path(case["state_root"]).resolve()
    root.mkdir(parents=True, exist_ok=True)
    registry = root / f"preview-{port}.json"
    expected = {"bundle": str(bundle), "exact_index_sha256": release["exact_index_sha256"]}
    if registry.is_file() and owned_preview(previous := read_json(registry)):
        if all(previous.get(key) == value for key, value in expected.items()):
            return previous, True
        stop_preview(previous)
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            raise RuntimeError(f"Preview port {port} is already in use")

    marker = secrets.token_hex(16)
    state = root / f"state-{marker}"
    log_path = root / f"preview-{marker}.log"
    command = [
        sys.executable,
        "-B",
        str(Path(__file__).with_name("run_financial_demo.py")),
        "--bundle",
        str(bundle),
        "--worker-python",
        case["worker_python"],
        "--embedding-cache",
        case["embedding_cache"],
        "--tokenizer-cache",
        case["tokenizer_cache"],
        "--state",
        str(state),
        "--port",
        str(port),
        "--credential-env",
        case["credential_env"],
    ]
    env = {
        **{key: value for key, value in os.environ.items() if not key.startswith("BCTC_MINIO_")},
        MARKER_ENV: marker,
        "FINANCIAL_REPORTS_EXACT_INDEX": str(index),
        "FINANCIAL_REPORTS_EXACT_INDEX_SHA256": release["exact_index_sha256"],
        "OMP_NUM_THREADS": "2",
        "MKL_NUM_THREADS": "2",
        "TOKENIZERS_PARALLELISM": "false",
        "CUDA_VISIBLE_DEVICES": "-1",
    }
    with log_path.open("xb") as log:
        process = subprocess.Popen(command, env=env, stdout=log, stderr=log, start_new_session=True)
    record = {**expected, "pid": process.pid, "marker": marker, "log": str(log_path)}
    write_json(registry, record)
    return record, False


def wait_for_catalog(client, record, documents, timeout, *, release=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not owned_preview(record):
            raise RuntimeError(f"Isolated preview exited. See {record['log']}")
        try:
            response = client.get("/financial-reports", timeout=2)
            response.raise_for_status()
        except (httpx.ConnectError, httpx.TimeoutException):
            time.sleep(1)
            continue
        catalog = response.json()
        served = {item["document_id"]: item["sha256"] for item in catalog["documents"]}
        if served != documents:
            raise RuntimeError("Preview is not serving the expected release catalog")
        if release and any(
            catalog.get("catalog_release", {}).get(key) != release[key]
            for key in ("source_manifest_sha256", "exact_index_sha256")
        ):
            raise RuntimeError(
                "Preview did not attest the expected source manifest and exact index"
            )
        startup = catalog.get("worker_startup")
        if startup == "ready":
            return
        if startup == "unavailable":
            raise RuntimeError(f"Isolated financial worker could not start. See {record['log']}")
        time.sleep(1)
    raise TimeoutError(f"Isolated financial worker did not become ready. See {record['log']}")


def read_chat_result(client, question):
    response = client.post("/conversations", json={})
    response.raise_for_status()
    conversation_id = response.json()["id"]
    request = {
        "question": question,
        "channel": "web",
        "conversation_id": conversation_id,
        "options": {"financial_new_question": True},
    }
    with client.stream("POST", "/query/stream", json=request) as stream:
        stream.raise_for_status()
        event_type = None
        for line in stream.iter_lines():
            if line.startswith("event: "):
                event_type = line[7:]
            elif line.startswith("data: ") and event_type in {"result", "error"}:
                payload = json.loads(line[6:])
                if event_type == "error":
                    raise RuntimeError("Financial chat returned a stream error")
                return conversation_id, payload
    raise RuntimeError("Financial chat stream ended before delivering a result")


def contains(text, expected):
    def normalized(value):
        return " ".join(unicodedata.normalize("NFC", value).casefold().split())

    return normalized(expected) in normalized(text)


def report_description(disclosure):
    scope = {
        "combined": "tổng hợp", "consolidated": "hợp nhất", "separate": "riêng",
        "parent": "công ty mẹ",
    }.get(disclosure["report_scope"])
    year = disclosure["fiscal_year"]
    frequency = disclosure["report_frequency"]
    if frequency == "quarterly" and disclosure["fiscal_quarter"] in range(1, 5):
        edition = f"quý {disclosure['fiscal_quarter']}/{year}"
    elif frequency == "semiannual":
        edition = f"bán niên {year}"
    elif frequency == "annual":
        edition = f"năm {year}"
    else:
        raise ValueError("Cannot select a smoke test without the verified report edition")
    if (
        not scope
        or type(year) is not int
        or not re.fullmatch(r"[A-Z0-9]{1,12}", disclosure["ticker"])
    ):
        raise ValueError("Cannot select a smoke test without verified issuer metadata")
    return f"BCTC {scope} {disclosure['ticker']} {edition}"


def normalized_box(box):
    return (
        isinstance(box, dict)
        and set(box) >= {"xmin", "xmax", "ymin", "ymax"}
        and 0 <= box["xmin"] < box["xmax"] <= 1
        and 0 <= box["ymin"] < box["ymax"] <= 1
    )


def new_report_check(disclosure, rows):
    from app.integrations.financial_publication_validator import printed_metric_names
    from app.integrations.financial_query_tasks import _source_amount

    if not disclosure.get("period_end"):
        return None
    description = report_description(disclosure)
    day = date.fromisoformat(disclosure["period_end"])
    units = {"vnd": "đồng", "million_vnd": "triệu đồng"}

    def total_assets(row):
        return "tong tai san" in printed_metric_names(row["label"])

    candidates = [
        row
        for row in rows
        if (
            row.get("day") == day.isoformat()
            and row.get("scope") == disclosure["report_scope"]
            and row.get("unit") in units
            and normalized_box(row.get("box"))
            and (row.get("code") or total_assets(row))
            and _source_amount(row.get("quote"))
        )
    ]
    candidates.sort(
        key=lambda row: (
            not total_assets(row),
            row["page"],
            row["row"],
            row["col"],
        )
    )
    for row in candidates:
        if (
            sum(
                (other["label"], other.get("code")) == (row["label"], row.get("code"))
                for other in candidates
            )
            != 1
        ):
            continue
        label = " ".join(row["label"].replace("<br>", " ").split())
        code = f" (mã {row['code']})" if row.get("code") else ""
        amount = _source_amount(row["quote"])
        return {
            "id": "new-report-cell",
            "document_id": "release",
            "page": row["page"],
            "question": (
                f"Theo {description}, {label}{code} tại {day:%d/%m/%Y} "
                f"là bao nhiêu {units[row['unit']]}? Dẫn ô nguồn."
            ),
            "answer_contains": f"{abs(amount):,.0f}".replace(",", "."),
            "source_contains": row["quote"],
            "source_box": row["box"],
            "exact": {
                "value": str(amount),
                **{
                    key: row[key]
                    for key in (
                        "unit",
                        "day",
                        "source_id",
                        "table_id",
                        "row",
                        "col",
                        "scope",
                    )
                },
            },
        }
    return None


def narrative_check(disclosure, registry):
    description = report_description(disclosure)
    methods = {}
    for line in registry.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("source_type") != "text" or not normalized_box(
            (row.get("grounding") or {}).get("box")
        ):
            continue
        excerpt = " ".join(row["text"].casefold().split())
        match = re.search(r"phương pháp (gián tiếp|trực tiếp)\b", excerpt)
        if match and "báo cáo lưu chuyển tiền tệ" in excerpt and row.get("page"):
            methods.setdefault(match[0], row)
    if len(methods) != 1:
        raise ValueError(
            "No unique grounded smoke test for the new report; add a checked PDF sample"
        )
    phrase, row = next(iter(methods.items()))
    return {
        "id": "new-report-method",
        "document_id": "release",
        "page": row["page"],
        "question": (
            f"Theo {description}, báo cáo lưu chuyển tiền tệ được lập theo phương pháp gì? "
            "Dẫn đoạn nguồn."
        ),
        "answer_contains": phrase,
        "source_contains": phrase,
        "require_box": True,
    }


def recurring_checks(case, release, bundle, index):
    from app.integrations.financial_exact_lookup import indexed_report_end

    raw_manifest = (bundle / MANIFEST).read_bytes()
    raw_index = index.read_bytes()
    if (
        digest(raw_manifest) != release["source_manifest_sha256"]
        or digest(raw_index) != release["exact_index_sha256"]
    ):
        raise ValueError("RELEASE_INDEX_MISMATCH: staged catalog or exact index changed")
    documents = json.loads(raw_manifest)["documents"]
    index_documents = json.loads(raw_index)["documents"]
    for document_id, entry in index_documents.items():
        pdf = (bundle / entry["pdf"]).resolve(strict=True)
        if (
            not pdf.is_relative_to(bundle)
            or digest(pdf.read_bytes()) != documents[document_id]["pdf_sha256"]
        ):
            raise ValueError(f"Invalid installed PDF for {document_id}")
    document_id = release["document_id"]
    doc = documents[document_id]
    disclosure = doc["disclosure"]
    if any(disclosure.get(key) != value for key, value in release["disclosure"].items()):
        raise ValueError("Release and report disclosure metadata differ")
    check = case.get("check_overrides", {}).get(release["pdf_sha256"])
    if check is None:
        entry = index_documents[document_id]
        period_end = disclosure.get("period_end") or indexed_report_end(entry, doc["pdf_sha256"])
        check = new_report_check({**disclosure, "period_end": period_end}, entry["rows"])
    if check is None:
        root = bundle / "workspace/finagent_v1_1"
        registry = (root / doc["registry_path"]).resolve(strict=True)
        if not registry.is_relative_to(root):
            raise ValueError("New report registry is outside the staged catalog")
        check = narrative_check(disclosure, registry)
    return [
        {**item, "accept_verified_fact": bool(item.get("exact"))}
        for item in [check, *case["checks"]]
    ]


def verify_question(client, release, documents, case, output_dir, evidence):
    document_id = case["document_id"]
    if document_id == "release":
        document_id = release["document_id"]
    expected_sha = documents[document_id]
    for attempt in range(3):
        conversation_id, result = read_chat_result(client, case["question"])
        warnings = result.get("warnings", [])
        if result.get("sections") or not PLANNER_RETRY_WARNINGS.intersection(warnings):
            break
        evidence.setdefault("planner_failures", []).append(
            {
                "trace_id": result.get("trace_id"),
                "warnings": warnings,
            }
        )
        if attempt < 2:
            time.sleep(2 ** (attempt + 1))
    evidence["response"] = result
    sections = [
        section
        for section in result.get("sections", [])
        if section.get("service") == "financial"
        and (section.get("financial") or {}).get("document_id") == document_id
    ]
    if len(sections) != 1:
        raise ValueError("Expected answer was not found in a completed section for the pinned PDF")
    section = sections[0]
    turn = section["financial"]
    exact = case.get("exact")
    visible = result.get("answer", "")
    display = "answer"
    if section.get("status") != "complete":
        # The chat renders a separate evidence card if composition failed after
        # the scalar was verified. Confirm the actual user-visible fact and its
        # citation, then require the same proof and PDF checks as a prose answer.
        fact = turn.get("verified_fact") or {}
        if not (
            case.get("accept_verified_fact")
            and exact
            and turn.get("status") == "partial"
            and fact.get("source_id") == exact["source_id"]
        ):
            raise ValueError("The pinned financial answer did not complete")
        visible = fact.get("amount", "")
        from decimal import Decimal

        from app.integrations.financial_query_tasks import _source_amount

        if _source_amount(visible) != Decimal(exact["value"]):
            raise ValueError("The displayed fact amount differs from the verified PDF cell")
        display = "verified_fact"
    if not contains(visible, case["answer_contains"]):
        raise ValueError("The expected value was not visible for the pinned PDF")
    if exact:
        expected = {
            **exact,
            "kind": "pinned_exact_cell",
            "document_id": document_id,
            "document_sha256": expected_sha,
            "page": case["page"],
        }
        actual = section.get("verified_numeric") or {}
        if any(actual.get(key) != value for key, value in expected.items()):
            raise ValueError("Numeric value, period, unit or cell did not match the expected proof")
    excerpt = case.get("source_contains", case["answer_contains"])
    source_base = f"/financial-reports/questions/{turn['turn_id']}"
    parameters = {"conversation_id": conversation_id, "revision": turn["revision"]}
    citation = next(
        (
            item
            for item in turn["citations"]
            if item.get("page") == case["page"]
            and contains(item.get("quote", ""), excerpt)
            and (not exact or item.get("source_id") == exact["source_id"])
        ),
        None,
    )
    if citation is None:
        raise ValueError("No matching citation was found on the expected PDF page")
    response = client.get(f"{source_base}/sources/{citation['source_id']}", params=parameters)
    response.raise_for_status()
    source = response.json()
    data = base64.b64decode(source.get("png_base64", ""), validate=True)
    if (
        source.get("page") != case["page"]
        or not data.startswith(b"\x89PNG\r\n\x1a\n")
        or ((exact or case.get("require_box")) and not source.get("boxes"))
    ):
        raise ValueError("The expected source page or numeric cell highlight did not open")
    if box := case.get("source_box"):
        expected = {
            "x": box["xmin"],
            "y": box["ymin"],
            "w": box["xmax"] - box["xmin"],
            "h": box["ymax"] - box["ymin"],
        }
        if not any(
            all(abs(candidate[key] - value) < 0.0001 for key, value in expected.items())
            for candidate in source["boxes"]
        ):
            raise ValueError("The opened highlight does not match the indexed source coordinates")
    response = client.get(f"{source_base}/pdf", params=parameters)
    response.raise_for_status()
    downloaded_sha = digest(response.content)
    if downloaded_sha != expected_sha:
        raise ValueError("Downloaded PDF SHA-256 differs from the pinned catalog")
    preview = output_dir / f"web-{case['id']}-source.png"
    preview.write_bytes(data)
    evidence.update(
        {
            "status": "passed",
            "answer": visible,
            "display": display,
            "document_id": document_id,
            "pdf_sha256": downloaded_sha,
            "page": source["page"],
            "boxes": source.get("boxes", []),
            "source_id": citation["source_id"],
            "preview": str(preview),
        }
    )


def run(release, case, output, evidence, *, recurring=False):
    bundle, index, documents = validate_pair(release)
    checks = recurring_checks(case, release, bundle, index) if recurring else case["checks"]
    identifiers = [check["id"] for check in checks]
    if (
        not checks
        or len(set(identifiers)) != len(checks)
        or any(not re.fullmatch(r"[a-zA-Z0-9_-]+", identifier) for identifier in identifiers)
        or not any(check["document_id"] == "release" for check in checks)
    ):
        raise ValueError("Use distinct check identifiers and include the newly staged report")
    record, reused = start_preview(case, release, bundle, index)
    verified = False
    try:
        evidence.update(
            {
                "preview_url": f"http://127.0.0.1:{case['port']}",
                "preview_log": record["log"],
                "preview_reused": reused,
            }
        )
        headers = {"X-Conversation-Key": secrets.token_hex(32)}
        with httpx.Client(
            base_url=evidence["preview_url"] + "/api/v1",
            headers=headers,
            timeout=90,
            trust_env=False,
        ) as client:
            wait_for_catalog(
                client,
                record,
                documents,
                case.get("startup_timeout", 220),
                release=release if recurring else None,
            )
            for check in checks:
                row = {"id": check["id"], "question": check["question"], "status": "failed"}
                evidence["checks"].append(row)
                verify_question(client, release, documents, check, output.parent, row)
                print(f"Web check {check['id']} passed on PDF page {row['page']}", flush=True)
        verified = True
    finally:
        if not reused and not (verified and case.get("keep_running", False)):
            stop_preview(record)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True, type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--recurring", action="store_true")
    parser.add_argument("release", type=Path)
    args = parser.parse_args()
    release = read_json(args.release)
    output = args.out or args.release.resolve().with_name("web-evidence.json")
    evidence = {
        key: release[key]
        for key in (
            "run_id",
            "document_id",
            "pdf_sha256",
            "source_manifest_sha256",
            "exact_index_sha256",
        )
    }
    if storage := release.get("pdf_storage"):
        evidence["bundle"] = str(Path(release["bundle"]).resolve(strict=True))
        evidence["pdf_inventory_sha256"] = storage["inventory_sha256"]
    evidence.update(status="failed", checks=[])
    try:
        run(release, read_json(args.case), output, evidence, recurring=args.recurring)
    except (KeyError, OSError, TypeError, ValueError, RuntimeError, httpx.HTTPError) as error:
        evidence["error"] = str(error)
        print(f"Web verification failed. See {output}", file=sys.stderr, flush=True)
    else:
        evidence["status"] = "passed"
    finally:
        write_json(output, evidence)
    return int(evidence["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
