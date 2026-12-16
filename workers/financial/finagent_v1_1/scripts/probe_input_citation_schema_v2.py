"""Synthetic, bounded provider-schema transport probe; no financial QA claim.

The default/--dry-run path never resolves credentials or calls a provider. An
explicit --run creates one exclusive receipt directory and submits one request
through the unchanged Candidate A transport (at most two HTTP attempts).
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import getpass
import hashlib
from importlib.metadata import version
import json
import math
import os
from pathlib import Path
import socket
import sys
import warnings


ROOT = Path(__file__).resolve().parents[1]
for _directory in (ROOT / "scripts", ROOT / "src"):
    if str(_directory) not in sys.path:
        sys.path.insert(0, str(_directory))

SOURCE_COUNT = 1024
HISTORICAL_MAX_SOURCE_COUNT = 748
OUTPUT = ROOT / "runs/source_catalog_v5_20261104_a/schema_probe_001"
RECORD_ID = "synthetic_finite_ids_1024"
POLICY = {
    "model": "gemini-3.5-flash-lite",
    "max_calls": 2,
    "external_discovery_call_reservation": 0,
    "max_wall_seconds": 300,
    "min_interval_seconds": 6.5,
    "requests_per_60_seconds": 10,
    "input_tokens_per_60_seconds": 180000,
    "max_attempts": 2,
    "request_timeout_seconds": 120,
}


def serialized(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(serialized(value).encode("utf8")).hexdigest()


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


def write_new(path, value):
    with Path(path).open("x", encoding="utf8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, sort_keys=True, indent=2,
                  allow_nan=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())


@contextmanager
def no_network():
    """Require a cached tokenizer; a missing cache must never trigger a fetch."""
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    original_create_connection = socket.create_connection
    original_getaddrinfo = socket.getaddrinfo

    def blocked(*args, **kwargs):
        raise RuntimeError("OFFLINE_PREPARATION_NETWORK_ACCESS_DENIED")

    socket.socket.connect = blocked
    socket.socket.connect_ex = blocked
    socket.create_connection = blocked
    socket.getaddrinfo = blocked
    try:
        yield
    finally:
        socket.socket.connect = original_connect
        socket.socket.connect_ex = original_connect_ex
        socket.create_connection = original_create_connection
        socket.getaddrinfo = original_getaddrinfo


def build_probe():
    from finagent_input_citation_v2 import constrain_request, constraint_record
    from source_id_contract_v1 import SYSTEM_PROMPT, build_id_request, parse_id_answer
    from source_provider_schema_v1 import provider_schema
    import tiktoken

    document = "synthetic-schema-compatibility-document"
    question = (
        "Synthetic transport-schema compatibility probe only. No financial "
        "question or financial answer is requested. Every supplied block is "
        "synthetic and contains no financial evidence. Return exactly "
        '{"status":"ABSTAIN","claims":[]}. Do not produce any financial answer.'
    )
    catalog, index = {}, []
    for number in range(1, SOURCE_COUNT + 1):
        identity = f"synthetic-block-{number:04d}"
        text = (f"Synthetic non-financial placeholder block {number:04d}. "
                "No financial evidence is present.")
        catalog[identity] = {
            "source_id": identity,
            "canonical_source_unit_ids": [identity],
            "source_document_id": document,
            "source_type": "text",
            "locator_precision": "BLOCK",
            "text": text,
            "page": 1,
            "pdf_page": 1,
            "table_id": None,
            "cell_id": None,
            "block_id": identity,
            "row": None,
            "col": None,
            "grounding": {"source_document_id": document, "page": 1,
                          "block_id": identity},
        }
        index.append({"source_id": identity, "source_type": "text", "page": 1,
                      "table_id": None, "row": None, "col": None, "text": text})
    payload = {"source_document_id": document, "question": question,
               "evidence_top5": [], "citation_index": index}
    prepared = {
        "qa_id": RECORD_ID,
        "source_document_id": document,
        "source_catalog": catalog,
        "source_catalog_sha256": fingerprint(catalog),
        "evidence_payload": payload,
        "context_sha256": fingerprint(payload),
        "user_prompt": ("CÂU HỎI:\n" + question
                        + "\n\nRAG EVIDENCE TOP-5 VÀ CITATION INDEX:\n"
                        + json.dumps(payload, ensure_ascii=False, indent=2,
                                     allow_nan=False)),
    }
    body = build_id_request(prepared)
    text_format = body["generationConfig"]["responseFormat"]["text"]
    text_format["schema"] = provider_schema(text_format["schema"])
    body = constrain_request(prepared, body)
    constraint = constraint_record(prepared, body)
    schema = body["generationConfig"]["responseFormat"]["text"]["schema"]
    allowed = schema["properties"]["claims"]["items"]["properties"]["source_ids"]["items"]["enum"]
    if not (len(allowed) == SOURCE_COUNT >= HISTORICAL_MAX_SOURCE_COUNT
            and allowed == list(catalog)
            and body["systemInstruction"] == {"parts": [{"text": SYSTEM_PROMPT}]}
            and body["generationConfig"]["temperature"] == 0
            and body["generationConfig"]["maxOutputTokens"] == 2048):
        raise ValueError("PROBE_REQUEST_INVARIANT_FAILED")
    # This self-check validates the unchanged parser without fabricating a
    # provider response or treating a local check as live compatibility.
    parser_check = parse_id_answer('{"status":"ABSTAIN","claims":[]}', prepared)
    if not (parser_check["status"] == "ABSTAIN"
            and parser_check["citation_validation"]["valid"]
            and parser_check["claims"] == []):
        raise ValueError("UNCHANGED_BACKEND_ABSTENTION_SELF_CHECK_FAILED")
    if not os.environ.get("TIKTOKEN_CACHE_DIR"):
        local_cache = ROOT.parent / "finagent_final/.runtime_cache/tiktoken"
        if not local_cache.is_dir():
            raise ValueError("EXISTING_LOCAL_TIKTOKEN_CACHE_REQUIRED")
        os.environ["TIKTOKEN_CACHE_DIR"] = str(local_cache)
    encoding = tiktoken.get_encoding("cl100k_base")
    body_serialized = serialized(body)
    token_count = len(encoding.encode(body_serialized))
    estimate = math.ceil(1.5 * token_count)
    if not 0 < estimate <= POLICY["input_tokens_per_60_seconds"]:
        raise ValueError("FULL_BODY_ESTIMATE_EXCEEDS_POLICY")
    pins = {}
    for relative in (
        "scripts/probe_input_citation_schema_v2.py",
        "scripts/source_id_contract_v1.py",
        "scripts/citation_contract_v1.py",
        "scripts/source_provider_schema_v1.py",
        "scripts/citation_transport_v1.py",
        "src/finagent_input_citation_v2/__init__.py",
        "src/finagent_input_citation_v2/constraint.py",
        "src/finagent_pilot/provider.py",
    ):
        pins[relative] = file_hash(ROOT / relative)
    provenance = {
        "schema": "input_citation_schema_transport_probe_v2",
        "created_at": now(),
        "synthetic": True,
        "purpose": "TRANSPORT_SCHEMA_COMPATIBILITY_ONLY",
        "request_mode": "source_id",
        "backend_contract": "source_id_contract_v1",
        "python_version": sys.version.split()[0],
        "financial_quality_claim": False,
        "historical_max_source_count_declared": HISTORICAL_MAX_SOURCE_COUNT,
        "source_count": len(catalog),
        "source_document_count": 1,
        "source_page_count": 1,
        "source_precision": "BLOCK",
        "source_document_id": document,
        "source_catalog_sha256": prepared["source_catalog_sha256"],
        "context_sha256": prepared["context_sha256"],
        "prepared_sha256": fingerprint(prepared),
        "request_body_sha256": fingerprint(body),
        "request_body_serialized_utf8_bytes": len(body_serialized.encode("utf8")),
        "system_prompt_sha256": hashlib.sha256(SYSTEM_PROMPT.encode("utf8")).hexdigest(),
        "citation_id_constraint": constraint,
        "token_estimation": {"method": "ceil(1.5 * tiktoken(full_serialized_body))",
                             "encoding": "cl100k_base", "tiktoken_version": version("tiktoken"),
                             "serialized_body_token_count": token_count,
                             "input_token_estimate": estimate,
                             "includes_schema_and_all_request_fields": True},
        "provider_policy": POLICY,
        "code_sha256": pins,
        "backend_abstention_local_self_check": True,
        "gpu_bge_invoked": False,
        "gold_opened": False,
        "fpt_opened": False,
        "model_fallback": False,
        "key_rotation": False,
        "semantic_retry": False,
        "response_repair": False,
        "live_acceptance_requires": ["HTTP_200", "UNCHANGED_BACKEND_VALID_ABSTAIN_EMPTY_CLAIMS"],
    }
    return prepared, body, provenance, estimate


def redact(value, secret):
    if isinstance(value, str):
        return value.replace(secret, "[REDACTED_SECRET]") if secret else value
    if isinstance(value, list):
        return [redact(item, secret) for item in value]
    if isinstance(value, dict):
        return {redact(str(key), secret): redact(item, secret) for key, item in value.items()}
    return value


def artifact_manifest(directory):
    return {path.relative_to(directory).as_posix(): {
        "sha256": file_hash(path), "bytes": path.stat().st_size}
        for path in sorted(directory.rglob("*")) if path.is_file()}


def run_probe(prepared, body, provenance, estimate, *, configured_credential):
    from finagent_pilot.provider import CandidateAProvider, resolve_secret
    from source_id_contract_v1 import parse_id_answer

    # Exclusive creation prevents both accidental replay and concurrent writers.
    OUTPUT.mkdir(parents=True, exist_ok=False)
    provider, secret, result, parsed = None, None, None, None
    provider_closed = False
    error_type, exit_code, provider_status = None, 1, None
    started_at = now()
    try:
        write_new(OUTPUT / "prepared.json", prepared)
        write_new(OUTPUT / "request.json", body)
        write_new(OUTPUT / "provenance.json", provenance)
        if configured_credential:
            secret = resolve_secret(ROOT.parent)
        else:
            # getpass may otherwise warn and fall back to echoing stdin.
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                secret = getpass.getpass("Gemini credential (hidden; not saved): ")
            if not isinstance(secret, str) or not secret.strip():
                raise ValueError("EMPTY_MANUAL_CREDENTIAL")
            secret = secret.strip()
        provider = CandidateAProvider(secret, OUTPUT / "transport", POLICY)
        result = provider.generate(body, RECORD_ID, estimate)
        if result.get("http_status") == 200:
            parsed = parse_id_answer(result.get("text", ""), prepared)
    except BaseException as error:
        # Do not persist or print arbitrary exception strings/tracebacks: they
        # can contain request credentials from third-party library errors.
        error_type = type(error).__name__
        exit_code = 130 if isinstance(error, KeyboardInterrupt) else 1
    finally:
        if provider is not None:
            try:
                provider_status = provider.status()
            except BaseException as error:
                error_type = error_type or type(error).__name__
            finally:
                try:
                    provider.close()
                    provider_closed = True
                except BaseException as error:
                    error_type = error_type or type(error).__name__
        terminal_path = OUTPUT / "transport/records" / RECORD_ID / "terminal.json"
        if result is None and terminal_path.is_file():
            result = json.loads(terminal_path.read_text(encoding="utf8"))
        schema_http_200 = bool(result and result.get("http_status") == 200)
        backend_valid_abstention = bool(parsed and parsed.get("status") == "ABSTAIN"
            and parsed.get("claims") == [] and parsed.get("citation_validation", {}).get("valid"))
        accepted = bool(schema_http_200 and result.get("api_ok")
                        and backend_valid_abstention and error_type is None)
        if accepted:
            exit_code = 0
        final = {
            "schema": "input_citation_schema_transport_probe_final_v2",
            "started_at": started_at,
            "completed_at": now(),
            "synthetic": True,
            "financial_quality_claim": False,
            "transport_schema_compatible": accepted,
            "http_200": schema_http_200,
            "unchanged_backend_valid_abstain_empty_claims": backend_valid_abstention,
            "source_count": SOURCE_COUNT,
            "historical_max_source_count_declared": HISTORICAL_MAX_SOURCE_COUNT,
            "request_body_sha256": fingerprint(body),
            "input_token_estimate": estimate,
            "credential_source": "CONFIGURED_PRIVATE_RESOLVER" if configured_credential else "MANUAL_HIDDEN_INPUT",
            "provider_status": provider_status,
            "transport_result": result,
            "backend_parse": parsed,
            "exception_type": error_type,
            "provider_closed_in_finally": provider_closed,
            "artifact_manifest_before_final_receipt": artifact_manifest(OUTPUT),
        }
        write_new(OUTPUT / "final_receipt.json", redact(final, secret))
        # No credential, environment contents, raw provider error, or answer is
        # emitted on stdout. Full redacted results remain in the run directory.
        print(json.dumps({"run_directory": str(OUTPUT),
                          "transport_schema_compatible": accepted,
                          "http_200": schema_http_200,
                          "unchanged_backend_valid_abstain_empty_claims": backend_valid_abstention,
                          "exception_type": error_type}, sort_keys=True))
        secret = None
    return exit_code


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="validate locally; default; no credential or provider access")
    mode.add_argument("--run", action="store_true", help="submit the exclusive synthetic transport probe")
    parser.add_argument("--configured-credential", action="store_true",
                        help="with --run, privately resolve the configured credential instead of hidden manual input")
    parser.add_argument('--corrected-manual-input', action='store_true',
                        help='retain the first invalid manual-input probe and use only its one remaining HTTP attempt')
    args = parser.parse_args(argv)
    if args.corrected_manual_input:
        global OUTPUT
        first = ROOT / 'runs/source_catalog_v5_20261104_a/schema_probe_001/final_receipt.json'
        initial = json.loads(first.read_text(encoding='utf8'))
        if (initial.get('transport_result', {}).get('http_status') != 401
                or initial.get('provider_status', {}).get('calls_total') != 1
                or initial.get('credential_source') != 'MANUAL_HIDDEN_INPUT'):
            parser.error('correction requires exactly one preserved invalid manual-credential attempt')
        OUTPUT = first.parent.with_name('schema_probe_002_corrected_input')
        POLICY['max_calls'] = 1
    if args.configured_credential and not args.run:
        parser.error("--configured-credential requires --run")
    with no_network():
        prepared, body, provenance, estimate = build_probe()
    if not args.run:
        print(json.dumps({"dry_run": True, "network_calls": 0, "credential_resolved": False,
                          "synthetic": True, "financial_quality_claim": False,
                          "source_count": SOURCE_COUNT,
                          "historical_max_source_count_declared": HISTORICAL_MAX_SOURCE_COUNT,
                          "request_body_sha256": fingerprint(body),
                          "request_body_serialized_utf8_bytes": provenance["request_body_serialized_utf8_bytes"],
                          "token_estimation": provenance["token_estimation"],
                          "citation_id_constraint": provenance["citation_id_constraint"],
                          "exclusive_run_directory": str(OUTPUT),
                          "exclusive_run_directory_exists": OUTPUT.exists()}, sort_keys=True))
        return 0
    return run_probe(prepared, body, provenance, estimate,
                     configured_credential=args.configured_credential)


if __name__ == "__main__":
    raise SystemExit(main())
