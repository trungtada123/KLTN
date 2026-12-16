"""Loopback-only entry point for the source-ID Candidate A pilot."""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True
sys.path[:0] = [str(ROOT), str(ROOT / 'scripts')]

def local(name):
    from .retrieval import resolve_path
    return resolve_path(name, ROOT)

def write(path, value, *, private=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600 if private else 0o644)
    with os.fdopen(descriptor, 'w', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())

def create_runtime(config_path, *, local_demo, prepare_only=False):
    from .api import create_app, ServicePolicy, credentials_from_environment
    from .engine import CandidateAEngine
    from .retrieval import FrozenModelOwner
    from .provider import CandidateAProvider, resolve_secret
    from .reviews import ReviewStore
    from .audit import PilotSourceAudit
    config = json.loads(Path(config_path).read_text(encoding='utf8'))
    if config.get('host') not in {'127.0.0.1', '::1', 'localhost'} or config.get('shadow_only') is not True:
        raise ValueError('Candidate A pilot is loopback-only and always a human-review draft')
    ids = config.get('documents')
    if ids != ['sawaco_dev', 'acb_dev2', 'hpg_dev3']:
        raise ValueError('only the three registered DEV documents are enabled')
    manifest = json.loads(local(config['source_manifest']).read_text(encoding='utf8'))
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    service_root = local(config['inference_path']).parent
    if not service_root.is_relative_to(ROOT / 'runs'):
        raise ValueError('service artifacts must remain in versioned workspace')
    session_dir = service_root / 'sessions' / stamp
    source_paths = [str(local(p)) for doc in manifest['documents'].values() for p in doc['input_pins']]
    audit = None if prepare_only else PilotSourceAudit(session_dir / 'source_access.jsonl',
        source_paths=source_paths, output_root=service_root)
    if audit is not None:
        audit.install()
    owner = FrozenModelOwner(ROOT)
    provider = None if prepare_only else CandidateAProvider(resolve_secret(ROOT.parent),
        local(config['provider_path']) / stamp, config['provider_policy'])
    engines = {doc: CandidateAEngine(ROOT, doc, source_manifest=local(config['source_manifest']),
        model_owner=owner, provider=provider, output_directory=local(config['inference_path']) / doc) for doc in ids}
    for document_id, engine in engines.items():
        engine.title = manifest['documents'][document_id]['display_name']
    for engine in engines.values():
        engine.retrieval.prepare_index()
    if prepare_only:
        return {'status': 'PILOT_THREE_SOURCE_INDEXES_READY_NO_API',
            'documents': [engine.registered_documents()[0] for engine in engines.values()],
            'API_calls': 0, 'production_approved': False}
    if not local_demo:
        credentials = credentials_from_environment(config['principals'])
    else:
        analyst, reviewer = secrets.token_urlsafe(36), secrets.token_urlsafe(36)
        credentials = {
            analyst: {'principal_id': 'pilot_analyst', 'tenant_id': 'local', 'document_ids': ids, 'roles': ['analyst']},
            reviewer: {'principal_id': 'pilot_reviewer', 'tenant_id': 'local', 'document_ids': ids, 'roles': ['reviewer']}}
        runtime = local(config['runtime_root'])
        runtime.mkdir(parents=True, exist_ok=True)
        private = runtime / 'demo_access.json'
        # Explicit service restart may replace the local private credential
        # pointer; old scientific outputs and review records are never replaced.
        temporary = runtime / ('demo_access_' + stamp + '.json')
        write(temporary, {'url': f"http://127.0.0.1:{config['port']}", 'api_key': analyst,
            'reviewer_api_key': reviewer, 'mode': 'CANDIDATE_A_LOCAL_PILOT_DRAFT',
            'session_id': stamp, 'production_approved': False}, private=True)
        os.replace(temporary, private)
        print('Private local credential file:', private, flush=True)
    review = ReviewStore(local(config['review_path']), allowed_root=ROOT, max_snapshot_bytes=4_194_304)
    write(session_dir / 'registration.json', {'created_at': datetime.now(timezone.utc).isoformat(),
        'candidate_id': engines[ids[0]].selected_config['candidate_id'], 'document_ids': ids,
        'config_sha256': hashlib.sha256(Path(config_path).read_bytes()).hexdigest(),
        'manifest_sha256': hashlib.sha256(local(config['source_manifest']).read_bytes()).hexdigest(),
        'provider_policy': config['provider_policy'], 'loopback_only': True, 'Gold_content_as_input': False,
        'no_saved_query_results': True, 'production_approved': False, 'quality_conclusion': 'NO_GO_M2_QUALITY'})
    app = create_app(engines, credentials, audit_path=local(config['audit_path']),
        review_store=review, policy=ServicePolicy(**config['policy']), static_root=ROOT / 'static/pilot_a_v1')
    return app, config, audit, provider

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=ROOT / 'configs/pilot_a.local.json')
    parser.add_argument('--local-demo', action='store_true')
    parser.add_argument('--prepare-only', action='store_true')
    args = parser.parse_args()
    value = create_runtime(args.config, local_demo=args.local_demo, prepare_only=args.prepare_only)
    if args.prepare_only:
        print(json.dumps(value, ensure_ascii=False))
        return
    app, config, audit, provider = value
    import uvicorn
    print(f"CANDIDATE_A_PILOT_DRAFT http://127.0.0.1:{config['port']}", flush=True)
    try:
        uvicorn.run(app, host=config['host'], port=config['port'], access_log=False, log_level='warning')
    finally:
        audit.close()
        provider.close()

if __name__ == '__main__':
    main()
