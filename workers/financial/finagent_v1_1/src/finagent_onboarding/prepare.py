"""Reuse verified notebook producers at the saved parser boundary.

No provider is called by default. Raw PDF parsing is a separate explicit mode;
its outputs still require source/model revision review before registration.
"""
from datetime import datetime, timezone
import hashlib
import importlib
import importlib.metadata
import json
import os
from pathlib import Path
import uuid

from .bundle import OnboardingError, inspect_pdf, source_path, digest


def _write(path, value, *, lines=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf8', newline='\n') as stream:
        if lines:
            for row in value:
                stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + '\n')
        else:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write('\n')


def prepare_sources(pdf_path, *, output_root, project_root, report_structure=None,
                    expected_pdf_sha256=None, expected_structure_sha256=None,
                    run_parser=False, secret=None, client_factory=None):
    if report_structure is not None and run_parser:
        raise OnboardingError('CHOOSE_SAVED_STRUCTURE_OR_EXPLICIT_PARSER')
    identity = inspect_pdf(pdf_path)
    if expected_pdf_sha256 is not None and identity['pdf_sha256'] != expected_pdf_sha256:
        raise OnboardingError('PDF_EXPECTED_HASH_DRIFT')
    if report_structure is None and not run_parser:
        return {**identity, 'status': 'PARSER_REQUIRED', 'parser_calls': 0, 'Gemini_calls': 0}
    from finagent_v11.frozen_reference_r5 import verify_frozen_package, _frozen_imports
    frozen_root, pins = verify_frozen_package(project_root)
    output_root = Path(output_root).absolute()
    if output_root.is_symlink() or any(parent.is_symlink() for parent in output_root.parents):
        raise OnboardingError('OUTPUT_SYMLINK_REFUSED')
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    attempt = output_root / ('attempt_' + stamp + '_' + uuid.uuid4().hex[:8])
    attempt.mkdir(parents=True, exist_ok=False)
    receipt = {'created_at': datetime.now(timezone.utc).isoformat(), **identity,
        'status': 'PREPARING_SOURCES', 'parser_calls': 0, 'Gemini_calls': 0,
        'predictions_executed': False, 'human_source_review_accepted': False,
        'attempt': str(attempt), 'frozen_package_manifest_sha256': digest(frozen_root / 'FINAL_PIPELINE_MANIFEST.json')}
    try:
        with _frozen_imports(frozen_root, pins):
            if run_parser:
                if os.environ.get('LANDINGAI_ADE_BASE_URL') or os.environ.get('LANDINGAI_ADE_LOG'):
                    raise OnboardingError('CUSTOM_ENDPOINT_OR_SDK_DEBUG_REFUSED')
                if not secret:
                    raise OnboardingError('LANDINGAI_SECRET_REQUIRED')
                if importlib.metadata.version('landingai-ade') != '1.18.1':
                    raise OnboardingError('PARSER_SDK_VERSION_REQUIRES_REVIEW')
                if client_factory is None:
                    from landingai_ade import LandingAIADE
                    client_factory = lambda **kwargs: LandingAIADE(**kwargs, max_retries=0, timeout=480.0)
                parser = importlib.import_module('finagent.io.parser')
                receipt['parser_calls'] = 1
                parsed = parser.parse_pdf(identity['pdf_path'], api_key=secret, client_factory=client_factory)
                serialized = json.dumps(parsed, ensure_ascii=False, allow_nan=False)
                if secret in serialized:
                    raise OnboardingError('SECRET_IN_PARSER_RESPONSE_REFUSED')
                compatibility = parsed['parser_compatibility_manifest']
                _write(attempt / 'parser_compatibility_manifest.json', compatibility)
                _write(attempt / 'report_structure.json', parsed['report_structure'])
                metadata = compatibility.get('metadata') or {}
                if metadata.get('failed_pages'):
                    raise OnboardingError('PARSER_FAILED_PAGES_REQUIRES_REVIEW')
                if compatibility.get('model_revision_matches_historical') is not True:
                    raise OnboardingError('PARSER_MODEL_REVISION_REQUIRES_REVIEW')
                structure = parsed['report_structure']
                receipt['association_basis'] = 'SINGLE_EXPLICIT_PARSER_REQUEST_FOR_PINNED_PDF'
            else:
                path = source_path(report_structure)
                observed = digest(path)
                if expected_structure_sha256 is not None and observed != expected_structure_sha256:
                    raise OnboardingError('SAVED_STRUCTURE_EXPECTED_HASH_DRIFT')
                structure = json.loads(path.read_text(encoding='utf-8-sig'))
                receipt.update(saved_structure_path=str(path), saved_structure_sha256=observed,
                    association_basis='OPERATOR_PROVIDED_SAVED_PARSER_BOUNDARY_NOT_NEW_PARSER_EXECUTION')
            if not isinstance(structure, dict) or structure.get('structure', structure).get('type') != 'document':
                raise OnboardingError('SAVED_PARSER_DOCUMENT_STRUCTURE_REQUIRED')
            producer = importlib.import_module('finagent.chunking')
            # Use the exact notebook-derived composition; only required source
            # outputs are persisted. This does not run retrieval or calculation.
            upstream = producer.reconstruct_upstream(structure, identity['pdf_sha256'])
        if digest(identity['pdf_path']) != identity['pdf_sha256']:
            raise OnboardingError('PDF_CHANGED_DURING_PREPARATION')
        sources = attempt / 'sources'
        _write(sources / 'chunks_c1.jsonl', upstream['c1_rows'], lines=True)
        _write(sources / 'source_registry.jsonl', upstream['source_registry'], lines=True)
        _write(sources / 'tables_reconstructed.json', upstream['tables'])
        _write(sources / 'document_manifest.json', upstream['manifest'])
        receipt.update(status='SOURCES_PREPARED_FOR_STRUCTURAL_VALIDATION',
            chunks=len(upstream['c1_rows']), source_units=len(upstream['source_registry']),
            paths={'pdf_path': identity['pdf_path'], 'chunks_path': str(sources / 'chunks_c1.jsonl'),
                'registry_path': str(sources / 'source_registry.jsonl'),
                'tables_path': str(sources / 'tables_reconstructed.json'),
                'document_manifest_path': str(sources / 'document_manifest.json')},
            output_pins={p.name: digest(p) for p in sources.iterdir() if p.is_file()},
            native_values_units_periods='EXACT_FROZEN_PRODUCERS_NO_ADDITIONAL_NORMALIZATION',
            raw_PDF_quality_verified=False, inference_executed=False)
    except Exception as exc:
        receipt.update(status='BLOCKED_SOURCE_PREPARATION', error_type=type(exc).__name__,
            error_code=str(exc) if isinstance(exc, OnboardingError) else 'INTERNAL_ERROR_DETAILS_REDACTED')
    _write(attempt / 'preparation_receipt.json', receipt)
    return receipt
