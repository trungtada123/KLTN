"""Opt-in intent transport with bounded pacing, transient retries and receipts."""

import asyncio
import copy
from email.utils import parsedate_to_datetime
import hashlib
import json
import math
from pathlib import Path
import re
import time

import httpx

from .intent_provider import INTENT_JSON_SCHEMA, SYSTEM_PROMPT
from .storage import write_json


def _duration_seconds(value):
    if isinstance(value, str) and re.fullmatch(r"\d+(?:\.\d+)?s", value):
        result = float(value[:-1])
    elif isinstance(value, dict):
        try:
            seconds, nanos = float(value.get("seconds", 0)), float(value.get("nanos", 0))
        except (TypeError, ValueError):
            return None
        if not 0 <= nanos < 1_000_000_000 or seconds < 0:
            return None
        result = seconds + nanos / 1_000_000_000
    else:
        return None
    return result if math.isfinite(result) and result >= 0 else None


def _retry_after(value, now):
    if not isinstance(value, str):
        return None
    try:
        result = float(value)
    except ValueError:
        try:
            result = max(0, parsedate_to_datetime(value).timestamp() - now)
        except (TypeError, ValueError, OverflowError):
            return None
    return result if math.isfinite(result) and result >= 0 else None


def _retry_details(payload):
    error = payload.get("error", {}) if isinstance(payload, dict) else {}
    details = error.get("details", []) if isinstance(error, dict) else []
    delays, daily_ids = [], []
    for detail in details if isinstance(details, list) else []:
        if not isinstance(detail, dict):
            continue
        if detail.get("@type") == "type.googleapis.com/google.rpc.RetryInfo":
            delay = _duration_seconds(detail.get("retryDelay"))
            if delay is not None:
                delays.append(delay)
        elif detail.get("@type") == "type.googleapis.com/google.rpc.QuotaFailure":
            violations = detail.get("violations", [])
            for violation in violations if isinstance(violations, list) else []:
                quota_id = violation.get("quotaId") if isinstance(violation, dict) else None
                if isinstance(quota_id, str) and re.search(r"per[-_]?day|daily", quota_id, re.I):
                    daily_ids.append(quota_id)
    return max(delays, default=0), sorted(set(daily_ids))


class GeminiIntentTransport:
    """Constructed only by explicit cloud opt-in; never selects another model."""

    def __init__(self, api_key, *, model, receipt_directory, max_calls=100,
                 timeout_seconds=30, min_interval_seconds=6.5, max_attempts=2,
                 max_wall_seconds=90, clock=None, sleeper=None, wall_clock=None,
                 client_factory=None):
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError("Gemini secret missing")
        if not isinstance(model, str) or not re.fullmatch(r"gemini-[A-Za-z0-9_.-]+", model):
            raise ValueError("model must be explicitly pinned")
        if type(max_calls) is not int or not 1 <= max_calls <= 100:
            raise ValueError("cloud call budget outside 1..100")
        if type(max_attempts) is not int or not 1 <= max_attempts <= 2:
            raise ValueError("transport attempts must be 1 or 2")
        for value, low, high in ((timeout_seconds, 0, 90), (min_interval_seconds, -1, 60), (max_wall_seconds, 0, 90)):
            if type(value) not in (int, float) or not math.isfinite(value) or not low < value <= high:
                raise ValueError("invalid finite transport timing budget")
        if min_interval_seconds < 0:
            raise ValueError("minimum interval cannot be negative")
        self.key, self.model = api_key.strip(), model
        self.directory = Path(receipt_directory)
        self.directory.mkdir(parents=True, exist_ok=False)
        self.max_calls, self.timeout = max_calls, timeout_seconds
        self.min_interval, self.max_attempts, self.max_wall = min_interval_seconds, max_attempts, max_wall_seconds
        self.clock, self.sleep = clock or time.monotonic, sleeper or time.sleep
        self.wall_clock, self.client_factory = wall_clock or time.time, client_factory or httpx.AsyncClient
        self.calls, self.requests, self.consecutive_429 = 0, 0, 0
        self.circuit_open, self.circuit_reason, self.last_call_started = False, None, None
        self.prompt, self.schema = SYSTEM_PROMPT, copy.deepcopy(INTENT_JSON_SCHEMA)
        self.prompt_hash = hashlib.sha256(self.prompt.encode()).hexdigest()
        self.schema_hash = hashlib.sha256(json.dumps(self.schema, sort_keys=True).encode()).hexdigest()

    def _redact(self, value, depth=0):
        if depth > 15:
            return "[DEPTH_LIMIT]"
        if isinstance(value, dict):
            result = {}
            for key, item in list(value.items())[:200]:
                name = str(key).replace(self.key, "[REDACTED_SECRET]")[:300]
                if re.search(r"api[_-]?key|authorization|credential|access[_-]?token", name, re.I):
                    result[name] = "[REDACTED_SECRET]"
                else:
                    result[name] = self._redact(item, depth + 1)
            return result
        if isinstance(value, list):
            return [self._redact(item, depth + 1) for item in value[:200]]
        if isinstance(value, str):
            return value.replace(self.key, "[REDACTED_SECRET]")[:30000]
        if isinstance(value, float) and not math.isfinite(value):
            return "[NONFINITE]"
        return value

    def _receipt(self, request, request_index):
        return {"request_index": request_index, "requested_model": self.model,
                "question_sha256": hashlib.sha256(request["question"].encode()).hexdigest(),
                "system_prompt_sha256": self.prompt_hash, "schema_sha256": self.schema_hash,
                "classification": "V11_INTENT_ONLY_NO_EVIDENCE_NO_GOLD_NO_ANSWER",
                "secret_persisted": False, "temperature": 0, "max_output_tokens": 4096,
                "min_interval_seconds": self.min_interval, "max_attempts": self.max_attempts,
                "request_wall_budget_seconds": self.max_wall, "network_attempt_count": 0,
                "http_status": None, "status": "INTENT_TRANSPORT_FAILED"}

    def _pause(self, delay, deadline):
        remaining = deadline - self.clock()
        if delay >= remaining:
            return False
        if delay > 0:
            self.sleep(delay)
        return self.clock() < deadline

    async def _post(self, body, receipt, remaining):
        async with self.client_factory(timeout=min(self.timeout, remaining), follow_redirects=False,
                                       trust_env=False) as client:
            self.calls += 1
            self.last_call_started = self.clock()
            receipt.update(call_index=self.calls, network_attempt_started=True)
            return await client.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent",
                headers={"x-goog-api-key": self.key}, json=body)

    def __call__(self, request):
        if not isinstance(request, dict) or request.get("model") != self.model:
            raise ValueError("cloud intent model mismatch")
        question = request.get("question")
        if not isinstance(question, str) or not question.strip() or len(question) > 4000:
            raise ValueError("cloud intent question budget invalid")
        if request.get("system_prompt", self.prompt) != self.prompt or request.get("response_schema", self.schema) != self.schema:
            raise ValueError("cloud intent prompt/schema mismatch")
        self.requests += 1
        request_index, started = self.requests, self.clock()
        deadline = started + self.max_wall
        summary = self._receipt(request, request_index)
        body = {"systemInstruction": {"parts": [{"text": self.prompt}]},
                "contents": [{"role": "user", "parts": [{"text": question}]}],
                "generationConfig": {"temperature": 0, "maxOutputTokens": 4096,
                                     "responseFormat": {"text": {"mimeType": "APPLICATION_JSON", "schema": self.schema}}}}
        try:
            if self.circuit_open:
                summary["disposition"] = "SKIPPED_CIRCUIT_OPEN"
                raise ValueError("CLOUD_INTENT_CIRCUIT_OPEN")
            if self.calls >= self.max_calls:
                summary["disposition"] = "SKIPPED_NETWORK_CALL_BUDGET_EXHAUSTED"
                raise ValueError("CLOUD_INTENT_NETWORK_CALL_BUDGET_EXHAUSTED")
            delay = 0
            for attempt_index in range(1, self.max_attempts + 1):
                pacing = max(0, self.last_call_started + self.min_interval - self.clock()) if self.last_call_started is not None else 0
                if not self._pause(max(delay, pacing), deadline):
                    summary["disposition"] = "RETRY_OR_PACING_EXCEEDS_WALL_BUDGET"
                    raise ValueError("CLOUD_INTENT_WALL_BUDGET_EXHAUSTED")
                if self.calls >= self.max_calls:
                    summary["disposition"] = "NETWORK_CALL_BUDGET_EXHAUSTED"
                    raise ValueError("CLOUD_INTENT_NETWORK_CALL_BUDGET_EXHAUSTED")
                receipt = self._receipt(request, request_index)
                receipt.update(attempt_index=attempt_index, network_attempt_started=False)
                attempt_started, retryable = self.clock(), False
                try:
                    remaining = deadline - self.clock()
                    response = asyncio.run(asyncio.wait_for(self._post(body, receipt, remaining), timeout=remaining))
                    status = response.status_code
                    if type(status) is not int or not 100 <= status <= 599:
                        raise ValueError("invalid provider HTTP status")
                    receipt["http_status"] = status
                    if self.clock() >= deadline:
                        raise TimeoutError("response completed after request wall budget")
                    try:
                        payload = response.json()
                    except (ValueError, json.JSONDecodeError):
                        payload = None
                        receipt["response_json_parse_failed"] = True
                    if status != 200:
                        receipt["provider_error_response"] = self._redact(payload)
                        header = getattr(response, "headers", {}).get("retry-after")
                        retry_after = _retry_after(header, self.wall_clock())
                        retry_info, daily_ids = _retry_details(payload)
                        receipt.update(retry_after={"raw": self._redact(header), "seconds": retry_after},
                                       retry_info_seconds=retry_info, explicit_daily_quota_ids=self._redact(daily_ids))
                        self.consecutive_429 = self.consecutive_429 + 1 if status == 429 else 0
                        if status == 429 and (daily_ids or self.consecutive_429 >= 3):
                            self.circuit_open = True
                            self.circuit_reason = "EXPLICIT_DAILY_QUOTA_ID" if daily_ids else "THREE_CONSECUTIVE_HTTP_429"
                        retryable = (status == 429 or 500 <= status <= 599) and not self.circuit_open
                        delay = max(2 ** (attempt_index - 1), retry_after or 0, retry_info)
                        receipt.update(error_type="HTTP_STATUS_FAILURE", retryable=retryable,
                                       status="RETRYABLE_HTTP_FAILURE" if retryable else "INTENT_TRANSPORT_FAILED")
                        summary["disposition"] = "CIRCUIT_OPEN" if self.circuit_open else "HTTP_FAILURE"
                    else:
                        self.consecutive_429 = 0
                        if not isinstance(payload, dict):
                            raise ValueError("provider JSON response invalid")
                        receipt["provider_response"] = self._redact(payload)
                        receipt["actual_model_version"] = self._redact(payload.get("modelVersion"))
                        receipt["usage"] = self._redact(payload.get("usageMetadata"))
                        candidates = payload.get("candidates") or []
                        if not isinstance(candidates, list) or len(candidates) != 1 or not isinstance(candidates[0], dict):
                            raise ValueError("cloud intent candidate count mismatch")
                        candidate = candidates[0]
                        receipt["finish_reason"] = candidate.get("finishReason")
                        if candidate.get("finishReason") != "STOP":
                            raise ValueError("cloud intent response incomplete")
                        content = candidate.get("content", {})
                        parts = content.get("parts", []) if isinstance(content, dict) else []
                        if not isinstance(parts, list) or any(not isinstance(p, dict) or ("text" in p and not isinstance(p["text"], str)) for p in parts):
                            raise ValueError("cloud intent parts invalid")
                        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
                        if not text or len(text) > 20000:
                            raise ValueError("cloud intent response exceeds budget or is empty")
                        receipt["status"] = "RESPONSE_COMPLETE_PENDING_SEMANTIC_VALIDATION"
                        summary.update(status=receipt["status"], disposition="RESPONSE_COMPLETE")
                        return text
                except (httpx.TimeoutException, TimeoutError) as exc:
                    self.consecutive_429 = 0
                    retryable, delay = self.clock() < deadline, 2 ** (attempt_index - 1)
                    receipt.update(error_type=type(exc).__name__, retryable=retryable, status="TRANSIENT_TIMEOUT")
                    summary["disposition"] = "TIMEOUT"
                except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
                    self.consecutive_429 = 0
                    receipt.update(error_type=type(exc).__name__, retryable=False, status="INTENT_TRANSPORT_FAILED")
                    summary["disposition"] = "NON_RETRYABLE_RESPONSE_OR_TRANSPORT_FAILURE"
                finally:
                    receipt.update(latency_seconds=self.clock() - attempt_started,
                                   circuit_open=self.circuit_open, circuit_reason=self.circuit_reason,
                                   consecutive_http_429=self.consecutive_429)
                    if receipt["network_attempt_started"]:
                        summary["network_attempt_count"] += 1
                        summary["http_status"] = receipt["http_status"]
                        write_json(self.directory / f"call_{receipt['call_index']:03d}.json", receipt)
                if not retryable or attempt_index == self.max_attempts:
                    raise ValueError("CLOUD_INTENT_FAILED_NO_ANSWER_NO_FALLBACK")
            raise ValueError("CLOUD_INTENT_FAILED_NO_ANSWER_NO_FALLBACK")
        finally:
            summary.update(latency_seconds=self.clock() - started,
                           network_calls_total=self.calls, circuit_open=self.circuit_open,
                           circuit_reason=self.circuit_reason, consecutive_http_429=self.consecutive_429)
            write_json(self.directory / f"request_{request_index:03d}.json", summary)
