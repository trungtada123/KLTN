"""Literal constraint preservation, not a second financial intent model.

The frozen AI proposes and the existing guard decides SEARCH/CLARIFY first.
This seam retains missing positive source/operation text and guarded fields in
the retrieval query. It never chooses a metric, calendar, source value or answer.
"""
from copy import deepcopy
import hashlib
import json
import re
import unicodedata

from finagent_query_pilot_final import core as previous
from finagent_query_pilot_final.guard import parse_periods
from finagent_query_dialogue.guard import _is_followup, _scope
from finagent_query_dialogue.state import project_history, comparison_cancelled

VERSION = 'user_requirement_preservation_v1'
MODEL = previous.MODEL
SYSTEM_PROMPT = previous.SYSTEM_PROMPT
RESPONSE_SCHEMA = deepcopy(previous.RESPONSE_SCHEMA)
MAX_REQUEST_BYTES = previous.MAX_REQUEST_BYTES
ProposalValidationError = previous.ProposalValidationError
InterpreterUnavailable = previous.InterpreterUnavailable
build_context = previous.build_context
make_request = previous.make_request

_ANCHOR = re.compile(r'\b(?:bang|bao cao|thuyet minh)\b')
_SOURCE_END = re.compile(r'\b(?:cua|ghi|cho biet|the hien|la bao nhieu|co bao nhieu|tu ngay|ngay\s+\d|'
    r'tai\s+(?:(?:ngay\s+)?\d+|thoi diem|cuoi|dau))\b')
_NEGATIVE = re.compile(r'\b(?:khong|dung)\s+(?:(?:can|duoc|chi)\s+)?'
    r'(?:lay|dung|tinh|hoi|thay(?:\s+bang)?|su dung|so sanh|doi chieu|chon|xem|bao gom)\b'
    r'|^bo\b|\bloai tru\b')
_OPERATION = re.compile(r'\b(?:tru|chenh(?: lech| nhau)?|so sanh|thay doi|doi chieu|'
    r'tang hay giam|tang giam|chia|nhan voi|ty le|ty suat|phan tram|tong (?:hai|ba|cac))\b'
    r'|\bcong\b(?!\s+ty\b)|%')


def _fold_map(text):
    chars, positions = [], []
    for index, char in enumerate(text):
        normalized = unicodedata.normalize('NFD', char.casefold().replace('đ', 'd'))
        for letter in normalized:
            if not unicodedata.combining(letter):
                chars.append(letter)
                positions.append(index)
    return ''.join(chars), positions


def _fold(text):
    return ' '.join(_fold_map(str(text))[0].split())


def _parts(text, origin):
    """Keep literal positions; command exclusions never become positive text."""
    positive, negative = [], []
    for match in re.finditer(r'[^,;!?\n]+', text):
        start, end = match.span()
        while start < end and text[start].isspace():
            start += 1
        while end > start and text[end - 1].isspace():
            end -= 1
        if start == end:
            continue
        raw = text[start:end]
        folded, offsets = _fold_map(raw)
        marker = _NEGATIVE.search(folded)
        split = offsets[marker.start()] if marker else len(raw)
        for target, left, right in ((positive, 0, split), (negative, split, len(raw))):
            while left < right and raw[left].isspace():
                left += 1
            while right > left and raw[right - 1].isspace():
                right -= 1
            if left < right:
                target.append({'text': raw[left:right], 'origin': origin,
                    'span': {'start': start + left, 'end': start + right},
                    'owner_sha256': hashlib.sha256(text.encode('utf8')).hexdigest()})
    return positive, negative


def _source_spans(text, origin):
    positive, negative = _parts(text, origin)
    sources = []
    for part in positive:
        folded, offsets = _fold_map(part['text'])
        for anchor in _ANCHOR.finditer(folded):
            literal_anchor = part['text'][offsets[anchor.start()]:offsets[anchor.end() - 1] + 1].casefold()
            if literal_anchor == 'bằng':
                # Accent folding must not create a table out of "bằng ngoại tệ".
                continue
            ending = _SOURCE_END.search(folded, anchor.end())
            finish = ending.start() if ending else len(folded)
            # A nested report/table anchor is its own literal source phrase.
            later = _ANCHOR.search(folded, anchor.end())
            if later and later.start() < finish:
                finish = later.start()
            left = offsets[anchor.start()]
            right = offsets[finish] if finish < len(offsets) else len(part['text'])
            phrase = part['text'][left:right].strip(' .:')
            phrase = re.sub(r'\s+(?:trong|trên|theo|ở)$', '', phrase, flags=re.IGNORECASE)
            if len(_fold(phrase).split()) < 2:
                continue
            local = part['text'].index(phrase, left)
            sources.append({**part, 'text': phrase, 'field': 'source',
                'span': {'start': part['span']['start'] + local,
                         'end': part['span']['start'] + local + len(phrase)}})
    return sources, negative


def _period_key(period):
    return period.get('kind'), period.get('start') or None, period.get('end')


def _calendar_text(period):
    def day(value):
        return '/'.join(reversed(value.split('-')))
    return ('tại ngày ' + day(period['end']) if period['kind'] == 'instant'
            else 'từ ' + day(period['start']) + ' đến ' + day(period['end']))


def preserve_requirements(result, question, context, history=()):
    """Only amend an already guarded SEARCH; no AI proposal earns authority."""
    if not isinstance(result, dict) or result.get('action') != 'SEARCH':
        return deepcopy(result)
    prepared = project_history(history, context['document_id'])
    value = deepcopy(result)
    original_query = value.get('resolved_question')
    if not isinstance(original_query, str) or not original_query.strip():
        raise ProposalValidationError('REQUIREMENTS_NEED_VALIDATED_QUERY')
    if value.get('original_question') != question:
        raise ProposalValidationError('REQUIREMENTS_ORIGINAL_QUESTION_DRIFT')
    intent = (value.get('ai_interpretation') or {}).get('intent') or {}
    basis = value.get('intent_confirmation') or {}
    if basis.get('needed') is True or basis.get('required') is True:
        raise ProposalValidationError('REQUIREMENTS_CANNOT_BYPASS_CONFIRMATION')
    # Clarifications projected by the old state machine retain only the latest
    # confirmed role. A later explicit source phrase supersedes an older one.
    texts = [(question, 'USER_TEXT')]
    if _is_followup(question):
        prior = next((item for item in reversed(prepared) if item.get('kind') == 'confirmed_intent'), None)
        if prior:
            texts.insert(0, (prior['original_question'], 'CONFIRMED_HISTORY'))
    texts.extend((item['value'], 'USER_CONFIRMED') for item in prepared if item.get('kind') == 'user_clarification')
    sources, exclusions = [], []
    for text, origin in texts:
        found, negative = _source_spans(text, origin)
        exclusions.extend(negative)
        if found:
            sources = found
    operations = []
    if not comparison_cancelled(question, prepared):
        for text, origin in texts:
            positive, _ = _parts(text, origin)
            found = [{**part, 'field': 'operation'} for part in positive if _OPERATION.search(_fold(part['text']))]
            if found:
                operations = found
    # Do not turn a negated child/table in the model query into positive search
    # terms. The untouched original/exclusions remain available to the answer.
    positive_query, query_exclusions = _parts(original_query, 'MODEL_QUERY_NOT_AUTHORITY')
    query = '; '.join(part['text'] for part in positive_query).strip()
    additions = []
    def add(text, field, origin, proof=None):
        nonlocal query
        if _fold(text) and _fold(text) not in _fold(query):
            query = query.rstrip(' .;') + '; ' + text
            additions.append({'field': field, 'text': text, 'origin': origin,
                              **({'proof': deepcopy(proof)} if proof else {})})
    for item in sources:
        add(item['text'], 'source', item['origin'], item)
    for metric in intent.get('metrics') or []:
        add(metric, 'metric', 'INHERITED_GUARDED_INTENT')
    periods = intent.get('periods') or []
    flow = bool(periods and all(p['kind'] == 'duration' for p in periods))
    existing = {_period_key(period) for period in parse_periods(query, flow=flow)}
    for period in periods:
        if _period_key(period) not in existing:
            add(_calendar_text(period), 'period', 'INHERITED_GUARDED_INTENT')
    scope = intent.get('scope')
    if scope in ('separate', 'consolidated') and _scope(query) != scope:
        add('báo cáo riêng' if scope == 'separate' else 'báo cáo hợp nhất',
            'scope', 'INHERITED_GUARDED_INTENT')
    for item in operations:
        add(item['text'], 'operation', item['origin'], item)
    trace = {'version': VERSION, 'original_resolved_query': original_query,
        'source_requirements': sources, 'operation_requirements': operations,
        'excluded_user_clauses': exclusions, 'excluded_query_clauses': query_exclusions,
        'added_requirements': additions, 'financial_answer_generated': False,
        'user_requirement_is_source_fact': False, 'semantic_answer_verified': False,
        'provider_prompt_changed': False, 'confirmed_history_supersedes_old_fields': True}
    if not query or len(query) > 4000:
        value.update(action='NEEDS_REVIEW', resolved_question=None,
            reason='USER_REQUIREMENT_QUERY_BUDGET',
            message='Yêu cầu đã rõ nhưng quá dài để giữ đủ trong câu tìm kiếm. Vui lòng rút gọn hoặc chuyển review.')
        trace['status'] = 'NOT_TRUNCATED_NEEDS_REVIEW'
    else:
        value['resolved_question'] = query
        trace['status'] = 'MISSING_REQUIREMENTS_PRESERVED' if additions or query_exclusions else 'UNCHANGED_REQUIREMENTS_PRESENT'
    value['query_requirements'] = trace
    # The existing API intentionally strips arbitrary interpreter metadata but
    # journals session facts. These are user-request provenance, never PDF facts.
    compact = {'version': VERSION, 'status': trace['status'],
        'original_resolved_query_sha256': hashlib.sha256(original_query.encode('utf8')).hexdigest(),
        'resolved_query_sha256': hashlib.sha256(query.encode('utf8')).hexdigest(),
        'source_requirements': deepcopy(sources), 'operation_requirements': deepcopy(operations),
        'excluded_clause_proofs': [{key: item[key] for key in ('origin', 'span', 'owner_sha256')}
                                  for item in exclusions],
        'added_fields': sorted({item['field'] for item in additions}),
        'user_requirement_is_source_fact': False, 'financial_answer_generated': False}
    facts = deepcopy(value.get('facts') or {})
    facts['query_requirements'] = compact
    if len(json.dumps(facts, ensure_ascii=False)) > 16000:
        # Referencing original literal positions loses no source/intent data;
        # original question and confirmed user turns remain server-bound.
        for field in ('source_requirements', 'operation_requirements'):
            compact[field] = [{key: item[key] for key in ('origin', 'span', 'owner_sha256', 'field')}
                              for item in compact[field]]
        compact['literal_text_location'] = 'SERVER_BOUND_ORIGINAL_OR_CONFIRMED_USER_TURN'
    value['facts'] = facts
    return value


def validate_reply(reply, question, context, history=()):
    return preserve_requirements(previous.validate_reply(reply, question, context, history), question, context, history)


class AIQuestionInterpreterRequirements(previous.AIQuestionInterpreterConfirm):
    def __call__(self, question, engine_or_context, history=(), *, record_id=None):
        context = engine_or_context if isinstance(engine_or_context, dict) else build_context(engine_or_context)
        result = super().__call__(question, context, history, record_id=record_id)
        try:
            return preserve_requirements(result, question, context, history)
        except ProposalValidationError as error:
            raise InterpreterUnavailable('AI_INTERPRETER_CONTRACT_REJECTED:' + str(error)) from None


AIQuestionInterpreterConfirm = AIQuestionInterpreterRequirements


def experiment_policy():
    return {**previous.experiment_policy(), 'requirement_preservation_version': VERSION,
        'provider_prompt_changed': False, 'literal_user_source_and_operation_preservation': True,
        'no_financial_answer_generated': True, 'query_limit': 4000}
