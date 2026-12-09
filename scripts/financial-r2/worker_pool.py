"""Opt-in shared Gemini credentials for the isolated, unchanged R2 worker.

The shared pool counts physical HTTP attempts. The sealed research transport
continues to journal logical generations and the final provider response. Every
physical request additionally gets a private, redacted pool receipt.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json as jsonlib
import math
import os
import runpy
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4


def _redact(value, secrets):
    if isinstance(value, str):
        for secret in secrets:
            if secret:
                value = value.replace(secret, "[REDACTED_SECRET]")
        return value
    if isinstance(value, dict):
        return {_redact(str(key), secrets): _redact(item, secrets) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact(item, secrets) for item in value]
    return value


def _private_json(path, value):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        jsonlib.dump(value, stream, ensure_ascii=False, allow_nan=False)


class PooledSession:
    """A requests-compatible, bounded HTTP adapter; never changes a model/body."""

    def __init__(
        self,
        session,
        pool,
        credentials,
        record_dir,
        *,
        call_limit=100,
        request_timeout=18,
        service_mode=False,
        clock=time.monotonic,
        sleep=time.sleep,
    ):
        self.session, self.pool = session, pool
        self.secrets = tuple(item.key for item in credentials)
        self.records = Path(record_dir)
        self.records.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.call_limit = int(call_limit) if call_limit is not None else None
        self.request_timeout = float(request_timeout)
        self.service_mode = service_mode
        self.clock = clock
        self.sleep = sleep
        self.input_token_estimate = None
        self.trust_env = False

    def close(self):
        self.session.close()

    @staticmethod
    def _unavailable(retry_after=0):
        import requests

        response = requests.Response()
        response.status_code = 429
        response.encoding = "utf-8"
        response._content = jsonlib.dumps(
            {
                "error": {
                    "code": 429,
                    "status": "RESOURCE_EXHAUSTED",
                    "message": "Configured Gemini credentials are temporarily unavailable.",
                }
            }
        ).encode("utf-8")
        if retry_after:
            response.headers["Retry-After"] = str(max(1, int(retry_after)))
        return response

    def post(self, url, *, headers=None, json=None, timeout=None, **kwargs):
        import requests

        parsed = urlsplit(url)
        prefix = "/v1beta/models/"
        suffix = ":generateContent"
        if (
            parsed.scheme != "https"
            or parsed.netloc != "generativelanguage.googleapis.com"
            or parsed.query
            or parsed.fragment
            or not parsed.path.startswith(prefix)
            or not parsed.path.endswith(suffix)
        ):
            raise requests.RequestException("Unexpected Gemini endpoint")
        model = parsed.path[len(prefix) : -len(suffix)]
        if not model or "/" in model:
            raise requests.RequestException("Unexpected Gemini model")
        # The frozen experiment passes its *process lifetime* remaining time.
        # A persistent service instead uses the real host turn deadline below;
        # retaining the old timeout would reduce every request to 1 ms after
        # the experiment's 90-minute lifetime, even with healthy credentials.
        seconds = (
            self.request_timeout
            if self.service_mode
            else min(self.request_timeout, float(timeout or self.request_timeout))
        )
        deadline_file = os.environ.get("FINAGENT_GEMINI_POOL_DEADLINE_FILE", "")
        if self.service_mode and not deadline_file:
            raise requests.Timeout("Gemini service turn deadline is required")
        if deadline_file:
            try:
                path = Path(deadline_file)
                if path.exists():
                    if not path.is_absolute() or path.is_symlink() or path.stat().st_size > 4096:
                        raise ValueError
                    marker = jsonlib.loads(path.read_text(encoding="utf-8"))
                    end = marker["deadline_epoch"]
                    if type(end) not in (int, float) or not math.isfinite(end):
                        raise ValueError
                    seconds = min(seconds, end - time.time())
                elif self.service_mode:
                    raise ValueError
            except (OSError, ValueError, KeyError, TypeError):
                raise requests.Timeout("Gemini request deadline unavailable") from None
        deadline = self.clock() + max(0, seconds)
        attempts = self.pool.attempts()
        last_response = None
        attempt = 0
        request_hash = hashlib.sha256(
            jsonlib.dumps(json, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8"
            )
        ).hexdigest()
        # Conservative byte estimate; actual prompt usage is reconciled by pool.finish.
        estimated_tokens = self.input_token_estimate
        if type(estimated_tokens) is not int or estimated_tokens <= 0:
            estimated_tokens = max(1, len(jsonlib.dumps(json, ensure_ascii=False).encode("utf-8")))
        while True:
            remaining = deadline - self.clock()
            if remaining <= 0:
                if last_response is not None:
                    return last_response
                raise requests.Timeout("Gemini generation deadline exhausted")
            if (
                self.call_limit is not None
                and len(list(self.records.glob("*.json"))) >= self.call_limit
            ):
                return last_response if last_response is not None else self._unavailable()
            try:
                lease = attempts.acquire(
                    self.pool,
                    model=model,
                    workload="financial",
                    estimated_tokens=estimated_tokens,
                    lease_seconds=remaining + 1,
                )
            except self.pool.unavailable_type as error:
                if last_response is not None:
                    return last_response
                if attempt:
                    raise requests.Timeout("Gemini transport unavailable within deadline") from None
                return self._unavailable(error.retry_after_seconds)
            attempt += 1
            receipt = {
                "credential_alias": lease.alias,
                "model": model,
                "request_sha256": request_hash,
                "attempt": attempt,
                "started_epoch": time.time(),
                "http_status": None,
            }
            finished = False
            try:
                self.session.trust_env = False
                outgoing = {
                    name: value
                    for name, value in (headers or {}).items()
                    if name.casefold() != "x-goog-api-key"
                }
                outgoing["x-goog-api-key"] = lease.key
                remaining = deadline - self.clock()
                if remaining <= 0:
                    raise requests.Timeout("Gemini generation deadline exhausted")
                response = self.session.post(
                    url, headers=outgoing, json=json, timeout=remaining, **kwargs
                )
                try:
                    payload = response.json()
                except (ValueError, TypeError):
                    payload = None
                receipt.update(
                    http_status=response.status_code,
                    provider_response=_redact(payload, self.secrets),
                )
                outcome = self.pool.finish(
                    lease,
                    status_code=response.status_code,
                    headers=dict(response.headers),
                    error_payload=payload,
                )
                finished = True
                receipt["outcome"] = outcome.reason
                if response.status_code == 200:
                    return response
                last_response = response
            except requests.RequestException as error:
                receipt["error_type"] = type(error).__name__
                outcome = self.pool.finish(lease, status_code=None)
                finished = True
                receipt["outcome"] = outcome.reason
                last_response = None
            finally:
                if not finished:
                    self.pool.finish(lease, status_code=None)
                receipt["completed_epoch"] = time.time()
                _private_json(
                    self.records / (uuid4().hex + ".json"),
                    _redact(receipt, self.secrets),
                )
            # Credential failures skip straight to the next eligible slot.
            # Provider failures get at most one backoff retry.
            retry_delay = attempts.retry_delay(lease, outcome)
            if retry_delay is None:
                if last_response is not None:
                    return last_response
                raise requests.Timeout("Gemini transport unavailable within deadline") from None
            if retry_delay:
                if retry_delay >= deadline - self.clock():
                    if last_response is not None:
                        return last_response
                    raise requests.Timeout("Gemini generation deadline exhausted") from None
                self.sleep(retry_delay)


def install_pool(transport_module, pool_module, config, state_path, *, service_mode=False):
    """Install only inside the disposable worker process, before factory imports."""
    credentials = pool_module.parse_credentials(config)
    pool = pool_module.CredentialPool(credentials, state_path)
    # Keep the session adapter independent of module import names/runpy details.
    pool.unavailable_type = pool_module.PoolUnavailable
    base = transport_module.PersistentGeminiTransport

    class PooledTransport(base):
        def __init__(self, api_key, output, policy=None, *args, session=None, **kwargs):
            import requests

            sealed = {
                **(policy or {}),
                "credential_pool": "shared_project_v1",
                "persistent_service": service_mode,
                "max_attempts": 1,
            }
            delegate = session or requests.Session()
            adapter = PooledSession(
                delegate,
                pool,
                credentials,
                Path(output) / "pool_attempts",
                # Persistent project/model budgets live in the shared SQLite
                # ledger. A worker lifetime counter would silently kill chat
                # after 100 calls regardless of the actual rolling quota.
                call_limit=None if service_mode else sealed.get("max_calls", 100),
                service_mode=service_mode,
                request_timeout=min(
                    18,
                    float(os.environ.get("FINAGENT_INTERACTIVE_PROVIDER_TIMEOUT", "18")),
                    float(os.environ.get("FINAGENT_GEMINI_POOL_TIMEOUT", "24")),
                ),
            )
            super().__init__(api_key, output, sealed, *args, session=adapter, **kwargs)

        def _redact(self, value):
            return _redact(value, (*[item.key for item in credentials], self.key))

        def _reconcile_receipts(self):
            super()._reconcile_receipts()
            # Historical per-key HTTP failures cannot poison all credentials.
            # Actual model-version confounds retain the original fail-closed rule.
            if self.state["fatal_provider_status"] != "MODEL_CONFOUND":
                self.state["fatal_provider_status"] = None
            self.state["cooldown_until_epoch"] = 0

        def _admit(self, estimate):
            now = self._now()
            if self.state["fatal_provider_status"] == "MODEL_CONFOUND":
                raise transport_module.FatalModelConfound("Persisted model confound")
            if not service_mode:
                if now >= self.state["deadline_epoch"]:
                    raise transport_module.BudgetStop("PERSISTED_DEADLINE_EXHAUSTED")
                if self.state["calls_total"] >= self.policy["max_calls"]:
                    raise transport_module.BudgetStop("GLOBAL_HTTP_CALL_CAP_EXHAUSTED")
            self.session.input_token_estimate = estimate
            return now

        def _finish_receipt(self, folder, intent, receipt):
            if receipt.get("http_status") == 200:
                return super()._finish_receipt(folder, intent, receipt)
            return self._terminal(
                folder,
                intent,
                status="API_FAILURE",
                receipt=receipt,
                error_type=receipt.get("error_type") or "PooledHTTPFailure",
                error_message="Gemini generation unavailable",
            )

        def _load_terminal(self, folder, intent):
            value = jsonlib.loads((folder / "terminal.json").read_text(encoding="utf-8"))
            pin = self.state["terminal_sha256"].get(intent["record_id"])
            if pin is not None or value.get("terminal_status") != "API_FAILURE":
                return super()._load_terminal(folder, intent)
            # Recover the same terminal-write/state-snapshot crash gap supported
            # by the original transport, using this adapter's request-local
            # error contract. Never issue a replacement HTTP request.
            starts = sorted(folder.glob("attempt_*_started.json"))
            if not starts:
                raise ValueError("Unsealed pooled terminal has no durable start")
            response = starts[-1].with_name(starts[-1].name.replace("_started", "_response"))
            receipt = jsonlib.loads(response.read_text(encoding="utf-8"))
            if receipt.get("http_status") == 200:
                return super()._load_terminal(folder, intent)
            expected = self._terminal_value(
                folder,
                intent,
                status="API_FAILURE",
                receipt=receipt,
                error_type=receipt.get("error_type") or "PooledHTTPFailure",
                error_message="Gemini generation unavailable",
                completed_epoch=value.get("completed_epoch"),
            )
            if value != expected:
                raise ValueError("Unsealed pooled terminal differs from durable response")
            self.state["terminal_sha256"][intent["record_id"]] = hashlib.sha256(
                (folder / "terminal.json").read_bytes()
            ).hexdigest()
            self._snapshot()
            return value

    transport_module.PersistentGeminiTransport = PooledTransport
    return pool


def install_provider_status(provider_class):
    """Expose opt-in pool accounting without changing frozen provider sources."""
    if getattr(provider_class, "_finagent_pool_status_installed", False):
        return
    original = provider_class.status

    def status(self):
        result = original(self)
        session = getattr(getattr(self, "transport", None), "session", None)
        if not isinstance(session, PooledSession):
            return result
        status = {
            **result,
            "key_rotation": True,
            "credential_pool": "shared_project_v1",
            "physical_http_attempts": len(list(session.records.glob("*.json"))),
        }
        if session.service_mode:
            status["budget_scope"] = "host_turn_and_persistent_project_model_quota"
        return status

    provider_class.status = status
    provider_class._finagent_pool_status_installed = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--original-worker", type=Path, required=True)
    parser.add_argument("--dense-shadow", type=Path)
    args, forwarded = parser.parse_known_args()
    if not forwarded:
        raise ValueError("Worker protocol entrypoint is missing")
    worker = Path(forwarded[0]).resolve()
    bundle = worker.parent.parent
    if worker != bundle / "integration/worker.py" or not worker.is_file():
        raise ValueError("Worker protocol entrypoint is invalid")
    if args.dense_shadow and os.environ.get("BCTC_R2_QDRANT_MODE", "").strip():
        sys.path.insert(0, str(args.dense_shadow.resolve(strict=True).parent))
        shadow = runpy.run_path(str(args.dense_shadow))
        shadow["install_from_environment"](bundle)
    config = os.environ.get("FINAGENT_GEMINI_POOL_CONFIG", "")
    if config:
        module_path = Path(os.environ["FINAGENT_GEMINI_POOL_MODULE"])
        spec = importlib.util.spec_from_file_location("_finagent_shared_gemini_pool", module_path)
        if spec is None or spec.loader is None:
            raise ValueError("Shared pool module is unavailable")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        sys.path.insert(0, str(bundle))
        from integration.portability import activate_bundle

        activate_bundle(bundle)
        import citation_transport_v1

        install_pool(
            citation_transport_v1,
            module,
            config,
            os.environ["FINAGENT_GEMINI_POOL_STATE"],
            service_mode=os.environ.get("FINAGENT_GEMINI_POOL_SERVICE_MODE") == "true",
        )
        from finagent_pilot_flash31_runtime.model import CandidateAProvider

        install_provider_status(CandidateAProvider)
        if os.environ.get("FINAGENT_GEMINI_POOL_SERVICE_MODE") == "true":
            # Repo-owned source-label adapter; the sealed R2 files stay intact.
            spec = importlib.util.spec_from_file_location(
                "_finagent_service_source_labels", Path(__file__).with_name("source_labels.py"),
            )
            if spec is None or spec.loader is None:
                raise ValueError("Source-label service adapter is unavailable")
            labels = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(labels)
            labels.install_source_label_aliases()
            spec = importlib.util.spec_from_file_location(
                "_finagent_service_disclosure_intent",
                Path(__file__).with_name("disclosure_intent.py"),
            )
            if spec is None or spec.loader is None:
                raise ValueError("Disclosure service adapter is unavailable")
            disclosure = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(disclosure)
            disclosure.install_disclosure_intent(args.original_worker.parent)
            marker = Path(os.environ["FINAGENT_GEMINI_POOL_DEADLINE_FILE"])
            if not marker.is_absolute() or marker.parent.is_symlink():
                raise ValueError("Service adapter receipt directory is invalid")
            _private_json(marker.parent / "service-adapters.json", {
                "budget_scope": "host_turn_and_persistent_project_model_quota",
                "sealed_research_files_modified": False,
                "source_label_version": labels.VERSION,
                "disclosure_version": disclosure.VERSION,
                "source_hashes": {
                    name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
                    for name in ("worker_pool.py", "source_labels.py", "disclosure_intent.py")
                },
            })
    sys.argv = [str(args.original_worker), *forwarded]
    runpy.run_path(str(args.original_worker), run_name="__main__")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:  # noqa: BLE001 -- never print credential-bearing tracebacks
        print(
            "Financial credential wrapper failed (" + type(error).__name__ + ")",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
