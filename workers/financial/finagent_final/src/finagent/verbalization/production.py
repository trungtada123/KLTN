"""Frozen production transport and parsing, without evaluation or Gold access."""
import re
import json
from .prompts import SYSTEM_PROMPT, plan_to_prompt

REQUEST_TIMEOUT = 120
TEMPERATURE = 0.0
MAX_TOKENS = 500
USE_JSON_MODE = False
RETRY_COUNT = 2
RETRY_SLEEP_SECONDS = 2
GEMINI_API_BASE = 'https://generativelanguage.googleapis.com/v1beta'
PREFERRED_GEMINI_MODELS = ['gemini-3.5-flash-lite', 'gemini-3.8-flash', 'gemini-3.7-flash', 'gemini-3.6-flash', 'gemini-2.5-flash-lite', 'gemini-2.5-flash']

def parse_json_response(text):
    text = str(text or '').strip()
    text = re.sub('^```(?:json)?\\s*', '', text, flags=re.IGNORECASE)
    text = re.sub('\\s*```$', '', text)
    try:
        return json.loads(text)
    except Exception:
        pass
    first = text.find('{')
    last = text.rfind('}')
    if first >= 0 and last > first:
        fragment = text[first:last + 1]
        try:
            return json.loads(fragment)
        except Exception:
            pass
    return None

def deterministic_abstention(plan):
    return {'answer_text': 'Chưa đủ bằng chứng trong dữ liệu đã truy xuất để trả lời chắc chắn.', 'used_evidence_labels': [], 'copied_result': None}

class ProductionVerbalizer:
    """Exact cell18 protocol; only secret/HTTP/clock bindings are explicit."""
    def __init__(self, api_key=None, transport=None, clock=None):
        import os
        import time
        self.api_key = api_key if api_key is not None else os.environ.get("GEMINI_API_KEY")
        if transport is None and self.api_key:
            import requests
            transport = requests
        self.transport = transport
        self.clock = clock if clock is not None else time
        self.active_models = []
        self.discovery = None
        self.ready = False

    def prepare(self):
        self.discovery = self.list_available_gemini_models()
        available = self.discovery.get("models") or []
        self.active_models = (
            [model for model in PREFERRED_GEMINI_MODELS if model in available]
            if self.discovery.get("ok") else list(PREFERRED_GEMINI_MODELS)
        )
        self.ready = bool(self.api_key and self.active_models)
        return {
            "status": "READY_FOR_PRODUCTION_VERBALIZATION" if self.ready else (
                "WAITING_FOR_GEMINI_SECRET" if not self.api_key else "NO_PREFERRED_GEMINI_MODEL"
            ),
            "model_discovery": self.discovery,
            "active_models": self.active_models,
            "model_revision": "UNKNOWN_DYNAMIC_SERVICE",
            "contract": "PRODUCTION_CELL18_NOT_ABLATION",
            "guard": "DIAGNOSTIC_ONLY",
        }

    def list_available_gemini_models(self):
        if not self.api_key:
            return {'ok': False, 'models': [], 'error': 'GEMINI_API_KEY is missing.'}
        url = GEMINI_API_BASE + '/models'
        headers = {'x-goog-api-key': self.api_key}
        try:
            response = self.transport.get(url, headers=headers, params={'pageSize': 1000}, timeout=REQUEST_TIMEOUT)
            if not response.ok:
                return {'ok': False, 'models': [], 'status_code': response.status_code, 'error': response.text}
            data = response.json()
            available = []
            for item in data.get('models') or []:
                raw_name = str(item.get('name') or '')
                model_id = raw_name.split('/')[-1]
                methods = item.get('supportedGenerationMethods') or []
                if model_id and 'generateContent' in methods:
                    available.append(model_id)
            return {'ok': True, 'models': sorted(set(available))}
        except Exception as exc:
            return {'ok': False, 'models': [], 'error': str(exc)}

    def build_gemini_url(self, model):
        return f'{GEMINI_API_BASE}/models/{model}:generateContent'

    def extract_gemini_text(self, data):
        candidates = data.get('candidates') or []
        if not candidates:
            return None
        content = candidates[0].get('content') or {}
        parts = content.get('parts') or []
        texts = []
        for part in parts:
            value = part.get('text')
            if value:
                texts.append(str(value))
        if not texts:
            return None
        return '\n'.join(texts).strip()

    def call_gemini_model(self, plan, model):
        url = self.build_gemini_url(model)
        headers = {'x-goog-api-key': self.api_key, 'Content-Type': 'application/json'}
        body = {'systemInstruction': {'parts': [{'text': SYSTEM_PROMPT}]}, 'contents': [{'role': 'user', 'parts': [{'text': plan_to_prompt(plan)}]}], 'generationConfig': {'temperature': TEMPERATURE, 'maxOutputTokens': MAX_TOKENS, 'responseMimeType': 'application/json'}}
        try:
            response = self.transport.post(url, headers=headers, json=body, timeout=REQUEST_TIMEOUT)
            response_text = response.text
            if not response.ok:
                return {'ok': False, 'status_code': response.status_code, 'model': model, 'error': response_text}
            try:
                data = response.json()
            except Exception as exc:
                return {'ok': False, 'status_code': response.status_code, 'model': model, 'error': 'Gemini response is not valid JSON: ' + str(exc), 'raw_response': response_text}
            content = self.extract_gemini_text(data)
            if not content:
                return {'ok': False, 'status_code': response.status_code, 'model': model, 'error': 'Gemini returned no textual candidate.', 'raw_response': data}
            return {'ok': True, 'model': model, 'selected_model': model, 'raw_response': data, 'content': content}
        except Exception as exc:
            return {'ok': False, 'model': model, 'error': str(exc)}

    def call_llm(self, plan):
        last_error = None
        for model in self.active_models:
            for attempt in range(RETRY_COUNT + 1):
                result = self.call_gemini_model(plan=plan, model=model)
                if result.get('ok'):
                    return result
                last_error = result
                status_code = result.get('status_code')
                if status_code in {429, 500, 502, 503, 504} and attempt < RETRY_COUNT:
                    self.clock.sleep(RETRY_SLEEP_SECONDS * (attempt + 1))
                    continue
                break
        return {'ok': False, 'error': 'All configured Gemini models failed.', 'last_error': last_error}

    def generate(self, plans):
        if not self.ready:
            return []
        FINAL_ROWS = []
        RUN_QA_IDS = [p['qa_id'] for p in plans]
        PLAN_BY_QA = {p['qa_id']: p for p in plans}
        for position, qa_id in enumerate(RUN_QA_IDS, start=1):
            plan = PLAN_BY_QA[qa_id]
            print(f"[{position}/{len(RUN_QA_IDS)}] {qa_id} | {plan['answer_mode']} | {plan['status']}")
            if plan['status'] != 'ready':
                parsed = deterministic_abstention(plan)
                FINAL_ROWS.append({'qa_id': qa_id, 'plan_fingerprint': plan['plan_fingerprint'], 'generation_mode': 'deterministic_abstention', 'provider': 'deterministic', 'model': None, 'api_ok': True, **parsed})
                continue
            llm_result = self.call_llm(plan)
            if not llm_result['ok']:
                FINAL_ROWS.append({'qa_id': qa_id, 'plan_fingerprint': plan['plan_fingerprint'], 'generation_mode': 'llm', 'provider': 'google_gemini', 'model': llm_result.get('selected_model') or (llm_result.get('last_error') or {}).get('model'), 'api_ok': False, 'api_error': llm_result.get('error'), 'answer_text': '', 'used_evidence_labels': [], 'copied_result': None})
                continue
            parsed = parse_json_response(llm_result['content'])
            if not isinstance(parsed, dict):
                FINAL_ROWS.append({'qa_id': qa_id, 'plan_fingerprint': plan['plan_fingerprint'], 'generation_mode': 'llm', 'provider': 'google_gemini', 'model': llm_result.get('selected_model'), 'api_ok': True, 'parse_ok': False, 'raw_content': llm_result['content'], 'answer_text': '', 'used_evidence_labels': [], 'copied_result': None})
                continue
            FINAL_ROWS.append({'qa_id': qa_id, 'plan_fingerprint': plan['plan_fingerprint'], 'generation_mode': 'llm', 'provider': 'google_gemini', 'model': llm_result.get('selected_model'), 'api_ok': True, 'parse_ok': True, 'answer_text': str(parsed.get('answer_text') or '').strip(), 'used_evidence_labels': parsed.get('used_evidence_labels') or [], 'copied_result': parsed.get('copied_result')})
        return FINAL_ROWS

