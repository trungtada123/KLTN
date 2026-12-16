"""Bounded, source-proven completion of one explicit current-minus-prior task.

This answer seam reads only the already admitted canonical input. It neither
retrieves evidence nor calls a model. The model selects IDs, never operands.
Raw model output and the review-only release policy are retained verbatim.
"""
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal, InvalidOperation, localcontext
import html
import re
import unicodedata

VERSION = 'task_completion_v1'
_UNIT_LABELS = {'vnd': 'VND', 'thousand_vnd': 'Nghìn VND',
                'million_vnd': 'Triệu VND', 'billion_vnd': 'Tỷ VND'}
_UNIT_KEYS = {'': 'vnd', 'nghin': 'thousand_vnd', 'ngan': 'thousand_vnd',
              'trieu': 'million_vnd', 'ty': 'billion_vnd'}
_UNIT = re.compile(r'\b(?:(trieu|nghin|ngan|ty) )?(?:vnd|dong viet nam)\b')
_DIRECTION = re.compile(r'\b(?:(?:ky (?:sau|nay|hien tai)|hien tai) tru ky truoc|'
                        r'(?:current|later) minus (?:prior|earlier))\b')
_CALC = re.compile(r'\b(?:tru|chenh lech|chenh nhau|minus|subtract|difference)\b')
_EXTRA = re.compile(r'%|\b(?:phan tram|ty le|tang truong|binh quan|trung binh|trung vi|'
                    r'chia|nhan|lam tron|quy doi|cong them|tinh tong|tuyet doi|'
                    r'cong (?:hai|2|cac|tong|voi)|tong (?:hai|2) (?:so|gia tri)|'
                    r'percentage|ratio|multiply|divide|round|average|sum|add)\b')
_BALANCE = re.compile(r'\b(?:bang can doi(?: ke toan)?|bao cao tinh hinh tai chinh)\b')
_NOTE = re.compile(r'\bthuyet minh\s+(\d+(?:\.\d+)*)(?:\s*\(\s*([a-z])\s*\))?')
_DATE = re.compile(r'\b(?:(\d{1,2})\s*[/.-]\s*(\d{1,2})\s*[/.-]\s*((?:19|20)\d{2})|'
                   r'((?:19|20)\d{2})-(\d{2})-(\d{2}))\b')


def _plain(value):
    value = html.unescape(re.sub(r'<[^>]*>', ' ', value or '')).lower().replace('đ', 'd')
    return ' '.join(''.join(c for c in unicodedata.normalize('NFKD', value)
                           if not unicodedata.combining(c)).split())


def _dates(value):
    from datetime import date
    result = set()
    for d, m, y, iy, im, iday in _DATE.findall(_plain(value)):
        try:
            result.add(date(int(y or iy), int(m or im), int(d or iday)).isoformat())
        except ValueError:
            pass
    return result


def _decimal(text):
    """Strict exact source parser; ambiguous single three-digit separator holds."""
    value = text.strip().replace('\u2212', '-')
    negative = value.startswith('(') and value.endswith(')')
    if negative:
        value = value[1:-1]
    if negative and value.startswith(('-', '+')):
        return None
    if len(value) > 100:
        return None
    if re.fullmatch(r'[+-]?\d+', value):
        normalized = value
    elif re.fullmatch(r'[+-]?\d{1,3}(?:\.\d{3}){2,}(?:,\d+)?', value):
        normalized = value.replace('.', '').replace(',', '.')
    elif re.fullmatch(r'[+-]?\d{1,3}(?:,\d{3}){2,}(?:\.\d+)?', value):
        normalized = value.replace(',', '')
    elif re.fullmatch(r'[+-]?\d{1,3}(?:\.\d{3})+,\d+', value):
        normalized = value.replace('.', '').replace(',', '.')
    elif re.fullmatch(r'[+-]?\d{1,3}(?:,\d{3})+\.\d+', value):
        normalized = value.replace(',', '')
    elif re.fullmatch(r'[+-]?\d+[.,]\d+', value) and not re.fullmatch(r'[+-]?\d+[.,]\d{3}', value):
        normalized = value.replace(',', '.')
    else:
        return None
    try:
        result = Decimal(normalized)
    except InvalidOperation:
        return None
    return -result if negative else result


def _numeric_cell(text):
    """Include ambiguous/missing numeric forms in the selected-cell guard."""
    text = text.strip()
    return bool(re.fullmatch(r'[\d.,()+\s\-−]+', text) or text in {'—', '–'})


def _format(value):
    text = format(value, 'f')
    whole, dot, fraction = text.partition('.')
    sign = '-' if whole.startswith('-') and value else ''
    whole = whole.lstrip('-+')
    groups = []
    while whole:
        groups.append(whole[-3:])
        whole = whole[:-3]
    fraction = fraction.rstrip('0')
    return sign + '.'.join(reversed(groups)) + (',' + fraction if fraction else '')


def _phrase(label, text):
    return len(label.split()) >= 2 and bool(re.search(r'(?<!\w)' + re.escape(label) + r'(?!\w)', text))


def _span(source):
    return ((source.get('grounding') or {}).get('range') or {})


def _witnesses(prepared, cell, dimension):
    """Require resolved metadata AND literal canonical same-column witnesses."""
    catalog = prepared['source_catalog']
    state = prepared.get('source_context_states', {}).get(cell['source_id'], {}).get(dimension) or {}
    if state.get('status') != 'VERIFIED':
        return None, []
    value, ids = state.get('value'), []
    for witness in state.get('witnesses', []):
        sid = witness.get('source_unit_id')
        source = catalog.get(sid, {})
        quote = witness.get('exact_quote')
        if (not quote or quote not in source.get('text', '') or sid == cell['source_id']
                or source.get('table_id') != cell['table_id'] or source.get('col') != cell['col']
                or source.get('row', cell['row']) >= cell['row']):
            continue
        if dimension == 'period':
            if (isinstance(value, dict) and value.get('period_kind') == 'instant'
                    and _dates(quote) == {value.get('period_end')}):
                ids.append(sid)
        elif dimension == 'unit' and {_UNIT_KEYS[m] for m in _UNIT.findall(_plain(quote))} == {value}:
            ids.append(sid)
    return (value, ids) if ids else (None, [])


def _owner(prepared, table, cells, question):
    """Prove requested table role from canonical ownership, never the query alone."""
    catalog = prepared['source_catalog']
    contexts = []
    for hit in prepared['evidence_payload'].get('evidence_top5', []):
        if catalog.get(hit.get('evidence_id'), {}).get('table_id') == table['source_id']:
            contexts.extend(hit.get('source_context', {}).get('items', []))
    related = {}
    for item in contexts:
        source = catalog.get(item.get('source_unit_id'), {})
        if (source.get('page') == table['page'] and source.get('text') == item.get('quote')
                and source.get('locator_precision') == 'BLOCK'):
            related[source['source_id']] = source
    start = _span(table).get('start')
    if type(start) is not int:
        return None
    # Reuse the frozen scope owner's exact report-title and balance-title rules.
    from finagent_primary_scope import _balance_title, _report_title
    from finagent_source_aware.scope import ScopeIndex
    index = ScopeIndex(prepared)
    if _BALANCE.search(question):
        title = (index.tables.get(table['source_id']) or {}).get('title') or _balance_title(index, table, contexts)
        if not title or _NOTE.search(question):
            return None
        owners, role = [title], 'BALANCE'
    else:
        headers = [c for c in cells if c['row'] < min(x['row'] for x in cells if _decimal(x['text']) is not None)
                   and len(_plain(c['text']).split()) >= 3 and _phrase(_plain(c['text']), question)
                   and not _dates(c['text'])]
        adjacent = [s for s in related.values() if type(_span(s).get('end')) is int
                    and 0 <= start - _span(s)['end'] <= 10]
        reports = list(_report_title(index, contexts, table))
        references = _NOTE.findall(question)
        if not headers or len(adjacent) != 1 or len(reports) != 1 or len(references) != 1:
            return None
        number, part = references[0]
        text = _plain(adjacent[0]['text']).replace('*', '').replace('_', '')
        if (not re.search(r'(?<![\d.])' + re.escape(number) + r'(?![\d.])', text)
                or (part and not re.search(r'\(\s*' + re.escape(part) + r'\s*\)', text))):
            return None
        owners, role = [*headers, adjacent[0], reports[0]], 'EXPLICIT_NOTE_TABLE'
    requested_scope = set(re.findall(r'\b(?:rieng|hop nhat)\b', question))
    source_scope = set(re.findall(r'\b(?:rieng|hop nhat)\b', _plain(owners[-1]['text'])))
    if len(source_scope) != 1 or (requested_scope and requested_scope != source_scope):
        return None
    return role, sorted(source_scope), list(dict.fromkeys(s['source_id'] for s in owners))


def complete_request(prepared, parsed, *, parse=None):
    """Return ``(answer, decision)``; append only one proven exact subtraction.

    Unprovable requested calculations remain visible for human review. Existing
    contract errors are never repaired. No provider or retriever is available at
    this seam, and no model prose supplies a numeric operand or a unit.
    """
    from source_id_contract_v1 import parse_id_answer, validate_prepared_input
    parse = parse or parse_id_answer

    def preserve(reason):
        return parsed, {'action': 'PRESERVE', 'reason': reason, 'version': VERSION}

    def review(reason):
        result = deepcopy(parsed)
        result.update(status='NEEDS_REVIEW', human_review_required=True,
                      semantic_answer_verified=False, automatic_release_authorized=False)
        return result, {'action': 'NEEDS_REVIEW', 'reason': reason, 'version': VERSION}

    if parsed.get('status') != 'ANSWER_DRAFT' or not parsed.get('citation_validation', {}).get('valid'):
        return preserve('KEEP_CONTRACT_OR_OPERATIONAL_OUTCOME')
    user = prepared.get('evidence_payload', {}).get('user_request') or {}
    if (user.get('origin') != 'SERVER_BOUND_SAME_DOCUMENT_USER_TEXT'
            or user.get('model_proposal_is_user_confirmation') is not False):
        return preserve('NO_SERVER_BOUND_USER_TASK')
    original = user.get('original_question')
    confirmations = user.get('confirmed_clarifications', [])
    if not isinstance(original, str) or not isinstance(confirmations, list) or not all(isinstance(x, str) for x in confirmations):
        return preserve('NO_SERVER_BOUND_USER_TASK')
    question = _plain(' '.join((original, *confirmations)))
    if not _CALC.search(question):
        return preserve('NO_EXPLICIT_SUBTRACTION_TASK')
    operation_text = question.replace('bao cao tinh hinh tai chinh', '')
    extra_task = re.search(r'(?<!chua )(?<!khong )\btinh\s+(?!(?:chenh lech|hieu)\b)', operation_text)
    if (len(_DIRECTION.findall(question)) != 1 or len(re.findall(r'\b(?:tru|minus|subtract)\b', question)) != 1
            or _EXTRA.search(question) or extra_task
            or re.search(r'\b(?:khong|dung)\b.{0,30}' + _DIRECTION.pattern, question)
            or re.search(r'\b(?:khong (?:dung|lay|hoi|phai|chap nhan|cho phep)|loai tru)\b', question)):
        return review('UNSUPPORTED_OR_AMBIGUOUS_OPERATION')
    tail = question[_DIRECTION.search(question).end():].strip(' ,.;:!?')
    if tail and not re.fullmatch(r'chi (?:dung|lay) (?:bang|nguon|thuyet minh) [\w ()]+', tail):
        return review('ADDITIONAL_OPERATION_NOT_PROVEN')
    dates = _dates(question)
    if len(dates) != 2:
        return review('EXACT_TWO_EXPLICIT_DATES_REQUIRED')
    try:
        validate_prepared_input(prepared)
        # Reparse the unchanged selected claims to catch fabricated validity flags.
        checked = parse({'status': 'ANSWER', 'claims': parsed.get('claims')}, prepared)
    except (ValueError, TypeError, KeyError):
        return preserve('PREPARED_OR_CITATION_INPUT_INVALID')
    if checked.get('status') != 'ANSWER_DRAFT':
        return preserve('PREPARED_OR_CITATION_INPUT_INVALID')
    catalog = prepared['source_catalog']
    selected = set(sid for claim in checked['claims'] for sid in claim['source_ids'])
    operands = [catalog[sid] for sid in sorted(selected) if catalog[sid].get('locator_precision') == 'CELL'
                and _numeric_cell(catalog[sid]['text'])]
    if len(operands) != 2 or any(_decimal(cell['text']) is None for cell in operands):
        return review('EXACT_TWO_SELECTED_NUMERIC_CELLS_REQUIRED')
    first, second = operands
    if (first.get('table_id') != second.get('table_id') or first['row'] != second['row']
            or first['col'] == second['col']):
        return review('OPERANDS_NOT_ONE_CANONICAL_ROW')
    tid, row = first['table_id'], first['row']
    table = catalog.get(tid, {})
    if table.get('locator_precision') != 'TABLE':
        return review('CANONICAL_TABLE_NOT_PROVEN')
    cells = [s for s in catalog.values() if s.get('table_id') == tid and s.get('locator_precision') == 'CELL']
    labels = [s for s in cells if s['row'] == row and s['col'] < min(first['col'], second['col'])
              and _decimal(s['text']) is None and _phrase(_plain(s['text']), question)]
    if len(labels) != 1:
        return review('SINGLE_REQUESTED_ROW_LABEL_NOT_PROVEN')
    # Match all requested metric rows, so a separately requested parent, child or
    # second metric cannot silently disappear behind the selected numeric pair.
    from finagent_statement_catalog_v3.lookup import _maximal_requested
    row_labels = {_plain(s['text']) for s in catalog.values() if s.get('locator_precision') == 'CELL'
                  and s.get('col') == 0 and _phrase(_plain(s['text']), question)
                  and any(c.get('table_id') == s.get('table_id') and c.get('row') == s.get('row')
                          and c.get('col', 0) > 0 and _decimal(c['text']) is not None for c in catalog.values())}
    if _maximal_requested(row_labels, question) != {_plain(labels[0]['text'])}:
        return review('MULTIPLE_REQUESTED_METRICS_OUTSIDE_POLICY')
    owner = _owner(prepared, table, cells, question)
    if not owner:
        return review('REQUESTED_SOURCE_ROLE_OR_SCOPE_NOT_PROVEN')
    proven = []
    for cell in operands:
        period, period_ids = _witnesses(prepared, cell, 'period')
        unit, unit_ids = _witnesses(prepared, cell, 'unit')
        if not period or period.get('period_end') not in dates or unit not in _UNIT_LABELS:
            return review('PERIOD_OR_UNIT_NOT_CANONICALLY_PROVEN')
        proven.append({'cell': cell, 'date': period['period_end'], 'unit': unit,
                       'period_ids': period_ids, 'unit_ids': unit_ids})
    if {p['date'] for p in proven} != dates or len({p['unit'] for p in proven}) != 1:
        return review('PERIOD_OR_UNIT_CONFLICT')
    requested_units = {_UNIT_KEYS[m] for m in _UNIT.findall(question)}
    if requested_units and requested_units != {proven[0]['unit']}:
        return review('REQUESTED_UNIT_CONVERSION_OUTSIDE_POLICY')
    # There must be one eligible canonical pair, including duplicate rows/tables
    # in this exact admitted catalog. Model selection cannot break a source tie.
    candidates = []
    possible_labels = [s for s in catalog.values() if s.get('locator_precision') == 'CELL'
                       and s.get('col') == labels[0]['col'] and _plain(s['text']) == _plain(labels[0]['text'])]
    for label in possible_labels:
        candidate_table = catalog.get(label.get('table_id'), {})
        candidate_cells = [s for s in catalog.values() if s.get('table_id') == label.get('table_id')
                           and s.get('locator_precision') == 'CELL']
        row_cells = [s for s in candidate_cells if s['row'] == label['row'] and s['col'] > label['col']
                     and _decimal(s['text']) is not None]
        eligible = []
        for cell in row_cells:
            period, _ = _witnesses(prepared, cell, 'period')
            unit, _ = _witnesses(prepared, cell, 'unit')
            if period and period.get('period_end') in dates and unit == proven[0]['unit']:
                eligible.append((cell['source_id'], period['period_end']))
        if (len(eligible) >= 2 and {date for _, date in eligible} == dates
                and candidate_table.get('locator_precision') == 'TABLE'
                and _owner(prepared, candidate_table, candidate_cells, question)):
            candidates.append({sid for sid, _ in eligible})
    if candidates != [{cell['source_id'] for cell in operands}]:
        return review('CANONICAL_OPERAND_PAIR_NOT_UNIQUE')
    current, prior = sorted(proven, key=lambda x: x['date'], reverse=True)
    minuend, subtrahend = (_decimal(x['cell']['text']) for x in (current, prior))
    with localcontext() as context:
        context.prec = max(100, len(str(minuend)) + len(str(subtrahend)) + 3)
        difference = minuend - subtrahend
    source_ids = list(dict.fromkeys([current['cell']['source_id'], prior['cell']['source_id'],
        labels[0]['source_id'], *current['period_ids'], *prior['period_ids'],
        *current['unit_ids'], *prior['unit_ids'], *owner[2]]))
    day = lambda value: '/'.join(reversed(value.split('-')))
    formula = f'{_format(minuend)} - ({_format(subtrahend)}) = {_format(difference)}'
    text = (f'{html.unescape(re.sub(r"<[^>]*>", " ", labels[0]["text"])).strip()}: '
            f'chênh lệch kỳ sau ({day(current["date"])}) trừ kỳ trước ({day(prior["date"])}) '
            f'là {formula} {_UNIT_LABELS[current["unit"]]}.')
    generated_claim = {'text': text, 'source_ids': source_ids}
    markers = parsed.get('backend_generated_claims') or []
    if (markers and checked['claims'][-1] == generated_claim
            and markers[-1].get('origin') == 'BACKEND_EXACT_DECIMAL_SUBTRACTION'
            and markers[-1].get('version') == VERSION
            and markers[-1].get('claim_index') == len(checked['claims']) - 1
            and markers[-1].get('operand_source_ids') == [current['cell']['source_id'], prior['cell']['source_id']]
            and markers[-1].get('formula') == formula
            and not any(_CALC.search(_plain(c['text'])) or '=' in c['text'] for c in checked['claims'][:-1])):
        return preserve('EXISTING_BACKEND_DIFFERENCE_IS_PROVEN')
    # Existing arithmetic is left to review; never conceal or repair model math.
    if any(_CALC.search(_plain(c['text'])) or '=' in c['text'] for c in checked['claims']):
        return review('EXISTING_MODEL_ARITHMETIC_REQUIRES_REVIEW')
    claims = [*deepcopy(checked['claims']), generated_claim]
    appended = parse({'status': 'ANSWER', 'claims': claims}, prepared)
    if appended.get('status') != 'ANSWER_DRAFT':
        return review('GENERATED_CLAIM_CITATION_CONTRACT_INVALID')
    result = {**deepcopy(parsed), **appended, 'raw_model_output': deepcopy(parsed.get('raw_model_output'))}
    provenance = {'version': VERSION, 'origin': 'BACKEND_EXACT_DECIMAL_SUBTRACTION',
        'claim_index': len(claims) - 1, 'operation': 'CURRENT_MINUS_PRIOR',
        'operand_source_ids': [current['cell']['source_id'], prior['cell']['source_id']],
        'operand_dates': [current['date'], prior['date']], 'operand_source_text':
        [current['cell']['text'], prior['cell']['text']], 'unit': current['unit'],
        'source_role': owner[0], 'source_scope': owner[1], 'formula': formula,
        'result_decimal': format(difference, 'f'), 'source_ids': source_ids,
        'numeric_operand_origin': 'CANONICAL_SOURCE_CELL_TEXT_ONLY'}
    result['backend_generated_claims'] = [*deepcopy(parsed.get('backend_generated_claims', [])), provenance]
    return result, {'action': 'APPEND_PROVEN_DIFFERENCE', 'reason': 'ONE_EXPLICIT_TASK_ONE_CANONICAL_PAIR',
                    **deepcopy(provenance)}


__all__ = ['VERSION', 'complete_request']
