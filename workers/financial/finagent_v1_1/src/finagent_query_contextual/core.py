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
from .state import TARGETS, confirmed_slots, project_history, needs_comparison, target_from_result, comparison_cancelled

MODEL = v2.MODEL
VERSION = 'ai_question_contextual_v5'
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

server_confirmed_slots là những lựa chọn đã xác nhận do server giữ riêng theo vai trò.
Giữ nguyên metric, primary_period (mốc chính), comparison_period (mốc đối chiếu),
comparison_relation và scope đã xác nhận; lựa chọn ở vai trò khác không xóa chúng.
Hai ngày chính/đối chiếu không phải mâu thuẫn. Một ngày ngoài catalog vẫn có thể là yêu cầu
hợp lệ: SEARCH đúng ý, downstream quyết định nguồn có đủ; không hỏi lặp lại vì thiếu nhãn nguồn.
Khi hỏi lại, clarification_target chỉ rõ một vai trò đang hỏi: metric, primary_period,
comparison_period, comparison_relation, scope hoặc other. SEARCH dùng none. options.value phải
là lời làm rõ tiếng Việt có nghĩa đầy đủ, không dùng enum như same_period_last_year.
Ví dụ hai ngày được xác nhận khác nhau: giữ cả hai và giữ task comparison/calculation;
không đổi yêu cầu thay đổi/so sánh thành hỏi một số. Nếu cần sửa một lựa chọn, hỏi riêng vai trò
đó; không bắt người dùng chọn lại phần còn lại đã rõ. Chỉ đưa tối đa ba gợi ý có căn cứ.

Câu hỏi về chính sách, phương pháp hoặc liệt kê nhóm là narrative; giữ phạm vi câu gốc và
không tự thêm kỳ báo cáo nếu người dùng không hỏi theo kỳ. Với câu nối tiếp, “cùng kỳ” giữ
nguyên khoảng thời gian vừa xác nhận; chỉ lùi năm khi người dùng nói “cùng kỳ năm trước”.
Nếu người dùng hỏi mức thay đổi của hai số vừa nêu, giữ hai kỳ đã được xác nhận và dẫn quote
nguyên văn cho từng kỳ. Hiểu cách gõ không dấu và viết tắt tài chính thông dụng khi catalog
khớp chính xác: “cp” là “chi phí” trong tên chỉ tiêu chi phí, “6t đầu” là “6 tháng đầu”.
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
RESPONSE_SCHEMA['properties']['clarification_target'] = {
    'type':'STRING','enum':list(TARGETS)}
RESPONSE_SCHEMA['required'].append('clarification_target')
RESPONSE_SCHEMA['propertyOrdering'].append('clarification_target')


def _require(condition, code):
    if not condition:
        raise ProposalValidationError(code)


def make_request(question, context, history=()):
    """Use V2's source-only input projection and the new independent contract."""
    prepared = project_history(history, context['document_id'])
    body = v2.make_request(question, context, prepared)
    packet = json.loads(body['contents'][0]['parts'][0]['text'])
    packet['server_confirmed_slots'] = confirmed_slots(history,context['document_id'])
    packet['comparison_requested'] = needs_comparison(question,packet['server_confirmed_slots']) and not comparison_cancelled(question,prepared)
    body['contents'][0]['parts'][0]['text'] = json.dumps(packet,ensure_ascii=False,allow_nan=False)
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


def _complete_confirmed_comparison(payload,question,context,history,slots):
    """Complete only a literal metric and two explicitly confirmed date roles.

    This is a merge of user-selected constraints, not a financial answer or a
    guessed operand. It prevents a later AI proposal erasing confirmed slots.
    Rich calculation/formula requests remain the AI's interpretation task.
    """
    from .guard import fold, _clean_label, _family, _path, parse_periods, _scope
    if not all(k in slots for k in ('metric','primary_period','comparison_period')) or not needs_comparison(question,{}):
        return payload,None
    if comparison_cancelled(question,history):
        return payload,None
    if '%' in question or re.search(r'\b(?:ty le|phan tram|cong thuc|binh quan|ty suat|tinh tong|tong cua|tong .+ va|cong (?!ty\b)|lam tron|chia|nhan voi)\b',fold(question)):
        return payload,None
    requested_scope=_scope(question)
    source_scope=(context.get('scope') or {}).get('value')
    if requested_scope and source_scope and requested_scope!=source_scope:
        return payload,None
    selected=slots['metric']['value']
    labels=[m['label'] for m in context.get('metric_catalog',[]) if
            fold(_clean_label(m.get('label')))==fold(_clean_label(selected))]
    if not labels:
        return payload,None
    metric=_clean_label(labels[0])
    family=_family(metric)
    flow=family in {'profit','revenue'} and _path(family,metric) not in {'retained','deferred_or_deduction'}
    flow=flow or bool(re.search(r'\b(?:thu nhap|chi phi|gia von|luu chuyen)\b',fold(metric)))
    primary=parse_periods(slots['primary_period']['value'],flow=flow)
    comparison=parse_periods(slots['comparison_period']['value'],flow=flow)
    if len(primary)!=1 or len(comparison)!=1 or primary[0]['kind']!=comparison[0]['kind']:
        return payload,None
    if flow and primary[0]['kind']!='duration':
        return payload,None
    result=deepcopy(payload)
    scope='riêng/công ty mẹ' if source_scope=='separate' else 'hợp nhất' if source_scope=='consolidated' else 'đang chọn'
    result.update(action='SEARCH',missing_fields=[],prompt='',options=[],
        query=f"So sánh {metric} theo báo cáo {scope}: kỳ/ngày chính {slots['primary_period']['value']}; kỳ/ngày đối chiếu {slots['comparison_period']['value']}. Cho biết tăng hay giảm và chênh lệch. Yêu cầu gốc: {question}")
    result['intent'].update(metrics=[metric],periods=primary+comparison,scope=source_scope or result['intent']['scope'],task='comparison')
    return result,{'fields':['metric','primary_period','comparison_period'],
        'origin':'SERVER_RENDERED_CONFIRMED_INTENT',
        'evidence':'EXACT_SOURCE_LABEL_AND_EXPLICIT_USER_SELECTIONS','original_request':question,
        'model_proposal_overrode_user':False,'financial_answer_generated':False}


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


def _contextualize_payload(payload, question, context, history):
    """Remove accidental narrowing only where user text or confirmed history proves it."""
    from .guard import (_period_key, _period_label, classification_request, fold, parse_periods,
                        source_expense_label)
    words = fold(question)
    if any(turn.get('kind') == 'user_clarification' for turn in history):
        return payload, None
    is_narrative = classification_request(question) or bool(re.search(
        r'\b(?:phuong phap tinh|nhung nhom .* nao)\b', words))
    has_calendar = bool(re.search(r'\b(?:20\d{2}|ky nay|ky truoc|nam nay|nam truoc|quy nay|quy truoc|'
                                  r'cung ky|luy ke|cuoi ky|dau ky|moi nhat|hien tai)\b', words))
    is_numeric = bool(re.search(r'\b(?:bao nhieu|phan tram|chenh lech|tang giam|so tien|tong so|'
                               r'bao nhieu nhom|ty le)\b', words) or '%' in question)
    label = source_expense_label(question, context)
    same_period = (bool(re.fullmatch(r'con .+ cung ky(?: (?:la )?bao nhieu)?', words))
                   and not re.search(r'\b(?:20\d{2}|nam truoc|nam ngoai|so voi|tang|giam|doi sang|quy nay)\b', words))
    if not (is_narrative or label or same_period):
        return payload, None
    checked = _validated_proposal(payload, question, context, history)
    intent = checked['ai_interpretation']['intent']
    if checked.get('pre_guard_redirect'):
        return payload, None
    if (checked['action'] == 'SEARCH' and is_narrative and not has_calendar and not is_numeric
            and intent.get('task') not in {'comparison', 'calculation'}):
        result = deepcopy(payload)
        result['query'] = question
        # Do not carry model-picked subgroups into a request to list all groups.
        metrics = [metric for metric in intent['metrics'] if fold(metric) in words]
        result['intent'].update(task='narrative', periods=[], metrics=metrics)
        return result, {'code': 'SOURCE_NARRATIVE_WITHOUT_PERIOD_NARROWING', 'basis': 'USER_TEXT'}
    if (label and checked['action'] == 'CLARIFY' and checked['missing_fields'] == ['metric']
            and not intent['metrics'] and intent.get('task') == 'lookup'
            and re.search(r'\b(?:bao nhieu|bn)\b', words)
            and not re.search(r'\b(?:so voi|chenh|tang|giam|tru|cong|nhan|chia|ty le|phan tram|khong|va|hoac)\b', words)
            and len(explicit := parse_periods(question, flow=True)) == 1
            and len(intent['periods']) == 1 and _period_key(explicit[0]) == _period_key(intent['periods'][0])):
        result = deepcopy(payload)
        result.update(action='SEARCH', query=label + ' — ' + question, missing_fields=[], prompt='', options=[])
        result['intent'].update(metrics=[label])
        return result, {'code': 'SOURCE_CONFIRMED_EXPENSE_ABBREVIATION', 'basis': 'USER_TEXT_AND_SOURCE_CATALOG',
                        'label': label}
    if same_period and checked['action'] == 'SEARCH' and intent.get('task') == 'lookup' and len(intent['periods']) == 1:
        turns = [item for item in history if item.get('kind') == 'confirmed_intent']
        last = turns[-1] if turns else {}
        fact = last.get('facts', {}).get('period', {})
        periods = fact.get('value')
        if (fact.get('status') == 'KNOWN' and isinstance(periods, list) and len(periods) == 1
                and periods[0]['kind'] == intent['periods'][0]['kind']):
            result = deepcopy(payload)
            literal = re.sub(r'\s+(?:là\s+)?bao nhiêu$', '', question.rstrip(' .?!'), flags=re.I)
            result['query'] = literal + ' — ' + _period_label(periods[0]) + ' là bao nhiêu?'
            result['intent'].update(periods=deepcopy(periods))
            return result, {'code': 'EXACT_SAME_PERIOD_FROM_CONFIRMED_HISTORY', 'basis': 'CONFIRMED_HISTORY',
                            'prior_question': last['original_question']}
    return payload, None


def validate_reply(reply, question, context, history=()):
    """Validate structure and then run the independent assumption gate."""
    try:
        raw = _read_reply(reply)
        v2._keys(raw, ['action', 'query', 'intent', 'missing_fields', 'prompt', 'options', 'grounding'], ['clarification_target'])
        target=raw.get('clarification_target')
        _require(target is None or target in TARGETS,'INVALID_CLARIFICATION_TARGET')
        prepared=project_history(history,context['document_id'])
        slots=confirmed_slots(history,context['document_id'])
        grounding, errors = _validated_grounding(raw['grounding'], question, context, prepared)
        payload = {key: value for key, value in raw.items() if key not in {'grounding','clarification_target'}}
        payload, contextual_adjustment = _contextualize_payload(payload, question, context, prepared)
        if contextual_adjustment and payload['action'] == 'SEARCH':
            target = 'none'
        payload,completion=_complete_confirmed_comparison(payload,question,context,prepared,slots)
        # A comparison's two calendar roles are kept, even when the language
        # model happens to label a ready query as lookup. No number is invented.
        if needs_comparison(question,slots) and not comparison_cancelled(question,prepared) and payload.get('intent',{}).get('task')=='lookup':
            payload['intent']['task']='comparison'
        # A resolved lookup phrase must not erase an explicit task such as
        # "hai số vừa nêu chênh nhau bao nhiêu". Retain the user's literal
        # instruction beside the resolved names/dates instead of inventing an
        # operation, time comparison, formula or answer.
        from .guard import fold
        task_pattern=r'\b(?:chenh|thay doi|so sanh|so voi|tang hay giam|tang giam|hon truoc|ty le|ty suat|phan tram)\b'
        task_text=next((text for text in reversed([question,*[h['value'] for h in prepared
            if h.get('kind')=='user_clarification']]) if re.search(task_pattern,fold(text)) or '%' in text),None)
        preserved_task=False
        if (payload.get('action')=='SEARCH' and task_text and not comparison_cancelled(question,prepared)
                and not re.search(task_pattern,fold(payload['query'])) and '%' not in payload['query']):
            payload['query']=payload['query'].rstrip()+'\nYêu cầu của người dùng: '+task_text
            preserved_task=True
        proposal = _validated_proposal(payload, question, context, prepared)
        proposal['clarification_target']=target
        proposal['grounding'] = grounding
        proposal['grounding_validation'] = {'literal_errors': errors,
            'semantic_verified': False, 'model_basis_is_authoritative': False}
        result = _apply_guard(proposal, question, context, prepared)
        result['clarification_target']=target_from_result(result,question,context,prepared)
        result['confirmed_slots']=slots
        if completion:
            result['server_confirmed_constraints_applied']=completion
        if contextual_adjustment:
            result['contextual_adjustment'] = contextual_adjustment
        if preserved_task:
            result['literal_user_task_preserved']={'text':task_text,'origin':'USER_REQUEST',
                'financial_answer_generated':False}
        if 'SELECTED_DOCUMENT_SCOPE_CONFLICT' in result.get('intent_confirmation',{}).get('reason_codes',[]) or result.get('pre_guard_redirect',{}).get('code')=='REQUESTED_SCOPE_CONFLICTS_WITH_SELECTED_DOCUMENT':
            result['terminal_source_reason']='REQUESTED_SCOPE_NOT_IN_SELECTED_DOCUMENT'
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
