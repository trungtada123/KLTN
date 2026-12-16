"""Separate Phase9.6b cell20 ablation. Never import production guard here."""
import json
import math
import re
import unicodedata
from decimal import Decimal
import numpy as np

RAG_TOP_K = 5
TEMPERATURE = 0.0
MAX_OUTPUT_TOKENS = 500
REQUEST_TIMEOUT = 120
MAX_RETRIES = 4
INTER_CALL_SLEEP = 1.5
MODEL_PREFERENCE = ['gemini-3.5-flash-lite', 'gemini-3.8-flash', 'gemini-3.7-flash', 'gemini-3.6-flash', 'gemini-2.5-flash-lite', 'gemini-2.5-flash']
API_BASE = 'https://generativelanguage.googleapis.com/v1beta'
OUTPUT_RULE = '\nCHỈ trả về JSON hợp lệ:\n\n{\n  "answer_text": "câu trả lời cuối bằng tiếng Việt"\n}\n\nKhông markdown.\nKhông giải thích ngoài JSON.\nTrả lời ngắn gọn, trực tiếp.\n'.strip()
S0_SYSTEM = f'\nBạn đang tham gia đánh giá Financial QA.\n\nBạn chỉ nhận CÂU HỎI.\n\nBạn không được retrieval hay dùng web.\n\nNếu câu hỏi yêu cầu số liệu cụ thể từ một báo cáo tài chính\nmà bạn không có đủ dữ liệu, không được bịa số.\n\nNếu không đủ thông tin, hãy nói rõ điều đó.\n\n{OUTPUT_RULE}\n'.strip()
S1_SYSTEM = f'\nBạn đang tham gia đánh giá Financial QA.\n\nBạn nhận:\n- câu hỏi\n- Top-5 evidence do RAG truy xuất\n\nBạn phải tự suy luận từ evidence.\n\nBạn được phép:\n- so sánh\n- cộng/trừ/chia\n- tính tỷ lệ phần trăm\n- tổng hợp nhiều evidence\n\nKhông được retrieval thêm.\nKhông được bịa dữ liệu ngoài evidence.\n\nNếu evidence không đủ, hãy nói chưa đủ bằng chứng.\n\n{OUTPUT_RULE}\n'.strip()
S2_SYSTEM = f'\nBạn là tầng verbalization cuối của FinAgent.\n\nBạn nhận STRUCTURED ANSWER PLAN đã được pipeline tạo sẵn.\n\nKHÔNG được:\n- retrieval lại\n- sửa route\n- đổi evidence\n- chọn operand khác\n- đổi operation\n- đổi formula\n- tự sửa plan\n- thay đổi result đã khóa\n\nNếu calculation có result:\nphải dùng CHÍNH XÁC result đó.\n\nNếu status = insufficient_support:\nhãy nói chưa đủ bằng chứng.\n\nNhiệm vụ duy nhất:\ndiễn đạt structured plan thành câu trả lời tiếng Việt.\n\n{OUTPUT_RULE}\n'.strip()

def json_safe(value):
    if isinstance(value, dict):
        return {k: json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    if isinstance(value, set):
        return sorted((json_safe(v) for v in value))
    if isinstance(value, Decimal):
        return format(value, 'f')
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.floating):
        value = float(value)
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
    return value

def normalize_text(text):
    text = str(text or '')
    text = unicodedata.normalize('NFKC', text)
    text = text.replace('\xa0', ' ').replace('“', '"').replace('”', '"')
    return re.sub('\\s+', ' ', text).strip()

class AblationVerbalizer:
    """Optional exact cell20 ablation; independent answer-only contract."""
    def __init__(self, plans, candidate_sets, rankings, api_key=None, transport=None, clock=None):
        import os
        import time
        self.api_key = api_key if api_key is not None else os.environ.get("GEMINI_API_KEY")
        if transport is None and self.api_key:
            import requests
            transport = requests
        self.transport = transport
        self.clock = clock if clock is not None else time
        self.selected_model = None
        self.plan_by_qa = {p["qa_id"]: p for p in plans}
        self.ranking_by_qa = {r["qa_id"]: r for r in rankings}
        self.candidate_by_qa = {r["qa_id"]: {c["candidate_id"]: c for c in r.get("candidates", [])} for r in candidate_sets}
        self.rag_evidence_by_qa = {
            qa_id: [self.render_candidate(qa_id, cid) for cid in self.ranked_candidate_ids(qa_id, RAG_TOP_K)]
            for qa_id in self.plan_by_qa
        }

    def prepare(self):
        assert self.api_key, "GEMINI_API_KEY is missing."
        discovery = self.list_models()
        assert discovery.get("ok"), "Could not list Gemini models: " + str(discovery.get("error"))
        self.selected_model = next((model for model in MODEL_PREFERENCE if model in discovery["models"]), None)
        assert self.selected_model, "None of the frozen preferred Gemini models are available."
        return {"model": self.selected_model, "contract": "ABLATION_CELL20_ANSWER_ONLY_NOT_PRODUCTION"}

    def ranked_candidate_ids(self, qa_id, k=5):
        row = self.ranking_by_qa.get(qa_id, {})
        ranked = None
        for key in ['ranked_candidates', 'ranking', 'results', 'candidates']:
            value = row.get(key)
            if isinstance(value, list):
                ranked = value
                break
        if ranked is None:
            ranked = []
        ids = []
        for item in ranked:
            if isinstance(item, str):
                cid = item
            elif isinstance(item, dict):
                cid = item.get('candidate_id') or item.get('evidence_id') or item.get('id')
            else:
                cid = None
            if cid:
                ids.append(str(cid))
            if len(ids) >= k:
                break
        return ids

    def render_candidate(self, qa_id, candidate_id):
        candidate = self.candidate_by_qa.get(qa_id, {}).get(candidate_id)
        if candidate is None:
            return {'evidence_id': candidate_id, 'text': ''}
        role = candidate.get('candidate_role')
        ctype = candidate.get('candidate_type')
        if role == 'data_cell' or ctype == 'table_cell':
            parts = []
            row_label = candidate.get('row_label')
            if row_label:
                parts.append(f'Chỉ tiêu: {row_label}')
            column_path = candidate.get('column_path') or []
            if isinstance(column_path, str):
                column_path = [column_path]
            if column_path:
                parts.append('Cột: ' + ' > '.join((str(x) for x in column_path)))
            period_aliases = candidate.get('period_aliases') or []
            if isinstance(period_aliases, str):
                period_aliases = [period_aliases]
            if period_aliases:
                parts.append('Kỳ: ' + ' | '.join((str(x) for x in period_aliases)))
            value = candidate.get('value')
            if value is not None:
                parts.append(f'Giá trị: {value}')
            text = '\n'.join(parts)
            if not text:
                text = str(candidate.get('selector_text') or '')
        else:
            text = str(candidate.get('selector_text') or candidate.get('text') or candidate.get('content') or candidate.get('markdown') or '')
        return {'evidence_id': candidate_id, 'page': candidate.get('page') or candidate.get('page_number'), 'candidate_role': role, 'text': normalize_text(text)}

    def prompt_s0(self, qa_id):
        return 'CÂU HỎI:\n' + self.plan_by_qa[qa_id]['question']

    def prompt_s1(self, qa_id):
        return 'CÂU HỎI:\n' + self.plan_by_qa[qa_id]['question'] + '\n\n' + 'RAG EVIDENCE TOP-5:\n' + json.dumps(self.rag_evidence_by_qa[qa_id], ensure_ascii=False, indent=2)

    def prompt_s2(self, qa_id):
        plan = self.plan_by_qa[qa_id]
        payload = {'question': plan.get('question'), 'frozen_route': plan.get('frozen_route'), 'answer_mode': plan.get('answer_mode'), 'status': plan.get('status'), 'allowed_evidence': plan.get('allowed_evidence'), 'canonical_direct_value': plan.get('canonical_direct_value'), 'calculation': plan.get('calculation')}
        return 'STRUCTURED ANSWER PLAN:\n' + json.dumps(json_safe(payload), ensure_ascii=False, indent=2)

    def list_models(self):
        response = self.transport.get(API_BASE + '/models', headers={'x-goog-api-key': self.api_key}, timeout=REQUEST_TIMEOUT)
        if not response.ok:
            return {'ok': False, 'error': response.text}
        data = response.json()
        models = []
        for model in data.get('models') or []:
            methods = model.get('supportedGenerationMethods') or []
            if 'generateContent' not in methods:
                continue
            name = str(model.get('name') or '')
            if name.startswith('models/'):
                name = name[7:]
            if name:
                models.append(name)
        return {'ok': True, 'models': sorted(set(models))}

    def gemini_url(self, model):
        return f'{API_BASE}/models/{model}:generateContent'

    def extract_text(self, data):
        candidates = data.get('candidates') or []
        if not candidates:
            return None
        parts = candidates[0].get('content', {}).get('parts', [])
        texts = [str(p.get('text')) for p in parts if p.get('text')]
        if not texts:
            return None
        return '\n'.join(texts).strip()

    def parse_json_response(self, text):
        text = str(text or '').strip()
        text = re.sub('^```(?:json)?\\s*', '', text, flags=re.I)
        text = re.sub('\\s*```$', '', text)
        try:
            return json.loads(text)
        except Exception:
            pass
        first = text.find('{')
        last = text.rfind('}')
        if first >= 0 and last > first:
            try:
                return json.loads(text[first:last + 1])
            except Exception:
                pass
        return None

    def call_gemini(self, system_prompt, user_prompt):
        body = {'systemInstruction': {'parts': [{'text': system_prompt}]}, 'contents': [{'role': 'user', 'parts': [{'text': user_prompt}]}], 'generationConfig': {'temperature': TEMPERATURE, 'maxOutputTokens': MAX_OUTPUT_TOKENS, 'responseMimeType': 'application/json'}}
        last_error = None
        for attempt in range(MAX_RETRIES):
            try:
                response = self.transport.post(self.gemini_url(self.selected_model), headers={'x-goog-api-key': self.api_key, 'Content-Type': 'application/json'}, json=body, timeout=REQUEST_TIMEOUT)
                if response.ok:
                    data = response.json()
                    text = self.extract_text(data)
                    parsed = self.parse_json_response(text)
                    if isinstance(parsed, dict):
                        return {'ok': True, 'model': self.selected_model, 'parsed': parsed, 'raw_text': text}
                    last_error = 'Invalid model JSON: ' + str(text)
                else:
                    last_error = f'HTTP {response.status_code}: {response.text[:1000]}'
                    if response.status_code == 429:
                        wait_time = 15 * (attempt + 1)
                        print(f'   ⏳ Rate limit. Sleep {wait_time}s...')
                        self.clock.sleep(wait_time)
                        continue
                    if response.status_code >= 500:
                        self.clock.sleep(5 * (attempt + 1))
                        continue
                    break
            except Exception as e:
                last_error = str(e)
                self.clock.sleep(3 * (attempt + 1))
        return {'ok': False, 'model': self.selected_model, 'error': last_error}

    def run_strategy(self, qa_id, strategy):
        if strategy == 'S0_LLM_ONLY':
            system_prompt = S0_SYSTEM
            user_prompt = self.prompt_s0(qa_id)
        elif strategy == 'S1_RAG_ONLY':
            system_prompt = S1_SYSTEM
            user_prompt = self.prompt_s1(qa_id)
        elif strategy == 'S2_FULL_FINAGENT':
            system_prompt = S2_SYSTEM
            user_prompt = self.prompt_s2(qa_id)
        else:
            raise ValueError(strategy)
        result = self.call_gemini(system_prompt, user_prompt)
        if result.get('ok'):
            return {'qa_id': qa_id, 'strategy': strategy, 'model': self.selected_model, 'temperature': TEMPERATURE, 'api_ok': True, 'answer_text': str(result['parsed'].get('answer_text') or '').strip()}
        return {'qa_id': qa_id, 'strategy': strategy, 'model': self.selected_model, 'temperature': TEMPERATURE, 'api_ok': False, 'answer_text': '', 'error': result.get('error')}

