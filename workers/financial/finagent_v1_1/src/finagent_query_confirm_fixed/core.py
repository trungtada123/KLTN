"""AI proposes intent; backend independently confirms unsupported assumptions.

This module neither retrieves evidence nor generates a financial answer. The
model's grounding labels are claims, not a proof that the proposed meaning is
the user's intent. The guard checks the proposal against question/source/history.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re
import uuid

from finagent_query_ai_v2 import core as v2

MODEL = v2.MODEL
VERSION = 'ai_question_assumption_confirmation_v3_1'
MAX_REQUEST_BYTES = v2.MAX_REQUEST_BYTES
ProposalValidationError = v2.ProposalValidationError
InterpreterUnavailable = v2.InterpreterUnavailable
build_context = v2.build_context

SYSTEM_PROMPT = v2.SYSTEM_PROMPT.replace(
    'Chỉ trả JSON đúng schema: action, query, intent, missing_fields, prompt, options.',
    'Chỉ trả JSON đúng schema: action, query, intent, missing_fields, prompt, options, grounding.') + '''

Grounding là danh sách ngắn cho các trường metric, period và scope bạn đã hiểu.
Mỗi mục chỉ có field, basis, quote. basis USER_TEXT khi ý được người dùng nói rõ;
quote phải là đoạn NGUYÊN VĂN trong câu hỏi hoặc lời làm rõ mới nhất chứng minh ý đó.
CONFIRMED_HISTORY dùng đoạn nguyên văn trong lịch sử cùng tài liệu được server xác nhận.
SOURCE_UNIQUE chỉ dùng khi ngữ cảnh nguồn xác định duy nhất điều được hỏi; một nhãn có trong
catalog không có nghĩa người dùng đã chọn nó. ASSUMPTION nghĩa là bạn đang đề xuất một cách
hiểu chưa được xác nhận; trường hợp đó phải CLARIFY, không tự đưa SEARCH.
Không thêm origin, source ID, anchor hay chuỗi giải thích dài. quote không được chứa số liệu
trả lời. Có thể để grounding=[] nếu không tách được căn cứ; backend vẫn kiểm độc lập.
Đoạn quote đúng ký tự không tự chứng minh ý đúng: 'lợi nhuận' không chứng minh 'sau thuế',
'vốn' không chứng minh 'vốn chủ sở hữu', và năm báo cáo không tự chứng minh ngày cuối kỳ.
Lời làm rõ mới nhất ưu tiên hơn câu gốc về đúng phần người dùng sửa. Khi người dùng đã chọn
chỉ tiêu hoặc kỳ, dùng lựa chọn đó và hỏi phần còn thiếu nếu có, không lặp lại lựa chọn cũ.
'''

RESPONSE_SCHEMA = deepcopy(v2.RESPONSE_SCHEMA)
RESPONSE_SCHEMA['properties']['grounding'] = {
    'type': 'ARRAY', 'items': {
        'type': 'OBJECT',
        'properties': {
            'field': {'type': 'STRING', 'enum': ['metric', 'period', 'scope']},
            'basis': {'type': 'STRING', 'enum': ['USER_TEXT', 'CONFIRMED_HISTORY', 'SOURCE_UNIQUE', 'ASSUMPTION']},
            'quote': {'type': 'STRING'},
        },
        'required': ['field', 'basis', 'quote'],
        'propertyOrdering': ['field', 'basis', 'quote'],
    },
}
RESPONSE_SCHEMA['required'].append('grounding')
RESPONSE_SCHEMA['propertyOrdering'].append('grounding')


def _require(condition, code):
    if not condition:
        raise ProposalValidationError(code)


def make_request(question, context, history=()):
    """Use V2's source-only input projection and the new independent contract."""
    body = v2.make_request(question, context, history)
    body['systemInstruction'] = {'parts': [{'text': SYSTEM_PROMPT}]}
    body['generationConfig']['responseSchema'] = deepcopy(RESPONSE_SCHEMA)
    _require(len(json.dumps(body, ensure_ascii=False, allow_nan=False).encode('utf8')) <= MAX_REQUEST_BYTES,
             'REQUEST_BUDGET_EXCEEDED')
    return body


def _read_reply(reply):
    if not isinstance(reply, str):
        return deepcopy(reply)
    _require(len(reply.encode('utf8')) <= 40000, 'REPLY_BUDGET_EXCEEDED')
    try:
        return json.loads(reply, object_pairs_hook=v2._pairs,
            parse_constant=lambda _: (_ for _ in ()).throw(ProposalValidationError('NONFINITE_JSON')))
    except json.JSONDecodeError:
        raise ProposalValidationError('INVALID_JSON_NO_REPAIR') from None


def _validated_grounding(raw, question, context, history):
    """Check literal provenance claims; semantic support is the guard's job.

    An invalid quote is retained as an untrusted assumption rather than repaired
    into a made-up quote or used to certify a model-selected metric/date.
    """
    _require(isinstance(raw, list) and len(raw) <= 12, 'INVALID_GROUNDING_LIST')
    # V2's projection validates same-document server-confirmed history first.
    packet = v2._packet(question, context, history)
    user_turns = [question] + [turn['value'] for turn in packet['server_confirmed_history']
                             if turn['kind'] == 'user_clarification']
    history_turns = [text for turn in packet['server_confirmed_history'] if turn['kind'] == 'confirmed_intent'
                     for text in (turn['original_question'], turn['resolved_question'])]
    values, errors = [], []
    for index, item in enumerate(raw):
        v2._keys(item, ['field', 'basis', 'quote'])
        _require(item['field'] in {'metric', 'period', 'scope'}, 'INVALID_GROUNDING_FIELD')
        _require(item['basis'] in {'USER_TEXT', 'CONFIRMED_HISTORY', 'SOURCE_UNIQUE', 'ASSUMPTION'},
                 'INVALID_GROUNDING_BASIS')
        v2._text(item['quote'], 1500, True)
        value = deepcopy(item)
        value['literal_quote_valid'] = False
        if item['basis'] in {'USER_TEXT', 'CONFIRMED_HISTORY'}:
            turns = user_turns if item['basis'] == 'USER_TEXT' else history_turns
            literal = bool(item['quote'].strip()) and any(item['quote'] in text for text in turns)
            value['literal_quote_valid'] = literal
            if not literal:
                errors.append({'index': index, 'field': item['field'], 'code': 'GROUNDING_QUOTE_NOT_IN_ALLOWED_TEXT'})
                value['claimed_basis'] = item['basis']
                value['basis'] = 'ASSUMPTION'
        # No SOURCE_UNIQUE proof is granted by trusting the model's label.
        value['semantic_verified'] = False
        values.append(value)
    return values, errors


def _apply_guard(proposal, question, context, history):
    from .guard import guard_proposal
    return guard_proposal(proposal, question, context, history=history)


def _validated_proposal(payload, question, context, history):
    try:
        return v2.validate_reply(payload, question, context, history)
    except ProposalValidationError as error:
        # These two V2 checks run only after the full structural/calendar
        # validation. Their new product behavior is a visible clarification,
        # not a provider failure or a guessed search. Other errors still fail.
        prompts = {
            'UNANCHORED_RELATIVE_PERIOD_REQUIRES_CLARIFICATION': (
                'period', 'Bạn muốn so với kỳ nào? Hãy ghi rõ quý hoặc khoảng thời gian.'),
            'REQUESTED_SCOPE_CONFLICTS_WITH_SELECTED_DOCUMENT': (
                'scope', 'Phạm vi bạn hỏi khác báo cáo đang chọn. Bạn muốn đổi tài liệu hay tra cứu theo báo cáo đang chọn?'),
        }
        if str(error) not in prompts:
            raise
        field, prompt = prompts[str(error)]
        safe = deepcopy(payload)
        safe.update(action='CLARIFY', query='', missing_fields=[field], prompt=prompt, options=[])
        result = v2.validate_reply(safe, question, context, history)
        result['pre_guard_redirect'] = {'code': str(error), 'field': field,
            'search_executed': False, 'proposal_preserved_for_guard': True}
        return result


def validate_reply(reply, question, context, history=()):
    """Validate structure and then run the independent assumption gate."""
    try:
        raw = _read_reply(reply)
        v2._keys(raw, ['action', 'query', 'intent', 'missing_fields', 'prompt', 'options', 'grounding'])
        grounding, errors = _validated_grounding(raw['grounding'], question, context, history)
        payload = {key: value for key, value in raw.items() if key != 'grounding'}
        proposal = _validated_proposal(payload, question, context, history)
        proposal['grounding'] = grounding
        proposal['grounding_validation'] = {'literal_errors': errors,
            'semantic_verified': False, 'model_basis_is_authoritative': False}
        result = _apply_guard(proposal, question, context, history)
        _require(isinstance(result, dict) and result.get('action') in {'SEARCH', 'CLARIFY'},
                 'INVALID_GUARD_RESULT')
        _require(result.get('original_question') == question, 'GUARD_ORIGINAL_QUESTION_DRIFT')
        confirmation = result.setdefault('intent_confirmation', {})
        _require(isinstance(confirmation, dict), 'INVALID_CONFIRMATION_RESULT')
        confirmation.setdefault('needed', result['action'] == 'CLARIFY')
        confirmation.setdefault('reason_codes', [])
        confirmation.setdefault('fields', result.get('missing_fields', []))
        confirmation['semantic_answer_verified'] = False
        result.setdefault('ai_interpretation', {}).update(version=VERSION, model=MODEL,
            status='INTERPRETED', primary_interpreter='AI', semantic_verified=False,
            semantic_intent_verified=False, guard_applied=True)
        return result
    except ProposalValidationError:
        raise
    except (TypeError, AttributeError, KeyError, OverflowError, RecursionError):
        raise ProposalValidationError('INVALID_RESPONSE_STRUCTURE') from None


def experiment_policy():
    return {'version': VERSION, 'model': MODEL, 'temperature': 0, 'maxOutputTokens': 2048,
        'prompt_sha256': hashlib.sha256(SYSTEM_PROMPT.encode('utf8')).hexdigest(),
        'schema_sha256': hashlib.sha256(json.dumps(RESPONSE_SCHEMA, sort_keys=True,
            ensure_ascii=False, separators=(',', ':')).encode('utf8')).hexdigest(),
        'max_request_bytes': MAX_REQUEST_BYTES, 'max_metric_labels': 200,
        'model_emits_simple_grounding': True, 'model_basis_is_authoritative': False,
        'independent_assumption_guard': True, 'semantic_retry': False, 'fallback': False,
        'semantic_validation_guarantee': False}


class AIQuestionInterpreterConfirm:
    interpreter_model = MODEL

    def __init__(self, provider):
        _require(callable(getattr(provider, 'generate', None)), 'PROVIDER_REQUIRED')
        policy = getattr(provider, 'policy', None)
        _require(policy is None or policy.get('model') == MODEL, 'MODEL_PIN_DRIFT')
        self.provider = provider

    def __call__(self, question, engine_or_context, history=(), *, record_id=None):
        try:
            context = engine_or_context if isinstance(engine_or_context, dict) else build_context(engine_or_context)
            body = make_request(question, context, history)
            record_id = record_id or 'query_confirm_' + uuid.uuid4().hex
            _require(isinstance(record_id, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,120}', record_id), 'INVALID_RECORD_ID')
            encoded = json.dumps(body, ensure_ascii=False, sort_keys=True,
                separators=(',', ':'), allow_nan=False).encode('utf8')
            terminal = self.provider.generate(body, record_id, len(encoded))
            if not isinstance(terminal, dict) or terminal.get('api_ok') is not True or terminal.get('status') != 'RESPONSE_COMPLETE':
                raise InterpreterUnavailable('AI_INTERPRETER_PROVIDER_UNAVAILABLE')
            result = validate_reply(terminal.get('text'), question, context, history)
            result['ai_interpretation'].update(record_id=record_id,
                request_sha256=hashlib.sha256(encoded).hexdigest(),
                actual_model_version=terminal.get('actual_model_version'),
                usage_metadata=terminal.get('usage_metadata'))
            return result
        except InterpreterUnavailable:
            raise
        except ProposalValidationError as error:
            raise InterpreterUnavailable('AI_INTERPRETER_CONTRACT_REJECTED:' + str(error)) from None
        except Exception:
            raise InterpreterUnavailable('AI_INTERPRETER_PROVIDER_UNAVAILABLE') from None
