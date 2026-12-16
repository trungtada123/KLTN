"""Bounded single-writer Gemini transport for the fixed Candidate A contract."""
from __future__ import annotations

from copy import deepcopy
import os
from pathlib import Path
import threading

from .retrieval import canonical_hash

MODEL = 'gemini-3.5-flash-lite'

def resolve_secret(project_root):
    value = os.environ.get('GEMINI_API_KEY')
    if not value:
        from dotenv import dotenv_values
        value = dotenv_values(Path(project_root) / 'finagent_final/.env').get('GEMINI_API_KEY')
    if not isinstance(value, str) or not value.strip():
        raise ValueError('GEMINI_API_KEY is not configured in environment or private .env')
    return value.strip()

class CandidateAProvider:
    """No model fallback, key rotation, semantic retry, JSON repair or answer cache.

    Each user question has a unique record ID and durable transport receipt.
    Repeated explicit questions are new requests; the transport never reuses an
    earlier question's answer as if it were a new generation.
    """
    def __init__(self, secret, output, policy, *, session=None):
        from citation_transport_v1 import PersistentGeminiTransport
        import requests
        expected = {'model': MODEL, 'min_interval_seconds': 6.5,
            'requests_per_60_seconds': 10, 'input_tokens_per_60_seconds': 180000,
            'max_attempts': 2, 'request_timeout_seconds': 120}
        if any(policy.get(k) != v for k, v in expected.items()):
            raise ValueError('Candidate A provider transport policy changed')
        self.policy = {**deepcopy(policy), 'external_discovery_call_reservation': 0}
        self.session = session or requests.Session()
        self.session.trust_env = False
        self.transport = PersistentGeminiTransport(secret, output, self.policy, session=self.session)
        self.output = Path(output).resolve()
        self._lock = threading.RLock()

    def generate(self, body, record_id, input_token_estimate):
        if body.get('generationConfig', {}).get('temperature') != 0 or body.get('generationConfig', {}).get('maxOutputTokens') != 2048:
            raise ValueError('Candidate A generation parameters changed')
        with self._lock:
            directory = self.output / 'records' / record_id
            if directory.exists():
                raise ValueError('request ID already submitted; reconcile existing receipt before any retry')
            result = self.transport.load_or_run(body, record_id, input_token_estimate)
            if result.get('request_sha256') != canonical_hash(body):
                raise ValueError('transport body identity differs')
            return result

    def status(self):
        with self._lock:
            state = self.transport.snapshot()
            return {'requested_model': MODEL, 'calls_total': state.get('calls_total'),
                'max_calls': self.policy['max_calls'], 'deadline_epoch': state.get('deadline_epoch'),
                'cooldown_until_epoch': state.get('cooldown_until_epoch'),
                'fatal_provider_status': state.get('fatal_provider_status'),
                'semantic_retries': False, 'key_rotation': False}

    def close(self):
        self.session.close()
