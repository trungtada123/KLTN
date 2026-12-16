"""In-process paired runtime. It deliberately does not start a listener."""
from dataclasses import dataclass
import json
from pathlib import Path
import secrets

from finagent_pilot.api import ServicePolicy
from finagent_pilot.audit import PilotSourceAudit
from finagent_pilot.engine import CandidateAEngine
from finagent_pilot.provider import CandidateAProvider
from finagent_pilot.retrieval import FrozenModelOwner, resolve_path
from finagent_pilot.reviews import ReviewStore
from finagent_pilot_dialogue.api import create_app as create_v10
from finagent_pilot_responsive.runtime import MonitoredEngine, RuntimeMonitor
from finagent_query_dialogue import AIQuestionInterpreterConfirm

from .api import ROOT, create_app as create_statement


CONFIG = ROOT / 'configs/pilot_a_dialogue.local.json'
MANIFEST = ROOT / 'configs/pilot_source_manifest.json'
DOCUMENTS = ('sawaco_dev', 'acb_dev2', 'hpg_dev3')
ARMS = ('v10_control', 'statement_candidate')
RUN_ROOT = ROOT / 'runs/source_catalog_v4_20261103_d'


def config():
    data = json.loads(CONFIG.read_text(encoding='utf8'))
    if (data.get('host'), data.get('port'), data.get('shadow_only'), tuple(data.get('documents', ()))) != (
            '127.0.0.1', 8788, True, DOCUMENTS):
        raise ValueError('unrecognized V10 source service configuration')
    if resolve_path(data['source_manifest'], ROOT) != MANIFEST:
        raise ValueError('unrecognized source registration')
    return data


class InferenceSourceAudit(PilotSourceAudit):
    """Keep authored expectations sealed until both branches are locked."""

    @staticmethod
    def always_forbidden(path):
        return path.name.casefold() == 'source_expectations.jsonl' or PilotSourceAudit.always_forbidden(path)


@dataclass
class RuntimePair:
    apps: dict
    provider: CandidateAProvider
    audit: PilotSourceAudit
    access_token: str

    def close(self):
        try:
            self.provider.close()
        finally:
            self.audit.close()


def create_pair(attempt_root, secret):
    """Use one pinned model owner and separate audit/review/request directories."""
    from finagent_pilot_source_catalog.engine import SourceCatalogEngine as StatementEngine

    attempt = Path(attempt_root).resolve()
    if attempt.parent != RUN_ROOT or attempt.name != 'live_attempt_001' or not attempt.is_dir():
        raise ValueError('expected the exclusive integrated experiment attempt directory')
    cfg = config()
    manifest = json.loads(MANIFEST.read_text(encoding='utf8'))
    sources = [resolve_path(path, ROOT) for doc in DOCUMENTS
               for path in manifest['documents'][doc]['input_pins']]
    audit = InferenceSourceAudit(attempt / 'source_access.jsonl', source_paths=sources, output_root=attempt)
    audit.install()
    provider = None
    try:
        provider = CandidateAProvider(secret, attempt / 'provider', cfg['provider_policy'])
        owner = FrozenModelOwner(ROOT)
        monitor = RuntimeMonitor()
        token = secrets.token_urlsafe(36)
        credentials = {token: {'principal_id': 'statement_eval', 'tenant_id': 'local',
                               'document_ids': list(DOCUMENTS), 'roles': ['analyst']}}
        apps = {}
        for arm, engine_type, app_factory in zip(ARMS, (CandidateAEngine, StatementEngine), (create_v10, create_statement)):
            root = attempt / arm
            engines = {}
            for doc in DOCUMENTS:
                engine = engine_type(ROOT, doc, source_manifest=MANIFEST, model_owner=owner,
                                     provider=provider, output_directory=root / 'inference' / doc)
                engine.title = manifest['documents'][doc]['display_name']
                engine.retrieval.prepare_index()
                engines[doc] = MonitoredEngine(engine, monitor)
            app = app_factory(engines, credentials, audit_path=root / 'audit.jsonl',
                              review_store=ReviewStore(root / 'reviews', allowed_root=ROOT,
                                                       max_snapshot_bytes=4_194_304),
                              policy=ServicePolicy(**cfg['policy']), static_root=ROOT / 'static/pilot_a_v10',
                              interpreter=AIQuestionInterpreterConfirm(provider),
                              clarification_journal_path=root / 'clarifications')
            app.state.runtime = monitor
            apps[arm] = app
        monitor.warmup(owner)
        if monitor.snapshot()['model_state'] != 'READY':
            raise RuntimeError('frozen model warmup failed; no trial calls made')
        return RuntimePair(apps, provider, audit, token)
    except BaseException:
        try:
            if provider is not None:
                provider.close()
        finally:
            audit.close()
        raise
