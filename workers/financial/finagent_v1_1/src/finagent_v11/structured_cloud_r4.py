"""Bounded structured proposals for the R4 experiment, never arbitrary tools."""

import asyncio
import hashlib
import json
import time

import httpx

from .cloud_intent import GeminiIntentTransport, _retry_after, _retry_details
from .storage import write_json


def canonical_hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def linker_wire_schema(schema):
    """Provider grammar projection only; callers still validate the full schema."""
    if isinstance(schema, list):
        return [linker_wire_schema(value) for value in schema]
    if isinstance(schema, dict):
        return {key: linker_wire_schema(value) for key, value in schema.items()
                if key not in {"minLength", "maxLength", "minItems", "maxItems"}}
    return schema


class StructuredCloudR4(GeminiIntentTransport):
    """Reuse transport timing/redaction; pin each stage's own prompt and schema.

    Only successful byte-identical requests are reused inside this new run.
    Failed calls are not repaired using Gold or retried by changing the prompt.
    """

    def __init__(self, api_key, *, model, receipt_directory, max_network_calls=600,
                 min_interval_seconds=3.0, max_attempts=2, **kwargs):
        if type(max_network_calls) is not int or not 1 <= max_network_calls <= 600:
            raise ValueError("R4 network budget outside 1..600")
        super().__init__(api_key, model=model, receipt_directory=receipt_directory,
                         max_calls=100, min_interval_seconds=min_interval_seconds,
                         max_attempts=max_attempts, **kwargs)
        self.max_calls = max_network_calls
        self.cache = {}
        self.cache_hits = 0

    def propose(self, *, stage, system_prompt, user_prompt, response_schema):
        if stage not in {"intent", "metric_link", "narrative", "synthetic_probe"}:
            raise ValueError("unregistered R4 proposal stage")
        if (not isinstance(system_prompt, str) or not system_prompt.strip()
                or len(system_prompt) > 30000 or not isinstance(user_prompt, str)
                or not user_prompt.strip() or len(user_prompt) > 300000
                or not isinstance(response_schema, dict)):
            raise ValueError("structured proposal exceeds input budget")
        request = {"stage": stage, "model": self.model, "system_prompt": system_prompt,
                   "user_prompt": user_prompt, "response_schema": response_schema,
                   "temperature": 0, "max_output_tokens": 8192}
        fingerprint = canonical_hash(request)
        wire_schema = linker_wire_schema(response_schema) if stage == "metric_link" else response_schema
        self.requests += 1
        index, started = self.requests, self.clock()
        receipt = {"request_index": index, "stage": stage, "requested_model": self.model,
                   "request_sha256": fingerprint, "system_prompt_sha256": canonical_hash(system_prompt),
                   "schema_sha256": canonical_hash(response_schema),
                   "application_schema_sha256": canonical_hash(response_schema),
                   "wire_schema_sha256": canonical_hash(wire_schema),
                   "wire_schema_policy": "LINKER_PROVIDER_SIZE_CONSTRAINT_PROJECTION_FULL_LOCAL_VALIDATION",
                   "user_prompt_sha256": canonical_hash(user_prompt),
                   "classification": "R4_SOURCE_GROUNDED_PROPOSAL_NOT_GOLD_NOT_VERIFIED_SEMANTICS",
                   "temperature": 0, "max_output_tokens": 8192, "network_attempt_count": 0,
                   "secret_persisted": False, "status": "TRANSPORT_FAILED"}
        deadline = started + self.max_wall
        body = {"systemInstruction": {"parts": [{"text": system_prompt}]},
                "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
                "generationConfig": {"temperature": 0, "maxOutputTokens": 8192,
                                     "responseFormat": {"text": {"mimeType": "APPLICATION_JSON",
                                                                  "schema": wire_schema}}}}
        try:
            if fingerprint in self.cache:
                self.cache_hits += 1
                receipt.update(status="EXACT_REQUEST_CACHE_HIT", cache_source=self.cache[fingerprint][1])
                return self.cache[fingerprint][0]
            if self.circuit_open or self.calls >= self.max_calls:
                raise ValueError("R4_CIRCUIT_OR_NETWORK_BUDGET_EXHAUSTED")
            delay = 0
            for attempt in range(1, self.max_attempts + 1):
                pacing = max(0, self.last_call_started + self.min_interval - self.clock()) if self.last_call_started is not None else 0
                if not self._pause(max(delay, pacing), deadline) or self.calls >= self.max_calls:
                    raise ValueError("R4_REQUEST_WALL_OR_NETWORK_BUDGET_EXHAUSTED")
                call = {"request_index": index, "stage": stage, "attempt": attempt,
                        "request_sha256": fingerprint, "requested_model": self.model,
                        "network_attempt_started": False}
                before, retryable = self.clock(), False
                try:
                    remaining = deadline - self.clock()
                    response = asyncio.run(asyncio.wait_for(self._post(body, call, remaining), timeout=remaining))
                    status = response.status_code
                    call["http_status"] = status
                    if self.clock() >= deadline:
                        raise TimeoutError("R4 response after wall budget")
                    try:
                        payload = response.json()
                    except ValueError:
                        payload = None
                    if status != 200:
                        call["provider_error_response"] = self._redact(payload)
                        retry_info, daily = _retry_details(payload)
                        delay = max(2 ** (attempt - 1), retry_info,
                                    _retry_after(response.headers.get("retry-after"), self.wall_clock()) or 0)
                        self.consecutive_429 = self.consecutive_429 + 1 if status == 429 else 0
                        if status in {400, 401, 403, 404} or daily or self.consecutive_429 >= 3:
                            self.circuit_open = True
                            self.circuit_reason = "CONTRACT_AUTH_MODEL_OR_QUOTA_FAILURE"
                        retryable = (status == 429 or 500 <= status <= 599) and not self.circuit_open
                        call["status"] = "HTTP_FAILURE"
                    else:
                        self.consecutive_429 = 0
                        if not isinstance(payload, dict):
                            raise ValueError("invalid provider JSON")
                        call["provider_response"] = self._redact(payload)
                        call["actual_model_version"] = self._redact(payload.get("modelVersion"))
                        if not isinstance(call["actual_model_version"], str) or not call["actual_model_version"].strip():
                            raise ValueError("provider did not report actual model version")
                        call["usage"] = self._redact(payload.get("usageMetadata"))
                        candidates = payload.get("candidates")
                        if (not isinstance(candidates, list) or len(candidates) != 1
                                or not isinstance(candidates[0], dict) or candidates[0].get("finishReason") != "STOP"):
                            raise ValueError("incomplete or multiple provider candidates")
                        content = candidates[0].get("content", {})
                        parts = content.get("parts", []) if isinstance(content, dict) else None
                        if (not isinstance(parts, list) or any(not isinstance(p, dict)
                                or ("text" in p and not isinstance(p["text"], str)) for p in parts)):
                            raise ValueError("invalid provider content")
                        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
                        if not text or len(text) > 60000:
                            raise ValueError("empty or oversized structured response")
                        call["status"] = "COMPLETE_PENDING_VALIDATION"
                        receipt.update(status="COMPLETE_PENDING_VALIDATION", actual_model_version=call["actual_model_version"])
                        self.cache[fingerprint] = (text, index)
                        return text
                except (httpx.TimeoutException, TimeoutError) as error:
                    retryable, delay = self.clock() < deadline, 2 ** (attempt - 1)
                    call.update(error_type=type(error).__name__, status="TIMEOUT")
                except (httpx.HTTPError, ValueError, TypeError, KeyError) as error:
                    call.update(error_type=type(error).__name__, status="INVALID_RESPONSE")
                finally:
                    call.update(latency_seconds=self.clock() - before, retryable=retryable)
                    if call.get("network_attempt_started"):
                        receipt["network_attempt_count"] += 1
                        write_json(self.directory / f"call_{call['call_index']:04d}.json", call)
                if not retryable or attempt == self.max_attempts:
                    raise ValueError("R4_STRUCTURED_TRANSPORT_FAILED_NO_FALLBACK")
            raise ValueError("R4_STRUCTURED_TRANSPORT_FAILED_NO_FALLBACK")
        finally:
            receipt.update(latency_seconds=self.clock() - started, network_calls_total=self.calls,
                           circuit_open=self.circuit_open)
            write_json(self.directory / f"request_{index:04d}.json", receipt)
