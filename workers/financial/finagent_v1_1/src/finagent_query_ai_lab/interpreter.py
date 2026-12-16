"""Strict proposal boundary for an experimental, injected Gemini interpreter.

No key loading, clients, file reads, service modification or network transport is
constructed here. Caller-owned transport keeps its existing immutable receipts.
Validation is structural and bounded provenance validation, not a semantic oracle.
"""
from __future__ import annotations

from calendar import monthrange
from copy import deepcopy
from datetime import date
import hashlib
import json
import re
import unicodedata

from .prompt import ORIGINS, RELATIONS, RESPONSE_SCHEMA, SYSTEM_PROMPT

MODEL = 'gemini-3.5-flash-lite'
VERSION = 'ai_primary_question_interpreter_lab_v1'


class ProposalValidationError(ValueError):
    pass


def _require(condition, code):
    if not condition:
        raise ProposalValidationError(code)


def _text(value, limit=4000, *, empty=False):
    _require(isinstance(value, str) and len(value) <= limit and (empty or bool(value.strip()))
        and not any(ord(c) < 32 and c not in '\n\t' for c in value), 'INVALID_TEXT')
    return value


def _keys(value, expected):
    _require(type(value) is dict and set(value) == set(expected), 'UNEXPECTED_OR_MISSING_FIELDS')


def _fold(value):
    value = unicodedata.normalize('NFD', value.casefold().replace('đ', 'd'))
    return ' '.join(''.join(c for c in value if not unicodedata.combining(c)).split())


def _period(value):
    _require(type(value) is dict and set(value) >= {'kind', 'start', 'end'}, 'INVALID_PERIOD')
    _require(value['kind'] in {'instant', 'duration'}, 'INVALID_PERIOD_KIND')
    start = value['start'] or None
    _require(type(value['end']) is str and re.fullmatch(r'\d{4}-\d{2}-\d{2}', value['end']), 'INVALID_PERIOD_END')
    try:
        end = date.fromisoformat(value['end'])
        if start is not None:
            _require(type(start) is str and re.fullmatch(r'\d{4}-\d{2}-\d{2}', start), 'INVALID_PERIOD_START')
            begin = date.fromisoformat(start)
            _require(begin <= end, 'REVERSED_PERIOD')
    except (ValueError, TypeError):
        raise ProposalValidationError('INVALID_CALENDAR_DATE') from None
    _require((value['kind'] == 'instant' and start is None) or
             (value['kind'] == 'duration' and start is not None), 'PERIOD_KIND_BOUNDARY_MISMATCH')
    return {'kind': value['kind'], 'start': start, 'end': value['end']}


def _witnesses(value):
    _require(isinstance(value, list) and len(value) <= 16, 'INVALID_SOURCE_WITNESSES')
    result = []
    for item in value[:4]:
        _require(isinstance(item, dict), 'INVALID_SOURCE_WITNESS')
        if item.get('kind') == 'VALUE_CELL':
            continue
        identity = item.get('source_unit_id', item.get('source_id'))
        quote = item.get('exact_quote')
        if not isinstance(identity, str) or not isinstance(quote, str) or not quote.strip():
            continue
        result.append({'source_unit_id': _text(identity, 200), 'exact_quote': _text(quote, 6000)})
    return result


def _history_intent(item):
    # Only allowlisted intent survives; answer/result/text fields are never sent.
    typed = item.get('intent')
    if isinstance(typed, dict):
        _keys(typed, ['metrics', 'periods', 'scope'])
        metrics = [_text(m['text'], 500) for m in typed['metrics'] if isinstance(m, dict) and isinstance(m.get('text'), str)]
        periods = [_period(p) for p in typed['periods']]
        scope = typed.get('scope', {}).get('value', 'unknown')
        _require(scope in {'unknown', 'separate', 'consolidated'}, 'INVALID_HISTORY_SCOPE')
        return {'metrics': metrics[:8], 'periods': periods[:8], 'scope': scope}
    facts = item.get('facts', item.get('slots', {}))
    _require(isinstance(facts, dict), 'INVALID_CONFIRMED_HISTORY')
    metric = facts.get('metric', {})
    metrics = metric.get('value', []) if metric.get('status') == 'KNOWN' else []
    metrics = [metrics] if isinstance(metrics, str) else metrics
    _require(isinstance(metrics, list) and len(metrics) <= 8, 'INVALID_HISTORY_METRICS')
    p = facts.get('period', {})
    periods = p.get('value', []) if p.get('status') == 'KNOWN' else []
    _require(isinstance(periods, list) and len(periods) <= 8, 'INVALID_HISTORY_PERIODS')
    s = facts.get('scope', {})
    scope = s.get('value') if s.get('status') == 'KNOWN' else 'unknown'
    _require(scope in {'unknown', 'separate', 'consolidated'}, 'INVALID_HISTORY_SCOPE')
    return {'metrics': [_text(m, 500) for m in metrics], 'periods': [_period(p) for p in periods], 'scope': scope}


def prepare_input(question, source_context, history=()):
    """Whitelist source metadata and server-confirmed same-document history."""
    _text(question)
    _require(type(source_context) is dict and source_context.get('source_only') is True, 'SOURCE_ONLY_CONTEXT_REQUIRED')
    doc = _text(source_context.get('document_id'), 128)
    source = _text(source_context.get('source_document_id'), 200)
    title = _text(source_context.get('title', doc), 500)
    refs = {'Q': {'kind': 'question', 'text': question}}
    scope = source_context.get('scope') or {}
    if scope.get('status') == 'KNOWN':
        _require(scope.get('value') in {'separate', 'consolidated'}, 'INVALID_SOURCE_SCOPE')
        proof = _witnesses(scope.get('witnesses', []))
        if proof:
            refs['S'] = {'kind': 'source_scope', 'value': scope['value'], 'witnesses': proof}
    report = source_context.get('report_period')
    if isinstance(report, dict):
        proof = _witnesses(report.get('witnesses', []))
        if proof:
            refs['R'] = {'kind': 'source_period', 'value': _period(report['value']), 'witnesses': proof,
                         'label': 'Canonical report cover period'}
    periods, metrics = source_context.get('period_options', []), source_context.get('metric_options', [])
    _require(isinstance(periods, list) and len(periods) <= 64 and isinstance(metrics, list)
             and len(metrics) <= 64, 'SOURCE_CONTEXT_BUDGET_EXCEEDED')
    for index, item in enumerate(periods):
        proof = _witnesses(item.get('witnesses', []))
        if proof:
            refs['P' + str(index)] = {'kind': 'source_period', 'value': _period(item['value']),
                                     'label': _text(item['label'], 300), 'witnesses': proof}
    for index, item in enumerate(metrics):
        proof = _witnesses(item.get('witnesses', []))
        if proof:
            refs['M' + str(index)] = {'kind': 'source_metric_label', 'label': _text(item['label'], 500), 'witnesses': proof}
    _require(isinstance(history, (list, tuple)) and len(history) <= 12, 'HISTORY_BUDGET_EXCEEDED')
    for index, item in enumerate(history):
        _require(isinstance(item, dict), 'INVALID_HISTORY')
        # Do not accept client guesses or another document as confirmed history.
        _require(item.get('confirmed') is True and item.get('document_id') == doc, 'UNCONFIRMED_OR_CROSS_DOCUMENT_HISTORY')
        if item.get('kind') == 'user_clarification':
            refs['U' + str(index)] = {'kind': 'user_clarification', 'text': _text(item.get('value'), 1500)}
        else:
            _require(item.get('kind') == 'confirmed_intent', 'UNKNOWN_HISTORY_KIND')
            original = item.get('original_question', item.get('question', ''))
            resolved = item.get('resolved_question', original)
            refs['H' + str(index)] = {'kind': 'confirmed_intent', 'original_question': _text(original),
                'resolved_question': _text(resolved), 'intent': _history_intent(item)}
    packet = {'original_question': question, 'selected_document': {'document_id': doc,
        'source_document_id': source, 'display_title': title}, 'reference_catalog': refs}
    _require(len(json.dumps(packet, ensure_ascii=False).encode('utf8')) <= 120000, 'INTERPRETER_INPUT_BUDGET_EXCEEDED')
    return packet


def make_request(question, source_context, history=()):
    packet = prepare_input(question, source_context, history)
    return {'systemInstruction': {'parts': [{'text': SYSTEM_PROMPT}]},
        'contents': [{'role': 'user', 'parts': [{'text': json.dumps(packet, ensure_ascii=False, allow_nan=False)}]}],
        'generationConfig': {'temperature': 0, 'maxOutputTokens': 2048,
            'responseMimeType': 'application/json', 'responseSchema': deepcopy(RESPONSE_SCHEMA)}}


def _strict_pairs(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, 'DUPLICATE_JSON_KEY')
        result[key] = value
    return result


def _support(item, refs, *, scope=False):
    origin, identities = item.get('origin'), item.get('support_refs')
    _require(origin in ORIGINS or (scope and origin == 'UNRESOLVED'), 'INVALID_ORIGIN')
    _require(isinstance(identities, list) and len(identities) <= 8
             and all(type(r) is str and r in refs for r in identities)
             and len(set(identities)) == len(identities), 'INVALID_SUPPORT_REFS')
    if origin == 'UNRESOLVED':
        _require(not identities, 'UNRESOLVED_WITH_PROOF')
        return
    _require(bool(identities), 'KNOWN_FIELD_REQUIRES_SUPPORT')
    needed = {'QUESTION': 'question', 'USER_CLARIFICATION': 'user_clarification',
              'CONFIRMED_HISTORY': 'confirmed_intent', 'SOURCE_CONTEXT': 'source_scope' if scope else 'source_period'}[origin]
    _require(any(refs[r]['kind'] == needed for r in identities), 'ORIGIN_SUPPORT_MISMATCH')


def _anchor_periods(ref):
    if ref['kind'] == 'source_period':
        return [ref['value']]
    return ref.get('intent', {}).get('periods', []) if ref['kind'] == 'confirmed_intent' else []


def _shift(value, relation):
    value = deepcopy(value)
    if relation == 'SAME_PERIOD_PREVIOUS_YEAR':
        for field in ('start', 'end'):
            if value[field]:
                previous = date.fromisoformat(value[field])
                value[field] = previous.replace(year=previous.year - 1,
                    day=min(previous.day, monthrange(previous.year - 1, previous.month)[1])).isoformat()
        return value
    if value['kind'] != 'duration':
        return None
    begin, end = date.fromisoformat(value['start']), date.fromisoformat(value['end'])
    if begin.day != 1 or end.year != begin.year or end.month - begin.month != 2 or end.day != monthrange(end.year, end.month)[1]:
        return None
    year, first = divmod(begin.year * 12 + begin.month - 1 - 3, 12)
    first += 1
    return {'kind': 'duration', 'start': f'{year}-{first:02d}-01',
            'end': f'{year}-{first + 2:02d}-{monthrange(year, first + 2)[1]}'}


def _validate_reply(reply, question, source_context, history=()):
    packet = prepare_input(question, source_context, history)
    refs = packet['reference_catalog']
    if isinstance(reply, str):
        _require(len(reply.encode('utf8')) <= 40000, 'MODEL_REPLY_TOO_LARGE')
        try:
            value = json.loads(reply, object_pairs_hook=_strict_pairs,
                parse_constant=lambda _: (_ for _ in ()).throw(ProposalValidationError('NONFINITE_JSON')))
        except json.JSONDecodeError:
            raise ProposalValidationError('INVALID_JSON_NO_REPAIR') from None
    else:
        value = deepcopy(reply)
    _keys(value, ['action', 'resolved_question', 'intent', 'missing_fields', 'clarification_question', 'options'])
    _require(value['action'] in {'SEARCH', 'CLARIFY'}, 'INVALID_ACTION')
    _text(value['resolved_question'], empty=True)
    _text(value['clarification_question'], 1500, empty=True)
    _keys(value['intent'], ['metrics', 'periods', 'scope'])
    intent = value['intent']
    _require(isinstance(intent['metrics'], list) and len(intent['metrics']) <= 8
        and isinstance(intent['periods'], list) and len(intent['periods']) <= 8, 'INTENT_LIST_BUDGET_EXCEEDED')
    for metric in intent['metrics']:
        _keys(metric, ['text', 'origin', 'support_refs'])
        _text(metric['text'], 500)
        _require(metric['origin'] != 'SOURCE_CONTEXT', 'SOURCE_LABEL_IS_NOT_USER_METRIC_CHOICE')
        _support(metric, refs)
    explicit_text = '\n'.join(r['text'] for r in refs.values() if r['kind'] in {'question', 'user_clarification'})
    folded = _fold(explicit_text)
    for period in intent['periods']:
        _keys(period, ['kind', 'start', 'end', 'origin', 'support_refs', 'relation', 'anchor_ref'])
        _require(type(period['start']) is str, 'PERIOD_START_MUST_BE_STRING_EMPTY_FOR_INSTANT')
        canonical = _period(period)
        _support(period, refs)
        relation, anchor = period['relation'], period['anchor_ref']
        _require(relation in RELATIONS and isinstance(anchor, str), 'INVALID_PERIOD_RELATION')
        if relation == 'EXPLICIT':
            _require(period['origin'] in {'QUESTION', 'USER_CLARIFICATION'} and anchor == '', 'EXPLICIT_PERIOD_ORIGIN_MISMATCH')
        else:
            _require(anchor in refs and anchor in period['support_refs'], 'INVALID_PERIOD_ANCHOR')
            anchors = _anchor_periods(refs[anchor])
            _require(bool(anchors), 'ANCHOR_HAS_NO_CONFIRMED_PERIOD')
            if relation == 'REPORT_CURRENT':
                _require(period['origin'] == 'SOURCE_CONTEXT' and refs[anchor]['kind'] == 'source_period'
                    and canonical in anchors, 'SOURCE_PERIOD_DRIFT')
                _require(not re.search(r'\b(?:ky|quy|nam|dot) (?:truoc|ngoai)\b', folded)
                    or bool(re.search(r'\b(?:ky nay|quy nay|nam nay|hien tai)\b', folded)), 'PREVIOUS_PERIOD_NOT_CURRENT_REPORT')
            elif relation == 'INHERITED':
                _require(period['origin'] == 'CONFIRMED_HISTORY' and refs[anchor]['kind'] == 'confirmed_intent'
                    and canonical in anchors, 'INHERITED_PERIOD_DRIFT')
            else:
                pattern = (r'\b(?:nam truoc|nam ngoai|cung ky|nam lien truoc)\b' if relation == 'SAME_PERIOD_PREVIOUS_YEAR'
                           else r'\b(?:quy truoc|quy lien truoc)\b')
                _require(bool(re.search(pattern, folded)), 'UNANCHORED_PREVIOUS_RELATION')
                _require(any(_shift(p, relation) == canonical for p in anchors), 'RELATIVE_PERIOD_CALCULATION_DRIFT')
    scope = intent['scope']
    _keys(scope, ['value', 'origin', 'support_refs'])
    _require(scope['value'] in {'unknown', 'separate', 'consolidated'}, 'INVALID_SCOPE')
    _support(scope, refs, scope=True)
    if scope['value'] == 'unknown':
        _require(scope['origin'] == 'UNRESOLVED', 'UNKNOWN_SCOPE_CLAIMED_KNOWN')
    else:
        _require(scope['origin'] != 'UNRESOLVED', 'KNOWN_SCOPE_REQUIRES_ORIGIN')
        if scope['origin'] == 'SOURCE_CONTEXT':
            _require(any(refs[r].get('value') == scope['value'] for r in scope['support_refs']
                if refs[r]['kind'] == 'source_scope'), 'SOURCE_SCOPE_DRIFT')
    missing = value['missing_fields']
    _require(isinstance(missing, list) and len(missing) <= 6 and all(type(f) is str and f in
        {'metric', 'period', 'scope', 'basis', 'reference', 'other'} for f in missing)
        and len(set(missing)) == len(missing), 'INVALID_MISSING_FIELDS')
    options = value['options']
    _require(isinstance(options, list) and len(options) <= 6, 'INVALID_OPTIONS')
    for option in options:
        _keys(option, ['label', 'value'])
        _text(option['label'], 240)
        _text(option['value'], 1500)
    if value['action'] == 'SEARCH':
        _require(bool(value['resolved_question'].strip()) and not missing and not options
            and value['clarification_question'] == '', 'SEARCH_CLARIFICATION_CONFLICT')
    else:
        _require(value['resolved_question'] == '' and bool(missing)
            and bool(value['clarification_question'].strip()), 'CLARIFY_REQUIRES_UNRESOLVED_FIELD')
    result = deepcopy(value)
    result.update(status='VALIDATED_INTERPRETATION', original_question=question,
        prompt=value['clarification_question'], semantic_answer_verified=False,
        semantic_intent_verified=False, research_only=True, interpretation_version=VERSION,
        validation={'schema_valid': True, 'support_refs_exist': True,
                    'bounded_calendar_relations_checked': True, 'semantic_guarantee': False})
    # IDs are assigned by the application, never accepted from model JSON.
    result['options'] = [dict(option, id='option_' + str(index) + '_' + hashlib.sha256(
        json.dumps(option, ensure_ascii=False, sort_keys=True).encode('utf8')).hexdigest()[:12])
        for index, option in enumerate(options)]
    return result


def validate_reply(reply, question, source_context, history=()):
    """Reject malformed output; never repair JSON or fall back to rule parsing."""
    try:
        return _validate_reply(reply, question, source_context, history)
    except ProposalValidationError:
        raise
    except (TypeError, AttributeError, KeyError, OverflowError, RecursionError):
        raise ProposalValidationError('INVALID_RESPONSE_STRUCTURE') from None


def experiment_policy():
    canonical = json.dumps(RESPONSE_SCHEMA, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return {'version': VERSION, 'model': MODEL, 'temperature': 0, 'maxOutputTokens': 2048,
        'prompt_sha256': hashlib.sha256(SYSTEM_PROMPT.encode('utf8')).hexdigest(),
        'response_schema_sha256': hashlib.sha256(canonical.encode('utf8')).hexdigest(),
        'primary_interpreter': 'AI', 'source_only_rule_parser_as_fallback': False,
        'semantic_retries': 0, 'model_fallback': False, 'key_rotation': False,
        'semantic_validator_guarantee': False, 'service_modified': False, 'research_only': True}


class AIQuestionInterpreter:
    """Inject a caller-owned provider; construction performs no provider calls."""
    def __init__(self, provider):
        _require(callable(getattr(provider, 'generate', None)), 'PROVIDER_GENERATE_REQUIRED')
        policy = getattr(provider, 'policy', None)
        _require(policy is None or policy.get('model') == MODEL, 'REQUESTED_MODEL_PIN_DRIFT')
        self.provider = provider

    def __call__(self, question, source_context, history=(), *, record_id):
        _require(isinstance(record_id, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,120}', record_id), 'INVALID_RECORD_ID')
        body = make_request(question, source_context, history)
        encoded = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf8')
        common = {'record_id': record_id, 'requested_model': MODEL,
            'request_sha256': hashlib.sha256(encoded).hexdigest(), 'original_question': question,
            'interpretation_version': VERSION, 'research_only': True}
        try:
            terminal = self.provider.generate(body, record_id, len(encoded))
        except Exception as error:
            return {**common, 'status': 'OPERATIONAL_FAILURE', 'action': None,
                'error_type': type(error).__name__, 'semantic_retries': 0}
        if not isinstance(terminal, dict) or terminal.get('api_ok') is not True or terminal.get('status') != 'RESPONSE_COMPLETE':
            return {**common, 'status': 'OPERATIONAL_FAILURE', 'action': None, 'semantic_retries': 0}
        try:
            decision = validate_reply(terminal.get('text'), question, source_context, history)
        except ProposalValidationError as error:
            return {**common, 'status': 'MODEL_OUTPUT_REJECTED', 'action': None,
                'reason_code': str(error), 'semantic_retries': 0}
        return {**decision, **common, 'actual_model_version': terminal.get('actual_model_version'),
            'usage_metadata': terminal.get('usage_metadata'), 'transport_status': terminal.get('terminal_status'),
            'semantic_retries': 0}
