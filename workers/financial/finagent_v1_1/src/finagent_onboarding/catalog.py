"""Versioned document registration without changing an existing document identity."""
from copy import deepcopy
import json
from pathlib import Path

from .bundle import OnboardingError, digest, native_path, source_path


def create_runtime_config(base_config, additions, output_config, *, project_root):
    from finagent_pilot.retrieval import resolve_path, SELECTED_CONFIG_SHA256
    root = Path(project_root).resolve()
    base_path = source_path(base_config)
    config = json.loads(base_path.read_text(encoding='utf8'))
    if config.get('host') != '127.0.0.1' or config.get('port') != 8788 or config.get('shadow_only') is not True:
        raise OnboardingError('LOCAL_PILOT_CONFIGURATION_REQUIRED')
    registrations = deepcopy(config.get('document_registrations', []))
    if not registrations:
        manifest_path = resolve_path(config['source_manifest'], root)
        base_manifest = json.loads(manifest_path.read_text(encoding='utf8'))
        registrations = [{'document_id': name, 'source_manifest': str(manifest_path)}
                         for name in config['documents'] if name in base_manifest['documents']]
        if len(registrations) != len(config['documents']):
            raise OnboardingError('BASE_DOCUMENT_REGISTRATION_MISSING')
    ids, pdfs, ignored = set(), {}, []
    for item in registrations:
        registration = json.loads(source_path(resolve_path(item['source_manifest'], root)).read_text(encoding='utf8'))
        entry = registration['documents'][item['document_id']]
        if item['document_id'] in ids:
            raise OnboardingError('DUPLICATE_DOCUMENT_ID')
        ids.add(item['document_id'])
        pdfs[entry['pdf_sha256']] = item['document_id']
    for value in additions:
        path = source_path(value)
        manifest = json.loads(path.read_text(encoding='utf8'))
        if manifest.get('candidate_config_sha256') != SELECTED_CONFIG_SHA256:
            raise OnboardingError('CANDIDATE_CONFIGURATION_DRIFT')
        if not isinstance(manifest.get('documents'), dict) or len(manifest['documents']) != 1:
            raise OnboardingError('ONE_ONBOARDED_REPORT_PER_MANIFEST_REQUIRED')
        document_id, entry = next(iter(manifest['documents'].items()))
        if entry.get('pdf_sha256') in pdfs:
            ignored.append({'document_id': document_id, 'existing_document_id': pdfs[entry['pdf_sha256']],
                            'reason': 'SAME_PDF_NOT_REGISTERED_TWICE'})
            continue
        if document_id in ids or document_id != 'report_' + entry['pdf_sha256'][:24]:
            raise OnboardingError('NEUTRAL_DOCUMENT_ID_REQUIRED')
        # Validate each file against the imported pinned source manifest before
        # offering it in a service config. No encoder/provider is constructed.
        from .bundle import validate_bundle
        expected = {role: entry['input_pins'][entry[role + '_path']] for role in
                    ('chunks', 'registry', 'tables', 'document_manifest')}
        expected['pdf'] = entry['input_pins'][entry['pdf_path']]
        validation = validate_bundle(entry['pdf_path'], chunks_path=entry['chunks_path'], registry_path=entry['registry_path'],
            tables_path=entry['tables_path'], document_manifest_path=entry['document_manifest_path'], expected_hashes=expected)
        if not validation['candidate_minimum_chunk_guard_satisfied']:
            raise OnboardingError('FROZEN_RETRIEVAL_REQUIRES_AT_LEAST_20_CHUNKS')
        registrations.append({'document_id': document_id, 'source_manifest': str(path)})
        ids.add(document_id)
        pdfs[entry['pdf_sha256']] = document_id
    if not 1 <= len(registrations) <= 16:
        raise OnboardingError('PILOT_DOCUMENT_COUNT_UNSUPPORTED')
    config.update(schema='pilot_catalog_runtime_v1', documents=[row['document_id'] for row in registrations],
        document_registrations=registrations, audit_path='runs/pilot_catalog_service/audit.jsonl',
        inference_path='runs/pilot_catalog_service/inference', provider_path='runs/pilot_catalog_service/provider')
    output = native_path(output_config).absolute()
    if output.is_symlink() or any(parent.is_symlink() for parent in output.parents):
        raise OnboardingError('CONFIG_SYMLINK_REFUSED')
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open('x', encoding='utf8') as stream:
        json.dump(config, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    return {'status': 'VERSIONED_PILOT_CONFIG_READY_NOT_ACTIVATED', 'config_path': str(output),
        'config_sha256': digest(output), 'document_count': len(registrations), 'ignored_duplicate_pdfs': ignored,
        'existing_document_manifest_paths_preserved': True, 'server_restarted': False,
        'new_predictions_executed': False, 'Gemini_calls': 0, 'new_report_accuracy_proven': False}
