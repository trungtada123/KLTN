"""Append-only HPG DEV intake; no Gold, ranking, QA authoring or answer model."""

import argparse
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import sys
from datetime import datetime, timezone
import uuid

OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
from finagent_v11.storage import digest, read_json, verify_v1_integrity, write_json, write_jsonl

SOURCE_PINS = {
    "parser": ("finagent_final/src/finagent/io/parser.py", "58754f520361e9c9bc3f33239412a8bef20325ec1b86db61fc5fff1e0532796f"),
    "tables": ("finagent_final/src/finagent/chunking/tables.py", "2d2f415143227394b8376be3e355cf20d455819b17004236496c82c3e501dede"),
    "registry": ("finagent_final/src/finagent/provenance/registry.py", "c6cdc4e37359ad11ce814335b2fe1d7c000549bad1e3acee6b0e41191e7d0af2"),
    "manifest": ("finagent_final/src/finagent/provenance/manifest.py", "76152de9d58be299eb0223d23db89ca4b126607842869ca8ea87a7952f0288cb"),
}
SDK_VERSION = "1.18.1"
TRANSPORT_POLICY = {"sdk_max_retries": 0, "parser_requests_maximum": 1, "sdk_timeout_seconds": 480,
                    "timeout_is_hard_wall_clock": False, "model_fallback": False}


class IntakeFailure(RuntimeError):
    pass


def native_path(value):
    value = str(value).replace("\\", "/")
    if os.name == "posix" and len(value) > 2 and value[1:3] == ":/":
        value = "/mnt/" + value[0].lower() + value[2:]
    return Path(value)


def resolve_pdf(registration, override=None):
    path = native_path(override or registration["input_pdf"]).resolve(strict=True)
    if not path.is_file() or path.suffix.lower() != ".pdf":
        raise IntakeFailure("HPG_PDF_NOT_REGULAR_PDF")
    actual = digest(path)
    if actual != registration["pdf_sha256"] or path.stat().st_size != registration["pdf_size_bytes"]:
        raise IntakeFailure("HPG_DOCUMENT_DRIFT")
    if registration["source_document_id"] != "doc_" + actual[:24]:
        raise IntakeFailure("HPG_DOCUMENT_ID_DRIFT")
    return path


def resolve_secret(project_root, environment=None, dotenv_loader=None):
    environment = os.environ if environment is None else environment
    value = environment.get("LANDINGAI_API_KEY")
    if isinstance(value, str) and value.strip():
        return value, "environment:LANDINGAI_API_KEY"
    if dotenv_loader is None:
        from dotenv import dotenv_values
        dotenv_loader = dotenv_values
    for relative in ("finagent_v1_1/.env", "finagent_final/.env"):
        path = Path(project_root) / relative
        if path.is_file():
            value = dotenv_loader(path).get("LANDINGAI_API_KEY")
            if isinstance(value, str) and value.strip():
                return value, "private_env:" + relative
    return None, "missing"


def load_verified_modules(project_root):
    modules = {}
    hashes = {}
    for name, (relative, expected) in SOURCE_PINS.items():
        path = Path(project_root) / relative
        actual = digest(path)
        if actual != expected:
            raise IntakeFailure("FROZEN_IMPLEMENTATION_DRIFT:" + relative)
        spec = importlib.util.spec_from_file_location("hpg_verified_" + name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        modules[name] = module
        hashes[relative] = actual
    return modules, hashes


def materialize_boundary(attempt, pdf_path, registration, parsed, modules):
    """The parser payload is kept as returned; downstream calls exact pinned code."""
    attempt = Path(attempt)
    output = attempt / "output"
    registry_root = attempt / "phase8/source_registry"
    output.mkdir()
    registry_root.mkdir(parents=True)
    structure = parsed["report_structure"]
    if not isinstance(structure, dict) or structure.get("type") != "document":
        raise IntakeFailure("PARSER_DOCUMENT_STRUCTURE_REQUIRED")
    metadata = parsed["report_response"].get("metadata") or {}
    write_json(output / "report_response.json", parsed["report_response"])
    write_json(output / "report_structure.json", structure)
    with (output / "report.md").open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(parsed["report_markdown"])
    compatibility = dict(parsed["parser_compatibility_manifest"])
    compatibility.update({"sdk_version": SDK_VERSION, "transport_policy": TRANSPORT_POLICY,
                          "source_document_id": registration["source_document_id"],
                          "historical_request_contract_unchanged": True,
                          "classification": "NEW_V11_DEVELOPMENT_PARSER_RUN_NOT_HISTORICAL_EXECUTION"})
    compatibility["status"] = ("PARSER_MODEL_REVISION_REVIEW_REQUIRED" if not compatibility["model_revision_matches_historical"]
                               else "PARSER_OUTPUT_READY_FOR_HUMAN_REVIEW")
    write_json(output / "parser_compatibility_manifest.json", compatibility)
    if not isinstance(metadata.get("model_version"), str) or not metadata["model_version"]:
        raise IntakeFailure("PARSER_RETURNED_MODEL_VERSION_MISSING")
    if metadata.get("failed_pages"):
        raise IntakeFailure("PARTIAL_PARSER_OUTPUT_REQUIRES_HUMAN_REVIEW")
    tables = modules["tables"].reconstruct_tables(structure)
    write_json(output / "tables_reconstructed.json", tables)
    sources = modules["registry"].build_source_registry(structure, tables, registration["source_document_id"])
    document = modules["manifest"].build_document_manifest(
        pdf_path, registration["pdf_sha256"], output / "report_structure.json", output / "tables_reconstructed.json", sources)
    write_json(registry_root / "document_manifest.json", document)
    for name in ("blocks", "table_cells", "source_registry"):
        write_jsonl(registry_root / (name + ".jsonl"), sources[name])
    artifacts = {str(path.relative_to(attempt)): {"sha256": digest(path), "size_bytes": path.stat().st_size}
                 for path in sorted(attempt.rglob("*")) if path.is_file()}
    return {"status": "HPG_CANONICAL_SOURCE_READY_FOR_HUMAN_REVIEW", "source_document_id": registration["source_document_id"],
            "pdf_sha256": registration["pdf_sha256"], "parser_compatibility_status": compatibility["status"],
            "requested_model": compatibility["requested_model"],
            "actual_returned_model_version": compatibility["actual_returned_model_version"],
            "tables": tables["total_tables"], "registry": document["registry"], "artifacts": artifacts}


def create_attempt(own_root):
    parent = Path(own_root) / "data/hpg_dev"
    parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    attempt = parent / ("attempt_" + stamp + "_" + uuid.uuid4().hex[:8])
    attempt.mkdir()
    return attempt


def execute(project_root, *, pdf_override=None, run_parser=False, client_factory=None,
            secret_resolver=resolve_secret, integrity_verifier=verify_v1_integrity, sdk_version=None):
    project_root = Path(project_root).resolve()
    own = project_root / "finagent_v1_1"
    registration = read_json(own / "datasets/dev/hpg_registration.json")
    attempt = create_attempt(own)
    report = {"dataset_id": registration["dataset_id"], "role": registration["role"],
              "timestamp": datetime.now(timezone.utc).isoformat(), "parser_executed": False,
              "parser_response_received": False,
              "parser_requests": 0, "gemini_calls": 0, "gold_reads": 0, "predictions_executed": False,
              "fpt_content_reads": 0, "frozen_v1_modified": False, "attempt": str(attempt),
              "ghi_chu": "HPG la DEV moi cua v1.1; FPT van duoc giu cho test chua mo."}
    try:
        report["v1_integrity_before"] = integrity_verifier(project_root)
        pdf = resolve_pdf(registration, pdf_override)
        modules, pins = load_verified_modules(project_root)
        report.update({"pdf_path": str(pdf), "pdf_sha256": registration["pdf_sha256"],
                       "source_document_id": registration["source_document_id"], "implementation_hashes": pins,
                       "parser_contract": modules["parser"].PARSER_CONTRACT, "transport_policy": TRANSPORT_POLICY})
        secret, key_source = secret_resolver(project_root)
        report["api_key_source"] = key_source
        report["api_key_persisted"] = False
        if not secret:
            report["status"] = "BLOCKED_MISSING_PARSER_CREDENTIAL"
        elif not run_parser:
            report["status"] = "HPG_PREFLIGHT_READY_PARSER_NOT_EXECUTED"
        else:
            if sdk_version is None:
                try:
                    sdk_version = importlib.metadata.version("landingai-ade")
                except importlib.metadata.PackageNotFoundError:
                    raise IntakeFailure("ISOLATED_PARSER_SDK_MISSING") from None
            if sdk_version != SDK_VERSION:
                raise IntakeFailure("PARSER_SDK_VERSION_DRIFT")
            report["sdk_version"] = sdk_version
            if client_factory is None:
                if os.environ.get("LANDINGAI_ADE_BASE_URL"):
                    raise IntakeFailure("CUSTOM_PARSER_ENDPOINT_REQUIRES_SEPARATE_SECURITY_REVIEW")
                if os.environ.get("LANDINGAI_ADE_LOG"):
                    raise IntakeFailure("SDK_DEBUG_LOG_REFUSED_FOR_SECRET_ISOLATION")
                from landingai_ade import LandingAIADE
                client_factory = lambda **kwargs: LandingAIADE(**kwargs, max_retries=0, timeout=480.0)
            report["parser_requests"] = 1
            report["parser_executed"] = True
            parsed = modules["parser"].parse_pdf(pdf, api_key=secret, client_factory=client_factory)
            report["parser_response_received"] = True
            serialized = json.dumps(parsed, ensure_ascii=False, allow_nan=False)
            if secret in serialized:
                raise IntakeFailure("PARSER_RESPONSE_CONTAINS_SECRET_REFUSED_PERSISTENCE")
            report.update(materialize_boundary(attempt, pdf, registration, parsed, modules))
        report["v1_integrity_after"] = integrity_verifier(project_root)
        if digest(pdf) != registration["pdf_sha256"]:
            raise IntakeFailure("HPG_DOCUMENT_CHANGED_DURING_INTAKE")
    except Exception as error:
        report.update({"status": "BLOCKED_HPG_INTAKE", "error_type": type(error).__name__,
                       "error_code": str(error) if isinstance(error, IntakeFailure) else "DETAILS_NOT_LOGGED_TO_AVOID_SECRET_LEAK"})
        try:
            report["v1_integrity_after"] = integrity_verifier(project_root)
        except Exception:
            report["v1_integrity_after"] = {"passed": False}
    write_json(attempt / "intake_manifest.json", report)
    write_json(attempt / "intake_access_log.json", {
        "mode": "REGISTERED_HPG_SOURCE_AND_EXACT_PINNED_UPSTREAM_ONLY", "binary_identity_hashes": True,
        "semantic_inputs": [report.get("pdf_path")] if report["parser_requests"] else [],
        "implementation_files": list(report.get("implementation_hashes", {})),
        "gold_content_reads": 0, "fpt_content_reads": 0, "retrieval_executed": False,
        "gemini_calls": 0, "qa_authoring_executed": False,
        "limitation": "Nhat ky luong chuong trinh; khong phai OS sandbox chong code doc hai."})
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, default=OWN.parent)
    parser.add_argument("--pdf", help="Path alias accepted only when registered SHA-256 and size match")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preflight", action="store_true")
    mode.add_argument("--run-parser", action="store_true", help="Explicit paid parser request, maximum one request")
    args = parser.parse_args()
    report = execute(args.project_root, pdf_override=args.pdf, run_parser=args.run_parser)
    print(json.dumps({name: report.get(name) for name in ("status", "attempt", "pdf_sha256", "parser_requests", "gemini_calls")},
                     ensure_ascii=False, indent=2))
    return 0 if not report["status"].startswith("BLOCKED") else 2


if __name__ == "__main__":
    raise SystemExit(main())
