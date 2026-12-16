"""Run Candidate A with optional, source-grounded question clarification."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
import secrets
from pathlib import Path
import sys
import threading
import time

from finagent_pilot.cli import ROOT, local, write

sys.dont_write_bytecode = True
sys.path[:0] = [str(ROOT), str(ROOT / 'scripts')]


def credentials_for_demo(config, stamp):
    """Retain explicit local demo access when upgrading only its viewer."""
    runtime = local(config['runtime_root'])
    runtime.mkdir(parents=True, exist_ok=True)
    private = runtime / 'demo_access.json'
    if private.exists():
        previous = json.loads(private.read_text(encoding='utf8'))
        if previous.get('url', '').rstrip('/') != f"http://127.0.0.1:{config['port']}":
            raise ValueError('existing local credential destination differs')
        tokens = [previous.get('api_key'), previous.get('reviewer_api_key')]
        if any(not isinstance(value, str) or not 24 <= len(value) <= 4096 or
               not value.isascii() or any(char.isspace() for char in value) for value in tokens):
            raise ValueError('existing local credential file is invalid')
        if tokens[0] == tokens[1]:
            raise ValueError('independent demo roles need distinct credentials')
        credential_source = 'EXISTING_LOCAL_DEMO_ACCESS_RETAINED'
    else:
        tokens = [secrets.token_urlsafe(36), secrets.token_urlsafe(36)]
        temporary = runtime / ('visual_demo_access_' + stamp + '.json')
        write(temporary, {'url': f"http://127.0.0.1:{config['port']}",
              'api_key': tokens[0], 'reviewer_api_key': tokens[1],
              'session_id': stamp, 'mode': 'CANDIDATE_A_LOCAL_PILOT_DRAFT',
              'production_approved': False}, private=True)
        os.replace(temporary, private)
        credential_source = 'NEW_LOCAL_DEMO_ACCESS_CREATED'
    ids = config['documents']
    credentials = {
        tokens[0]: {'principal_id': 'pilot_analyst', 'tenant_id': 'local', 'document_ids': ids, 'roles': ['analyst']},
        tokens[1]: {'principal_id': 'pilot_reviewer', 'tenant_id': 'local', 'document_ids': ids, 'roles': ['reviewer']}}
    return credentials, credential_source


def create_runtime(config_path, *, prepare_only=False):
    from finagent_pilot.api import ServicePolicy
    from finagent_pilot.audit import PilotSourceAudit
    from finagent_pilot.engine import SELECTED_CONFIG_SHA256
    from finagent_source_aware import SourceAwareEngine as CandidateAEngine
    from finagent_pilot.provider import CandidateAProvider, resolve_secret
    from finagent_pilot.retrieval import FrozenModelOwner
    from finagent_pilot.reviews import ReviewStore
    from .api import create_app
    from finagent_query_contextual import AIQuestionInterpreterConfirm
    from finagent_pilot_responsive.runtime import MonitoredEngine, RuntimeMonitor

    config = json.loads(Path(config_path).read_text(encoding='utf8'))
    if config.get('host') != '127.0.0.1' or config.get('port') != 8788 or config.get('shadow_only') is not True:
        raise ValueError('visual pilot requires the existing local-only draft service')
    if config.get('documents') != ['sawaco_dev', 'acb_dev2', 'hpg_dev3']:
        raise ValueError('only the three registered DEV documents are enabled')
    manifest = json.loads(local(config['source_manifest']).read_text(encoding='utf8'))
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    service_root = local(config['inference_path']).parent
    if not service_root.is_relative_to(ROOT / 'runs'):
        raise ValueError('visual pilot outputs must stay in the versioned workspace')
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
        model_owner=owner, provider=provider, output_directory=local(config['inference_path']) / doc)
        for doc in config['documents']}
    for doc, engine in engines.items():
        engine.title = manifest['documents'][doc]['display_name']
        engine.retrieval.prepare_index()
    if prepare_only:
        return {'status': 'CLARIFICATION_PILOT_SOURCE_INDEXES_READY_NO_API', 'API_calls': 0,
                'documents': list(engines), 'retrieval_changed': False}
    credentials, credential_source = credentials_for_demo(config, stamp)
    review = ReviewStore(local(config['review_path']), allowed_root=ROOT, max_snapshot_bytes=4_194_304)
    implementation = (list((ROOT / 'src/finagent_pilot_sourceaware').glob('*.py'))
        + list((ROOT / 'src/finagent_query_contextual').glob('*.py'))
        + list((ROOT / 'src/finagent_source_aware').glob('*.py'))
        + list((ROOT / 'src/finagent_query_ai_v2').glob('*.py'))
        + [ROOT / 'src/finagent_pilot_clarify/understanding.py'])
    static = list((ROOT / 'static/pilot_a_v11').glob('*'))
    write(session_dir / 'registration.json', {'created_at': datetime.now(timezone.utc).isoformat(),
        'viewer_version': 'pilot-a-v11-sourceaware', 'credential_source': credential_source,
        'document_ids': config['documents'], 'loopback_only': True,
        'config_sha256': hashlib.sha256(Path(config_path).read_bytes()).hexdigest(),
        'manifest_sha256': hashlib.sha256(local(config['source_manifest']).read_bytes()).hexdigest(),
        'candidate_config_sha256': SELECTED_CONFIG_SHA256,
        'provider_policy': config['provider_policy'], 'retrieval_changed': False,
        'clarification_mode': 'AI_WITH_TASK_AWARE_SOURCE_VALIDATION_V5',
        'clarification_provider_calls': 'LIVE_SHARED_PROVIDER',
        'answer_requires_server_confirmed_question': True,
        'Gold_content_as_input': False, 'no_saved_query_results': True,
        'production_approved': False, 'quality_conclusion': 'NO_GO_M2_QUALITY',
        'visual_implementation_pins': {str(path): hashlib.sha256(path.read_bytes()).hexdigest()
                                       for path in implementation + static if path.is_file()}})
    runtime = RuntimeMonitor()
    monitored_engines = {doc: MonitoredEngine(engine, runtime) for doc, engine in engines.items()}
    app = create_app(monitored_engines, credentials, audit_path=local(config['audit_path']),
        review_store=review, policy=ServicePolicy(**config['policy']), static_root=ROOT / 'static/pilot_a_v11',
        interpreter=AIQuestionInterpreterConfirm(provider), clarification_journal_path=session_dir / 'clarifications')
    app.state.runtime = runtime

    def warm_retrieval():
        began = time.monotonic()
        runtime.warmup(owner, lambda error_type: write(session_dir / 'warmup_failure.json',
            {'error_type': error_type, 'model_state': 'FAILED', 'query_encodes': 0, 'Gemini_calls': 0}))
        write(session_dir / 'warmup_completed.json', {'state': runtime.snapshot(),
            'elapsed_seconds': time.monotonic() - began, 'query_encodes': 0, 'Gemini_calls': 0,
            'exact_frozen_model_only': True})

    app.state.retrieval_warmup = threading.Thread(target=warm_retrieval, name='frozen-retrieval-warmup', daemon=True)
    app.state.retrieval_warmup.start()
    return app, config, audit, provider


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=ROOT / 'configs/pilot_a_sourceaware.local.json')
    parser.add_argument('--prepare-only', action='store_true')
    parser.add_argument('--local-demo', action='store_true', help='use the retained local pilot access roles')
    args = parser.parse_args()
    value = create_runtime(args.config, prepare_only=args.prepare_only)
    if args.prepare_only:
        print(json.dumps(value))
        return
    app, config, audit, provider = value
    import uvicorn
    print('CANDIDATE_A_CLARIFICATION_PILOT http://127.0.0.1:8788/', flush=True)
    try:
        uvicorn.run(app, host=config['host'], port=config['port'], access_log=False, log_level='warning')
    finally:
        audit.close()
        provider.close()


if __name__ == '__main__':
    main()
