"""New isolated pair, one GPU owner and a full prospective transport budget."""
from copy import deepcopy

from finagent_pilot_source_catalog import runtime as c4
from .api import ROOT, create_app
from .engine import SourceCatalogEngineV5

RUN_ROOT = ROOT / 'runs/source_catalog_v5_20261104_a'
CONFIG, MANIFEST = c4.CONFIG, c4.MANIFEST
DOCUMENTS, ARMS = c4.DOCUMENTS, c4.ARMS
MAX_PROVIDER_ATTEMPTS = 34 * 2 * 3 * 2


def config():
    cfg = deepcopy(c4.config())
    cfg['provider_policy']['max_calls'] = MAX_PROVIDER_ATTEMPTS
    return cfg


# Copy the existing exact ownership/audit/app-construction algorithm, retaining
# one FrozenModelOwner. The frozen C4 function imports its engine inside the
# function, so a separate small factory is necessary instead of rebinding only
# a global name and inadvertently evaluating the old engine.
def create_pair(attempt_root, secret):
    import json
    from pathlib import Path
    import secrets
    from finagent_pilot.api import ServicePolicy
    from finagent_pilot.engine import CandidateAEngine
    from finagent_pilot.provider import CandidateAProvider
    from finagent_pilot.retrieval import FrozenModelOwner, resolve_path
    from finagent_pilot.reviews import ReviewStore
    from finagent_pilot_dialogue.api import create_app as create_v10
    from finagent_pilot_responsive.runtime import MonitoredEngine, RuntimeMonitor
    from finagent_query_dialogue import AIQuestionInterpreterConfirm

    attempt = Path(attempt_root).resolve()
    if attempt.parent != RUN_ROOT or attempt.name != 'live_attempt_001' or not attempt.is_dir():
        raise ValueError('expected exclusive C5 experiment attempt directory')
    cfg = config()
    manifest = json.loads(MANIFEST.read_text(encoding='utf8'))
    sources = [resolve_path(path, ROOT) for doc in DOCUMENTS
               for path in manifest['documents'][doc]['input_pins']]
    audit = c4.InferenceSourceAudit(attempt / 'source_access.jsonl',
                                    source_paths=sources, output_root=attempt)
    audit.install()
    provider = None
    try:
        provider = CandidateAProvider(secret, attempt / 'provider', cfg['provider_policy'])
        owner, monitor = FrozenModelOwner(ROOT), RuntimeMonitor()
        token = secrets.token_urlsafe(36)
        credentials = {token: {'principal_id': 'source_catalog_c5_eval', 'tenant_id': 'local',
            'document_ids': list(DOCUMENTS), 'roles': ['analyst']}}
        apps = {}
        for arm, engine_type, factory in zip(ARMS,
                (CandidateAEngine, SourceCatalogEngineV5), (create_v10, create_app)):
            branch = attempt / arm
            engines = {}
            for doc in DOCUMENTS:
                engine = engine_type(ROOT, doc, source_manifest=MANIFEST, model_owner=owner,
                    provider=provider, output_directory=branch / 'inference' / doc)
                engine.title = manifest['documents'][doc]['display_name']
                engine.retrieval.prepare_index()
                engines[doc] = MonitoredEngine(engine, monitor)
            app = factory(engines, credentials, audit_path=branch / 'audit.jsonl',
                review_store=ReviewStore(branch / 'reviews', allowed_root=ROOT,
                                         max_snapshot_bytes=4_194_304),
                policy=ServicePolicy(**cfg['policy']), static_root=ROOT / 'static/pilot_a_v10',
                interpreter=AIQuestionInterpreterConfirm(provider),
                clarification_journal_path=branch / 'clarifications')
            app.state.runtime = monitor
            apps[arm] = app
        monitor.warmup(owner)
        if monitor.snapshot()['model_state'] != 'READY':
            raise RuntimeError('frozen model warmup failed; no provider trial calls made')
        return c4.RuntimePair(apps, provider, audit, token)
    except BaseException:
        try:
            if provider is not None:
                provider.close()
        finally:
            audit.close()
        raise
