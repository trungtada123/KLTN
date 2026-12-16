"""Expose one source-proven, expressly requested currency-risk table.

This is additional model evidence, not a raw Top5 retrieval success. Selection
uses the user's source requirement but every table/row/date/unit/scope fact must
have an independent canonical source witness. Unknown or competing tables stay
unattached. No company, question ID, answer value or Gold label is consulted.
"""
from copy import deepcopy
import hashlib
import json
import re
import unicodedata

from citation_contract_v1 import _source_record
from source_id_contract_v1 import validate_prepared_input
from source_context_resolver_v1 import resolve_source_context, fold, visible
from source_witness_period_catalog_v2 import _canonical, _body_rows, _column_headers, _period_with_headers
from source_metric_binding_v1 import metric_identity
from finagent_primary_scope import _dates, _label, _same_phrase, _SCOPE
from finagent_query_requirements.core import _parts, _source_spans
from finagent_table_input_recovery import _table, _sid, _numeric

VERSION = 'explicit_source_currency_risk_context_v1'
_CURRENCIES = {'usd', 'eur', 'jpy', 'aud', 'cad', 'sgd', 'gbp', 'hkd', 'chf', 'cny', 'vang', 'gold'}
_TOTAL = {'tong cong', 'tong', 'total'}
_EXPLICIT_FX_ROLE = re.compile(r'^bang (?:(?:phan tich )?rui ro tien te|phan tich ngoai te)\b')
_SHORT_ACCENTED_FX_ROLE = re.compile(r'^bảng\s+ngoại\s+tệ\b')
_REPORT_CONTEXT = re.compile(r'^bao cao tai chinh(?:\s|$)')


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode('utf8')).hexdigest()


def _span(source):
    return (source.get('grounding') or {}).get('range') or {}


def _positive(text):
    return ' '.join(item['text'] for item in _parts(text, 'USER_REQUEST')[0])


def _named_sources(text):
    # Preserve accents when deciding whether the short phrase is a table name.
    # "bằng ngoại tệ" is a unit/basis phrase, never "bảng ngoại tệ".
    normalized = unicodedata.normalize('NFC', text)
    sources, _ = _source_spans(normalized, 'USER_REQUEST')
    return [item['text'] for item in sources
            if not _REPORT_CONTEXT.match(fold(item['text']))]


def _explicit_fx_role(text):
    return bool(_EXPLICIT_FX_ROLE.match(fold(text))
                or _SHORT_ACCENTED_FX_ROLE.match(text.casefold()))


def _request(prepared):
    request = prepared.get('evidence_payload', {}).get('user_request') or {}
    if (request.get('origin') != 'SERVER_BOUND_SAME_DOCUMENT_USER_TEXT'
            or request.get('model_proposal_is_user_confirmation') is not False
            or not isinstance(request.get('original_question'), str)):
        return None
    original = request['original_question']
    confirmed = request.get('confirmed_clarifications') or []
    if not isinstance(confirmed, list) or any(not isinstance(value, str) for value in confirmed):
        return None
    # A later explicit source choice wins. Ordinary period/metric replies cannot
    # turn an omitted source name into a new source fact.
    source_text = _positive(original)
    sources = _named_sources(original)
    for text in confirmed:
        named = _named_sources(text)
        if named:
            source_text = _positive(text)
            sources = named
    if not sources or not all(_explicit_fx_role(source) for source in sources):
        return None
    text = _positive(' '.join([original, *confirmed]))
    dates = _dates(text)
    scopes = set(_SCOPE.findall(fold(source_text))) or set(_SCOPE.findall(fold(text)))
    if not dates or len(dates) > 2 or len(scopes) > 1:
        return None
    return {'source_text': source_text, 'text': text, 'dates': dates,
        'scope': next(iter(scopes), None)}


def _context_proofs(index, table):
    context = index.get('contexts', {}).get(table['table_id']) or {}
    if context.get('scope_conflict'):
        return None
    start = _span(table).get('start')
    if type(start) is not int:
        return None
    rows = [row for row in context.get('rows', ())
        if index['registry'].get(row.get('source_unit_id')) == row
        and row.get('source_document_id') == index['source_document_id']
        and row.get('page') == table['page'] and row.get('source_type') not in ('table', 'table_cell')]
    role = []
    reports = []
    for row in rows:
        lines = [fold(line).strip(' #*_') for line in row['text'].splitlines()]
        is_role = any(re.match(r'^(?:(?:\([a-zivx]+\)|[a-zivx0-9]+[.)])\s*)?rui ro tien te(?:\s|$)', line)
                      for line in lines)
        end = _span(row).get('end')
        if is_role and type(end) is int and 0 <= start - end <= 10:
            role.append(row)
        if any(re.search(r'\b(?:thuyet minh )?bao cao tai chinh (?:rieng|hop nhat)\b', line) for line in lines):
            report_scopes = set(_SCOPE.findall(fold(row['text'])))
            if len(report_scopes) == 1:
                reports.append((row, next(iter(report_scopes))))
    if len(role) != 1 or len(reports) != 1:
        return None
    return {'heading': role[0], 'report': reports[0][0], 'scope': reports[0][1]}


def _foreign_total(table):
    by_row = {}
    for cell in table['cells']:
        by_row.setdefault(cell['row'], []).append(cell)
    found = []
    for number, row in sorted(by_row.items())[:4]:
        names = {fold(visible(cell['markdown'])).strip(' :'): cell for cell in row if visible(cell['markdown']).strip()}
        currencies = set(names) & _CURRENCIES
        total = set(names) & _TOTAL
        if len(currencies) >= 3 and len(total) == 1:
            if any(re.search(r'\b(?:vnd|noi te|dong viet nam)\b', name) for name in names):
                continue
            if set(names) - _CURRENCIES - _TOTAL - {'khac', 'other', 'ngoai te khac'}:
                continue
            found.append({'row': number, 'total_col': names[next(iter(total))]['col'],
                          'header_ids': [_sid(names[name]) for name in sorted(currencies | total)]})
    return found[0] if len(found) == 1 else None


def _safe_states(index, table, cell):
    identity = {'candidate_id': _sid(cell), 'source_document_id': index['source_document_id'],
        'table_id': table['table_id'], 'page': table['page'], 'row': cell['row'],
        'col': cell['col'], 'value': cell['markdown']}
    state = resolve_source_context(identity, index)
    canonical = _canonical(index, table)
    body = _body_rows(canonical)
    headers = _column_headers(canonical, min(body)) if body else []
    if state.get('period', {}).get('status') != 'CONTRADICTED':
        computed = _period_with_headers(identity, table, cell, index, headers)
        if (state.get('period', {}).get('status') == 'VERIFIED'
                and computed.get('status') == 'VERIFIED'
                and state['period']['value'] != computed['value']):
            return None
        state['period'] = computed
    allowed = {_sid(item) for item in table['cells']}
    allowed |= {row['source_unit_id'] for row in index.get('contexts', {}).get(table['table_id'], {}).get('rows', ())}
    for key in ('period', 'unit'):
        item = state.get(key) or {}
        if item.get('status') != 'VERIFIED' or not item.get('witnesses'):
            return None
        for proof in item['witnesses']:
            source = index['registry'].get(proof.get('source_unit_id'))
            if (source is None or source['source_unit_id'] not in allowed
                    or source['text'] != proof.get('exact_quote') or source['page'] != proof.get('page')):
                return None
    return state


def locate(document, prepared):
    """Find an independently proved unique table; return no ambiguous proposal."""
    request = _request(prepared)
    if request is None:
        return {'reason': 'NO_SUPPORTED_EXPLICIT_CURRENCY_RISK_REQUIREMENT', 'selection': None}
    index = document.index
    candidates = []
    for tid in index['tables']:
        canonical = _table(index, tid)
        if not canonical:
            continue
        table, _ = canonical
        proofs = _context_proofs(index, table)
        foreign = _foreign_total(table)
        if not proofs or not foreign or request['scope'] and proofs['scope'] != request['scope']:
            continue
        leading = [cell for cell in table['cells'] if cell['col'] == 0 and cell['row'] > foreign['row']
            and not _numeric(cell['markdown']) and _same_phrase(_label(metric_identity(cell['markdown'])), fold(request['text']))]
        # Distinct or repeated labels leave interpretation to review, not this lane.
        if len(leading) != 1:
            continue
        label = leading[0]
        values = [cell for cell in table['cells'] if cell['row'] == label['row']
                  and cell['col'] == foreign['total_col'] and _numeric(cell['markdown'])]
        accepted = []
        for cell in values:
            state = _safe_states(index, table, cell)
            period = (state or {}).get('period', {}).get('value') or {}
            if state and period.get('period_kind') == 'instant' and period.get('period_end') in request['dates']:
                accepted.append({'source_id': _sid(cell), 'states': state,
                                 'date': period['period_end']})
        if {value['date'] for value in accepted} != request['dates']:
            continue
        candidates.append({'table_id': tid, 'proofs': proofs, 'foreign': foreign,
            'label_source_id': _sid(label), 'period_cell_witnesses': accepted,
            'request_source_text': request['source_text'], 'source_fact_from_question': False})
    return {'reason': 'UNIQUE_CANONICAL_REQUIRED_SOURCE' if len(candidates) == 1 else 'MISSING_OR_AMBIGUOUS_REQUIRED_SOURCE',
            'selection': candidates[0] if len(candidates) == 1 else None, 'candidate_count': len(candidates)}


def enrich(document, prepared):
    validate_prepared_input(prepared)
    if document.index['source_document_id'] != prepared['source_document_id']:
        raise ValueError('EXPLICIT_SOURCE_CONTEXT_DOCUMENT_MISMATCH')
    selected = locate(document, prepared)['selection']
    if selected is None:
        return deepcopy(prepared)
    index, tid = document.index, selected['table_id']
    required = {tid, selected['proofs']['heading']['source_unit_id'], selected['proofs']['report']['source_unit_id'],
                *selected['foreign']['header_ids'], selected['label_source_id']}
    for item in selected['period_cell_witnesses']:
        required.add(item['source_id'])
        required |= {proof['source_unit_id'] for dimension in ('period', 'unit')
                     for proof in item['states'][dimension]['witnesses']}
    if required <= set(prepared['source_catalog']):
        return deepcopy(prepared)
    output = deepcopy(prepared)
    catalog, payload = output['source_catalog'], output['evidence_payload']
    table = index['tables'][tid]
    added = []
    def add(sid):
        record = index['registry'][sid]
        if not record['text'].strip():
            return
        source = _source_record(record, origin_chunk_ids=['explicit_required_source_context/' + tid],
                                manifest_pdf=document.manifest.get('pdf') or {})
        if sid in catalog:
            if any(catalog[sid].get(key) != source.get(key) for key in
                    ('text', 'grounding', 'table_id', 'row', 'col', 'source_document_id')):
                raise ValueError('EXPLICIT_SOURCE_CONTEXT_CANONICAL_CONFLICT')
            return
        source['input_presence_proof'] = {'mode': VERSION, 'input_origin': 'EXPLICIT_REQUIRED_SOURCE_CONTEXT',
            'canonical_table_id': tid, 'raw_top5_membership_asserted': False}
        catalog[sid] = source
        added.append(sid)
    for sid in [tid, *[_sid(cell) for cell in table['cells']], *sorted(required)]:
        add(sid)
    context_ids = [selected['proofs'][key]['source_unit_id'] for key in ('report', 'heading')]
    context_ids += sorted(required - {tid, selected['label_source_id']} - {_sid(c) for c in table['cells']})
    context = {'items': [{'source_unit_id': sid, 'quote': index['registry'][sid]['text'],
        'relation': 'CANONICAL_OWNED_REQUIRED_TABLE_METADATA'} for sid in dict.fromkeys(context_ids)]}
    for cell in table['cells']:
        if not _numeric(cell['markdown']):
            continue
        state = _safe_states(index, table, cell)
        if state:
            for dimension in ('period', 'unit'):
                for proof in state[dimension]['witnesses']:
                    add(proof['source_unit_id'])
            output.setdefault('source_context_states', {})[_sid(cell)] = deepcopy(state)
    entry = {'evidence_id': tid, 'table_id': tid, 'table_text': index['registry'][tid]['text'],
        'source_context': context, 'input_origin': 'EXPLICIT_REQUIRED_SOURCE_CONTEXT',
        'source_requirement_proof': {'role': 'CURRENCY_RISK_FOREIGN_ONLY',
            'heading_source_id': selected['proofs']['heading']['source_unit_id'],
            'scope_source_id': selected['proofs']['report']['source_unit_id'],
            'source_scope': selected['proofs']['scope'], 'foreign_header_source_ids': selected['foreign']['header_ids'],
            'metric_row_source_id': selected['label_source_id'],
            'requested_period_source_ids': [w['source_id'] for w in selected['period_cell_witnesses']],
            'source_fact_from_question': False, 'atomic_operand_selected': False},
        'requested_source_text': selected['request_source_text']}
    payload['explicit_required_source_context'] = {'version': VERSION, 'tables': [entry],
        'raw_top5_changed': False, 'new_numeric_body_evidence_added': True,
        'candidate_policy': 'UNIQUE_SOURCE_ROLE_ROW_PERIOD_SCOPE_WITNESSES_NOT_RANKING'}
    indexed = {source['source_id'] for source in payload['citation_index']}
    for sid, source in catalog.items():
        if sid not in indexed:
            payload['citation_index'].append({key: deepcopy(source[key])
                for key in ('source_id', 'source_type', 'page', 'table_id', 'row', 'col', 'text')})
    output['explicit_source_context_recovery'] = {'version': VERSION, 'table_ids': [tid],
        'added_source_ids': added, 'new_numeric_body_evidence_added': True, 'raw_top5_changed': False}
    output['new_table_or_page_evidence_added'] = True
    output['source_catalog_sha256'] = _hash(catalog)
    output['context_sha256'] = _hash(payload)
    output['user_prompt'] = ('CÂU HỎI:\n' + payload['question'] + '\n\nRAG EVIDENCE TOP-5 VÀ CITATION INDEX:\n'
        + json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False))
    output['plain_user_prompt'] = output['user_prompt']
    validate_prepared_input(output)
    return output


def scope_context_hits(prepared):
    """Validator-only view of actual additional input, never fake raw Top5 hits."""
    output = []
    payload = prepared.get('evidence_payload') or {}
    container = payload.get('explicit_required_source_context') or {}
    if container.get('version') != VERSION:
        return output
    for entry in container.get('tables') or []:
        tid = entry.get('table_id')
        source = prepared.get('source_catalog', {}).get(tid) or {}
        if (entry.get('input_origin') != 'EXPLICIT_REQUIRED_SOURCE_CONTEXT'
                or entry.get('evidence_id') != tid or source.get('locator_precision') != 'TABLE'
                or source.get('text') != entry.get('table_text')):
            raise ValueError('EXPLICIT_SOURCE_CONTEXT_SCOPE_VIEW_DRIFT')
        output.append({'evidence_id': tid, 'source_context': deepcopy(entry['source_context']),
                       'input_origin': 'EXPLICIT_REQUIRED_SOURCE_CONTEXT'})
    return output


__all__ = ['VERSION', 'enrich', 'locate', 'scope_context_hits']
