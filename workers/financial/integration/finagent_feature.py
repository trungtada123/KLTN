"""Python financial-QA feature; uses existing app logic in memory, no TCP server.

Use client.FinAgentClient when the host has a different Python/ML environment.
Questions enter the confirmed-dialogue flow so ANSWER_SCOPE is never bypassed.
"""
import asyncio
import base64
from concurrent.futures import TimeoutError as FutureTimeout
import json
import os
from pathlib import Path
import secrets
import sys
import threading
import uuid

try:
    from .portability import activate_bundle
except ImportError:
    from portability import activate_bundle

MODEL = 'gemini-3.1-flash-lite'


class OfflineProvider:
    def generate(self, *args, **kwargs):
        raise RuntimeError('Offline validation has no provider')

    def status(self):
        return {'requested_model': MODEL, 'calls_total': 0, 'max_calls': 0,
            'fatal_provider_status': 'OFFLINE_VALIDATION', 'semantic_retries': False,
            'key_rotation': False}

    def close(self):
        pass


class ResearchFeature:
    def __init__(self, app, engines, provider, runtime, root, runtime_dir, tokens, actor):
        self.app, self.engines, self.provider, self.runtime = app, engines, provider, runtime
        self.root, self.runtime_dir = root, runtime_dir
        self._token, self._closed = tokens[actor], False
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()
        self._client = self._submit(self._open_client())

    async def _open_client(self):
        import httpx
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
            base_url='http://in-process', headers={'Authorization': 'Bearer ' + self._token},
            timeout=310)

    def _submit(self, awaitable):
        future = asyncio.run_coroutine_threadsafe(awaitable, self._loop)
        try:
            return future.result(timeout=325)
        except FutureTimeout:
            future.cancel()
            raise TimeoutError('Research call timed out; do not retry answer automatically') from None

    def _request(self, method, route, body=None, *, binary=False):
        if self._closed:
            raise RuntimeError('Feature closed')
        async def invoke():
            response = await self._client.request(method, route, **({'json': body} if body is not None else {}))
            if binary:
                payload = {'content_type': response.headers.get('content-type'),
                    'base64': base64.b64encode(response.content).decode('ascii')}
            else:
                try:
                    payload = response.json()
                except ValueError:
                    payload = {'error': 'NON_JSON_INTERNAL_RESPONSE'}
            return {'http_status': response.status_code, 'payload': payload}
        return self._submit(invoke())

    @staticmethod
    def methods():
        return ('status', 'documents', 'interpret', 'resolve', 'answer', 'search',
            'highlight', 'review', 'review_event', 'pdf_info', 'page_image', 'page_geometry', 'close')

    def status(self):
        return {'http_status': 200, 'payload': {'model': MODEL,
            'runtime': self.runtime.snapshot(), 'provider': self.provider.status(),
            'integration': 'PYTHON_IN_PROCESS_ASGI_NO_NETWORK_SERVICE',
            'requires_human_review': True, 'production_verified': False}}

    def documents(self):
        return self._request('GET', '/v1/documents')

    def interpret(self, document_id, question, context_session_id=None):
        body = {'document_id': document_id, 'question': question}
        if context_session_id is not None:
            body['context_session_id'] = context_session_id
        return self._request('POST', '/v1/query/interpret', body)

    def resolve(self, document_id, session_id, expected_revision, selected_option_id=None, free_text=None):
        if (selected_option_id is None) == (free_text is None):
            raise ValueError('Choose exactly one option ID or free text')
        body = {'document_id': document_id, 'session_id': session_id,
            'expected_revision': expected_revision}
        body.update({'selected_option_id': selected_option_id} if selected_option_id is not None
                    else {'free_text': free_text})
        return self._request('POST', '/v1/query/resolve', body)

    def answer(self, document_id, session_id, expected_revision):
        return self._request('POST', '/v1/query/answer', {'document_id': document_id,
            'session_id': session_id, 'expected_revision': expected_revision})

    def search(self, document_id, query, max_results=5):
        return self._request('POST', '/v1/search', {'document_id': document_id,
            'query': query, 'max_results': max_results})

    def highlight(self, document_id, draft_id, source_id):
        return self._request('POST', '/v1/source-highlight', {'document_id': document_id,
            'draft_id': draft_id, 'source_id': source_id})

    def review(self, draft_id):
        return self._request('GET', '/v1/reviews/' + _identity(draft_id))

    def review_event(self, draft_id, expected_revision, action, comment='', corrected_text=None):
        body = {'expected_revision': expected_revision, 'action': action, 'comment': comment}
        if corrected_text is not None:
            body['corrected_text'] = corrected_text
        return self._request('POST', '/v1/reviews/' + _identity(draft_id) + '/events', body)

    def pdf_info(self, document_id):
        # Ask the existing ACL boundary before returning an operator-local path.
        result = self.documents()
        allowed = {doc['document_id'] for doc in result['payload'].get('documents', [])}
        if document_id not in allowed:
            return {'http_status': 404, 'payload': {'error': 'DOCUMENT_NOT_AVAILABLE'}}
        engine = self.engines[document_id]
        return {'http_status': 200, 'payload': {'document_id': document_id,
            'path': str(engine.document_pdf_path), 'sha256': engine.document_pdf_sha256,
            'content_type': 'application/pdf'}}

    def page_image(self, document_id, page):
        return self._request('GET', '/v1/documents/' + _identity(document_id)
            + '/pages/' + _page(page) + '/image', binary=True)

    def page_geometry(self, document_id, page):
        return self._request('GET', '/v1/documents/' + _identity(document_id)
            + '/pages/' + _page(page) + '/geometry')

    def close(self):
        if self._closed:
            return
        self._submit(self._client.aclose())
        self.provider.close()
        self._closed = True
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)
        self._loop.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def _identity(value):
    import re
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', value):
        raise ValueError('Invalid identity')
    return value


def _page(value):
    if type(value) is not int or not 1 <= value <= 10000:
        raise ValueError('Invalid PDF page')
    return str(value)


def create_feature(bundle_root, *, gemini_api_key=None, runtime_dir=None,
                   actor='analyst', warmup=True, offline=False):
    if not offline and sys.version_info[:2] != (3, 11):
        raise RuntimeError('Live research runtime requires Python 3.11; use the isolated Python client')
    root = activate_bundle(bundle_root)
    if actor not in ('analyst', 'reviewer'):
        raise ValueError('This demo has analyst/reviewer profiles; map host identities explicitly')
    runtime_dir = Path(runtime_dir).resolve() if runtime_dir else (
        root / '.runtime_cache/handoff' / uuid.uuid4().hex)
    if not runtime_dir.is_relative_to(root) or runtime_dir == root:
        raise ValueError('Runtime must stay inside the extracted research workspace')
    runtime_dir.mkdir(parents=True, exist_ok=True)
    from finagent_pilot.retrieval import FrozenModelOwner
    from finagent_pilot.api import ServicePolicy
    from finagent_pilot.reviews import ReviewStore
    from finagent_pilot_flash31_runtime.engine import Flash31ScopeEngine
    from finagent_pilot_flash31_runtime.model import CandidateAProvider, AIQuestionInterpreterConfirm
    from finagent_pilot_flash31_runtime.api import create_app
    from finagent_pilot_responsive.runtime import MonitoredEngine, RuntimeMonitor
    manifest_path = root / 'configs/pilot_source_manifest.json'
    manifest = json.loads(manifest_path.read_text(encoding='utf8'))
    documents = list(manifest['documents'])
    tokens = {role: secrets.token_urlsafe(32) for role in ('analyst', 'reviewer')}
    credentials = {tokens[role]: {'principal_id': 'handoff_' + role, 'tenant_id': 'handoff_local',
        'document_ids': documents, 'roles': [role]} for role in tokens}
    cfg = json.loads((root / 'configs/pilot_a_dialogue.local.json').read_text(encoding='utf8'))
    policy = {**cfg['provider_policy'], 'model': MODEL}
    if offline:
        provider = OfflineProvider()
    else:
        key = gemini_api_key or os.environ.get('GEMINI_API_KEY')
        if not key:
            raise ValueError('GEMINI_API_KEY must be supplied by the host backend')
        provider = CandidateAProvider(key, runtime_dir / 'provider', policy)
    owner, monitor = FrozenModelOwner(root), RuntimeMonitor()
    engines = {}
    try:
        for document_id in documents:
            engine = Flash31ScopeEngine(root, document_id, source_manifest=manifest_path,
                provider=provider, model_owner=owner, output_directory=runtime_dir / 'inference' / document_id)
            if warmup and not offline:
                engine.retrieval.prepare_index()
            engines[document_id] = MonitoredEngine(engine, monitor)
        app = create_app(engines, credentials, policy=ServicePolicy(**cfg['policy']),
            review_store=ReviewStore(runtime_dir / 'reviews', allowed_root=root, max_snapshot_bytes=4_194_304),
            audit_path=runtime_dir / 'audit.jsonl',
            interpreter=AIQuestionInterpreterConfirm(provider),
            clarification_journal_path=runtime_dir / 'clarifications')
        app.state.runtime = monitor
        if warmup and not offline:
            monitor.warmup(owner)
            if monitor.snapshot()['model_state'] != 'READY':
                raise RuntimeError('BGE warmup did not reach READY; verify the pinned snapshot and runtime')
        return ResearchFeature(app, engines, provider, monitor, root, runtime_dir, tokens, actor)
    except BaseException:
        provider.close()
        raise
